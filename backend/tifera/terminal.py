"""Interactive shell sessions (the core feature).

A Session owns one `pods/exec` PTY stream against the K8s API. Sessions are
isolated per user: each has its own exec stream, PTY size, scrollback buffer
and lifecycle, and only its owner - the authenticated username, never a
browser-chosen ID - may reattach to it. Others may join only while the owner
shares it.

The session outlives the browser WebSocket: on drop, the PTY keeps running
for RECONNECT_GRACE_SECONDS and the scrollback buffer is replayed on
reattach. Sessions with no input/output for IDLE_TIMEOUT_SECONDS are closed.

The exec stream is binary end to end: decoding each WebSocket frame as UTF-8
corrupted any multibyte character split across a frame boundary.
"""

import codecs
import glob
import json
import logging
import os
import re
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable

from kubernetes import client
from kubernetes.stream import stream
from kubernetes.stream.ws_client import ERROR_CHANNEL, RESIZE_CHANNEL

from . import config as cfg
from .actionlog import actionlog
from .presence import presence, target_key

log = logging.getLogger("tifera.terminal")

# sink(chunk) receives PTY output; sink(None) means the session ended.
Sink = Callable[[bytes | None], None]


_HANDSHAKE = re.compile(r"Handshake status (\d{3})")
_STATUS_MESSAGE = re.compile(r'"message"\s*:\s*"((?:[^"\\]|\\.)*)"')


def describe_exec_error(exc: BaseException) -> str:
    """A sentence for the user from an exec failure. The websocket client
    reports a refused upgrade as status 0 with "Handshake status 404 ..."
    plus every response header; the API server's own message sits in the
    JSON body at the end."""
    text = str(getattr(exc, "reason", None) or exc)
    status = getattr(exc, "status", 0) or 0
    if m := _HANDSHAKE.search(text):
        status = int(m.group(1))
    found = _STATUS_MESSAGE.search(text)
    detail = found.group(1).replace('\\"', '"') if found else ""
    low = (detail or text).lower()
    if status == 404 or ("not found" in low and "container" not in low):
        return ("the pod no longer exists - it may have been deleted or replaced "
                "by a new one; pick it again in the inventory")
    if status == 403:
        return "Kubernetes refused the exec (TifEra's ServiceAccount needs pods/exec here)"
    if "not valid for pod" in low:
        return f"that container does not exist in this pod ({detail})"
    if "does not have a host assigned" in low:
        return ("the pod is still waiting for a node (Pending), so nothing runs yet; "
                "its events say why it cannot be scheduled")
    # The runtime says "container not found" for a container that is defined
    # but has not started (image pull failing, crash loop between restarts).
    if "container not found" in low or "not running" in low or "containercreating" in low \
            or "waiting" in low:
        return ("the container is not running (still starting, or failing to start), so there "
                "is nothing to open a shell in; its status and events say why")
    if status >= 500:
        return f"the node could not start the shell ({detail or f'HTTP {status}'})"
    first = (detail or text).strip().splitlines()[0] if (detail or text).strip() else ""
    return first[:200] or type(exc).__name__


class ShellNotFound(RuntimeError):
    """No usable shell in the target container; the console offers the
    ephemeral debug-container fallback when it sees this."""


class SessionLimit(RuntimeError):
    """The user already holds MAX_SESSIONS_PER_USER sessions."""


def _text(raw) -> str:
    if isinstance(raw, bytes):
        return raw.decode("utf-8", "replace")
    return raw or ""


def _open_exec(namespace: str, pod: str, container: str, shell: str | tuple):
    """Open a TTY exec stream running `shell` (an executable, or a full
    argv tuple for the node shell); raise ShellNotFound if the kubelet
    rejects it (typically: executable not found)."""
    v1 = client.CoreV1Api()
    ws = stream(v1.connect_get_namespaced_pod_exec, pod, namespace,
                container=container, command=[shell] if isinstance(shell, str) else list(shell),
                stdin=True, stdout=True, stderr=True, tty=True,
                binary=True, _preload_content=False)
    # A missing binary is reported on the error channel moments after the
    # handshake; wait briefly so the caller can try the next candidate.
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        ws.update(timeout=0.1)
        if not ws.is_open():
            try:
                reason = _text(ws.read_channel(ERROR_CHANNEL))
            except Exception:  # noqa: BLE001
                reason = ""
            name = shell if isinstance(shell, str) else shell[0]
            raise ShellNotFound(f"{name}: {reason.strip() or 'exec stream closed immediately'}")
        if ws.peek_stdout() or ws.peek_stderr():
            break  # the shell produced output (prompt) - it is alive
    return ws


class Session:
    def __init__(self, ws, *, namespace: str, pod: str, container: str,
                 shell: str, owner: str, client_id: str, client_ip: str) -> None:
        self.id = uuid.uuid4().hex[:16]
        self.namespace = namespace
        self.pod = pod
        self.container = container
        self.target = target_key(namespace, pod, container)
        self.shell = shell
        self.owner = owner              # authenticated username
        self.client_id = client_id      # browser instance, for the log only
        self.client_ip = client_ip
        self.created_at = time.time()
        self.last_activity = time.time()
        self.exit_message = ""
        self.closed = threading.Event()
        self.detached_at: float | None = time.time()  # no console attached yet
        self.shared = False   # collaborative: other users may join (feature 1)
        self._ws = ws
        self._send_lock = threading.Lock()
        self._buffer: deque[bytes] = deque()
        self._buffer_bytes = 0
        self._sinks: dict[str, Sink] = {}   # attach handle -> console feed
        self._sink_lock = threading.Lock()
        self._thread = threading.Thread(target=self._pump, name=f"term-{self.id}", daemon=True)
        self._cast = None
        self._cast_lock = threading.Lock()   # pump ("o") and resize ("r") both write
        self._cast_decoder = codecs.getincrementaldecoder("utf-8")("replace")
        if cfg.RECORD_SESSIONS:  # cast v2 file format
            try:
                cast_dir = os.path.join(cfg.DATA_DIR, "casts")
                os.makedirs(cast_dir, exist_ok=True)
                self._cast = open(os.path.join(cast_dir, f"{int(self.created_at)}-{self.id}.cast"),  # noqa: SIM115 - lives as long as the session
                                  "w", encoding="utf-8")
                self._cast.write(json.dumps({
                    "version": 2, "width": 80, "height": 24,
                    "timestamp": int(self.created_at),
                    "title": f"{self.target} ({owner})"}) + "\n")
            except OSError as exc:
                log.warning("session recording disabled for %s: %s", self.id, exc)
                self._cast = None

    # -- console attachment (one owner + optional collaborators) ---------

    def attach(self, sink: Sink) -> tuple[str, bytes]:
        """Register a console feed; returns (handle, scrollback-to-replay).
        A session may have several feeds at once when it is shared."""
        handle = uuid.uuid4().hex[:12]
        with self._sink_lock:
            self._sinks[handle] = sink
            self.detached_at = None
            replay = b"".join(self._buffer)
        if self.closed.is_set():
            sink(None)
        elif self.shared:
            self._announce_participants()
        return handle, replay

    def detach(self, handle: str) -> None:
        with self._sink_lock:
            self._sinks.pop(handle, None)
            empty = not self._sinks
            if empty:
                self.detached_at = time.time()
        if self.shared and not self.closed.is_set():
            self._announce_participants()

    def participant_count(self) -> int:
        with self._sink_lock:
            return len(self._sinks)

    def set_shared(self, on: bool, by: str) -> None:
        """Owner toggles collaboration. Shared sessions can be joined by any
        operator and everyone attached can type (tmux-style shared control)."""
        self.shared = on
        self._announce_participants()
        actionlog.record(
            "shell_share" if on else "shell_unshare",
            client_id=self.client_id, client_name=by,
            client_ip=self.client_ip, namespace=self.namespace, pod=self.pod,
            container=self.container, detail=json.dumps({"sessionId": self.id}))

    def _announce_participants(self) -> None:
        presence.set_shared(self.id, self.shared, self.participant_count())

    # -- browser -> PTY (blocking: callers run these off the event loop) ---

    def write_stdin(self, data: bytes) -> None:
        self.last_activity = time.time()
        try:
            with self._send_lock:
                self._ws.write_stdin(bytes(data))
        except Exception:  # noqa: BLE001 - session is closing; exit follows
            pass

    def resize(self, cols: int, rows: int) -> None:
        # Applies only to this session's own PTY.
        cols, rows = max(1, min(cols, 1000)), max(1, min(rows, 1000))
        try:
            with self._send_lock:
                self._ws.write_channel(
                    RESIZE_CHANNEL, json.dumps({"Width": cols, "Height": rows}).encode())
        except Exception:  # noqa: BLE001
            pass
        self._record("r", f"{cols}x{rows}")

    def close(self, reason: str) -> None:
        if not self.exit_message:
            self.exit_message = reason
        # websocket-client's close() performs a close handshake and can block
        # while the pump thread is mid-recv - never run it on the event loop.
        threading.Thread(target=self._close_ws, name=f"close-{self.id}",
                         daemon=True).start()

    def _close_ws(self) -> None:
        try:
            self._ws.close()
        except Exception:  # noqa: BLE001
            pass

    # -- PTY -> console ----------------------------------------------------

    def _pump(self) -> None:
        ws = self._ws
        try:
            while ws.is_open():
                ws.update(timeout=1)
                out = b""
                if ws.peek_stdout():
                    out += ws.read_stdout()
                if ws.peek_stderr():
                    out += ws.read_stderr()
                if out:
                    self.last_activity = time.time()
                    self._emit(out)
        except Exception as exc:  # noqa: BLE001
            if not self.exit_message:
                self.exit_message = f"exec stream error: {exc}"
        if not self.exit_message:
            try:
                status = json.loads(_text(ws.read_channel(ERROR_CHANNEL)) or "{}")
                self.exit_message = (status.get("message") or "shell exited"
                                     if status.get("status") != "Success" else "shell exited")
            except Exception:  # noqa: BLE001
                self.exit_message = "shell exited"
        self._finalize()

    def _emit(self, chunk: bytes) -> None:
        with self._sink_lock:
            self._remember(chunk)
            sinks = list(self._sinks.values())
        self._record("o", self._cast_decoder.decode(chunk))
        for sink in sinks:
            sink(chunk)

    def _remember(self, chunk: bytes) -> None:
        """Append to the replay buffer, keeping at most REPLAY_BYTES."""
        limit = max(cfg.REPLAY_BYTES, 1)
        if len(chunk) >= limit:
            self._buffer.clear()
            chunk = chunk[-limit:]
            self._buffer_bytes = 0
        self._buffer.append(chunk)
        self._buffer_bytes += len(chunk)
        while self._buffer_bytes > limit and len(self._buffer) > 1:
            self._buffer_bytes -= len(self._buffer.popleft())

    def replay_size(self) -> int:
        with self._sink_lock:
            return self._buffer_bytes

    def _record(self, kind: str, data: str) -> None:
        if not self._cast or not data:
            return
        line = json.dumps([round(time.time() - self.created_at, 6), kind, data]) + "\n"
        with self._cast_lock:
            try:
                if self._cast:
                    self._cast.write(line)
            except (OSError, ValueError):
                pass

    def _finalize(self) -> None:
        self.closed.set()
        with self._cast_lock:
            if self._cast:
                try:
                    self._cast.close()
                except OSError:
                    pass
                self._cast = None
        presence.remove(self.id)
        actionlog.record(
            "shell_close", client_id=self.client_id, client_name=self.owner,
            client_ip=self.client_ip, namespace=self.namespace, pod=self.pod,
            container=self.container,
            detail=json.dumps({"sessionId": self.id, "reason": self.exit_message,
                               "durationSeconds": round(time.time() - self.created_at, 1)}))
        with self._sink_lock:
            sinks = list(self._sinks.values())
        for sink in sinks:
            sink(None)
        sessions._discard(self.id)
        log.info("session %s closed (%s)", self.id, self.exit_message)


class SessionManager:
    def __init__(self) -> None:
        self._sessions: dict[str, Session] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()

    def start(self) -> None:
        if cfg.RECORD_SESSIONS:
            self._prune_casts()
        threading.Thread(target=self._reap_loop, name="session-reaper", daemon=True).start()

    @staticmethod
    def _prune_casts() -> None:
        """Recording retention: drop cast files older than CAST_RETENTION_DAYS."""
        cutoff = time.time() - cfg.CAST_RETENTION_DAYS * 86400
        for path in glob.glob(os.path.join(cfg.DATA_DIR, "casts", "*.cast")):
            try:
                if os.path.getmtime(path) < cutoff:
                    os.remove(path)
            except OSError:
                pass

    def stop(self) -> None:
        self._stop.set()

    def create(self, namespace: str, pod: str, container: str, *,
               owner: str, client_id: str, client_ip: str,
               shell: str | tuple | None = None) -> Session:
        if self.count_for(owner) >= cfg.MAX_SESSIONS_PER_USER:
            raise SessionLimit(f"you already have {cfg.MAX_SESSIONS_PER_USER} open "
                               "sessions - close some first")
        # Auto-detection order bash -> sh -> ash, user-overridable.
        candidates = (shell,) if shell else cfg.SHELL_CANDIDATES
        ws = None
        last_error: Exception | None = None
        for candidate in candidates:
            try:
                ws = _open_exec(namespace, pod, container, candidate)
                break
            except ShellNotFound as exc:
                last_error = exc
        if ws is None:
            tried = ", ".join(c if isinstance(c, str) else c[0] for c in candidates)
            raise ShellNotFound(
                f"no usable shell in {target_key(namespace, pod, container)} "
                f"(tried {tried}) - last error: {last_error}")
        if not isinstance(candidate, str):
            candidate = " ".join(candidate[:2]) + " …"     # display/log form
        session = Session(ws, namespace=namespace, pod=pod, container=container,
                          shell=candidate, owner=owner, client_id=client_id,
                          client_ip=client_ip)
        with self._lock:
            self._sessions[session.id] = session
        session._thread.start()
        presence.add(session.id, namespace, pod, container, owner)
        actionlog.record(
            "shell_open", client_id=client_id, client_name=owner,
            client_ip=client_ip, namespace=namespace, pod=pod, container=container,
            detail=json.dumps({"sessionId": session.id, "shell": candidate}))
        log.info("session %s opened by %s (%s) on %s [%s]",
                 session.id, owner, client_ip, session.target, candidate)
        return session

    def count(self) -> int:
        with self._lock:
            return len(self._sessions)

    def count_for(self, owner: str) -> int:
        with self._lock:
            return sum(1 for s in self._sessions.values()
                       if s.owner == owner and not s.closed.is_set())

    def get(self, session_id: str, owner: str) -> Session | None:
        """Reattach: only the user who opened the session."""
        with self._lock:
            s = self._sessions.get(session_id)
        if s is None or s.owner != owner or s.closed.is_set():
            return None
        return s

    def get_joinable(self, session_id: str, user: str) -> Session | None:
        """A session `user` may attach to: the owner always may (reconnect);
        anyone else only while the owner shares it."""
        with self._lock:
            s = self._sessions.get(session_id)
        if s is None or s.closed.is_set():
            return None
        if s.owner == user or s.shared:
            return s
        return None

    def close_all(self, reason: str) -> None:
        """Graceful shutdown."""
        with self._lock:
            active = list(self._sessions.values())
        for s in active:
            s.close(reason)

    def _discard(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(session_id, None)

    def _reap_loop(self) -> None:
        while not self._stop.wait(5):
            now = time.time()
            with self._lock:
                active = list(self._sessions.values())
            for s in active:
                try:
                    if s.closed.is_set():
                        continue
                    if (s.detached_at is not None
                            and now - s.detached_at > cfg.RECONNECT_GRACE_SECONDS):
                        s.close("reconnect grace expired")
                    elif now - s.last_activity > cfg.IDLE_TIMEOUT_SECONDS:
                        s.close("idle timeout")
                except Exception:
                    # stop the reaper from ever running again (it is a
                    # daemon thread with no supervisor).
                    log.exception("session reaper failed on session %s", s.id)


sessions = SessionManager()
