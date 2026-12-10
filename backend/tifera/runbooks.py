"""Runbooks: named, ordered troubleshooting steps an operator walks through
in a terminal. SQLite on the PVC (same database file as the action log and
snippets, separate connection).

Commands may contain {{param}} placeholders. {{namespace}}, {{pod}} and
{{container}} are filled from the terminal they run in; anything else is
asked for once per run. Tags link runbooks to pod-diagnosis codes
(diagnose.py: OOMKilled, CrashLoop, ProbeFailing, ...) so the pod page can
suggest the right one. A small starter set is seeded once; it can be edited
or deleted like any other runbook.
"""

import json
import logging
import os
import re
import sqlite3
import threading
import time

from . import config as cfg

log = logging.getLogger("tifera.runbooks")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runbooks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '[]',
    steps TEXT NOT NULL DEFAULT '[]',
    author TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tifera_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

MAX_STEPS = 50
MAX_TAGS = 20
MAX_COMMAND = 4000
_TAG_RE = re.compile(r"^[A-Za-z0-9][-A-Za-z0-9_.]{0,39}$")
PARAM_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]{0,39})\s*\}\}")
CONTEXT_PARAMS = ("namespace", "pod", "container")

STARTERS = [
    {"title": "Container keeps crashing", "tags": ["CrashLoop", "Exited", "StartError"],
     "description": "First checks inside a container that restarts. Run them quickly after "
                    "a restart, or in a debug container if it dies too fast.",
     "steps": [
         {"title": "What is PID 1 and how long has it run?", "command": "ps -o pid,etime,args 2>/dev/null || ps"},
         {"title": "Environment the app sees", "command": "env | sort"},
         {"title": "Free disk space (a full volume crashes many apps)", "command": "df -h"},
         {"title": "Can it resolve and reach its dependencies?",
          "command": "nslookup {{service}} 2>&1 | tail -4",
          "note": "{{service}}: a Service it talks to, e.g. postgres.db"},
     ]},
    {"title": "Out of memory", "tags": ["OOMKilled"],
     "description": "Compare the cgroup limit with current usage and find the biggest processes.",
     "steps": [
         {"title": "Memory limit (cgroup v2, then v1)",
          "command": "cat /sys/fs/cgroup/memory.max 2>/dev/null || cat /sys/fs/cgroup/memory/memory.limit_in_bytes"},
         {"title": "Current usage and peak",
          "command": "cat /sys/fs/cgroup/memory.current /sys/fs/cgroup/memory.peak 2>/dev/null || cat /sys/fs/cgroup/memory/memory.usage_in_bytes"},
         {"title": "OOM events so far", "command": "cat /sys/fs/cgroup/memory.events 2>/dev/null"},
         {"title": "Largest processes by resident memory",
          "command": "ps -eo rss,pid,args --sort=-rss 2>/dev/null | head || ps"},
     ]},
    {"title": "Readiness or liveness probe failing", "tags": ["ProbeFailing", "NotReady"],
     "description": "Call the probe endpoint from inside the container, the way the kubelet does.",
     "steps": [
         {"title": "Is anything listening?", "command": "netstat -tln 2>/dev/null || ss -tln"},
         {"title": "Call the probe endpoint",
          "command": "wget -qSO- http://127.0.0.1:{{port}}{{path}} 2>&1 | head -20 || curl -si http://127.0.0.1:{{port}}{{path}} | head -20",
          "note": "{{port}} and {{path}} as in the probe, e.g. 8080 and /healthz"},
     ]},
    {"title": "DNS and service connectivity", "tags": ["dns", "network"],
     "description": "Resolver configuration, cluster DNS and a TCP check to a Service.",
     "steps": [
         {"title": "Resolver configuration", "command": "cat /etc/resolv.conf"},
         {"title": "Cluster DNS answers?", "command": "nslookup kubernetes.default.svc 2>&1 | tail -3"},
         {"title": "Resolve the target", "command": "nslookup {{service}}.{{namespace}}.svc 2>&1 | tail -3"},
         {"title": "TCP connect to it", "command": "nc -zv -w 3 {{service}}.{{namespace}}.svc {{port}}"},
     ]},
]


def params_of(steps: list[dict]) -> list[str]:
    """Placeholders the user must fill (context ones excluded), in order."""
    seen: list[str] = []
    for s in steps:
        for text in (s.get("command", ""), s.get("note", "")):
            for name in PARAM_RE.findall(text):
                if name not in seen and name not in CONTEXT_PARAMS:
                    seen.append(name)
    return seen


def fill(command: str, values: dict) -> str:
    return PARAM_RE.sub(lambda m: str(values.get(m.group(1), m.group(0))), command)


def validate(data: dict) -> dict:
    title = str(data.get("title") or "").strip()
    if not 1 <= len(title) <= 120:
        raise ValueError("title must be 1-120 characters")
    description = str(data.get("description") or "").strip()[:2000]
    tags = data.get("tags") or []
    if not isinstance(tags, list) or len(tags) > MAX_TAGS:
        raise ValueError(f"tags must be a list of at most {MAX_TAGS}")
    tags = [str(t).strip() for t in tags if str(t).strip()]
    for t in tags:
        if not _TAG_RE.match(t):
            raise ValueError(f"invalid tag {t!r}: letters, digits, - _ . (max 40)")
    steps = data.get("steps") or []
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        raise ValueError(f"a runbook needs 1-{MAX_STEPS} steps")
    clean = []
    for i, s in enumerate(steps, 1):
        if not isinstance(s, dict):
            raise ValueError(f"step {i} must be an object")
        command = str(s.get("command") or "")
        if not command.strip() or len(command) > MAX_COMMAND:
            raise ValueError(f"step {i}: command must be 1-{MAX_COMMAND} characters")
        clean.append({"title": str(s.get("title") or "").strip()[:200],
                      "command": command, "note": str(s.get("note") or "").strip()[:500]})
    return {"title": title, "description": description, "tags": tags, "steps": clean}


class RunbookStore:
    def __init__(self) -> None:
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.Lock()

    def open(self, path: str | None = None) -> None:
        os.makedirs(cfg.DATA_DIR, exist_ok=True)
        self._conn = sqlite3.connect(path or os.path.join(cfg.DATA_DIR, "tifera.db"),
                                     check_same_thread=False, timeout=10)
        self._conn.executescript(_SCHEMA)
        self._conn.commit()
        self._seed()

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None

    def _seed(self) -> None:
        with self._lock:
            done = self._conn.execute(
                "SELECT value FROM tifera_meta WHERE key = 'runbooks_seeded'").fetchone()
            if done:
                return
            now = time.time()
            for rb in STARTERS:
                self._conn.execute(
                    "INSERT INTO runbooks (title, description, tags, steps, author, created, updated)"
                    " VALUES (?,?,?,?,?,?,?)",
                    (rb["title"], rb["description"], json.dumps(rb["tags"]),
                     json.dumps(rb["steps"]), "tifera", now, now))
            self._conn.execute("INSERT INTO tifera_meta (key, value) VALUES ('runbooks_seeded', '1')")
            self._conn.commit()
        log.info("seeded %d starter runbooks", len(STARTERS))

    @staticmethod
    def _row(r) -> dict:
        steps = json.loads(r[4])
        return {"id": r[0], "title": r[1], "description": r[2], "tags": json.loads(r[3]),
                "steps": steps, "params": params_of(steps), "author": r[5],
                "created": r[6], "updated": r[7]}

    def list(self, tag: str = "") -> list[dict]:
        if self._conn is None:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, title, description, tags, steps, author, created, updated"
                " FROM runbooks ORDER BY title COLLATE NOCASE").fetchall()
        out = [self._row(r) for r in rows]
        if tag:
            out = [rb for rb in out if tag.lower() in (t.lower() for t in rb["tags"])]
        return out

    def get(self, runbook_id: int) -> dict | None:
        if self._conn is None:
            return None
        with self._lock:
            r = self._conn.execute(
                "SELECT id, title, description, tags, steps, author, created, updated"
                " FROM runbooks WHERE id = ?", (runbook_id,)).fetchone()
        return self._row(r) if r else None

    def save(self, data: dict, author: str, runbook_id: int | None = None) -> dict:
        if self._conn is None:
            raise RuntimeError("runbook store not open")
        rb = validate(data)
        now = time.time()
        with self._lock:
            if runbook_id is None:
                cur = self._conn.execute(
                    "INSERT INTO runbooks (title, description, tags, steps, author, created, updated)"
                    " VALUES (?,?,?,?,?,?,?)",
                    (rb["title"], rb["description"], json.dumps(rb["tags"]),
                     json.dumps(rb["steps"]), author, now, now))
                runbook_id = cur.lastrowid
            else:
                cur = self._conn.execute(
                    "UPDATE runbooks SET title=?, description=?, tags=?, steps=?, author=?,"
                    " updated=? WHERE id=?",
                    (rb["title"], rb["description"], json.dumps(rb["tags"]),
                     json.dumps(rb["steps"]), author, now, runbook_id))
                if cur.rowcount == 0:
                    raise KeyError(runbook_id)
            self._conn.commit()
        return self.get(runbook_id)

    def delete(self, runbook_id: int) -> bool:
        if self._conn is None:
            return False
        with self._lock:
            cur = self._conn.execute("DELETE FROM runbooks WHERE id = ?", (runbook_id,))
            self._conn.commit()
        return cur.rowcount > 0


runbook_store = RunbookStore()
