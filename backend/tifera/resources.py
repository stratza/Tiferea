"""Lightweight, cached name index of non-pod resources for the command
palette (feature 5): Services, Deployments, StatefulSets, DaemonSets,
ConfigMaps and Secrets. Names only - never values (secret data is masked in
the describe endpoint). Cached briefly so repeated palette opens are cheap.
Secrets are only listed when the ServiceAccount may (Helm rbac.allowSecrets).
"""

from __future__ import annotations

import json
import logging
import threading
import time

from kubernetes import client

from . import config as cfg

log = logging.getLogger("tifera.resources")

_TTL = 15  # seconds


class ResourceIndex:
    def __init__(self) -> None:
        self._cache: list[dict] = []
        self._at = 0.0
        self._lock = threading.Lock()

    def list(self) -> list[dict]:
        with self._lock:
            if time.monotonic() - self._at < _TTL and self._cache:
                return self._cache
        items = self._collect()
        with self._lock:
            self._cache = items
            self._at = time.monotonic()
        return items

    def _collect(self) -> list[dict]:
        started = time.monotonic()
        core = client.CoreV1Api()
        apps = client.AppsV1Api()
        out: list[dict] = []

        def grab(kind, fn):
            try:
                # NB: this deserializes full objects (Secrets/ConfigMaps
                # included, with their data payloads) even though only
                # name/namespace are kept - on a cluster with many/large
                # Secrets this is the single biggest transient memory spike
                # in the process. Logged per-kind so it's visible against a
                # fixed pod memory limit when diagnosing OOM kills.
                items = fn(limit=2000).items
                for it in items:
                    out.append({"kind": kind,
                                "namespace": it.metadata.namespace or "",
                                "name": it.metadata.name})
                if len(items) >= 2000:
                    log.warning("%s list hit the 2000-item page cap - "
                               "the palette index is truncated", kind)
                log.debug("resource index: %d %s(s)", len(items), kind)
            except client.ApiException as exc:
                if exc.status not in (403, 404):
                    log.warning("listing %s failed: %s", kind, exc.reason)
            except Exception as exc:  # noqa: BLE001
                log.warning("listing %s failed: %s", kind, exc)

        grab("Service", core.list_service_for_all_namespaces)
        grab("ConfigMap", core.list_config_map_for_all_namespaces)
        if cfg.LIST_SECRETS:
            grab("Secret", core.list_secret_for_all_namespaces)
        grab("Deployment", apps.list_deployment_for_all_namespaces)
        grab("StatefulSet", apps.list_stateful_set_for_all_namespaces)
        grab("DaemonSet", apps.list_daemon_set_for_all_namespaces)
        log.info("resource index rebuilt: %d items in %.1fs",
                 len(out), time.monotonic() - started)
        return out


resource_index = ResourceIndex()


# kind -> (api factory, read-method name) for the describe endpoint.
_READERS = {
    "Service": (client.CoreV1Api, "read_namespaced_service"),
    "ConfigMap": (client.CoreV1Api, "read_namespaced_config_map"),
    "Secret": (client.CoreV1Api, "read_namespaced_secret"),
    "Endpoints": (client.CoreV1Api, "read_namespaced_endpoints"),
    "Deployment": (client.AppsV1Api, "read_namespaced_deployment"),
    "StatefulSet": (client.AppsV1Api, "read_namespaced_stateful_set"),
    "DaemonSet": (client.AppsV1Api, "read_namespaced_daemon_set"),
    "ReplicaSet": (client.AppsV1Api, "read_namespaced_replica_set"),
}


def read_object(kind: str, namespace: str, name: str):
    """Fetch a resource object for the describe endpoint; None if the kind is
    unsupported here."""
    entry = _READERS.get(kind)
    if entry is None:
        return None
    api_cls, method = entry
    return getattr(api_cls(), method)(name, namespace)


# Kinds that may be edited & applied from the console (YAML apply). Secrets are
# excluded on purpose (their values are masked, so an edit would clobber them);
# Pods are excluded (mostly immutable - edits just error confusingly).
_WRITERS = {
    "Service": (client.CoreV1Api, "replace_namespaced_service"),
    "ConfigMap": (client.CoreV1Api, "replace_namespaced_config_map"),
    "Deployment": (client.AppsV1Api, "replace_namespaced_deployment"),
    "StatefulSet": (client.AppsV1Api, "replace_namespaced_stateful_set"),
    "DaemonSet": (client.AppsV1Api, "replace_namespaced_daemon_set"),
}


def writable(kind: str) -> bool:
    return kind in _WRITERS


def replace_object(kind: str, namespace: str, name: str, body: dict):
    """Apply edited YAML via a full replace (update). Raises ApiException on
    RBAC/conflict/validation errors; returns None for unsupported kinds."""
    entry = _WRITERS.get(kind)
    if entry is None:
        return None
    api_cls, method = entry
    return getattr(api_cls(), method)(name, namespace, body)


MASK = "***"
LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"


def _mask_values(obj: dict, fields: tuple[str, ...]) -> None:
    for field in fields:
        if isinstance(obj.get(field), dict):
            obj[field] = dict.fromkeys(obj[field], MASK)


def _rewrite_last_applied(data: dict, fn) -> None:
    """Apply `fn` to the parsed last-applied-configuration annotation. Unparseable
    annotations are replaced outright - never passed through."""
    annotations = (data.get("metadata") or {}).get("annotations")
    if not isinstance(annotations, dict) or LAST_APPLIED not in annotations:
        return
    try:
        applied = json.loads(annotations[LAST_APPLIED])
        if not isinstance(applied, dict):
            raise ValueError("not an object")
        fn(applied)
        annotations[LAST_APPLIED] = json.dumps(applied, separators=(",", ":"))
    except (TypeError, ValueError):
        annotations[LAST_APPLIED] = MASK


def mask_secret(data: dict) -> dict:
    """Replace Secret values with placeholders (never expose secret data).

    `kubectl apply` stores the whole applied manifest - data included - in the
    last-applied-configuration annotation, so it is masked too."""
    if data.get("kind") == "Secret":
        _mask_values(data, ("data", "stringData"))
        _rewrite_last_applied(data, lambda a: _mask_values(a, ("data", "stringData")))
    return data


def _pod_specs(obj: dict) -> list[dict]:
    spec = obj.get("spec") or {}
    out = []
    template = (spec.get("template") or {}).get("spec")
    if isinstance(template, dict):
        out.append(template)            # Deployment / StatefulSet / DaemonSet / RS / Job
    job = (((spec.get("jobTemplate") or {}).get("spec") or {}).get("template") or {}).get("spec")
    if isinstance(job, dict):
        out.append(job)                 # CronJob
    if "containers" in spec:
        out.append(spec)                # Pod
    return out


def _mask_env(obj: dict) -> None:
    for pod_spec in _pod_specs(obj):
        for key in ("containers", "initContainers", "ephemeralContainers"):
            for c in pod_spec.get(key) or []:
                for env in c.get("env") or []:
                    if isinstance(env, dict) and "value" in env:
                        env["value"] = MASK


def redact_for_viewer(data: dict) -> dict:
    """Viewers get the shape of an object, not its configuration values:
    ConfigMap data and literal container env values routinely hold
    credentials even though they shouldn't. Applied on top of mask_secret."""
    mask_secret(data)
    kind = data.get("kind")
    if kind == "ConfigMap":
        _mask_values(data, ("data", "binaryData"))
        _rewrite_last_applied(data, lambda a: _mask_values(a, ("data", "binaryData")))
    else:
        _mask_env(data)
        _rewrite_last_applied(data, _mask_env)
    return data
