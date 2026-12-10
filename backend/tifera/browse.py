"""Generic, read-only resource browser driven by API discovery.

Lists every kind the cluster serves (built-ins and CRDs), the objects of a
kind, and one object as YAML - within what TifEra's ServiceAccount may read
(the curated read rules in the ClusterRole, plus Helm
rbac.extraReadResources for custom resources).

Requests are built only from discovery-validated group/version/plural
triples and DNS-validated namespace/name values, never from free-form
paths. Who may see what (viewers: built-in namespaced kinds; operators: also
custom resources; cluster-scoped kinds need a cluster-wide role) is decided
in app.py.
"""

import json
import logging
import re
import threading
import time

from kubernetes import client
from kubernetes.client import ApiClient

log = logging.getLogger("tifera.browse")

_DISCOVERY_TTL = 600
LIST_LIMIT = 500
_DNS_RE = re.compile(r"^[a-z0-9]([-a-z0-9.]{0,251}[a-z0-9])?$")
_NAME_RE = re.compile(r"^[A-Za-z0-9]([-A-Za-z0-9_.:@]{0,251}[A-Za-z0-9])?$")

BUILTIN_GROUPS = {
    "", "apps", "batch", "autoscaling", "policy", "networking.k8s.io", "storage.k8s.io",
    "rbac.authorization.k8s.io", "apiextensions.k8s.io", "admissionregistration.k8s.io",
    "coordination.k8s.io", "discovery.k8s.io", "node.k8s.io", "scheduling.k8s.io",
    "certificates.k8s.io", "flowcontrol.apiserver.k8s.io", "events.k8s.io",
    "apiregistration.k8s.io", "resource.k8s.io", "storagemigration.k8s.io",
    "internal.apiserver.k8s.io", "metrics.k8s.io",
}
# Never browsable here: values (Secrets - names-only via describe), handled
# elsewhere (pods, events), or noise / write-only review APIs.
EXCLUDED = {
    ("", "secrets"), ("", "pods"), ("", "events"), ("events.k8s.io", "events"),
    ("", "bindings"), ("", "componentstatuses"), ("metrics.k8s.io", "pods"),
    ("metrics.k8s.io", "nodes"), ("coordination.k8s.io", "leases"),
}


class BrowseError(ValueError):
    pass


def _get(path: str, query: list | None = None) -> dict:
    api = ApiClient()
    method, url, headers, body, post = api.param_serialize(
        "GET", path, query_params=query or [], header_params={"Accept": "application/json"},
        auth_settings=["BearerToken"])
    resp = api.call_api(method, url, headers, body, post, _request_timeout=30)
    resp.read()
    if resp.status >= 400:
        raise client.ApiException(status=resp.status, reason=resp.reason, body=resp.data)
    return json.loads(resp.data)


def parse_resource_list(group: str, version: str, doc: dict) -> list[dict]:
    """Listable, non-subresource kinds from an APIResourceList."""
    out = []
    for r in doc.get("resources") or ():
        plural = r.get("name", "")
        if "/" in plural or "list" not in (r.get("verbs") or ()) or (group, plural) in EXCLUDED:
            continue
        out.append({"group": group, "version": version, "plural": plural,
                    "kind": r.get("kind", ""), "namespaced": bool(r.get("namespaced")),
                    "builtin": group in BUILTIN_GROUPS,
                    "shortNames": r.get("shortNames") or []})
    return out


class Discovery:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._kinds: list[dict] = []
        self._at = 0.0

    def kinds(self, refresh: bool = False) -> list[dict]:
        with self._lock:
            if self._kinds and not refresh and time.monotonic() - self._at < _DISCOVERY_TTL:
                return self._kinds
        started = time.monotonic()
        kinds = parse_resource_list("", "v1", _get("/api/v1"))
        for g in _get("/apis").get("groups") or ():
            pv = (g.get("preferredVersion") or {}).get("groupVersion", "")
            group, _, version = pv.partition("/")
            if not version:
                continue
            try:
                kinds += parse_resource_list(group, version, _get(f"/apis/{group}/{version}"))
            except (client.ApiException, ValueError) as exc:    # one broken APIService
                log.warning("discovery of %s failed: %s", pv, exc)
        kinds.sort(key=lambda k: (not k["builtin"], k["group"], k["kind"]))
        log.info("discovery: %d listable kinds in %.2fs", len(kinds), time.monotonic() - started)
        with self._lock:
            self._kinds, self._at = kinds, time.monotonic()
        return kinds

    def find(self, group: str, version: str, plural: str) -> dict:
        for refresh in (False, True):                 # a CRD may be new
            for k in self.kinds(refresh):
                if (k["group"], k["version"], k["plural"]) == (group, version, plural):
                    return k
        raise BrowseError(f"unknown resource {plural}.{group or 'core'}/{version}")


discovery = Discovery()


def _path(k: dict, namespace: str = "", name: str = "") -> str:
    if namespace and not _DNS_RE.match(namespace):
        raise BrowseError("invalid namespace")
    if name and not _NAME_RE.match(name):
        raise BrowseError("invalid name")
    base = "/api/v1" if not k["group"] else f"/apis/{k['group']}/{k['version']}"
    ns = f"/namespaces/{namespace}" if namespace and k["namespaced"] else ""
    return f"{base}{ns}/{k['plural']}" + (f"/{name}" if name else "")


def status_hint(obj: dict) -> tuple[str, str]:
    """(tone, text) from the common status shapes: phase, Ready/Available
    conditions, or nothing."""
    st = obj.get("status") if isinstance(obj.get("status"), dict) else {}
    conds = {c.get("type"): c for c in st.get("conditions") or () if isinstance(c, dict)}
    for t in ("Ready", "Available", "Established", "Complete"):
        c = conds.get(t)
        if c:
            ok = c.get("status") == "True"
            return ("ok" if ok else "warn"), (t if ok else f"not {t.lower()}" +
                                              (f": {c.get('reason')}" if c.get("reason") else ""))
    if isinstance(st.get("phase"), str):
        phase = st["phase"]
        tone = "ok" if phase in ("Active", "Bound", "Running", "Succeeded", "Available") else \
            "bad" if phase in ("Failed", "Lost") else "warn"
        return tone, phase
    return "", ""


def list_objects(k: dict, namespace: str = "") -> dict:
    doc = _get(_path(k, namespace), [("limit", LIST_LIMIT)])
    items = []
    for o in doc.get("items") or ():
        meta = o.get("metadata") or {}
        tone, text = status_hint(o)
        items.append({"name": meta.get("name", ""), "namespace": meta.get("namespace", ""),
                      "createdAt": meta.get("creationTimestamp"), "tone": tone, "status": text})
    return {"items": items, "truncated": bool((doc.get("metadata") or {}).get("continue"))}


def get_object(k: dict, namespace: str, name: str) -> dict:
    obj = _get(_path(k, namespace, name))
    (obj.get("metadata") or {}).pop("managedFields", None)
    return obj
