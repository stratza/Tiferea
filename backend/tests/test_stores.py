"""SQLite-backed stores: action log and snippets."""

import json

from tifera import config as cfg
from tifera.actionlog import ActionLog
from tifera.snippets import SnippetStore


def test_actionlog_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    log = ActionLog()
    log.open()
    try:
        log.record("shell_open", client_id="c1", client_name="alice",
                   client_ip="10.0.0.5", namespace="ns", pod="p", container="c",
                   detail=json.dumps({"shell": "bash"}))
        log.record("file_upload", client_id="c2", namespace="ns", pod="p",
                   container="c", detail=json.dumps({"path": "/tmp/x", "bytes": 42}))
        assert log.flush()   # record() is asynchronous

        rows = log.recent()
        assert len(rows) == 2
        assert rows[0]["action"] == "file_upload"  # newest first
        assert rows[1]["clientName"] == "alice"
        assert rows[1]["clientIp"] == "10.0.0.5"

        lines = log.export_jsonl().splitlines()
        assert len(lines) == 2
        assert json.loads(lines[0])["action"] == "shell_open"  # oldest first
    finally:
        log.close()


def test_actionlog_closed_is_safe():
    log = ActionLog()
    log.record("noop")          # before open: silently dropped
    assert log.recent() == []
    assert log.export_jsonl() == ""
    assert log.flush()


def test_actionlog_retention_and_full_export(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(cfg, "ACTIONLOG_RETENTION_DAYS", 1)
    log = ActionLog()
    log.open()
    try:
        # Backdate one row past the retention window, then reopen to prune.
        log.record("old")
        log.record("new")
        assert log.flush()
        with log._lock:
            log._conn.execute("UPDATE actions SET ts = ts - 3 * 86400 WHERE action = 'old'")
            log._conn.commit()
        log._prune()
        assert [r["action"] for r in log.recent()] == ["new"]

        # Export is not capped and streams every row, oldest first.
        for i in range(1200):
            log.record(f"a{i}")
        assert log.flush()
        exported = [json.loads(line)["action"] for line in log.iter_jsonl()]
        assert len(exported) == 1201
        assert exported[0] == "new" and exported[-1] == "a1199"
    finally:
        log.close()


def test_actionlog_limit_is_clamped(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    log = ActionLog()
    log.open()
    try:
        for i in range(3):
            log.record(f"a{i}")
        assert log.flush()
        assert len(log.recent(limit=-1)) == 1      # not "LIMIT -1" = unlimited
        assert len(log.recent(limit=0)) == 1
        assert len(log.recent(limit=10**9)) == 3
    finally:
        log.close()


def test_snippets_crud(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    store = SnippetStore()
    store.open()
    try:
        added = store.add("disk hogs", "du -sh /* 2>/dev/null | sort -h | tail")
        assert added["id"] > 0
        store.add("listeners", "netstat -tlnp")

        names = [s["name"] for s in store.list()]
        assert names == ["disk hogs", "listeners"]  # sorted by name

        store.delete(added["id"])
        assert [s["name"] for s in store.list()] == ["listeners"]
    finally:
        store.close()


def test_actionlog_filter_runs_before_the_limit(tmp_path, monkeypatch):
    # A namespace-scoped reader asking for the newest N must get its newest N,
    # not its share of the cluster-wide newest N (which is often empty).
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    log = ActionLog()
    log.open()
    try:
        for i in range(3):
            log.record("mine", namespace="team-a", detail=str(i))
        for _ in range(1200):           # several read batches of other namespaces
            log.record("other", namespace="team-b")
        assert log.flush()
        keep = lambda e: e["namespace"] == "team-a"   # noqa: E731
        rows = log.recent(limit=6, keep=keep)
        assert [r["detail"] for r in rows] == ["2", "1", "0"]
        assert [r["detail"] for r in log.recent(limit=2, keep=keep)] == ["2", "1"]
        assert len(log.recent(limit=6)) == 6
        assert log.recent(limit=5, keep=lambda e: False) == []
    finally:
        log.close()
