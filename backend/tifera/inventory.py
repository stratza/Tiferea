"""Cluster inventory (namespaces → pods → containers) kept live with a
K8s watch stream and pushed to consoles as deltas over /ws/events.
"""

import logging
import threading
import time

from kubernetes import client, watch

from .broadcast import broadcaster

log = logging.getLogger("tifera.inventory")


def _container_state(status) -> str:
    if status is None or status.state is None:
        return "unknown"
    st = status.state
    if st.running:
        return "running"
    if st.waiting:
        return st.waiting.reason or "waiting"
    if st.terminated:
        return st.terminated.reason or "terminated"
    return "unknown"


def pod_summary(pod) -> dict:
    spec_containers = {c.name: c for c in (pod.spec.containers or [])}
    statuses = {s.name: s for s in (pod.status.container_statuses or [])}
    containers = []
    for name, c in spec_containers.items():
        s = statuses.get(name)
        res = c.resources
        containers.append({
            "name": name,
            "image": c.image,
            "ready": bool(s.ready) if s else False,
            "state": _container_state(s),
            "restarts": s.restart_count if s else 0,
            # Raw quantity strings; shown next to live usage.
            "requests": dict(res.requests) if res and res.requests else {},
            "limits": dict(res.limits) if res and res.limits else {},
        })
    # Surface the most useful status word (CrashLoopBackOff beats "Running").
    phase = pod.status.phase or "Unknown"
    reason = pod.status.reason or ""
    for c in containers:
        if c["state"] not in ("running", "unknown") and not c["ready"]:
            reason = c["state"]
            break
    if pod.metadata.deletion_timestamp is not None:
        reason = "Terminating"
    # "Kind/name" of the controlling owner, "" for a bare pod: deleting a bare
    # pod loses it for good, which the UI must say before a restart.
    ctrl = next((o for o in (pod.metadata.owner_references or []) if o.controller), None)
    return {
        "uid": pod.metadata.uid,
        "namespace": pod.metadata.namespace,
        "name": pod.metadata.name,
        "phase": phase,
        "reason": reason,
        "node": pod.spec.node_name or "",
        "createdAt": pod.metadata.creation_timestamp.isoformat()
        if pod.metadata.creation_timestamp else None,
        "restarts": sum(c["restarts"] for c in containers),
        "labels": pod.metadata.labels or {},
        "controller": f"{ctrl.kind}/{ctrl.name}" if ctrl else "",
        "containers": containers,
    }


class InventoryWatcher:
    """Maintains an in-memory snapshot of all pods and streams deltas."""

    def __init__(self) -> None:
        self._pods: dict[str, dict] = {}  # uid -> summary
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="inventory-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def snapshot(self) -> list[dict]:
        with self._lock:
            return list(self._pods.values())

    def count(self) -> int:
        with self._lock:
            return len(self._pods)

    def _run(self) -> None:
        """LIST once, then keep re-watching from the last resourceVersion seen
        (bookmarks keep it fresh on quiet clusters). A full LIST + snapshot
        broadcast happens only at start, after 410 Gone, or after an error -
        not every time the 5-minute watch window ends, which on a large
        cluster meant re-listing every pod every 5 minutes."""
        v1 = client.CoreV1Api()
        resource_version: str | None = None
        while not self._stop.is_set():
            if resource_version is None:
                resource_version = self._resync(v1)
                if resource_version is None:
                    self._stop.wait(5)
                    continue
            w = watch.Watch()
            try:
                for event in w.stream(v1.list_pod_for_all_namespaces,
                                      resource_version=resource_version,
                                      allow_watch_bookmarks=True,
                                      timeout_seconds=300):
                    if self._stop.is_set():
                        return
                    if event["type"] == "BOOKMARK":
                        continue   # only advances w.resource_version
                    self._apply(event["type"], event["object"])
                # Window ended normally: resume from where it left off.
                resource_version = w.resource_version or resource_version
            except client.ApiException as exc:
                resource_version = None
                if exc.status == 410:  # resourceVersion too old - full resync
                    log.info("watch expired, resyncing")
                else:
                    log.warning("pod watch error: %s", exc)
                    self._stop.wait(5)
            except Exception as exc:  # noqa: BLE001
                resource_version = None
                log.warning("pod watch dropped: %s", exc)
                self._stop.wait(5)

    def _resync(self, v1) -> str | None:
        started = time.monotonic()
        try:
            pods = v1.list_pod_for_all_namespaces()
        except Exception as exc:  # noqa: BLE001
            log.error("pod list failed: %s", exc)
            return None
        with self._lock:
            self._pods = {p.metadata.uid: pod_summary(p) for p in pods.items}
        broadcaster.publish({"type": "snapshot", "pods": self.snapshot()})
        # Cluster-wide, unbounded list - the size of this scales with the
        # cluster, which matters for a fixed-memory pod: watch this number
        # against the container's memory usage when diagnosing OOM kills.
        log.info("pod inventory resynced: %d pods in %.1fs",
                 len(pods.items), time.monotonic() - started)
        return pods.metadata.resource_version

    def _apply(self, event_type: str, pod) -> None:
        summary = pod_summary(pod)
        with self._lock:
            if event_type == "DELETED":
                self._pods.pop(summary["uid"], None)
            else:
                self._pods[summary["uid"]] = summary
        broadcaster.publish({
            "type": "pod",
            "op": "delete" if event_type == "DELETED" else "upsert",
            "pod": summary,
        })


inventory = InventoryWatcher()
