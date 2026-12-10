"""Pod diagnosis rules (pure: pod JSON + events in, findings out)."""

from datetime import UTC, datetime, timedelta

from tifera.diagnose import diagnose

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def _ago(seconds):
    return (NOW - timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def pod(statuses=(), init=(), phase="Running", conditions=(), limits=None, **meta):
    return {
        "metadata": {"name": "api", "creationTimestamp": _ago(3600), **meta},
        "spec": {"containers": [{"name": "app", "resources": {"limits": limits or {}}}]},
        "status": {"phase": phase, "containerStatuses": list(statuses),
                   "initContainerStatuses": list(init), "conditions": list(conditions)},
    }


def codes(findings):
    return [f["code"] for f in findings]


def test_healthy_pod_has_no_findings():
    s = {"name": "app", "ready": True, "restartCount": 0, "state": {"running": {}}}
    assert diagnose(pod([s], conditions=[{"type": "Ready", "status": "True"}]), [], now=NOW) == []


def test_oom_kill_names_the_limit():
    s = {"name": "app", "ready": False, "restartCount": 7,
         "state": {"waiting": {"reason": "CrashLoopBackOff"}},
         "lastState": {"terminated": {"reason": "OOMKilled", "exitCode": 137}}}
    out = diagnose(pod([s], limits={"memory": "256Mi"}), [], now=NOW)
    assert codes(out) == ["OOMKilled"]          # not also reported as a plain crash loop
    assert "256Mi" in out[0]["detail"] and out[0]["container"] == "app"


def test_crash_loop_explains_exit_code_and_hides_message_from_viewers():
    s = {"name": "app", "ready": False, "restartCount": 4,
         "state": {"waiting": {"reason": "CrashLoopBackOff"}},
         "lastState": {"terminated": {"exitCode": 127, "reason": "Error",
                                      "message": "password=hunter2"}}}
    op = diagnose(pod([s]), [], messages=True, now=NOW)
    assert codes(op) == ["CrashLoop"] and "not found in the image" in op[0]["hint"]
    assert "hunter2" in op[0]["detail"]
    assert "hunter2" not in diagnose(pod([s]), [], messages=False, now=NOW)[0]["detail"]


def test_image_pull_hint_depends_on_the_registry_answer():
    def waiting(msg):
        return {"name": "app", "ready": False, "restartCount": 0,
                "state": {"waiting": {"reason": "ImagePullBackOff", "message": msg}}}
    assert "imagePullSecrets" in diagnose(pod([waiting("401 Unauthorized")]), [], now=NOW)[0]["hint"]
    assert "does not exist" in diagnose(pod([waiting("manifest unknown")]), [], now=NOW)[0]["hint"]


def test_unschedulable_hint_matches_scheduler_message():
    cond = {"type": "PodScheduled", "status": "False", "reason": "Unschedulable",
            "message": "0/3 nodes are available: 3 Insufficient memory."}
    out = diagnose(pod(phase="Pending", conditions=[cond]), [], now=NOW)
    assert codes(out) == ["Unschedulable"] and "free memory" in out[0]["hint"]
    taint = {**cond, "message": "0/2 nodes are available: 2 node(s) had untolerated taint {x: y}."}
    assert "toleration" in diagnose(pod(phase="Pending", conditions=[taint]), [], now=NOW)[0]["hint"]


def test_config_error_mount_and_probe_events():
    s = {"name": "app", "ready": False, "restartCount": 0,
         "state": {"waiting": {"reason": "CreateContainerConfigError",
                               "message": 'configmap "settings" not found'}}}
    events = [{"reason": "Unhealthy", "message": "Liveness probe failed: HTTP 500", "count": 9},
              {"reason": "Unhealthy", "message": "Liveness probe failed: HTTP 500", "count": 3},
              {"reason": "FailedMount", "message": 'secret "db" not found'}]
    out = diagnose(pod([s]), events, now=NOW)
    assert sorted(codes(out)) == ["ConfigError", "MountFailed", "ProbeFailing"]
    assert [f["severity"] for f in out] == ["critical"] * 3


def test_init_container_failures_and_stuck_init():
    failed = {"name": "migrate", "state": {"terminated": {"exitCode": 1, "reason": "Error"}}}
    assert codes(diagnose(pod(init=[failed], phase="Pending"), [], now=NOW)) == ["InitFailed"]
    stuck = {"name": "wait-db", "state": {"running": {"startedAt": _ago(900)}}}
    out = diagnose(pod(init=[stuck], phase="Pending"), [], now=NOW)
    assert codes(out) == ["InitStuck"] and "15 min" in out[0]["title"]
    done = {"name": "migrate", "state": {"terminated": {"exitCode": 0}}}
    assert diagnose(pod(init=[done]), [], now=NOW) == []


def test_stuck_terminating_evicted_and_not_ready():
    out = diagnose(pod(deletionTimestamp=_ago(1200), finalizers=["example.com/cleanup"]), [],
                   now=NOW)
    assert codes(out) == ["StuckTerminating"] and "example.com/cleanup" in out[0]["detail"]
    ev = pod(phase="Failed")
    ev["status"].update(reason="Evicted", message="The node was low on resource: memory.")
    assert codes(diagnose(ev, [], now=NOW)) == ["Evicted"]
    s = {"name": "app", "ready": False, "restartCount": 0, "state": {"running": {}}}
    nr = diagnose(pod([s], conditions=[{"type": "Ready", "status": "False"}]), [], now=NOW)
    assert codes(nr) == ["NotReady"]


def test_many_restarts_while_running():
    s = {"name": "app", "ready": True, "restartCount": 12, "state": {"running": {}},
         "lastState": {"terminated": {"exitCode": 143, "reason": "Error"}}}
    out = diagnose(pod([s]), [], now=NOW)
    assert codes(out) == ["Restarts"] and "SIGTERM" in out[0]["hint"]
