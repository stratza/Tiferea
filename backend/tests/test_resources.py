"""Secret masking and viewer redaction of describe output; topology owner
resolution."""

import json
from types import SimpleNamespace

from tifera.resources import LAST_APPLIED, MASK, mask_secret, redact_for_viewer
from tifera.topology import _owner


def _pod(owner_kind, owner_name, labels=None):
    ref = SimpleNamespace(kind=owner_kind, name=owner_name, controller=True)
    return SimpleNamespace(metadata=SimpleNamespace(owner_references=[ref], labels=labels or {}))


def test_owner_maps_replicaset_to_deployment_only_with_template_hash():
    assert _owner(_pod("ReplicaSet", "web-api-7d9f8c6b5", {"pod-template-hash": "7d9f8c6b5"})) \
        == ("Deployment", "web-api")
    # standalone ReplicaSet: no hash label -> stays a ReplicaSet (was "my")
    assert _owner(_pod("ReplicaSet", "my-rs")) == ("ReplicaSet", "my-rs")
    assert _owner(_pod("StatefulSet", "db")) == ("StatefulSet", "db")


def _secret_with_last_applied() -> dict:
    applied = {"apiVersion": "v1", "kind": "Secret",
               "metadata": {"name": "db", "namespace": "app"},
               "data": {"password": "aHVudGVyMg=="},
               "stringData": {"token": "plain-text-token"}}
    return {
        "apiVersion": "v1", "kind": "Secret",
        "metadata": {"name": "db", "namespace": "app",
                     "annotations": {LAST_APPLIED: json.dumps(applied), "team": "core"}},
        "data": {"password": "aHVudGVyMg=="},
    }


def test_secret_values_masked_including_last_applied():
    out = mask_secret(_secret_with_last_applied())
    assert out["data"] == {"password": MASK}
    text = json.dumps(out)
    assert "aHVudGVyMg==" not in text
    assert "plain-text-token" not in text
    applied = json.loads(out["metadata"]["annotations"][LAST_APPLIED])
    assert applied["data"] == {"password": MASK}
    assert applied["stringData"] == {"token": MASK}
    assert out["metadata"]["annotations"]["team"] == "core"   # untouched


def test_unparseable_last_applied_is_replaced_not_passed_through():
    obj = _secret_with_last_applied()
    obj["metadata"]["annotations"][LAST_APPLIED] = "{not json aHVudGVyMg=="
    out = mask_secret(obj)
    assert out["metadata"]["annotations"][LAST_APPLIED] == MASK


def test_non_secret_untouched_by_mask_secret():
    cm = {"kind": "ConfigMap", "metadata": {"name": "c"}, "data": {"k": "v"}}
    assert mask_secret(dict(cm))["data"] == {"k": "v"}


def test_viewer_redaction_configmap_and_env():
    cm = {"kind": "ConfigMap", "metadata": {"name": "c"},
          "data": {"DB_URL": "postgres://u:pw@h"}, "binaryData": {"blob": "AAA="}}
    out = redact_for_viewer(cm)
    assert out["data"] == {"DB_URL": MASK} and out["binaryData"] == {"blob": MASK}

    env = [{"name": "PASSWORD", "value": "s3cret"},
           {"name": "FROM_SECRET", "valueFrom": {"secretKeyRef": {"name": "x", "key": "y"}}}]
    dep = {"kind": "Deployment", "metadata": {"name": "d", "annotations": {
               LAST_APPLIED: json.dumps({"kind": "Deployment", "spec": {"template": {"spec": {
                   "containers": [{"name": "app", "env": [{"name": "PASSWORD", "value": "s3cret"}]}]}}}})}},
           "spec": {"template": {"spec": {"containers": [{"name": "app", "env": env}],
                                          "initContainers": [{"name": "init", "env": [
                                              {"name": "T", "value": "tok"}]}]}}}}
    out = redact_for_viewer(dep)
    text = json.dumps(out)
    assert "s3cret" not in text and "tok\"" not in text
    containers = out["spec"]["template"]["spec"]["containers"]
    assert containers[0]["env"][0] == {"name": "PASSWORD", "value": MASK}
    # references stay visible - they are not values
    assert containers[0]["env"][1]["valueFrom"]["secretKeyRef"]["name"] == "x"
