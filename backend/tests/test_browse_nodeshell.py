"""Resource browser discovery/paths/status and node-shell pod rules."""

import pytest

from tifera import browse, nodeshell, resources
from tifera import config as cfg


def test_parse_resource_list_keeps_listable_top_level_kinds():
    doc = {"resources": [
        {"name": "persistentvolumeclaims", "kind": "PersistentVolumeClaim", "namespaced": True,
         "verbs": ["get", "list"], "shortNames": ["pvc"]},
        {"name": "persistentvolumeclaims/status", "kind": "PersistentVolumeClaim",
         "verbs": ["get"]},
        {"name": "secrets", "kind": "Secret", "namespaced": True, "verbs": ["list"]},
        {"name": "tokenreviews", "kind": "TokenReview", "verbs": ["create"]},
    ]}
    kinds = browse.parse_resource_list("", "v1", doc)
    assert [k["plural"] for k in kinds] == ["persistentvolumeclaims"]
    assert kinds[0]["builtin"] and kinds[0]["shortNames"] == ["pvc"]
    crd = browse.parse_resource_list("cert-manager.io", "v1", {"resources": [
        {"name": "certificates", "kind": "Certificate", "namespaced": True, "verbs": ["list"]}]})
    assert crd[0]["builtin"] is False


def test_paths_are_validated():
    pvc = {"group": "", "version": "v1", "plural": "persistentvolumeclaims", "namespaced": True}
    pv = {"group": "", "version": "v1", "plural": "persistentvolumes", "namespaced": False}
    cert = {"group": "cert-manager.io", "version": "v1", "plural": "certificates",
            "namespaced": True}
    assert browse._path(pvc, "web") == "/api/v1/namespaces/web/persistentvolumeclaims"
    assert browse._path(pv, "web", "pv-1") == "/api/v1/persistentvolumes/pv-1"
    assert browse._path(cert, "", "") == "/apis/cert-manager.io/v1/certificates"
    for ns, name in (("../kube-system", ""), ("web", "a/b"), ("web", "x?y"), ("Web", "")):
        with pytest.raises(browse.BrowseError):
            browse._path(pvc, ns, name)


def test_status_hint():
    assert browse.status_hint({"status": {"phase": "Bound"}}) == ("ok", "Bound")
    assert browse.status_hint({"status": {"phase": "Pending"}}) == ("warn", "Pending")
    assert browse.status_hint({"status": {"conditions": [
        {"type": "Ready", "status": "False", "reason": "Issuing"}]}}) == \
        ("warn", "not ready: Issuing")
    assert browse.status_hint({"spec": {}}) == ("", "")


def test_cronjob_env_is_redacted_for_viewers():
    cj = {"kind": "CronJob", "spec": {"jobTemplate": {"spec": {"template": {"spec": {
        "containers": [{"env": [{"name": "TOKEN", "value": "s3cret"}]}]}}}}}}
    out = resources.redact_for_viewer(cj)
    env = out["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["env"]
    assert env == [{"name": "TOKEN", "value": resources.MASK}]


def test_node_shell_pod(monkeypatch):
    monkeypatch.setattr(cfg, "NAMESPACE", "tifera")
    pod = nodeshell.pod_manifest("worker-1", "ada", "tifera", "busybox:1.36")
    name = pod["metadata"]["name"]
    assert name.startswith(nodeshell.PREFIX) and len(name) <= 63
    spec = pod["spec"]
    assert spec["nodeName"] == "worker-1" and spec["hostPID"] and spec["hostNetwork"]
    assert spec["automountServiceAccountToken"] is False and spec["serviceAccountName"] == "tifera"
    assert spec["containers"][0]["securityContext"] == {"privileged": True}
    assert spec["activeDeadlineSeconds"] == nodeshell.MAX_AGE_SECONDS
    assert nodeshell.is_node_shell("tifera", name)
    assert not nodeshell.is_node_shell("default", name)
    assert nodeshell.COMMAND[:3] == ("nsenter", "-t", "1")


def test_node_shell_reaping_rule():
    assert not nodeshell.stale(60, has_session=False)                 # grace to connect
    assert nodeshell.stale(nodeshell.IDLE_GRACE_SECONDS + 1, has_session=False)
    assert not nodeshell.stale(3600, has_session=True)
    assert nodeshell.stale(nodeshell.MAX_AGE_SECONDS + 1, has_session=True)
    # feature turned off: even a fresh pod in use goes
    assert nodeshell.stale(5, has_session=True, enabled=False)


def test_reaper_removes_node_shells_when_the_feature_is_off(monkeypatch):
    from datetime import UTC, datetime
    from types import SimpleNamespace
    pod = SimpleNamespace(metadata=SimpleNamespace(
        name="tifera-node-shell-ab-cd", creation_timestamp=datetime.now(UTC)))
    deleted = []

    class V1:
        def list_namespaced_pod(self, ns, label_selector):
            return SimpleNamespace(items=[pod])

        def delete_namespaced_pod(self, name, ns, grace_period_seconds):
            deleted.append(name)

    monkeypatch.setattr(nodeshell.client, "CoreV1Api", V1)
    monkeypatch.setattr(cfg, "NODE_SHELL", True)
    nodeshell.Reaper().sweep()
    assert deleted == []                       # fresh, feature on: grace to connect
    monkeypatch.setattr(cfg, "NODE_SHELL", False)
    nodeshell.Reaper().sweep()
    assert deleted == ["tifera-node-shell-ab-cd"]


def test_node_shell_pods_are_protected(monkeypatch):
    from tifera import app as app_module
    monkeypatch.setattr(cfg, "NAMESPACE", "tifera")
    monkeypatch.setattr(cfg, "POD_NAME", "tifera-abc")
    assert app_module._protected_pod("tifera", nodeshell.PREFIX + "1234abcd-ff00aa")


def test_node_shell_disabled(monkeypatch):
    monkeypatch.setattr(cfg, "NODE_SHELL", False)
    with pytest.raises(nodeshell.NodeShellError, match="disabled"):
        nodeshell.create("n1", "ada")
