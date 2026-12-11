"""Nodes: summaries, cordon/uncordon and drain (admin-only in app.py).

Drain works like `kubectl drain --ignore-daemonsets --delete-emptydir-data`:
cordon, then ask the Eviction API to evict every pod on the node except
DaemonSet pods (their controller would put them straight back), static
mirror pods (the kubelet owns them) and finished pods. Evictions honour
PodDisruptionBudgets - a blocked eviction is reported, not forced. It does
not wait for the pods to be gone; their replacements show up live.

TifEra's own pod is never evicted by its own drain (that would cut the
request off half-way); it is reported so the admin can move it last.
"""

import logging
from datetime import UTC, datetime

from kubernetes import client
from kubernetes.client import ApiClient

from . import config as cfg

log = logging.getLogger("tifera.nodes")

MIRROR = "kubernetes.io/config.mirror"
ROLE_PREFIX = "node-role.kubernetes.io/"


def _json(obj) -> dict:
    return ApiClient().sanitize_for_serialization(obj)


# -- pure ------------------------------------------------------------------------

def summarize(d: dict) -> dict:
    meta = d.get("metadata") or {}
    spec = d.get("spec") or {}
    status = d.get("status") or {}
    labels = meta.get("labels") or {}
    conds = {c.get("type"): c for c in status.get("conditions") or ()}
    ready = conds.get("Ready") or {}
    pressure = [t for t in ("MemoryPressure", "DiskPressure", "PIDPressure", "NetworkUnavailable")
                if (conds.get(t) or {}).get("status") == "True"]
    info = status.get("nodeInfo") or {}
    addrs = {a.get("type"): a.get("address") for a in status.get("addresses") or ()}
    roles = sorted(k[len(ROLE_PREFIX):] or "-" for k in labels if k.startswith(ROLE_PREFIX))
    if ready.get("status") == "True":
        tone, text = ("warn", "Ready · cordoned") if spec.get("unschedulable") else ("ok", "Ready")
    else:
        tone, text = "bad", "NotReady" if ready.get("status") == "False" else "Unknown"
    if pressure and tone == "ok":
        tone, text = "warn", f"Ready · {', '.join(pressure)}"
    return {
        "name": meta.get("name", ""), "uid": meta.get("uid", ""),
        "createdAt": meta.get("creationTimestamp"), "roles": roles,
        "unschedulable": bool(spec.get("unschedulable")),
        "taints": [{"key": t.get("key"), "value": t.get("value", ""), "effect": t.get("effect")}
                   for t in spec.get("taints") or ()],
        "ready": ready.get("status") == "True", "pressure": pressure,
        "tone": tone, "statusText": text,
        "kubelet": info.get("kubeletVersion", ""), "os": info.get("osImage", ""),
        "kernel": info.get("kernelVersion", ""), "runtime": info.get("containerRuntimeVersion", ""),
        "arch": info.get("architecture", ""),
        "internalIP": addrs.get("InternalIP", ""), "hostname": addrs.get("Hostname", ""),
        "zone": labels.get("topology.kubernetes.io/zone", ""),
        "instanceType": labels.get("node.kubernetes.io/instance-type", ""),
        "capacity": status.get("capacity") or {}, "allocatable": status.get("allocatable") or {},
        "conditions": [{"type": c.get("type"), "status": c.get("status"),
                        "reason": c.get("reason", ""), "message": c.get("message", ""),
                        "since": c.get("lastTransitionTime")}
                       for c in status.get("conditions") or ()],
    }


UNMANAGED = ("not managed by a controller: evicting it deletes it for good "
             "(nothing recreates it); move it yourself or drain with force")


def drain_plan(pods: list[dict], self_ns: str = "", self_pod: str = "", *,
               force: bool = False) -> tuple[list, list]:
    """(to evict, skipped) from the node's pods (Kubernetes JSON).
    Each item is {namespace, name[, reason][, unmanaged]}. Like `kubectl
    drain`, a pod without a controller is only evicted with `force`: nothing
    would recreate it elsewhere."""
    evict, skipped = [], []
    for p in pods:
        meta = p.get("metadata") or {}
        ref = {"namespace": meta.get("namespace", ""), "name": meta.get("name", "")}
        owners = meta.get("ownerReferences") or ()
        managed = any(o.get("controller") for o in owners)
        phase = (p.get("status") or {}).get("phase")
        if MIRROR in (meta.get("annotations") or {}):
            skipped.append({**ref, "reason": "static pod (managed by the kubelet)"})
        elif any(o.get("kind") == "DaemonSet" for o in owners):
            skipped.append({**ref, "reason": "DaemonSet pod"})
        elif phase in ("Succeeded", "Failed"):
            skipped.append({**ref, "reason": f"already {phase.lower()}"})
        elif meta.get("deletionTimestamp"):
            skipped.append({**ref, "reason": "already terminating"})
        elif self_pod and ref == {"namespace": self_ns, "name": self_pod}:
            skipped.append({**ref, "reason": "this TifEra console - evict it last, "
                                             "from kubectl or another console"})
        elif not managed and not force:
            skipped.append({**ref, "reason": UNMANAGED, "unmanaged": True})
        else:
            evict.append(ref if managed else {**ref, "unmanaged": True})
    return evict, skipped


# -- API (blocking) ------------------------------------------------------------------

def list_nodes() -> list[dict]:
    return [summarize(_json(n)) for n in client.CoreV1Api().list_node(limit=5000).items]


def read(name: str) -> dict:
    return summarize(_json(client.CoreV1Api().read_node(name)))


def node_events(name: str) -> list[dict]:
    v1 = client.CoreV1Api()
    resp = v1.list_event_for_all_namespaces(
        field_selector=f"involvedObject.kind=Node,involvedObject.name={name}", limit=200)
    out = []
    for e in resp.items:
        ts = e.last_timestamp or e.event_time or e.metadata.creation_timestamp
        out.append({"type": e.type or "", "reason": e.reason or "", "message": e.message or "",
                    "count": e.count or 1, "time": ts.isoformat() if ts else None})
    return sorted(out, key=lambda e: e["time"] or "", reverse=True)[:100]


def cordon(name: str, on: bool = True) -> None:
    client.CoreV1Api().patch_node(name, {"spec": {"unschedulable": on or None}})


def drain(name: str, *, force: bool = False, dry_run: bool = False) -> dict:
    """Cordon, then evict. dry_run returns the plan and changes nothing."""
    v1 = client.CoreV1Api()
    pods = [_json(p) for p in v1.list_pod_for_all_namespaces(
        field_selector=f"spec.nodeName={name}", limit=5000).items]
    evict, skipped = drain_plan(pods, cfg.NAMESPACE, cfg.POD_NAME, force=force)
    if dry_run:
        return {"node": name, "dryRun": True, "evict": evict, "skipped": skipped}
    cordon(name, True)
    evicted, failed = [], []
    for ref in evict:
        body = client.V1Eviction(metadata=client.V1ObjectMeta(name=ref["name"],
                                                              namespace=ref["namespace"]))
        try:
            v1.create_namespaced_pod_eviction(ref["name"], ref["namespace"], body)
            evicted.append(ref)
        except client.ApiException as exc:
            if exc.status == 404:
                continue                       # gone meanwhile
            reason = ("blocked by a PodDisruptionBudget - retry later"
                      if exc.status == 429 else f"{exc.reason} (HTTP {exc.status})")
            failed.append({**ref, "reason": reason})
    log.info("drain %s: %d evicted, %d skipped, %d failed", name, len(evicted),
             len(skipped), len(failed))
    return {"node": name, "evicted": evicted, "skipped": skipped, "failed": failed,
            "at": datetime.now(UTC).isoformat()}
