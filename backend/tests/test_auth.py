"""Authentication: session tokens, Secret-backed state (with a fake
CoreV1Api - no cluster), revocation, throttling and validation."""

import base64
import json
import secrets

import pytest
from kubernetes import client

from tifera import auth
from tifera import config as cfg
from tifera.auth import ABSENT, READY, UNKNOWN, AuthStore, LoginThrottle


def _store_with_key(users=None) -> AuthStore:
    store = AuthStore()
    store._signing_key = secrets.token_bytes(32)
    store._users = users or {}
    store._status = READY
    return store


class FakeCoreApi:
    """Records Secret writes; read/write behaviour is scripted per test."""

    def __init__(self, secret=None, read_error=None, write_error=None):
        self.secret = secret
        self.read_error = read_error
        self.write_error = write_error
        self.created = []
        self.replaced = []

    def read_namespaced_secret(self, name, namespace):
        if self.read_error:
            raise self.read_error
        if self.secret is None:
            raise client.ApiException(status=404, reason="Not Found")
        return self.secret

    def create_namespaced_secret(self, namespace, body):
        if self.write_error:
            raise self.write_error
        if self.secret is not None:
            raise client.ApiException(status=409, reason="AlreadyExists")
        self.created.append(body)
        self.secret = _as_read(body)

    def replace_namespaced_secret(self, name, namespace, body):
        if self.write_error:
            raise self.write_error
        self.replaced.append(body)
        self.secret = _as_read(body)


def _as_read(body):
    raw = body.string_data["state"].encode()
    return client.V1Secret(data={"state": base64.b64encode(raw).decode()})


def _with_api(store: AuthStore, api: FakeCoreApi) -> AuthStore:
    store._api = lambda: api
    return store


# -- tokens -------------------------------------------------------------------

def test_anonymous_viewer_token_only_while_enabled(monkeypatch):
    store = _store_with_key()
    token = store.make_token("", "viewer")
    monkeypatch.setattr(cfg, "ANONYMOUS_VIEWER", True)
    assert store.verify_token(token) == {"username": "viewer", "role": "viewer",
                                         "anonymous": True}
    monkeypatch.setattr(cfg, "ANONYMOUS_VIEWER", False)
    assert store.verify_token(token) is None
    # an anonymous token can never carry a higher role
    monkeypatch.setattr(cfg, "ANONYMOUS_VIEWER", True)
    assert store.verify_token(store.make_token("", "admin")) is None


def test_named_viewer_is_revoked_when_user_is_removed():
    """A named account with the viewer role must be checked against the
    user table like any other role - not treated as the anonymous session."""
    store = _store_with_key({"bob": {"role": "viewer", "password": "irrelevant"}})
    token = store.make_token("bob", "viewer")
    assert store.verify_token(token) == {"username": "bob", "role": "viewer"}

    del store._users["bob"]
    assert store.verify_token(token) is None


def test_named_viewer_is_revoked_when_role_changes():
    store = _store_with_key({"bob": {"role": "viewer", "password": "irrelevant"}})
    token = store.make_token("bob", "viewer")
    store._users["bob"]["role"] = "operator"
    assert store.verify_token(token) is None


def test_tampered_signature_is_rejected():
    store = _store_with_key({"alice": {"role": "admin", "password": "x"}})
    token = store.make_token("alice", "admin")
    payload, _, sig = token.partition(".")
    assert store.verify_token(f"{payload}.{sig[:-2]}AA") is None


def test_expired_token_is_rejected(monkeypatch):
    store = _store_with_key({"alice": {"role": "admin", "password": "x"}})
    monkeypatch.setattr(cfg, "SESSION_TTL_SECONDS", -1)
    assert store.verify_token(store.make_token("alice", "admin")) is None


def test_logout_revokes_only_that_token(monkeypatch):
    store = _store_with_key({"alice": {"role": "admin", "password": "x"}})
    t1 = store.make_token("alice", "admin")
    monkeypatch.setattr(cfg, "SESSION_TTL_SECONDS", cfg.SESSION_TTL_SECONDS + 60)
    t2 = store.make_token("alice", "admin")   # another browser: different token
    assert t1 != t2
    store.revoke_token(t1)
    assert store.verify_token(t1) is None
    assert store.verify_token(t2) == {"username": "alice", "role": "admin"}


def test_password_change_and_sign_out_everywhere_revoke_sessions():
    api = FakeCoreApi()
    store = _with_api(_store_with_key({"alice": {"role": "admin",
                                                 "password": auth.hash_password("pw-alice-1")}}), api)
    old = store.make_token("alice", "admin")
    store.set_password("alice", "pw-alice-2")
    assert store.verify_token(old) is None
    fresh = store.make_token("alice", "admin")
    assert store.verify_token(fresh) is not None
    store.revoke_all("alice")
    assert store.verify_token(fresh) is None


# -- Secret-backed state ------------------------------------------------------

def test_transient_read_error_never_enters_setup_mode():
    """Critical regression: a failed read must not look like a first run."""
    api = FakeCoreApi(read_error=client.ApiException(status=503, reason="Unavailable"))
    store = _with_api(AuthStore(), api)
    with pytest.raises(auth.AuthUnavailable):
        store.load()
    assert store.status()[0] == UNKNOWN
    assert not store.is_setup()
    with pytest.raises(auth.AuthUnavailable):
        store.setup("mallory", "password123")
    assert api.created == [] and api.replaced == []


def test_malformed_secret_is_not_overwritten():
    bad = client.V1Secret(data={"state": base64.b64encode(b"{not json").decode()})
    api = FakeCoreApi(secret=bad)
    store = _with_api(AuthStore(), api)
    with pytest.raises(auth.AuthUnavailable):
        store.load()
    with pytest.raises(auth.AuthUnavailable):
        store.setup("mallory", "password123")
    assert api.created == [] and api.replaced == []


def test_setup_creates_and_never_replaces():
    api = FakeCoreApi()
    store = _with_api(AuthStore(), api)
    assert store.load() == ABSENT
    store.setup("admin", "password123")
    assert len(api.created) == 1 and api.replaced == []
    assert store.is_setup()
    with pytest.raises(auth.AlreadySetUp):
        store.setup("again", "password123")

    # A second replica / stale view: the Secret exists, create gets 409.
    other = _with_api(AuthStore(), api)
    other._status = ABSENT
    with pytest.raises(auth.AlreadySetUp):
        other.setup("mallory", "password123")
    assert other.status()[0] == UNKNOWN
    assert other.load() == READY
    assert [u["username"] for u in other.list_users()] == ["admin"]


def test_failed_write_leaves_memory_unchanged():
    api = FakeCoreApi()
    store = _with_api(AuthStore(), api)
    store.load()
    store.setup("admin", "password123")
    api.write_error = client.ApiException(status=500, reason="boom")
    with pytest.raises(client.ApiException):
        store.add_user("bob", "password123", "operator")
    assert [u["username"] for u in store.list_users()] == ["admin"]
    token = store.make_token("admin", "admin")
    with pytest.raises(client.ApiException):
        store.set_password("admin", "password456")
    # the password (and token version) did not change in memory either
    assert store.verify_token(token) is not None
    assert store.verify("admin", "password123") is not None


def test_verify_requires_loaded_state():
    store = AuthStore()
    with pytest.raises(auth.AuthUnavailable):
        store.verify("admin", "whatever1")


def test_verify_unknown_user_costs_a_hash(monkeypatch):
    calls = []
    real = auth.verify_password
    monkeypatch.setattr(auth, "verify_password", lambda pw, stored: calls.append(1) or real(pw, stored))
    store = _store_with_key({"alice": {"role": "admin", "password": auth.hash_password("pw-alice-1")}})
    assert store.verify("nobody", "x") is None
    assert calls, "unknown users must still run scrypt (no timing oracle)"
    assert store.verify("alice", "pw-alice-1") == {"username": "alice", "role": "admin"}


# -- throttle & validation ----------------------------------------------------

def test_login_throttle_backs_off_per_user_and_ip():
    t = LoginThrottle()
    for _ in range(LoginThrottle.PER_KEY):
        assert t.retry_after("1.2.3.4", "admin") == 0
        t.failure("1.2.3.4", "admin")
    assert t.retry_after("1.2.3.4", "admin") > 0
    assert t.retry_after("1.2.3.4", "bob") == 0        # other user, same IP: fine
    assert t.retry_after("5.6.7.8", "admin") == 0      # same user, other IP: fine
    t.success("1.2.3.4", "admin")
    assert t.retry_after("1.2.3.4", "admin") == 0

    for i in range(LoginThrottle.PER_IP):
        t.failure("9.9.9.9", f"user{i}")
    assert t.retry_after("9.9.9.9", "someone-new") > 0


def test_username_validation():
    for good in ("alice", "a.b-c_d", "ops@example.com", "x" * 64):
        auth._validate_username(good)
    for bad in ("", " ", "a b", "a/b", "x" * 65, "tab\there", "evil‮"):
        with pytest.raises(ValueError):
            auth._validate_username(bad)


def test_token_payload_shape():
    store = _store_with_key({"alice": {"role": "admin", "password": "x", "tv": 3}})
    payload = store.make_token("alice", "admin").partition(".")[0]
    data = json.loads(auth._b64d(payload))
    assert data["u"] == "alice" and data["r"] == "admin" and data["v"] == 3


# -- namespace scopes -------------------------------------------------------------

def test_effective_role_with_grants_and_restriction():
    gina = {"role": "viewer", "grants": {"payments": "operator", "team-*": "operator"}}
    assert auth.effective_role(gina, "payments") == "operator"
    assert auth.effective_role(gina, "team-a") == "operator"
    assert auth.effective_role(gina, "web") == "viewer"
    assert auth.max_role(gina) == "operator"
    assert not auth.cluster_wide(gina, "operator") and auth.cluster_wide(gina, "viewer")

    rita = {"role": "viewer", "grants": {"team-*": "viewer"}, "restrict": True}
    assert auth.effective_role(rita, "team-x") == "viewer"
    assert auth.effective_role(rita, "web") is None
    assert not auth.cluster_wide(rita, "viewer")

    # Grants only raise: an operator stays an operator where a grant says viewer.
    assert auth.effective_role({"role": "operator", "grants": {"web": "viewer"}}, "web") \
        == "operator"
    assert auth.effective_role({"role": "admin"}, "anything") == "admin"
    assert auth.effective_role(None, "web") is None


def test_normalize_scopes_rejects_bad_input():
    assert auth.normalize_scopes("viewer", {"team-*": "operator"}, False) == \
        ({"team-*": "operator"}, False)
    for grants, restrict, role in (({"Team": "viewer"}, False, "viewer"),
                                   ({"ok": "admin"}, False, "viewer"),
                                   ({}, True, "viewer"),
                                   ({"ok": "viewer"}, True, "admin"),
                                   ("payments", False, "viewer")):
        with pytest.raises(ValueError):
            auth.normalize_scopes(role, grants, restrict)

