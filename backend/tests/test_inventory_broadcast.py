"""Inventory watch loop (re-watch instead of re-list) and the events
broadcaster's overflow -> resync behaviour."""

import asyncio
from types import SimpleNamespace

from tifera import inventory as inv_module
from tifera.broadcast import RESYNC, Broadcaster


class FakeV1:
    def __init__(self):
        self.lists = 0

    def list_pod_for_all_namespaces(self, **kw):
        self.lists += 1
        return SimpleNamespace(items=[], metadata=SimpleNamespace(resource_version="100"))


def test_watch_window_end_resumes_without_relisting(monkeypatch):
    v1 = FakeV1()
    streams = []
    watcher = inv_module.InventoryWatcher()

    class FakeWatch:
        def __init__(self):
            self.resource_version = None

        def stream(self, fn, **kw):
            streams.append(kw)
            # a bookmark advances the version without touching the inventory
            self.resource_version = str(int(kw["resource_version"]) + 5)
            yield {"type": "BOOKMARK", "object": {"metadata": {"resourceVersion": self.resource_version}}}
            if len(streams) >= 3:
                watcher._stop.set()

    monkeypatch.setattr(inv_module.client, "CoreV1Api", lambda: v1)
    monkeypatch.setattr(inv_module.watch, "Watch", FakeWatch)
    monkeypatch.setattr(inv_module.broadcaster, "publish", lambda msg: None)
    watcher._run()

    assert v1.lists == 1, "a normal end of the watch window must not trigger a full LIST"
    assert [s["resource_version"] for s in streams] == ["100", "105", "110"]
    assert all(s["allow_watch_bookmarks"] for s in streams)


def test_watch_410_triggers_full_resync(monkeypatch):
    v1 = FakeV1()
    calls = []
    watcher = inv_module.InventoryWatcher()

    class GoneWatch:
        resource_version = None

        def stream(self, fn, **kw):
            calls.append(kw["resource_version"])
            if len(calls) >= 2:
                watcher._stop.set()
            raise inv_module.client.ApiException(status=410, reason="Gone")
            yield  # pragma: no cover

    monkeypatch.setattr(inv_module.client, "CoreV1Api", lambda: v1)
    monkeypatch.setattr(inv_module.watch, "Watch", GoneWatch)
    monkeypatch.setattr(inv_module.broadcaster, "publish", lambda msg: None)
    watcher._run()
    assert v1.lists == 2


def test_slow_subscriber_gets_resync_instead_of_silent_gaps():
    async def scenario():
        b = Broadcaster()
        b.bind_loop(asyncio.get_running_loop())
        q = b.subscribe()
        for i in range(q.maxsize + 5):
            b._publish_on_loop({"type": "pod", "n": i})
        items = []
        while not q.empty():
            items.append(q.get_nowait())
        return items

    items = asyncio.run(scenario())
    assert items[0] == RESYNC
    # the backlog (and the message that overflowed) is superseded by the
    # snapshot the marker triggers; later deltas follow it in order
    assert [m["n"] for m in items[1:]] == list(range(1001, 1005))


def test_pod_summary_names_its_controller():
    from datetime import UTC, datetime

    from tifera.inventory import pod_summary

    def pod(owners):
        return SimpleNamespace(
            metadata=SimpleNamespace(uid="u", namespace="ns", name="p", labels={},
                                     deletion_timestamp=None, owner_references=owners,
                                     creation_timestamp=datetime.now(UTC)),
            spec=SimpleNamespace(containers=[], node_name="n1"),
            status=SimpleNamespace(phase="Running", reason=None, container_statuses=[]))

    rs = SimpleNamespace(kind="ReplicaSet", name="web-5d", controller=True)
    assert pod_summary(pod([rs]))["controller"] == "ReplicaSet/web-5d"
    other = SimpleNamespace(kind="ConfigMap", name="x", controller=None)
    assert pod_summary(pod([other]))["controller"] == ""
    assert pod_summary(pod(None))["controller"] == ""
