"""Single sign-on: group mapping, claim checks, the sealed flow cookie and
the callback route (identity provider stubbed - no network)."""

import base64
import json
import secrets
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from tifera import app as app_module
from tifera import auth, oidc
from tifera import config as cfg
from tifera.app import app

RULES = "admins=admin, sre=operator, pay=operator@payments, readers=viewer, team=viewer@team-*"


def test_parse_role_map():
    assert oidc.parse_role_map(RULES) == [
        ("admins", "admin", None), ("sre", "operator", None),
        ("pay", "operator", "payments"), ("readers", "viewer", None),
        ("team", "viewer", "team-*")]
    assert oidc.parse_role_map("") == []
    # the last '=' splits group from role, so group names may contain '='
    assert oidc.parse_role_map("role=ops=operator") == [("role=ops", "operator", None)]
    for bad in ("admins", "x=root", "x=admin@ns", "x=operator@Bad_NS", "=viewer"):
        with pytest.raises(ValueError):
            oidc.parse_role_map(bad)


def test_map_groups():
    rules = oidc.parse_role_map(RULES)
    assert oidc.map_groups(["sre", "readers"], rules) == \
        {"role": "operator", "grants": {}, "restrict": False}
    assert oidc.map_groups(["readers", "pay"], rules) == \
        {"role": "viewer", "grants": {"payments": "operator"}, "restrict": False}
    # grants only -> sees only those namespaces
    assert oidc.map_groups(["team"], rules) == \
        {"role": "viewer", "grants": {"team-*": "viewer"}, "restrict": True}
    # admins are cluster-wide: grants dropped
    assert oidc.map_groups(["admins", "pay"], rules)["grants"] == {}
    assert oidc.map_groups(["nobody"], rules) is None
    assert oidc.map_groups([], rules, "viewer") == \
        {"role": "viewer", "grants": {}, "restrict": False}


def _claims(**over):
    base = {"iss": "https://idp", "aud": "tifera", "exp": time.time() + 60, "nonce": "n1",
            "sub": "123", "preferred_username": "dana"}
    return {**base, **over}


def test_check_claims():
    oidc.check_claims(_claims(), "https://idp", "tifera", "n1")
    oidc.check_claims(_claims(aud=["tifera", "other"], azp="tifera"), "https://idp", "tifera", "n1")
    for bad in (_claims(iss="https://evil"), _claims(aud="other"),
                _claims(exp=time.time() - 3600), _claims(nonce="n2"),
                _claims(aud=["tifera", "other"], azp="other"), _claims(exp="soon")):
        with pytest.raises(oidc.OIDCError):
            oidc.check_claims(bad, "https://idp", "tifera", "n1")
    with pytest.raises(oidc.OIDCError):
        oidc.check_claims(_claims(), "https://idp", "tifera", "")


def test_jwt_payload_and_pkce():
    payload = base64.urlsafe_b64encode(json.dumps({"sub": "x"}).encode()).decode().rstrip("=")
    assert oidc.decode_jwt_payload(f"h.{payload}.s") == {"sub": "x"}
    with pytest.raises(oidc.OIDCError):
        oidc.decode_jwt_payload("garbage")
    # RFC 7636 appendix B test vector
    assert oidc.code_challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") == \
        "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_http_is_refused_unless_allowed(monkeypatch):
    monkeypatch.setattr(cfg, "OIDC_ALLOW_HTTP", False)
    with pytest.raises(oidc.OIDCError, match="non-HTTPS"):
        oidc._http_json("http://idp/.well-known/openid-configuration")


@pytest.fixture
def store(monkeypatch):
    s = auth.AuthStore()
    s._signing_key = secrets.token_bytes(32)
    s._status = auth.READY
    s._users = {"ada": {"role": "admin", "password": auth.hash_password("admin-pass-1"), "tv": 0}}
    monkeypatch.setattr(s, "_api", lambda: SimpleNamespace(
        replace_namespaced_secret=lambda *a, **k: None))
    monkeypatch.setattr(auth, "store", s)
    return s


def test_seal_is_bound_to_purpose_and_expiry(store):
    sealed = store.seal("oidc-flow", {"state": "s", "exp": time.time() + 60})
    assert store.unseal("oidc-flow", sealed)["state"] == "s"
    assert store.unseal("session", sealed) is None
    assert store.unseal("oidc-flow", sealed[:-2] + "xx") is None
    assert store.unseal("oidc-flow", store.seal("oidc-flow", {"exp": time.time() - 1})) is None
    # a session token is not a valid flow value either
    assert store.unseal("oidc-flow", store.make_token("ada", "admin")) is None


def test_sso_user_provisioning(store):
    store.upsert_sso_user("dana", "operator", {}, False)
    assert store.get_user("dana") == {"username": "dana", "role": "operator", "source": "oidc"}
    assert store.verify("dana", "") is None          # no password sign-in
    with pytest.raises(ValueError, match="SSO"):
        store.set_password("dana", "whatever-123")
    store.upsert_sso_user("dana", "viewer", {"team-*": "viewer"}, True)
    assert store.get_user("dana")["restrict"] is True
    with pytest.raises(ValueError, match="local account"):
        store.upsert_sso_user("ada", "admin", {}, False)   # never take over a local account
    assert store.get_user("ada")["role"] == "admin"


@pytest.fixture
def sso(monkeypatch, store):
    monkeypatch.setattr(cfg, "OIDC_ISSUER", "https://idp")
    monkeypatch.setattr(cfg, "OIDC_CLIENT_ID", "tifera")
    monkeypatch.setattr(cfg, "OIDC_ROLES", RULES)
    monkeypatch.setattr(cfg, "OIDC_DEFAULT_ROLE", "")
    monkeypatch.setattr(cfg, "OIDC_REDIRECT_URL", "https://tifera.example/api/auth/oidc/callback")
    monkeypatch.setattr(oidc, "discovery", lambda: {
        "issuer": "https://idp", "authorization_endpoint": "https://idp/auth",
        "token_endpoint": "https://idp/token"})
    monkeypatch.setattr(app_module.actionlog, "record", lambda *a, **k: None)
    return store


def _start(client):
    r = client.get("/api/auth/oidc/login", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"].startswith("https://idp/auth?")
    assert "code_challenge_method=S256" in r.headers["location"]
    sealed = r.cookies.get("tifera_oidc")
    return auth.store.unseal("oidc-flow", sealed)


def test_sso_round_trip(sso, monkeypatch):
    c = TestClient(app, base_url="https://testserver")
    flow = _start(c)
    seen = {}

    def exchange(code, f, redirect):
        seen.update(code=code, verifier=f["verifier"], redirect=redirect)
        return _claims(nonce=f["nonce"], groups=["readers", "pay"])
    monkeypatch.setattr(oidc, "exchange", exchange)
    r = c.get("/api/auth/oidc/callback", params={"code": "abc", "state": flow["state"]},
              follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert seen == {"code": "abc", "verifier": flow["verifier"],
                    "redirect": "https://tifera.example/api/auth/oidc/callback"}
    user = sso.get_user("dana")
    assert user["grants"] == {"payments": "operator"} and user["source"] == "oidc"
    me = auth.store.verify_token(r.cookies.get(cfg.SESSION_COOKIE))
    assert me["username"] == "dana" and auth.role_at_least(me, "payments", "operator")


def test_sso_rejects_wrong_state_and_unmapped_users(sso, monkeypatch):
    c = TestClient(app, base_url="https://testserver")
    flow = _start(c)
    monkeypatch.setattr(oidc, "exchange", lambda code, f, r: _claims(nonce=f["nonce"],
                                                                     groups=["strangers"]))
    r = c.get("/api/auth/oidc/callback", params={"code": "abc", "state": "forged"},
              follow_redirects=False)
    assert r.status_code == 303 and "sso_error=" in r.headers["location"]
    assert cfg.SESSION_COOKIE not in r.cookies
    flow = _start(c)            # a failed callback consumes the flow
    r = c.get("/api/auth/oidc/callback", params={"code": "abc", "state": flow["state"]},
              follow_redirects=False)
    assert "has%20no%20TifEra%20role" in r.headers["location"]
    assert sso.get_user("dana") is None


def test_sso_routes_404_when_not_configured(store, monkeypatch):
    monkeypatch.setattr(cfg, "OIDC_ISSUER", "")
    c = TestClient(app)
    assert c.get("/api/auth/oidc/login", follow_redirects=False).status_code == 404
    assert c.get("/api/auth/state").json()["sso"]["enabled"] is False
