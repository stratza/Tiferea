"""HTTP/WebSocket boundary tests through FastAPI's TestClient (no cluster:
the lifespan is not run and k8s-touching helpers are stubbed).

test_every_route_has_a_reviewed_role pins invariant #2: adding a route
without deciding who may reach it fails here.
"""

import secrets
from types import SimpleNamespace

import pytest
from fastapi.routing import APIRoute, APIWebSocketRoute
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tifera import app as app_module
from tifera import auth, fsops
from tifera import config as cfg
from tifera.app import _min_role, _scrub_for_viewer, app

# Every REST route under /api/ and the minimum role the gate demands.
EXPECTED_ROLES = {
    ("GET", "/api/auth/state"): "public",
    ("POST", "/api/auth/setup"): "public",
    ("POST", "/api/auth/login"): "public",
    ("POST", "/api/auth/viewer"): "public",
    ("POST", "/api/auth/logout"): "public",
    ("GET", "/api/auth/oidc/login"): "public",
    ("GET", "/api/auth/oidc/callback"): "public",
    ("POST", "/api/auth/signout-all"): "viewer",
    ("GET", "/api/auth/users"): "admin",
    ("POST", "/api/auth/users"): "admin",
    ("PATCH", "/api/auth/users/{username}"): "admin",
    ("DELETE", "/api/auth/users/{username}"): "admin",
    ("GET", "/api/config"): "viewer",
    ("GET", "/api/pods"): "viewer",
    ("GET", "/api/metrics"): "viewer",
    ("GET", "/api/metrics/history"): "viewer",
    ("GET", "/api/topology"): "viewer",
    ("GET", "/api/resources"): "viewer",
    ("GET", "/api/events"): "viewer",
    ("GET", "/api/diagnose/{namespace}/{pod}"): "viewer",
    ("GET", "/api/workloads"): "viewer",
    ("GET", "/api/workloads/{kind}/{namespace}/{name}"): "viewer",
    ("POST", "/api/workloads/{kind}/{namespace}/{name}/{action}"): "operator",
    ("GET", "/api/nodes"): "viewer",
    ("GET", "/api/nodes/{name}"): "viewer",
    ("POST", "/api/nodes/{name}/{action}"): "admin",
    ("GET", "/api/browse/kinds"): "viewer",
    ("GET", "/api/browse/list"): "viewer",
    ("GET", "/api/browse/object"): "viewer",
    ("GET", "/api/describe/{kind}/{namespace}/{name}"): "viewer",
    ("PUT", "/api/describe/{kind}/{namespace}/{name}"): "operator",
    ("GET", "/api/recordings"): "operator",
    ("GET", "/api/recordings/{name}"): "operator",
    ("DELETE", "/api/recordings/{name}"): "operator",
    ("DELETE", "/api/pods/{namespace}/{pod}"): "operator",
    ("GET", "/api/pods/{namespace}/{pod}/yaml"): "operator",
    ("POST", "/api/debug/{namespace}/{pod}"): "operator",
    ("GET", "/api/fs/{namespace}/{pod}/{container}/list"): "operator",
    ("GET", "/api/fs/{namespace}/{pod}/{container}/file"): "operator",
    ("PUT", "/api/fs/{namespace}/{pod}/{container}/file"): "operator",
    ("POST", "/api/fs/{namespace}/{pod}/{container}/upload"): "operator",
    ("GET", "/api/fs/{namespace}/{pod}/{container}/download"): "operator",
    ("POST", "/api/fs/{namespace}/{pod}/{container}/op"): "operator",
    ("GET", "/api/fs/{namespace}/{pod}/{container}/df"): "operator",
    ("POST", "/api/editor"): "operator",
    ("GET", "/api/logs/{namespace}/{pod}/{container}"): "operator",
    ("GET", "/api/actions"): "operator",
    ("GET", "/api/actions/export"): "operator",
    ("GET", "/api/snippets"): "operator",
    ("POST", "/api/snippets"): "operator",
    ("DELETE", "/api/snippets/{snippet_id}"): "operator",
    ("GET", "/api/runbooks"): "operator",
    ("POST", "/api/runbooks"): "operator",
    ("PUT", "/api/runbooks/{runbook_id}"): "operator",
    ("DELETE", "/api/runbooks/{runbook_id}"): "operator",
}
EXPECTED_WS = {"/ws/events", "/ws/terminal/{namespace}/{pod}/{container}",
               "/ws/kubectl", "/ws/logs/{namespace}/{pod}/{container}"}


def _concrete(path: str) -> str:
    return (path.replace("{kind}", "Deployment").replace("{namespace}", "ns")
            .replace("{name}", "x").replace("{pod}", "p").replace("{container}", "c")
            .replace("{action}", "restart").replace("{runbook_id}", "1")
            .replace("{username}", "u").replace("{snippet_id}", "1"))


def test_every_route_has_a_reviewed_role():
    seen = set()
    for route in app.routes:
        if isinstance(route, APIRoute) and route.path.startswith("/api/"):
            for method in route.methods:
                key = (method, route.path)
                seen.add(key)
                assert key in EXPECTED_ROLES, f"unreviewed route {key}: add it to EXPECTED_ROLES"
                want = EXPECTED_ROLES[key]
                if want == "public":
                    assert route.path in app_module._PUBLIC_API, key
                else:
                    assert route.path not in app_module._PUBLIC_API, key
                    assert _min_role(method, _concrete(route.path)) == want, key
    assert seen == set(EXPECTED_ROLES), set(EXPECTED_ROLES) - seen
    ws = {r.path for r in app.routes if isinstance(r, APIWebSocketRoute)}
    assert ws == EXPECTED_WS, "new WebSocket: give it an _ws_user role check and list it here"


# -- fixtures ------------------------------------------------------------------

@pytest.fixture
def store(monkeypatch):
    s = auth.AuthStore()
    s._signing_key = secrets.token_bytes(32)
    s._status = auth.READY
    s._users = {
        "ada": {"role": "admin", "password": auth.hash_password("admin-pass-1"), "tv": 0},
        "olu": {"role": "operator", "password": auth.hash_password("oper-pass-1"), "tv": 0},
        "vic": {"role": "viewer", "password": auth.hash_password("view-pass-1"), "tv": 0},
        # Operator in payments only, viewer elsewhere.
        "gina": {"role": "viewer", "password": auth.hash_password("gina-pass-1"), "tv": 0,
                 "grants": {"payments": "operator"}},
        # Sees nothing but team-* namespaces, read-only.
        "rita": {"role": "viewer", "password": auth.hash_password("rita-pass-1"), "tv": 0,
                 "grants": {"team-*": "viewer"}, "restrict": True},
    }
    monkeypatch.setattr(s, "_api", lambda: SimpleNamespace(
        replace_namespaced_secret=lambda *a, **k: None))
    monkeypatch.setattr(auth, "store", s)
    monkeypatch.setattr(auth, "throttle", auth.LoginThrottle())
    return s


def _client(store, username=None) -> TestClient:
    c = TestClient(app)
    if username:
        role = store._users[username]["role"]
        c.cookies.set(cfg.SESSION_COOKIE, store.make_token(username, role))
    return c


# -- gate ------------------------------------------------------------------------

def test_gate_requires_session_and_role(store):
    assert _client(store).get("/api/actions").status_code == 401
    assert _client(store, "vic").get("/api/actions").status_code == 403
    assert _client(store, "olu").get("/api/actions").status_code == 200
    assert _client(store, "olu").get("/api/auth/users").status_code == 403
    assert _client(store, "ada").get("/api/auth/users").status_code == 200


def test_websockets_enforce_roles(store, monkeypatch):
    monkeypatch.setattr(cfg, "KUBECTL_MIN_ROLE", "admin")
    for who, path in (("vic", "/ws/terminal/ns/p/c"), ("vic", "/ws/logs/ns/p/c"),
                      ("olu", "/ws/kubectl"), (None, "/ws/events")):
        with pytest.raises(WebSocketDisconnect) as exc, \
                _client(store, who).websocket_connect(path) as ws:
            ws.receive_text()
        assert exc.value.code == 4401, (who, path)


def test_docs_and_schema_are_not_published(store):
    c = _client(store)
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert c.get(path).status_code == 404, path


def test_security_headers(store):
    r = _client(store).get("/api/auth/state")
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["cache-control"] == "no-store"


def test_vendored_fonts_are_served_as_woff2(store):
    # The sign-in page needs them, so they are reachable without a session.
    r = _client(store).get("/vendor/fonts/Geist-Variable.woff2")
    assert r.status_code == 200
    assert r.headers["content-type"] == "font/woff2"


# -- auth endpoints ----------------------------------------------------------------

def test_unknown_auth_state_refuses_setup_and_login(monkeypatch):
    s = auth.AuthStore()          # never loaded: UNKNOWN
    monkeypatch.setattr(auth, "store", s)
    c = TestClient(app)
    state = c.get("/api/auth/state").json()
    assert state["status"] == "unknown" and state["setup"] is False
    assert c.post("/api/auth/setup", json={"username": "m", "password": "password123"}).status_code == 503
    assert c.post("/api/auth/login", json={"username": "m", "password": "x"}).status_code == 503


def test_anonymous_viewer_disabled_by_default(store, monkeypatch):
    monkeypatch.setattr(cfg, "ANONYMOUS_VIEWER", False)
    assert _client(store).post("/api/auth/viewer").status_code == 403
    monkeypatch.setattr(cfg, "ANONYMOUS_VIEWER", True)
    c = _client(store)
    assert c.post("/api/auth/viewer").status_code == 200
    assert c.get("/api/pods").status_code == 200


def test_login_is_throttled(store):
    c = _client(store)
    for _ in range(auth.LoginThrottle.PER_KEY):
        assert c.post("/api/auth/login", json={"username": "ada", "password": "nope"}).status_code == 401
    r = c.post("/api/auth/login", json={"username": "ada", "password": "admin-pass-1"})
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0


def test_login_logout_revokes_cookie(store):
    c = _client(store)
    r = c.post("/api/auth/login", json={"username": "olu", "password": "oper-pass-1"})
    assert r.status_code == 200
    token = c.cookies.get(cfg.SESSION_COOKIE)
    assert c.post("/api/auth/logout").status_code == 200
    replay = TestClient(app)
    replay.cookies.set(cfg.SESSION_COOKIE, token)
    assert replay.get("/api/pods").status_code == 401


def test_session_cookie_is_secure_only_over_https(store):
    login = {"username": "olu", "password": "oper-pass-1"}
    plain = _client(store).post("/api/auth/login", json=login)
    assert plain.status_code == 200 and "secure" not in plain.headers["set-cookie"].lower()
    tls = TestClient(app, base_url="https://testserver").post("/api/auth/login", json=login)
    cookie = tls.headers["set-cookie"].lower()
    assert tls.status_code == 200 and "; secure" in cookie and "httponly" in cookie


def test_invalid_json_is_400_not_500(store):
    r = _client(store).post("/api/auth/login", content=b"{nope",
                            headers={"content-type": "application/json"})
    assert r.status_code == 400


# -- TifEra's own pods / namespace -------------------------------------------------

def test_own_pods_are_admin_only(store, monkeypatch):
    monkeypatch.setattr(app_module, "_protected_pod", lambda ns, pod: True)
    monkeypatch.setattr(fsops, "list_dir", lambda *a: [])
    assert _client(store, "olu").get("/api/fs/tifera/tifera-0/tifera/list").status_code == 403
    assert _client(store, "ada").get("/api/fs/tifera/tifera-0/tifera/list").status_code == 200

    with pytest.raises(WebSocketDisconnect), \
            _client(store, "olu").websocket_connect("/ws/terminal/tifera/tifera-0/tifera") as ws:
        msg = ws.receive_json()
        assert msg["type"] == "error" and "admin-only" in msg["error"]
        ws.receive_json()


def test_apply_in_own_namespace_is_admin_only(store, monkeypatch):
    monkeypatch.setattr(cfg, "NAMESPACE", "tifera")
    r = _client(store, "olu").put("/api/describe/Deployment/tifera/tifera",
                                  content=b"metadata: {name: tifera}")
    assert r.status_code == 403


# -- uploads -------------------------------------------------------------------------

def test_upload_limit_enforced_without_client_total(store, monkeypatch):
    monkeypatch.setattr(app_module, "_protected_pod", lambda ns, pod: False)
    monkeypatch.setattr(cfg, "MAX_UPLOAD_BYTES", 10)
    monkeypatch.setattr(fsops, "write_file", lambda *a, **k: None)
    c = _client(store, "olu")
    base = "/api/fs/ns/p/c/upload?path=/tmp/f"
    assert c.post(f"{base}&append=0&final=0", content=b"x" * 6).status_code == 200
    assert c.post(f"{base}&append=1&final=1", content=b"x" * 6).status_code == 413


def test_upload_chunk_cap(store, monkeypatch):
    monkeypatch.setattr(app_module, "_protected_pod", lambda ns, pod: False)
    monkeypatch.setattr(cfg, "UPLOAD_CHUNK_LIMIT", 4)
    r = _client(store, "olu").post("/api/fs/ns/p/c/upload?path=/tmp/f", content=b"12345")
    assert r.status_code == 413


# -- events / presence ---------------------------------------------------------------

def test_viewer_event_scrubbing():
    presence = {"type": "presence", "target": "ns/p/c",
                "sessions": [{"sessionId": "s1", "owner": "olu", "clientName": "olu"}]}
    assert _scrub_for_viewer(presence) == {"type": "presence", "target": "ns/p/c",
                                           "sessions": [{"target": "ns/p/c"}]}
    assert _scrub_for_viewer({"type": "editor", "path": "/etc/passwd"}) is None
    hello = {"type": "hello", "presence": {"ns/p/c": [{"sessionId": "s1", "owner": "olu"}]}}
    assert _scrub_for_viewer(hello)["presence"] == {"ns/p/c": [{"target": "ns/p/c"}]}
    assert _scrub_for_viewer({"type": "pod", "pod": {}}) == {"type": "pod", "pod": {}}


def _event(name, ts):
    import datetime
    when = datetime.datetime.fromtimestamp(ts, tz=datetime.UTC)
    return SimpleNamespace(type="Normal", reason="R", message=name, count=1,
                           last_timestamp=when, event_time=None,
                           metadata=SimpleNamespace(creation_timestamp=when),
                           involved_object=SimpleNamespace(kind="Pod", name=name, namespace="ns"))


def test_events_feed_returns_newest_across_pages(monkeypatch):
    # Page order is namespace/name order, not time order: the newest event
    # is on the last page.
    pages = [[_event(f"old{i}", 1000 + i) for i in range(500)],
             [_event("newest", 9999)]]

    class FakeV1:
        def list_event_for_all_namespaces(self, limit, _continue=None):
            idx = int(_continue or 0)
            more = str(idx + 1) if idx + 1 < len(pages) else None
            return SimpleNamespace(items=pages[idx], metadata=SimpleNamespace(_continue=more))

    monkeypatch.setattr(app_module.k8s, "CoreV1Api", FakeV1)
    events = app_module._collect_events("", "")
    assert len(events) == 500
    assert events[0]["message"] == "newest"


# -- namespace-scoped access ------------------------------------------------------------

def _namespaced(min_role):
    for route in app.routes:
        if isinstance(route, APIRoute) and "{namespace}" in route.path:
            for method in route.methods:
                if EXPECTED_ROLES[(method, route.path)] == min_role:
                    yield method, route.path


def _forbid_cluster_calls(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("reached the Kubernetes API before the namespace check")
    monkeypatch.setattr(app_module, "_protected_pod", boom)
    monkeypatch.setattr(app_module.k8s, "CoreV1Api", boom)
    for name in ("read_object", "replace_object"):
        monkeypatch.setattr(app_module.resources, name, boom)


def test_grants_do_not_reach_other_namespaces(store, monkeypatch):
    """gina is an operator only in payments: every namespaced operator route
    refuses namespace "ns" before touching the cluster."""
    _forbid_cluster_calls(monkeypatch)
    c = _client(store, "gina")
    checked = 0
    for method, path in _namespaced("operator"):
        r = c.request(method, _concrete(path), params={"path": "/x"}, content=b"{}")
        assert r.status_code == 403, (method, path, r.status_code, r.text)
        checked += 1
    assert checked >= 12
    r = c.post("/api/editor", json={"namespace": "ns", "pod": "p", "container": "c",
                                    "path": "/x", "action": "open"})
    assert r.status_code == 403


def test_restricted_user_sees_only_granted_namespaces(store, monkeypatch):
    _forbid_cluster_calls(monkeypatch)
    c = _client(store, "rita")
    for method, path in _namespaced("viewer"):
        assert c.request(method, _concrete(path)).status_code == 403, (method, path)
    assert c.get("/api/metrics/history", params={"target": "ns/p/c"}).status_code == 403
    assert c.get("/api/events", params={"namespace": "ns"}).status_code == 403
    assert c.get("/api/topology", params={"namespace": "ns"}).status_code == 403
    monkeypatch.setattr(app_module.inventory, "snapshot", lambda: [
        {"namespace": "team-a", "name": "p1"}, {"namespace": "web", "name": "p2"}])
    assert [p["name"] for p in c.get("/api/pods").json()["pods"]] == ["p1"]


def test_grant_unlocks_operator_routes_in_its_namespace(store, monkeypatch):
    deleted = []
    monkeypatch.setattr(app_module.k8s, "CoreV1Api", lambda: SimpleNamespace(
        delete_namespaced_pod=lambda pod, ns: deleted.append((ns, pod))))
    monkeypatch.setattr(app_module.actionlog, "record", lambda *a, **k: None)
    c = _client(store, "gina")
    assert c.delete("/api/pods/payments/p").status_code == 200
    assert c.delete("/api/pods/web/p").status_code == 403
    assert deleted == [("payments", "p")]
    assert _client(store, "rita").get("/api/actions").status_code == 403   # no operator anywhere


def test_scoped_websockets(store, monkeypatch):
    monkeypatch.setattr(cfg, "KUBECTL_MIN_ROLE", "operator")
    for who, path in (("gina", "/ws/terminal/ns/p/c"), ("gina", "/ws/logs/ns/p/c"),
                      ("gina", "/ws/kubectl"),       # grants never unlock kubectl
                      ("rita", "/ws/logs/team-a/p/c")):
        with pytest.raises(WebSocketDisconnect) as exc, \
                _client(store, who).websocket_connect(path) as ws:
            ws.receive_text()
        assert exc.value.code == 4401, (who, path)


def test_event_stream_is_filtered_per_namespace():
    gina = {"username": "gina", "role": "viewer", "grants": {"payments": "operator"}}
    rita = {"username": "rita", "role": "viewer", "grants": {"team-*": "viewer"},
            "restrict": True}
    sess = [{"sessionId": "s1", "owner": "olu"}]
    view = app_module._view_for
    assert view(gina, {"type": "presence", "target": "payments/p/c", "sessions": sess}) \
        ["sessions"] == sess
    assert view(gina, {"type": "presence", "target": "web/p/c", "sessions": sess}) \
        ["sessions"] == [{"target": "web/p/c"}]
    assert view(gina, {"type": "editor", "target": "web/p/c", "path": "/x"}) is None
    assert view(gina, {"type": "editor", "target": "payments/p/c", "path": "/x"}) is not None
    assert view(rita, {"type": "presence", "target": "web/p/c", "sessions": sess}) is None
    assert view(rita, {"type": "pod", "op": "upsert", "pod": {"namespace": "web"}}) is None
    hello = {"type": "hello",
             "pods": [{"namespace": "team-a"}, {"namespace": "web"}],
             "presence": {"team-a/p/c": sess, "web/p/c": sess},
             "metrics": {"available": True, "nodes": [{"name": "n1"}],
                         "pods": {"team-a/p/c": {"cpu": 1}, "web/p/c": {"cpu": 2}}}}
    out = view(rita, hello)
    assert out["pods"] == [{"namespace": "team-a"}]
    assert out["presence"] == {"team-a/p/c": [{"target": "team-a/p/c"}]}
    assert out["metrics"]["pods"] == {"team-a/p/c": {"cpu": 1}}
    assert out["metrics"]["nodes"] == [{"name": "n1"}]


def test_admin_edits_namespace_grants(store):
    c = _client(store, "ada")
    r = c.patch("/api/auth/users/olu", json={"grants": {"team-*": "operator"},
                                             "restrict": True})
    assert r.status_code == 200, r.text
    assert store.get_user("olu")["grants"] == {"team-*": "operator"}
    assert c.patch("/api/auth/users/olu", json={"grants": {"Bad NS": "viewer"}}).status_code == 400
    assert c.patch("/api/auth/users/olu", json={"grants": {"x": "admin"}}).status_code == 400
    assert c.patch("/api/auth/users/ada", json={"grants": {"x": "viewer"},
                                                "restrict": True}).status_code == 400


# -- workloads and nodes ---------------------------------------------------------------

def test_workload_action_is_logged_and_own_namespace_is_admin_only(store, monkeypatch):
    calls, logged = [], []
    monkeypatch.setattr(app_module.workloads, "act",
                        lambda *a: calls.append(a) or "rollout restart")
    monkeypatch.setattr(app_module.actionlog, "record", lambda *a, **k: logged.append((a, k)))
    monkeypatch.setattr(cfg, "NAMESPACE", "tifera")
    r = _client(store, "gina").post("/api/workloads/Deployment/payments/api/restart")
    assert r.status_code == 200, r.text
    assert calls == [("Deployment", "payments", "api", "restart", {})]
    assert logged[0][0] == ("workload_restart",) and logged[0][1]["namespace"] == "payments"
    assert _client(store, "olu").post("/api/workloads/Deployment/tifera/tifera/restart") \
        .status_code == 403
    r = _client(store, "olu").post("/api/workloads/Deployment/web/api/scale", content=b"[1]")
    assert r.status_code == 400


def test_node_routes(store, monkeypatch):
    monkeypatch.setattr(app_module.nodes, "cordon", lambda name, on: None)
    monkeypatch.setattr(app_module.actionlog, "record", lambda *a, **k: None)
    monkeypatch.setattr(app_module.nodes, "list_nodes", lambda: [{"name": "n1"}])
    monkeypatch.setattr(app_module.inventory, "snapshot", lambda: [{"node": "n1"}])
    assert _client(store, "olu").post("/api/nodes/n1/cordon").status_code == 403
    assert _client(store, "ada").post("/api/nodes/n1/cordon").status_code == 200
    assert _client(store, "ada").post("/api/nodes/n1/reboot").status_code == 404
    r = _client(store, "vic").get("/api/nodes")
    assert r.status_code == 200 and r.json()["nodes"][0]["pods"] == 1
    assert _client(store, "rita").get("/api/nodes").status_code == 403   # restricted: no cluster data


def test_browser_filters_kinds_by_role(store, monkeypatch):
    kinds = [
        {"group": "", "version": "v1", "plural": "persistentvolumeclaims", "kind": "PVC",
         "namespaced": True, "builtin": True},
        {"group": "", "version": "v1", "plural": "persistentvolumes", "kind": "PV",
         "namespaced": False, "builtin": True},
        {"group": "x.io", "version": "v1", "plural": "widgets", "kind": "Widget",
         "namespaced": True, "builtin": False},
    ]
    monkeypatch.setattr(app_module.browse.discovery, "kinds", lambda refresh=False: kinds)

    def plurals(who):
        return [k["plural"] for k in _client(store, who).get("/api/browse/kinds").json()["kinds"]]
    assert plurals("olu") == ["persistentvolumeclaims", "persistentvolumes", "widgets"]
    assert plurals("vic") == ["persistentvolumeclaims", "persistentvolumes"]   # no custom resources
    assert plurals("rita") == ["persistentvolumeclaims"]                         # no cluster scope
    r = _client(store, "vic").get("/api/browse/list", params={
        "group": "x.io", "version": "v1", "plural": "widgets", "namespace": "web"})
    assert r.status_code == 403
    r = _client(store, "rita").get("/api/browse/list", params={
        "version": "v1", "plural": "persistentvolumes"})
    assert r.status_code == 403


def test_other_consoles_only_link_http_urls(monkeypatch):
    monkeypatch.setattr(cfg, "OTHER_CONSOLES",
                        "prod-eu=https://t.eu.example, bad=javascript:alert(1), x=, =https://y,"
                        " staging = http://t.stg:8080/ ")
    assert app_module._other_consoles() == [
        {"name": "prod-eu", "url": "https://t.eu.example"},
        {"name": "staging", "url": "http://t.stg:8080/"}]

