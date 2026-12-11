"""Exec-based file operations - no agent in the target.

Every operation is a short non-TTY exec in the target container over a
binary WebSocket stream. Transfers are `cat`/`tar` pipes; nothing
is staged on TifEra's own filesystem.

The exec protocol cannot half-close stdin, so commands that read from stdin
use `head -c <n>` with an exact byte count instead of waiting for EOF. They
must also keep the exec's stdout open until the copy ends (see write_file).

User-supplied paths always follow a `--` so a name like `-rf` is an operand,
never an option (GNU coreutils and busybox both honour `--`).
"""

import json
import logging
import re
import shlex
import threading
import time
from collections.abc import Iterator

from kubernetes import client
from kubernetes.stream import stream
from kubernetes.stream.ws_client import ERROR_CHANNEL
from websocket import WebSocketException

log = logging.getLogger("tifera.fsops")

_WRITE_CHUNK = 256 * 1024

_NO_SHELL_HINT = (
    "this container has no shell or core utilities - it looks distroless or "
    "scratch. File browsing and transfer run commands (sh, ls, cat, tar) "
    "inside the target, so they aren't available here. Open a terminal and "
    "use the ephemeral debug container to inspect its filesystem instead.")


class ExecError(RuntimeError):
    pass


class NoShellError(ExecError):
    """The target container ships no shell / coreutils (distroless/scratch)."""


def _looks_shellless(text: str) -> bool:
    low = text.lower()
    return ("executable file not found" in low
            or "exec format error" in low
            or ('"sh"' in text and "not found" in low)
            or ("no such file or directory" in low and "oci runtime exec" in low))


def _connect(namespace: str, pod: str, container: str, argv: list[str], *,
             stdin: bool = False):
    v1 = client.CoreV1Api()
    return stream(v1.connect_get_namespaced_pod_exec, pod, namespace,
                  container=container, command=argv,
                  stdin=stdin, stdout=True, stderr=True, tty=False,
                  binary=True, _preload_content=False)


_NO_STATUS = "exec stream ended without an exit status (connection lost?)"


def _exit_info(ws) -> tuple[int, str]:
    """(exit code, message) from the exec status channel. The kubelet always
    sends a status before closing, so a missing or unreadable one means the
    stream was cut - report a failure, never a silent success."""
    try:
        raw = ws.read_channel(ERROR_CHANNEL)
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        status = json.loads(raw) if raw else {}
    except Exception:  # noqa: BLE001
        return 1, _NO_STATUS
    if not isinstance(status, dict) or not status:
        return 1, _NO_STATUS
    if status.get("status") == "Success":
        return 0, ""
    code = 1
    for cause in (status.get("details") or {}).get("causes") or []:
        if cause.get("reason") == "ExitCode":
            try:
                code = int(cause.get("message") or 1)
            except ValueError:
                pass
    return code, status.get("message") or ""


def run(namespace: str, pod: str, container: str, argv: list[str], *,
        stdin_bytes: bytes | None = None, timeout: float = 60,
        ) -> tuple[int, bytes, bytes]:
    """Run argv to completion; returns (exit_code, stdout, stderr)."""
    ws = _connect(namespace, pod, container, argv, stdin=stdin_bytes is not None)
    out, err = bytearray(), bytearray()
    try:
        if stdin_bytes:
            for i in range(0, len(stdin_bytes), _WRITE_CHUNK):
                ws.write_stdin(stdin_bytes[i:i + _WRITE_CHUNK])
        deadline = time.monotonic() + timeout
        while ws.is_open():
            if time.monotonic() > deadline:
                raise ExecError(f"exec timed out after {timeout:.0f}s: {argv[0]}")
            ws.update(timeout=1)
            if ws.peek_stdout():
                out += ws.read_stdout()
            if ws.peek_stderr():
                err += ws.read_stderr()
        if ws.peek_stdout():
            out += ws.read_stdout()
        if ws.peek_stderr():
            err += ws.read_stderr()
        code, msg = _exit_info(ws)
    except (OSError, WebSocketException) as exc:
        # The server ended the stream mid-transfer (reset, broken pipe):
        # an ExecError the caller maps to a message, not a 500.
        raise ExecError(f"exec stream lost: {exc or type(exc).__name__}") from exc
    finally:
        ws.close()
    if code != 0 and not err and msg:
        err = bytearray(msg.encode())
    return code, bytes(out), bytes(err)


def _check(namespace: str, pod: str, container: str, argv: list[str],
           *, stdin_bytes: bytes | None = None, timeout: float = 60) -> bytes:
    code, out, err = run(namespace, pod, container, argv,
                         stdin_bytes=stdin_bytes, timeout=timeout)
    if code != 0:
        text = err.decode("utf-8", "replace").strip()
        if _looks_shellless(text):
            raise NoShellError(_NO_SHELL_HINT)
        raise ExecError(text or f"{argv[0]} failed (exit {code})")
    return out


# -- directory listing ------------------------------------------

_TYPES = {"d": "dir", "l": "link", "-": "file", "b": "block", "c": "char",
          "p": "fifo", "s": "socket"}


def parse_ls_line(line: str) -> dict | None:
    """Parse one `ls -lnA` line (GNU coreutils and busybox layouts)."""
    if not line or line.startswith("total"):
        return None
    f = line.split()
    if len(f) < 9 or len(f[0]) < 10:
        return None
    perms = f[0]
    if perms[0] in "bc" and f[4].endswith(","):  # device: "maj, min" not size
        size, rest = 0, f[9:]
    else:
        try:
            size = int(f[4])
        except ValueError:
            return None
        rest = f[8:]
    name = " ".join(rest)
    target = None
    if perms[0] == "l" and " -> " in name:
        name, target = name.split(" -> ", 1)
    return {
        "name": name,
        "type": _TYPES.get(perms[0], "file"),
        "perms": perms[1:10],
        "uid": f[2],
        "gid": f[3],
        "size": size,
        "mtimeText": " ".join(f[5:8]) if perms[0] not in "bc" else " ".join(f[6:9]),
        "linkTarget": target,
    }


def list_dir(namespace: str, pod: str, container: str, path: str) -> list[dict]:
    out = _check(namespace, pod, container, ["ls", "-lnA", "--", path], timeout=30)
    entries = []
    for line in out.decode("utf-8", "replace").splitlines():
        e = parse_ls_line(line)
        if e:
            entries.append(e)
    return entries


def stat_mtime(namespace: str, pod: str, container: str, path: str) -> int | None:
    """Unix mtime via `stat -c %Y`; None when stat is unavailable/fails."""
    return _stat_int(namespace, pod, container, path, "%Y")


def stat_size(namespace: str, pod: str, container: str, path: str) -> int | None:
    """File size in bytes via `stat -c %s`; None when stat is unavailable/fails."""
    return _stat_int(namespace, pod, container, path, "%s")


def _stat_int(namespace: str, pod: str, container: str, path: str,
              fmt: str) -> int | None:
    code, out, _ = run(namespace, pod, container,
                       ["stat", "-c", fmt, "--", path], timeout=15)
    if code != 0:
        return None
    try:
        return int(out.strip())
    except ValueError:
        return None


def exists(namespace: str, pod: str, container: str, path: str) -> bool:
    code, _, err = run(namespace, pod, container,
                       ["sh", "-c", f"test -e {shlex.quote(path)}"], timeout=15)
    if code != 0 and _looks_shellless(err.decode("utf-8", "replace")):
        raise NoShellError(_NO_SHELL_HINT)
    return code == 0


# -- small-file editor -----------------------------------------------

def read_file(namespace: str, pod: str, container: str, path: str,
              max_bytes: int) -> bytes:
    out = _check(namespace, pod, container,
                 ["head", "-c", str(max_bytes + 1), "--", path], timeout=30)
    if len(out) > max_bytes:
        raise ExecError(f"file larger than the {max_bytes} byte editor limit")
    return out


# Prints a file's size (through symlinks), or "?" when it is not a regular
# file (/dev/null and /proc report 0) or the container has neither stat nor wc.
_SIZE_FN = ('sz() { [ -f "$1" ] || { echo "?"; return; }; '
            'stat -L -c %s -- "$1" 2>/dev/null || { wc -c < "$1"; } 2>/dev/null || echo "?"; }')


def write_script(path: str, size: int, append: bool) -> str:
    """The shell for write_file. The trailing size report keeps the shell -
    and so the exec's stdout - alive until `head` is done: as the last
    command of `sh -c` the writer is exec'd with stdout on the file, the
    stream's stdout closes at once, and containerd 2.x then ends the session
    while stdin is still arriving, leaving a truncated file behind a zero
    exit status. The sizes printed ("<before> <after>") are then checked."""
    q = shlex.quote(path)
    before = f"$(sz {q})" if append else "0"
    return (f"{_SIZE_FN}; b={before}; head -c {size} {'>>' if append else '>'} {q} || exit $?; "
            f'echo "$b $(sz {q})"')


def written_bytes(report: bytes, append: bool) -> int | None:
    """Bytes the write added, from write_script's report; None when the
    container could not tell (no stat or wc)."""
    parts = report.decode("ascii", "replace").split()
    if len(parts) < 2 or not (parts[-2].isdigit() and parts[-1].isdigit()):
        return None
    before, after = int(parts[-2]), int(parts[-1])
    return after - before if append else after


def write_file(namespace: str, pod: str, container: str, path: str,
               data: bytes, *, append: bool = False) -> None:
    out = _check(namespace, pod, container,
                 ["sh", "-c", write_script(path, len(data), append)],
                 stdin_bytes=data, timeout=300)
    got = written_bytes(out, append)
    if got is not None and got != len(data):
        raise ExecError(f"incomplete write: {got} of {len(data)} bytes reached {path} "
                        "(the exec stream was cut) - try again")


# -- download: streamed, directories as tar.gz -----------------------

_FIRST_BYTE_TIMEOUT = 60


def _stderr_text(ws) -> str:
    try:
        if ws.peek_stderr():
            return ws.read_stderr().decode("utf-8", "replace").strip()
    except Exception:  # noqa: BLE001
        pass
    return ""


def download(namespace: str, pod: str, container: str, path: str,
             *, as_tar: bool) -> Iterator[bytes]:
    """Stream a file (or a directory as tar.gz).

    The first chunk is read before returning, so a command that fails up
    front (permission denied, vanished path) raises ExecError - an HTTP
    error - instead of a 200 with an empty body. A failure after streaming
    has started can only be logged: the headers are already sent.
    """
    if not exists(namespace, pod, container, path):
        raise ExecError(f"no such file or directory: {path}")
    if as_tar:
        parent, _, name = path.rstrip("/").rpartition("/")
        argv = ["tar", "-cz", "-C", parent or "/", "--", name or "/"]
    else:
        argv = ["cat", "--", path]
    ws = _connect(namespace, pod, container, argv)

    first = b""
    try:
        deadline = time.monotonic() + _FIRST_BYTE_TIMEOUT
        while ws.is_open() and not first:
            if time.monotonic() > deadline:
                raise ExecError(f"{argv[0]} produced no output within "
                                f"{_FIRST_BYTE_TIMEOUT}s")
            ws.update(timeout=1)
            if ws.peek_stdout():
                first = ws.read_stdout()
        if not first and ws.peek_stdout():
            first = ws.read_stdout()
        if not first and not ws.is_open():
            code, msg = _exit_info(ws)
            if code != 0:
                err = _stderr_text(ws)
                if _looks_shellless(err):
                    raise NoShellError(_NO_SHELL_HINT)
                raise ExecError(err or msg or f"{argv[0]} failed (exit {code})")
    except BaseException:
        ws.close()
        raise

    def generate() -> Iterator[bytes]:
        try:
            if first:
                yield first
            while ws.is_open():
                ws.update(timeout=1)
                if ws.peek_stdout():
                    yield ws.read_stdout()
            if ws.peek_stdout():
                yield ws.read_stdout()
            code, msg = _exit_info(ws)
            if code != 0:
                log.warning("download of %s/%s/%s:%s ended with exit %d - the "
                            "client received a truncated body: %s",
                            namespace, pod, container, path, code,
                            _stderr_text(ws) or msg)
        finally:
            # An abandoned download is finalized wherever the generator is
            # garbage-collected - possibly the event loop - and close() does a
            # blocking close handshake. Never do that inline.
            threading.Thread(target=_close_quietly, args=(ws,),
                             name="exec-close", daemon=True).start()

    return generate()


def _close_quietly(ws) -> None:
    try:
        ws.close()
    except Exception:  # noqa: BLE001
        pass


# -- inline actions ---------------------------------------------------

def mkdir(namespace: str, pod: str, container: str, path: str) -> None:
    _check(namespace, pod, container, ["mkdir", "-p", "--", path], timeout=15)


def rename(namespace: str, pod: str, container: str, src: str, dst: str) -> None:
    _check(namespace, pod, container, ["mv", "--", src, dst], timeout=30)


def delete(namespace: str, pod: str, container: str, path: str) -> None:
    if path.rstrip("/") in ("", "/"):
        raise ExecError("refusing to delete /")
    _check(namespace, pod, container, ["rm", "-rf", "--", path], timeout=60)


# Octal (644, 0755) or comma-separated symbolic clauses (u+x, go-w, a=rX,u+w).
_MODE_RE = re.compile(
    r"^(?:[0-7]{3,4}|[ugoa]*[+=-][rwxXst]*(?:,[ugoa]*[+=-][rwxXst]*)*)$")


def valid_mode(mode: str) -> bool:
    return bool(_MODE_RE.match(mode or ""))


def chmod(namespace: str, pod: str, container: str, path: str, mode: str) -> None:
    if not valid_mode(mode):
        raise ExecError(f"invalid mode: {mode}")
    _check(namespace, pod, container, ["chmod", mode, "--", path], timeout=15)


# -- disk usage sampling (opt-in per request) ----------------------------------

def disk_usage(namespace: str, pod: str, container: str) -> list[dict]:
    out = _check(namespace, pod, container, ["df", "-P", "-k"], timeout=30)
    rows = []
    for line in out.decode("utf-8", "replace").splitlines()[1:]:
        f = line.split()
        if len(f) < 6:
            continue
        try:
            rows.append({
                "filesystem": f[0],
                "sizeKb": int(f[1]),
                "usedKb": int(f[2]),
                "availKb": int(f[3]),
                "mount": " ".join(f[5:]),
            })
        except ValueError:
            continue
    return rows
