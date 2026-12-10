"""Workload operations: Deployments, StatefulSets, DaemonSets and CronJobs.

Summaries, revision history, the pods a workload owns, and the actions an
operator reaches for during an incident: rollout restart, scale,
pause/resume, roll back; for CronJobs run-now and suspend/resume.

The summarize/plan functions are pure (Kubernetes JSON in, dicts out) and
unit-tested; the thin API wrappers below them block and run in FastAPI's
threadpool (sync routes).
"""

import logging
import time
from datetime import UTC, datetime

from kubernetes import client
from kubernetes.client import ApiClient

from . import gitops

log = logging.getLogger("tifera.workloads")

KINDS = ("Deployment", "StatefulSet", "DaemonSet", "CronJob")
MAX_REPLICAS = 1000
_LIST_LIMIT = 2000
RESTARTED_AT = "kubectl.kubernetes.io/restartedAt"
REVISION = "deployment.kubernetes.io/revision"
CHANGE_CAUSE = "kubernetes.io/change-cause"

# What each kind supports (the UI shows only these buttons).
ACTIONS = {
    "Deployment": ("restart", "scale", "pause", "resume", "undo"),
    "StatefulSet": ("restart", "scale", "undo"),
    "DaemonSet": ("restart", "undo"),
    "CronJob": ("run", "suspend", "resume"),
}


class ActionError(ValueError):
    """A refused action; the message is shown to the user."""


def _json(obj) -> dict:
    return ApiClient().sanitize_for_serialization(obj)


# -- pure: summaries ------------------------------------------------------------

def _template(kind: str, d: dict) -> dict:
    spec = d.get("spec") or {}
    if kind == "CronJob":
        spec = ((spec.get("jobTemplate") or {}).get("spec")) or {}
    return spec.get("template") or {}


def images(kind: str, d: dict) -> list[str]:
    pod = _template(kind, d).get("spec") or {}
    return [c.get("image", "") for c in pod.get("containers") or ()]


def _health(desired: int, ready: int, updated: int, rolling: bool) -> tuple[str, str]:
    if desired == 0:
        return "idle", "scaled to zero"
    if ready == 0:
        return "bad", f"0 of {desired} ready"
    if rolling or updated < desired:
        return "progress", f"rolling out · {updated} of {desired} updated"
    if ready < desired:
        return "warn", f"{ready} of {desired} ready"
    return "ok", f"{ready} of {desired} ready"


def summarize(kind: str, d: dict) -> dict:
    meta = d.get("metadata") or {}
    spec = d.get("spec") or {}
    status = d.get("status") or {}
    out = {
        "kind": kind, "namespace": meta.get("namespace", ""), "name": meta.get("name", ""),
        "uid": meta.get("uid", ""), "createdAt": meta.get("creationTimestamp"),
        "labels": meta.get("labels") or {}, "images": images(kind, d),
        "selector": (spec.get("selector") or {}),
        "actions": list(ACTIONS[kind]),
    }
    rolling = (status.get("observedGeneration") or 0) < (meta.get("generation") or 0)
    if kind == "Deployment":
        desired = spec.get("replicas", 1)
        ready, updated = status.get("readyReplicas") or 0, status.get("updatedReplicas") or 0
        conds = {c.get("type"): c for c in status.get("conditions") or ()}
        progressing = conds.get("Progressing") or {}
        out.update(desired=desired, ready=ready, updated=updated,
                   available=status.get("availableReplicas") or 0,
                   paused=bool(spec.get("paused")),
                   revision=(meta.get("annotations") or {}).get(REVISION, ""),
                   strategy=(spec.get("strategy") or {}).get("type", ""))
        tone, text = _health(desired, ready, updated, rolling or (status.get("replicas") or 0) > desired)
        if progressing.get("reason") == "ProgressDeadlineExceeded":
            tone, text = "bad", "rollout stuck (progress deadline exceeded)"
        if out["paused"]:
            tone, text = "paused", f"paused · {ready} of {desired} ready"
    elif kind == "StatefulSet":
        desired = spec.get("replicas", 1)
        ready, updated = status.get("readyReplicas") or 0, status.get("updatedReplicas") or 0
        if status.get("currentRevision") == status.get("updateRevision"):
            updated = max(updated, status.get("currentReplicas") or 0)
        out.update(desired=desired, ready=ready, updated=updated,
                   available=status.get("availableReplicas") or 0,
                   revision=status.get("updateRevision", ""))
        tone, text = _health(desired, ready, updated, rolling)
    elif kind == "DaemonSet":
        desired = status.get("desiredNumberScheduled") or 0
        ready, updated = status.get("numberReady") or 0, status.get("updatedNumberScheduled") or 0
        out.update(desired=desired, ready=ready, updated=updated,
                   available=status.get("numberAvailable") or 0,
                   misscheduled=status.get("numberMisscheduled") or 0)
        tone, text = _health(desired, ready, updated, rolling)
        if desired == 0:
            tone, text = "idle", "no matching nodes"
    else:   # CronJob
        out.update(schedule=spec.get("schedule", ""), timeZone=spec.get("timeZone"),
                   suspended=bool(spec.get("suspend")),
                   lastSchedule=status.get("lastScheduleTime"),
                   lastSuccess=status.get("lastSuccessfulTime"),
                   active=len(status.get("active") or ()))
        if out["suspended"]:
            tone, text = "paused", "suspended"
        elif out["active"]:
            tone, text = "progress", f"{out['active']} running"
        else:
            tone, text = "ok", f"schedule {out['schedule']}"
    out.update(tone=tone, statusText=text)
    return out


# -- pure: selectors and pods ------------------------------------------------------

def selector_matches(selector: dict, labels: dict) -> bool:
    """LabelSelector semantics (matchLabels + matchExpressions). An empty
    selector matches nothing here: a workload always has one."""
    ml = selector.get("matchLabels") or {}
    exprs = selector.get("matchExpressions") or []
    if not ml and not exprs:
        return False
    if any(labels.get(k) != v for k, v in ml.items()):
        return False
    for e in exprs:
        key, op, values = e.get("key"), e.get("operator"), e.get("values") or []
        if op == "In" and labels.get(key) not in values:
            return False
        if op == "NotIn" and key in labels and labels[key] in values:
            return False
        if op == "Exists" and key not in labels:
            return False
        if op == "DoesNotExist" and key in labels:
            return False
    return True


def label_selector_string(selector: dict) -> str:
    """matchLabels as a list-call selector (narrows the server-side list;
    matchExpressions are re-checked client-side)."""
    return ",".join(f"{k}={v}" for k, v in sorted((selector.get("matchLabels") or {}).items()))


def owned_by(d: dict, uid: str) -> bool:
    return any(o.get("uid") == uid for o in (d.get("metadata") or {}).get("ownerReferences") or ())


# -- pure: history -------------------------------------------------------------------

def deployment_history(dep: dict, replicasets: list[dict]) -> list[dict]:
    uid = (dep.get("metadata") or {}).get("uid")
    current = ((dep.get("metadata") or {}).get("annotations") or {}).get(REVISION)
    out = []
    for rs in replicasets:
        if not owned_by(rs, uid):
            continue
        ann = (rs.get("metadata") or {}).get("annotations") or {}
        rev = ann.get(REVISION)
        if not (rev or "").isdigit():
            continue
        out.append({"revision": int(rev), "name": rs["metadata"].get("name"),
                    "createdAt": rs["metadata"].get("creationTimestamp"),
                    "images": [c.get("image", "") for c in
                               (((rs.get("spec") or {}).get("template") or {}).get("spec") or {})
                               .get("containers") or ()],
                    "replicas": (rs.get("status") or {}).get("replicas") or 0,
                    "changeCause": ann.get(CHANGE_CAUSE, ""),
                    "current": rev == current})
    return sorted(out, key=lambda r: r["revision"], reverse=True)


def revision_history(owner: dict, revisions: list[dict]) -> list[dict]:
    """StatefulSet / DaemonSet ControllerRevisions."""
    meta = owner.get("metadata") or {}
    uid = meta.get("uid")
    status = owner.get("status") or {}
    current = status.get("updateRevision") or status.get("currentRevision")
    out = []
    for cr in revisions:
        if not owned_by(cr, uid):
            continue
        data = cr.get("data") or {}
        tpl = ((data.get("spec") or {}).get("template") or {}).get("spec") or {}
        name = cr["metadata"].get("name")
        out.append({"revision": cr.get("revision", 0), "name": name,
                    "createdAt": cr["metadata"].get("creationTimestamp"),
                    "images": [c.get("image", "") for c in tpl.get("containers") or ()],
                    "changeCause": ((cr["metadata"].get("annotations") or {})
                                    .get(CHANGE_CAUSE, "")),
                    "current": name == current if current else False})
    if not current and out:
        max(out, key=lambda r: r["revision"])["current"] = True
    return sorted(out, key=lambda r: r["revision"], reverse=True)


def pick_revision(history: list[dict], revision: int | None) -> dict:
    """The entry to roll back to: `revision`, or the newest that isn't current."""
    if revision is not None:
        for h in history:
            if h["revision"] == revision:
                if h["current"]:
                    raise ActionError(f"revision {revision} is already the current one")
                return h
        raise ActionError(f"revision {revision} not found")
    for h in history:
        if not h["current"]:
            return h
    raise ActionError("no previous revision to roll back to")


def rollback_template(rs: dict) -> dict:
    """A ReplicaSet's pod template, as `kubectl rollout undo` restores it."""
    tpl = dict(((rs.get("spec") or {}).get("template")) or {})
    meta = dict(tpl.get("metadata") or {})
    labels = {k: v for k, v in (meta.get("labels") or {}).items() if k != "pod-template-hash"}
    meta["labels"] = labels
    tpl["metadata"] = meta
    return tpl


def manual_job(cronjob: dict, now: float | None = None) -> dict:
    """The Job `kubectl create job --from=cronjob/x` makes."""
    meta = cronjob.get("metadata") or {}
    jt = (cronjob.get("spec") or {}).get("jobTemplate") or {}
    suffix = f"-manual-{int(now if now is not None else time.time()) % 10**6}"
    name = meta["name"][:63 - len(suffix)].rstrip("-.") + suffix
    jmeta = jt.get("metadata") or {}
    return {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {
            "name": name, "namespace": meta.get("namespace"),
            "labels": jmeta.get("labels") or {},
            "annotations": {**(jmeta.get("annotations") or {}),
                            "cronjob.kubernetes.io/instantiate": "manual"},
            "ownerReferences": [{"apiVersion": "batch/v1", "kind": "CronJob",
                                 "name": meta["name"], "uid": meta["uid"],
                                 "controller": True, "blockOwnerDeletion": True}],
        },
        "spec": jt.get("spec") or {},
    }


# -- API (blocking) ------------------------------------------------------------------

def _apis():
    return client.AppsV1Api(), client.BatchV1Api()


def _reader(kind: str):
    apps, batch = _apis()
    return {
        "Deployment": (apps.read_namespaced_deployment, apps.patch_namespaced_deployment,
                       apps.list_namespaced_deployment, apps.list_deployment_for_all_namespaces),
        "StatefulSet": (apps.read_namespaced_stateful_set, apps.patch_namespaced_stateful_set,
                        apps.list_namespaced_stateful_set,
                        apps.list_stateful_set_for_all_namespaces),
        "DaemonSet": (apps.read_namespaced_daemon_set, apps.patch_namespaced_daemon_set,
                      apps.list_namespaced_daemon_set, apps.list_daemon_set_for_all_namespaces),
        "CronJob": (batch.read_namespaced_cron_job, batch.patch_namespaced_cron_job,
                    batch.list_namespaced_cron_job, batch.list_cron_job_for_all_namespaces),
    }[kind]


def check_kind(kind: str) -> None:
    if kind not in KINDS:
        raise ActionError(f"unsupported kind {kind!r}: one of {', '.join(KINDS)}")


def list_all(namespace: str = "") -> tuple[list[dict], list[str]]:
    """Summaries of every workload (in one namespace or all). Kinds the
    ServiceAccount may not list are reported, not fatal."""
    started = time.monotonic()
    out, errors = [], []
    for kind in KINDS:
        _read, _patch, list_ns, list_any = _reader(kind)
        try:
            resp = list_ns(namespace, limit=_LIST_LIMIT) if namespace \
                else list_any(limit=_LIST_LIMIT)
        except client.ApiException as exc:
            errors.append(f"{kind}: {exc.reason} (HTTP {exc.status})")
            continue
        for item in resp.items:
            d = _json(item)
            out.append({**summarize(kind, d), "managedBy": gitops.managed_by(d)})
    log.info("listed %d workloads%s in %.2fs", len(out),
             f" in {namespace}" if namespace else "", time.monotonic() - started)
    return out, errors


def read(kind: str, namespace: str, name: str) -> dict:
    check_kind(kind)
    return _json(_reader(kind)[0](name, namespace))


def history(kind: str, d: dict) -> list[dict]:
    ns = d["metadata"]["namespace"]
    sel = label_selector_string((d.get("spec") or {}).get("selector") or {})
    apps, _ = _apis()
    if kind == "Deployment":
        items = apps.list_namespaced_replica_set(ns, label_selector=sel, limit=500).items
        return deployment_history(d, [_json(i) for i in items])
    if kind in ("StatefulSet", "DaemonSet"):
        items = apps.list_namespaced_controller_revision(ns, label_selector=sel, limit=500).items
        return revision_history(d, [_json(i) for i in items])
    return []


def cronjob_jobs(d: dict) -> list[dict]:
    _, batch = _apis()
    uid = d["metadata"]["uid"]
    items = [_json(j) for j in batch.list_namespaced_job(d["metadata"]["namespace"],
                                                         limit=500).items]
    jobs = []
    for j in items:
        if not owned_by(j, uid):
            continue
        st = j.get("status") or {}
        jobs.append({"name": j["metadata"]["name"], "createdAt": j["metadata"].get("creationTimestamp"),
                     "active": st.get("active") or 0, "succeeded": st.get("succeeded") or 0,
                     "failed": st.get("failed") or 0, "completedAt": st.get("completionTime"),
                     "manual": "cronjob.kubernetes.io/instantiate" in
                               (j["metadata"].get("annotations") or {})})
    return sorted(jobs, key=lambda j: j["createdAt"] or "", reverse=True)


def act(kind: str, namespace: str, name: str, action: str, params: dict) -> str:
    """Run one action; returns a short description for the action log."""
    check_kind(kind)
    if action not in ACTIONS[kind]:
        raise ActionError(f"{kind} does not support {action!r}")
    read_fn, patch_fn, _l, _a = _reader(kind)
    if action == "restart":
        d = _json(read_fn(name, namespace))
        if (d.get("spec") or {}).get("paused"):
            raise ActionError("the rollout is paused - resume it first")
        now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        patch_fn(name, namespace, {"spec": {"template": {"metadata": {
            "annotations": {RESTARTED_AT: now}}}}})
        return "rollout restart"
    if action == "scale":
        try:
            replicas = int(params.get("replicas"))
        except (TypeError, ValueError):
            raise ActionError("replicas must be a whole number") from None
        if not 0 <= replicas <= MAX_REPLICAS:
            raise ActionError(f"replicas must be between 0 and {MAX_REPLICAS}")
        patch_fn(name, namespace, {"spec": {"replicas": replicas}})
        return f"scale to {replicas}"
    if action in ("pause", "resume") and kind == "Deployment":
        patch_fn(name, namespace, {"spec": {"paused": action == "pause"}})
        return action
    if action in ("suspend", "resume") and kind == "CronJob":
        patch_fn(name, namespace, {"spec": {"suspend": action == "suspend"}})
        return action
    if action == "run":
        job = manual_job(_json(read_fn(name, namespace)))
        _, batch = _apis()
        batch.create_namespaced_job(namespace, job)
        return f"run now (job {job['metadata']['name']})"
    if action == "undo":
        d = _json(read_fn(name, namespace))
        raw = params.get("revision")
        try:
            revision = int(raw) if raw not in (None, "") else None
        except (TypeError, ValueError):
            raise ActionError("revision must be a number") from None
        target = pick_revision(history(kind, d), revision)
        apps, _ = _apis()
        if kind == "Deployment":
            rs = _json(apps.read_namespaced_replica_set(target["name"], namespace))
            patch_fn(name, namespace, [{"op": "replace", "path": "/spec/template",
                                        "value": rollback_template(rs)}])
        else:
            cr = _json(apps.read_namespaced_controller_revision(target["name"], namespace))
            patch_fn(name, namespace, cr.get("data") or {})
        return f"roll back to revision {target['revision']}"
    raise ActionError(f"{kind} does not support {action!r}")
