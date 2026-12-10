"""Audit forwarding: formatting, action filters, and that emit() never blocks."""

import json
import logging

from tifera import audit
from tifera import config as cfg

ENTRY = {"ts": 1.0, "action": "pod_delete", "clientId": "", "clientName": "olu",
         "clientIp": "10.0.0.3", "namespace": "payments", "pod": "api-7f",
         "container": "", "detail": ""}


def test_summary_and_payload(monkeypatch):
    assert audit.summary(ENTRY) == "olu · pod_delete · payments/api-7f"
    assert audit.summary({"action": "login", "detail": "x" * 300}).endswith("...")
    monkeypatch.setattr(cfg, "CLUSTER_NAME", "prod-eu")
    assert json.loads(audit.payload(ENTRY, "slack")) == \
        {"text": "[TifEra prod-eu] olu · pod_delete · payments/api-7f"}
    body = json.loads(audit.payload(ENTRY, "json"))
    assert body["event"] == ENTRY and body["text"].startswith("[TifEra prod-eu]")


def test_action_filter():
    assert audit.wanted("pod_delete", "")
    assert audit.wanted("pod_delete", "login, pod_*")
    assert not audit.wanted("fs_upload", "login, pod_*")
    assert audit.wanted("login", " login ")


def test_emit_logs_json_and_queues_without_blocking(monkeypatch, caplog):
    monkeypatch.setattr(cfg, "AUDIT_STDOUT", True)
    monkeypatch.setattr(cfg, "AUDIT_WEBHOOK_ACTIONS", "pod_*")
    f = audit.AuditForwarder()
    with caplog.at_level(logging.INFO, logger="tifera.audit"):
        f.emit(ENTRY)
    assert json.loads(caplog.records[-1].getMessage()) == ENTRY
    assert f._queue.qsize() == 0          # webhook not started: nothing queued
    f._thread = object()                  # pretend the worker runs
    f.emit(ENTRY)
    f.emit({**ENTRY, "action": "fs_upload"})   # filtered out
    assert f._queue.qsize() == 1
    for _ in range(audit._QUEUE_MAX + 5):
        f.emit(ENTRY)
    assert f.dropped == 6 and f._queue.qsize() == audit._QUEUE_MAX


def test_actionlog_forwards_even_without_its_database(monkeypatch):
    from tifera.actionlog import ActionLog
    seen = []
    monkeypatch.setattr(audit.forwarder, "emit", seen.append)
    ActionLog().record("login", client_name="ada", client_ip="1.2.3.4")
    assert seen and seen[0]["action"] == "login" and seen[0]["clientName"] == "ada"
