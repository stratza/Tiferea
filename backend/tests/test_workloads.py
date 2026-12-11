"""Workload summaries, history/rollback planning, CronJob run-now, node
drain planning and GitOps ownership detection (pure; no cluster)."""

import pytest

from tifera import gitops, nodes, workloads
from tifera.workloads import ActionError


def dep(replicas=3, ready=3, updated=3, paused=False, gen=2, observed=2, **status):
    return {"metadata": {"name": "api", "namespace": "web", "uid": "D1", "generation": gen,
                         "annotations": {workloads.REVISION: "4"}},
            "spec": {"replicas": replicas, "paused": paused,
                     "selector": {"matchLabels": {"app": "api"}},
                     "template": {"spec": {"containers": [{"image": "api:2"}]}}},
            "status": {"readyReplicas": ready, "updatedReplicas": updated,
                       "replicas": replicas, "observedGeneration": observed, **status}}


def test_deployment_health():
    assert workloads.summarize("Deployment", dep())["tone"] == "ok"
    assert workloads.summarize("Deployment", dep(ready=1))["tone"] == "warn"
    assert workloads.summarize("Deployment", dep(ready=0))["tone"] == "bad"
    assert workloads.summarize("Deployment", dep(updated=1))["tone"] == "progress"
    assert workloads.summarize("Deployment", dep(observed=1))["tone"] == "progress"
    assert workloads.summarize("Deployment", dep(replicas=0, ready=0, updated=0))["tone"] == "idle"
    assert workloads.summarize("Deployment", dep(paused=True))["tone"] == "paused"
    stuck = dep(ready=1, conditions=[{"type": "Progressing",
                                      "reason": "ProgressDeadlineExceeded"}])
    s = workloads.summarize("Deployment", stuck)
    assert s["tone"] == "bad" and "stuck" in s["statusText"]
    assert s["images"] == ["api:2"] and s["revision"] == "4"
    assert s["actions"] == ["restart", "scale", "pause", "resume", "undo"]


def test_cronjob_and_daemonset_summaries():
    cj = {"metadata": {"name": "backup", "namespace": "ops"},
          "spec": {"schedule": "0 3 * * *", "suspend": True,
                   "jobTemplate": {"spec": {"template": {"spec": {"containers": [{"image": "b:1"}]}}}}},
          "status": {}}
    s = workloads.summarize("CronJob", cj)
    assert s["tone"] == "paused" and s["images"] == ["b:1"] and s["actions"] == ["run", "suspend", "resume"]
    ds = {"metadata": {"name": "agent"}, "spec": {},
          "status": {"desiredNumberScheduled": 4, "numberReady": 4, "updatedNumberScheduled": 4}}
    assert workloads.summarize("DaemonSet", ds)["statusText"] == "4 of 4 ready"


def test_selector_matching():
    sel = {"matchLabels": {"app": "api"},
           "matchExpressions": [{"key": "tier", "operator": "In", "values": ["web", "edge"]},
                                {"key": "canary", "operator": "DoesNotExist"}]}
    assert workloads.selector_matches(sel, {"app": "api", "tier": "web"})
    assert not workloads.selector_matches(sel, {"app": "api", "tier": "db"})
    assert not workloads.selector_matches(sel, {"app": "api", "tier": "web", "canary": "1"})
    assert not workloads.selector_matches({}, {"app": "api"})
    assert workloads.label_selector_string(sel) == "app=api"


def rs(rev, uid="D1", image="api:1", name=None):
    return {"metadata": {"name": name or f"api-{rev}", "uid": f"R{rev}",
                         "annotations": {workloads.REVISION: str(rev)},
                         "ownerReferences": [{"uid": uid}]},
            "spec": {"template": {"metadata": {"labels": {"app": "api", "pod-template-hash": "x"}},
                                  "spec": {"containers": [{"image": image}]}}},
            "status": {"replicas": 0}}


def test_deployment_history_and_rollback_target():
    hist = workloads.deployment_history(dep(), [rs(2), rs(4, image="api:2"), rs(3), rs(9, uid="OTHER")])
    assert [h["revision"] for h in hist] == [4, 3, 2]
    assert hist[0]["current"] and hist[0]["images"] == ["api:2"]
    assert workloads.pick_revision(hist, None)["revision"] == 3
    assert workloads.pick_revision(hist, 2)["revision"] == 2
    with pytest.raises(ActionError, match="already the current"):
        workloads.pick_revision(hist, 4)
    with pytest.raises(ActionError, match="not found"):
        workloads.pick_revision(hist, 7)
    with pytest.raises(ActionError, match="no previous"):
        workloads.pick_revision(hist[:1], None)
    tpl = workloads.rollback_template(rs(3))
    assert tpl["metadata"]["labels"] == {"app": "api"}       # pod-template-hash dropped
    assert rs(3)["spec"]["template"]["metadata"]["labels"]["pod-template-hash"] == "x"


def test_controller_revision_history():
    owner = {"metadata": {"uid": "S1"}, "status": {"updateRevision": "db-b"}}
    revs = [{"metadata": {"name": "db-a", "ownerReferences": [{"uid": "S1"}]}, "revision": 1,
             "data": {"spec": {"template": {"spec": {"containers": [{"image": "pg:15"}]}}}}},
            {"metadata": {"name": "db-b", "ownerReferences": [{"uid": "S1"}]}, "revision": 2,
             "data": {"spec": {"template": {"spec": {"containers": [{"image": "pg:16"}]}}}}}]
    hist = workloads.revision_history(owner, revs)
    assert [(h["revision"], h["current"], h["images"]) for h in hist] == \
        [(2, True, ["pg:16"]), (1, False, ["pg:15"])]


def test_manual_job_from_cronjob():
    cj = {"metadata": {"name": "nightly-" + "x" * 60, "namespace": "ops", "uid": "C1"},
          "spec": {"jobTemplate": {"metadata": {"labels": {"team": "a"}},
                                   "spec": {"backoffLimit": 1, "template": {"spec": {}}}}}}
    job = workloads.manual_job(cj, now=1_700_000_123)
    assert len(job["metadata"]["name"]) <= 63 and job["metadata"]["name"].endswith("-manual-123")
    assert job["metadata"]["ownerReferences"][0]["uid"] == "C1"
    assert job["metadata"]["annotations"]["cronjob.kubernetes.io/instantiate"] == "manual"
    assert job["spec"] == {"backoffLimit": 1, "template": {"spec": {}}}


def test_act_rejects_unsupported_and_bad_input():
    with pytest.raises(ActionError):
        workloads.act("Pod", "ns", "x", "restart", {})
    with pytest.raises(ActionError):
        workloads.act("DaemonSet", "ns", "x", "scale", {"replicas": 2})
    with pytest.raises(ActionError):
        workloads.act("CronJob", "ns", "x", "undo", {})


def test_scale_validates_replicas(monkeypatch):
    patched = []
    monkeypatch.setattr(workloads, "_reader", lambda kind: (
        None, lambda name, ns, body: patched.append(body), None, None))
    workloads.act("Deployment", "ns", "x", "scale", {"replicas": "5"})
    assert patched == [{"spec": {"replicas": 5}}]
    for bad in ({"replicas": -1}, {"replicas": 5000}, {"replicas": "many"}, {}):
        with pytest.raises(ActionError):
            workloads.act("Deployment", "ns", "x", "scale", bad)


def test_restart_refuses_paused_rollout(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(workloads, "_reader", lambda kind: (
        lambda name, ns: SimpleNamespace(), lambda *a: None, None, None))
    monkeypatch.setattr(workloads, "_json", lambda obj: {"spec": {"paused": True}})
    with pytest.raises(ActionError, match="paused"):
        workloads.act("Deployment", "ns", "x", "restart", {})


def _pod(name, ns="web", owner=None, phase="Running", controller=True, **meta):
    refs = [{"kind": owner, "controller": controller}] if owner else []
    return {"metadata": {"name": name, "namespace": ns, "ownerReferences": refs, **meta},
            "status": {"phase": phase}}


def test_drain_plan():
    pods = [
        _pod("api-1", owner="ReplicaSet"), _pod("agent", owner="DaemonSet"),
        _pod("etcd", ns="kube-system", annotations={nodes.MIRROR: "abc"}),
        _pod("job-1", owner="Job", phase="Succeeded"), _pod("bare"),
        _pod("adopted", owner="ConfigMap", controller=False),
        _pod("tifera-0", ns="tifera", owner="ReplicaSet")]
    evict, skipped = nodes.drain_plan(pods, "tifera", "tifera-0")
    # Nothing would recreate a pod without a controller: kept unless forced.
    assert [p["name"] for p in evict] == ["api-1"]
    assert {p["name"]: p["reason"].split(" ")[0] for p in skipped} == \
        {"agent": "DaemonSet", "etcd": "static", "job-1": "already", "bare": "not",
         "adopted": "not", "tifera-0": "this"}
    assert [p["name"] for p in skipped if p.get("unmanaged")] == ["bare", "adopted"]

    evict, skipped = nodes.drain_plan(pods, "tifera", "tifera-0", force=True)
    assert [(p["name"], p.get("unmanaged", False)) for p in evict] == \
        [("api-1", False), ("bare", True), ("adopted", True)]
    assert "bare" not in {p["name"] for p in skipped}


def test_node_summary():
    n = nodes.summarize({
        "metadata": {"name": "n1", "labels": {"node-role.kubernetes.io/control-plane": ""}},
        "spec": {"unschedulable": True, "taints": [{"key": "k", "effect": "NoSchedule"}]},
        "status": {"conditions": [{"type": "Ready", "status": "True"},
                                  {"type": "DiskPressure", "status": "True"}],
                   "nodeInfo": {"kubeletVersion": "v1.31.2"}}})
    assert n["roles"] == ["control-plane"] and n["unschedulable"]
    assert n["tone"] == "warn" and n["statusText"] == "Ready · cordoned"
    assert n["pressure"] == ["DiskPressure"] and n["kubelet"] == "v1.31.2"
    down = nodes.summarize({"metadata": {"name": "n2"}, "spec": {},
                            "status": {"conditions": [{"type": "Ready", "status": "Unknown"}]}})
    assert (down["tone"], down["statusText"]) == ("bad", "Unknown")


def test_gitops_detection():
    def obj(labels=None, annotations=None):
        return {"metadata": {"labels": labels or {}, "annotations": annotations or {}}}
    assert gitops.managed_by(obj(annotations={
        "argocd.argoproj.io/tracking-id": "payments:apps/Deployment:web/api"}))["name"] == "payments"
    assert gitops.managed_by(obj({"argocd.argoproj.io/instance": "shop"}))["tool"] == "Argo CD"
    flux = gitops.managed_by(obj({"kustomize.toolkit.fluxcd.io/name": "apps",
                                  "kustomize.toolkit.fluxcd.io/namespace": "flux-system"}))
    assert flux["tool"] == "Flux" and flux["source"] == "Kustomization flux-system/apps"
    # a Flux HelmRelease also stamps Helm's annotations: Flux wins
    both = obj({"helm.toolkit.fluxcd.io/name": "redis"}, {"meta.helm.sh/release-name": "redis"})
    assert gitops.managed_by(both)["tool"] == "Flux"
    assert gitops.managed_by(obj(annotations={"meta.helm.sh/release-name": "pg",
                                              "meta.helm.sh/release-namespace": "db"}))["source"] \
        == "release db/pg"
    assert gitops.managed_by(obj({"app.kubernetes.io/managed-by": "Helm"}))["tool"] == "Helm"
    assert gitops.managed_by(obj({"app.kubernetes.io/managed-by": "kubectl"})) is None
    assert gitops.managed_by(obj()) is None
