"""Audit forwarding: every action-log entry also leaves the pod.

The SQLite action log lives on TifEra's own PVC, which an admin can delete
along with the history. Copies go to:

- stdout, one JSON document per line on the `tifera.audit` logger
  (TIFERA_AUDIT_STDOUT, default on) - picked up by whatever already ships
  the cluster's container logs;
- an HTTP webhook (TIFERA_AUDIT_WEBHOOK_URL), e.g. a Slack/Mattermost
  incoming webhook or a log collector's HTTP input, optionally only for
  some actions (TIFERA_AUDIT_WEBHOOK_ACTIONS).

emit() never blocks: the webhook is posted from one worker thread through a
bounded queue; when the receiver is down entries are dropped (and counted),
never buffered without limit. The SQLite log remains the record of truth.
"""

import json
import logging
import queue
import threading
import time
import urllib.error
import urllib.request

from . import config as cfg

log = logging.getLogger("tifera.audit-forwarder")
audit_log = logging.getLogger("tifera.audit")

_QUEUE_MAX = 1000
_TIMEOUT = 5
_RETRIES = 2


def summary(entry: dict) -> str:
    """One readable line for chat webhooks: "olu · pod_delete · payments/api-7f"."""
    target = "/".join(x for x in (entry.get("namespace"), entry.get("pod"),
                                  entry.get("container")) if x)
    parts = [entry.get("clientName") or "someone", entry.get("action", "?")]
    if target:
        parts.append(target)
    detail = entry.get("detail") or ""
    if detail:
        parts.append(detail if len(detail) <= 200 else detail[:197] + "...")
    return " · ".join(parts)


def wanted(action: str, spec: str) -> bool:
    """spec: comma list of action names or prefixes ending in '*'; empty = all."""
    items = [s.strip() for s in spec.split(",") if s.strip()]
    if not items:
        return True
    return any(action.startswith(i[:-1]) if i.endswith("*") else action == i for i in items)


def payload(entry: dict, fmt: str) -> bytes:
    text = f"[TifEra{' ' + cfg.CLUSTER_NAME if cfg.CLUSTER_NAME else ''}] {summary(entry)}"
    body = {"text": text} if fmt == "slack" else {"text": text, "event": entry}
    return json.dumps(body).encode()


class AuditForwarder:
    def __init__(self) -> None:
        self._queue: queue.Queue = queue.Queue(maxsize=_QUEUE_MAX)
        self._thread: threading.Thread | None = None
        self.sent = 0
        self.dropped = 0
        self.failed = 0

    def start(self) -> None:
        url = cfg.AUDIT_WEBHOOK_URL
        if not url:
            return
        if not url.startswith(("https://", "http://")):
            log.error("TIFERA_AUDIT_WEBHOOK_URL must be an http(s) URL - webhook disabled")
            return
        self._thread = threading.Thread(target=self._run, name="audit-webhook", daemon=True)
        self._thread.start()
        log.info("audit webhook enabled (%s format%s)", cfg.AUDIT_WEBHOOK_FORMAT,
                 f", actions: {cfg.AUDIT_WEBHOOK_ACTIONS}" if cfg.AUDIT_WEBHOOK_ACTIONS else "")

    def emit(self, entry: dict) -> None:
        if cfg.AUDIT_STDOUT:
            try:
                audit_log.info(json.dumps(entry, sort_keys=True))
            except (TypeError, ValueError):
                log.exception("audit entry not serializable: %r", entry.get("action"))
        if self._thread is None or not wanted(entry.get("action", ""), cfg.AUDIT_WEBHOOK_ACTIONS):
            return
        try:
            self._queue.put_nowait(entry)
        except queue.Full:
            self.dropped += 1
            if self.dropped % 100 == 1:
                log.warning("audit webhook backlog full - %d entries dropped so far", self.dropped)

    def _run(self) -> None:
        while True:
            entry = self._queue.get()
            try:
                self._post(payload(entry, cfg.AUDIT_WEBHOOK_FORMAT))
            except Exception:   # an unsupervised daemon must not die
                log.exception("audit webhook worker error")

    def _post(self, body: bytes) -> None:
        req = urllib.request.Request(  # noqa: S310 - scheme checked in start()
            cfg.AUDIT_WEBHOOK_URL, data=body,
            headers={"Content-Type": "application/json", "User-Agent": "tifera-audit"})
        for attempt in range(_RETRIES + 1):
            try:
                with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:  # noqa: S310
                    resp.read(1024)
                self.sent += 1
                return
            except urllib.error.HTTPError as exc:
                if 400 <= exc.code < 500 and exc.code != 429:
                    self.failed += 1
                    log.warning("audit webhook refused an entry (HTTP %s)", exc.code)
                    return
                err = f"HTTP {exc.code}"
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                err = str(exc)
            if attempt < _RETRIES:
                time.sleep(1 + attempt * 2)
        self.failed += 1
        log.warning("audit webhook unreachable (%s) - entry dropped", err)


forwarder = AuditForwarder()
