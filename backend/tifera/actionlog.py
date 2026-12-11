"""Action log.

Every shell session, file transfer/edit and quick action is recorded with
timestamp, the authenticated username, client IP and target. SQLite on the
PVC; exportable as JSONL.

record() never blocks its caller: it is called from asyncio handlers, and a
commit fsyncs on the PVC (possibly network storage). Rows go through a queue
to one writer thread, which also applies the retention policy.

The rollback journal is kept on purpose (no WAL): WAL needs shared memory
and is unsafe on the network filesystems some ReadWriteOnce PVCs use.
"""

import json
import logging
import os
import queue
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator

from . import config as cfg
from .audit import forwarder

log = logging.getLogger("tifera.actionlog")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    action TEXT NOT NULL,
    client_id TEXT,
    client_name TEXT,
    client_ip TEXT,
    namespace TEXT,
    pod TEXT,
    container TEXT,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_actions_ts ON actions (ts);
"""

_INSERT = ("INSERT INTO actions (ts, action, client_id, client_name, client_ip,"
           " namespace, pod, container, detail) VALUES (?,?,?,?,?,?,?,?,?)")
_COLUMNS = "ts, action, client_id, client_name, client_ip, namespace, pod, container, detail"
_KEYS = ("ts", "action", "clientId", "clientName", "clientIp",
         "namespace", "pod", "container", "detail")

MAX_RECENT = 10_000
_PRUNE_EVERY = 3600     # seconds between retention passes
_BATCH = 500
_STOP = object()


def clamp_limit(limit: int) -> int:
    return max(1, min(int(limit), MAX_RECENT))


class ActionLog:
    def __init__(self) -> None:
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.Lock()          # serializes use of _conn
        self._queue: queue.Queue = queue.Queue(maxsize=10_000)
        self._writer: threading.Thread | None = None
        self._last_prune = 0.0

    def open(self) -> None:
        os.makedirs(cfg.DATA_DIR, exist_ok=True)
        path = os.path.join(cfg.DATA_DIR, "tifera.db")
        conn = sqlite3.connect(path, check_same_thread=False, timeout=10)
        conn.executescript(_SCHEMA)
        conn.commit()
        self._conn = conn
        self._prune()
        self._writer = threading.Thread(target=self._write_loop,
                                        name="actionlog-writer", daemon=True)
        self._writer.start()
        log.info("action log at %s (retention: %s)", path,
                 f"{cfg.ACTIONLOG_RETENTION_DAYS} days"
                 if cfg.ACTIONLOG_RETENTION_DAYS > 0 else "forever")

    def close(self) -> None:
        if self._conn is None:
            return
        if self._writer and self._writer.is_alive():
            self._queue.put(_STOP)
            self._writer.join(timeout=5)
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def record(self, action: str, *, client_id: str = "", client_name: str = "",
               client_ip: str = "", namespace: str = "", pod: str = "",
               container: str = "", detail: str = "") -> None:
        row = (time.time(), action, client_id, client_name, client_ip,
               namespace, pod, container, detail)
        forwarder.emit(dict(zip(_KEYS, row, strict=True)))
        if self._conn is None:
            return
        try:
            self._queue.put_nowait(row)
        except queue.Full:
            log.error("action log queue full - dropped %r by %s", action, client_name)

    def flush(self, timeout: float = 5.0) -> bool:
        """Wait until everything recorded so far is committed."""
        if self._conn is None or not (self._writer and self._writer.is_alive()):
            return True
        done = threading.Event()
        self._queue.put(done)
        return done.wait(timeout)

    # -- writer thread -----------------------------------------------------

    def _write_loop(self) -> None:
        while True:
            item = self._queue.get()
            rows, events, stop = [], [], False
            while True:
                if item is _STOP:
                    stop = True
                elif isinstance(item, threading.Event):
                    events.append(item)
                else:
                    rows.append(item)
                if stop or len(rows) >= _BATCH:
                    break
                try:
                    item = self._queue.get_nowait()
                except queue.Empty:
                    break
            if rows:
                try:
                    with self._lock:
                        if self._conn is not None:
                            self._conn.executemany(_INSERT, rows)
                            self._conn.commit()
                except sqlite3.Error as exc:
                    log.error("action log write failed (%d rows lost): %s", len(rows), exc)
            for ev in events:
                ev.set()
            if stop:
                return
            if time.time() - self._last_prune > _PRUNE_EVERY:
                self._prune()

    def _prune(self) -> None:
        self._last_prune = time.time()
        if cfg.ACTIONLOG_RETENTION_DAYS <= 0:
            return
        cutoff = time.time() - cfg.ACTIONLOG_RETENTION_DAYS * 86400
        try:
            with self._lock:
                if self._conn is None:
                    return
                cur = self._conn.execute("DELETE FROM actions WHERE ts < ?", (cutoff,))
                self._conn.commit()
            if cur.rowcount:
                log.info("action log retention: removed %d entries older than %d days",
                         cur.rowcount, cfg.ACTIONLOG_RETENTION_DAYS)
        except sqlite3.Error as exc:
            log.error("action log retention pass failed: %s", exc)

    # -- readers -----------------------------------------------------------

    def recent(self, limit: int = 200,
               keep: Callable[[dict], bool] | None = None) -> list[dict]:
        """The newest `limit` rows, newest first. With `keep`, the newest
        `limit` rows it accepts: the filter must run before the limit, or a
        namespace-scoped reader gets whatever of the cluster-wide newest
        page is theirs - often nothing."""
        limit = clamp_limit(limit)
        out: list[dict] = []
        before = (1 << 63) - 1      # SQLite's largest rowid
        while len(out) < limit:
            with self._lock:
                if self._conn is None:
                    break
                rows = self._conn.execute(
                    f"SELECT id, {_COLUMNS} FROM actions WHERE id < ? ORDER BY id DESC LIMIT ?",  # noqa: S608
                    (before, limit if keep is None else _BATCH)).fetchall()
            for row in rows:
                entry = dict(zip(_KEYS, row[1:], strict=True))
                if keep is None or keep(entry):
                    out.append(entry)
            if keep is None or len(rows) < _BATCH:
                break
            before = rows[-1][0]
        return out[:limit]

    def iter_jsonl(self) -> Iterator[str]:
        """Every row, oldest first, one JSON document per item. Reads in
        batches so a large log is never materialized at once."""
        last_id = 0
        while True:
            with self._lock:
                if self._conn is None:
                    return
                rows = self._conn.execute(
                    f"SELECT id, {_COLUMNS} FROM actions WHERE id > ? ORDER BY id LIMIT ?",  # noqa: S608
                    (last_id, _BATCH)).fetchall()
            if not rows:
                return
            for row in rows:
                last_id = row[0]
                yield json.dumps(dict(zip(_KEYS, row[1:], strict=True)))

    def export_jsonl(self) -> str:
        return "\n".join(self.iter_jsonl())


actionlog = ActionLog()
