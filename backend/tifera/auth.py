"""Authentication & authorization.

TifEra gates access behind login. State - the session-signing key and the
user table - lives in a Kubernetes Secret that TifEra manages in its own
namespace, so nothing sensitive is written to disk.

Roles (increasing power): viewer < operator < admin.
  viewer   - read-only, non-sensitive (inventory, metrics, topology, events,
             redacted non-Secret describe). No shells/files/logs/kubectl/
             secrets/writes.
  operator - full operator access (the kubectl console only if
             TIFERA_KUBECTL_MIN_ROLE=operator).
  admin    - operator + user management + TifEra's own pods + kubectl.

Namespace scoping: a user's `role` applies cluster-wide; `grants` maps
namespace glob patterns to viewer/operator and can only raise the role there.
With `restrict` the user sees nothing but the namespaces a grant matches (at
the granted role). Admin is cluster-wide only and cannot be restricted. The
kubectl console runs as TifEra's ServiceAccount, so grants never unlock it
and restricted users never get it.

Passwords are hashed with scrypt (stdlib). Sessions are HMAC-signed tokens
in an HttpOnly, SameSite=Strict cookie. They are stateless apart from two
revocation mechanisms: a per-user token version (bumped by a password change
or "sign out everywhere") and an in-memory list of logged-out tokens.

Load state is explicit. "Could not read the Secret" is never treated as "no
Secret yet": that once let anyone run first-run setup after a transient API
error at startup and overwrite every account.
"""

import base64
import fnmatch
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time

from kubernetes import client

from . import config as cfg

log = logging.getLogger("tifera.auth")

ROLE_LEVEL = {"viewer": 1, "operator": 2, "admin": 3}
ROLES = set(ROLE_LEVEL)

# Load states
UNKNOWN = "unknown"   # not loaded yet / load failed - refuse setup and login
ABSENT = "absent"     # the Secret does not exist: first-run setup allowed
READY = "ready"       # loaded

GRANT_ROLES = ("viewer", "operator")
_MAX_GRANTS = 64
# Namespace names (RFC 1123 label) plus the glob characters * and ?.
_NS_PATTERN_RE = re.compile(r"^[a-z0-9*?][-a-z0-9*?]{0,62}$")

_SCRYPT = {"n": 2**14, "r": 8, "p": 1, "dklen": 32, "maxmem": 64 * 1024 * 1024}
_USERNAME_RE = re.compile(r"^[A-Za-z0-9._@-]{1,64}$")


def normalize_scopes(role: str, grants, restrict) -> tuple[dict, bool]:
    """Validate a user's namespace grants; returns (grants, restrict).
    Raises ValueError with a message fit for the admin UI."""
    grants = grants or {}
    if not isinstance(grants, dict):
        raise ValueError("grants must map namespace patterns to roles")
    if len(grants) > _MAX_GRANTS:
        raise ValueError(f"at most {_MAX_GRANTS} namespace grants per user")
    clean = {}
    for raw, grole in grants.items():
        pattern = str(raw).strip()
        if not _NS_PATTERN_RE.match(pattern):
            raise ValueError(f"invalid namespace pattern: {pattern!r} "
                             "(lowercase letters, digits, '-', '*' and '?')")
        if grole not in GRANT_ROLES:
            raise ValueError(f"namespace grants are viewer or operator, not {grole!r}")
        clean[pattern] = grole
    restrict = bool(restrict)
    if restrict and role == "admin":
        raise ValueError("admins are cluster-wide; remove the restriction or pick another role")
    if restrict and not clean:
        raise ValueError("a restricted user needs at least one namespace grant")
    return clean, restrict


def effective_role(user: dict | None, namespace: str) -> str | None:
    """The user's role in `namespace`, or None if they may not see it."""
    if not user or user.get("role") not in ROLES:
        return None
    matched = [g for p, g in (user.get("grants") or {}).items()
               if fnmatch.fnmatchcase(namespace, p)]
    if user.get("restrict"):
        return max(matched, key=ROLE_LEVEL.__getitem__) if matched else None
    return max([user["role"], *matched], key=ROLE_LEVEL.__getitem__)


def role_at_least(user: dict | None, namespace: str, minimum: str) -> bool:
    role = effective_role(user, namespace)
    return role is not None and ROLE_LEVEL[role] >= ROLE_LEVEL[minimum]


def max_role(user: dict | None) -> str | None:
    """The highest role the user holds anywhere (route-level gate)."""
    if not user or user.get("role") not in ROLES:
        return None
    roles = list((user.get("grants") or {}).values())
    if not user.get("restrict"):
        roles.append(user["role"])
    return max(roles, key=ROLE_LEVEL.__getitem__) if roles else None


def cluster_wide(user: dict | None, minimum: str) -> bool:
    """True if the user holds `minimum` everywhere (not via grants, not
    restricted) - for cluster-scoped data and the kubectl console."""
    return bool(user) and not user.get("restrict") and user.get("role") in ROLES \
        and ROLE_LEVEL[user["role"]] >= ROLE_LEVEL[minimum]


def _public(username: str, rec: dict) -> dict:
    """The parts of a user record a session (and the UI) may see."""
    out = {"username": username, "role": rec["role"]}
    if rec.get("grants"):
        out["grants"] = dict(rec["grants"])
    if rec.get("restrict"):
        out["restrict"] = True
    if rec.get("source", "local") != "local":
        out["source"] = rec["source"]
    return out


class AuthUnavailable(RuntimeError):
    """Auth state is not loaded (API error, malformed Secret) - try later."""


class AlreadySetUp(ValueError):
    pass


class Busy(RuntimeError):
    """Too many password checks in flight."""


def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, salt_hex, hash_hex = stored.split("$")
        if algo != "scrypt":
            return False
        dk = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), **_SCRYPT)
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:  # noqa: BLE001
        return False


# scrypt is ~16 MiB and tens of ms of CPU per call: cap how many run at once
# so a flood of logins cannot exhaust memory or the worker pool.
_SCRYPT_SLOTS = threading.BoundedSemaphore(2)
_dummy_hash: str | None = None


def _checked_verify(password: str, stored: str | None) -> bool:
    """verify_password with bounded concurrency. Unknown users are checked
    against a dummy hash, so response time does not reveal which usernames
    exist."""
    global _dummy_hash
    if not _SCRYPT_SLOTS.acquire(timeout=10):
        raise Busy("too many sign-in attempts in progress - try again shortly")
    try:
        if stored is None:
            if _dummy_hash is None:
                _dummy_hash = hash_password(secrets.token_hex(16))
            verify_password(password, _dummy_hash)
            return False
        return verify_password(password, stored)
    finally:
        _SCRYPT_SLOTS.release()


class LoginThrottle:
    """Failed-login limiter.

    Per (client IP, username): after PER_KEY failures in WINDOW seconds,
    each further attempt waits an exponentially growing delay (capped).
    Per client IP: at most PER_IP failures per WINDOW across all usernames.
    A success clears the (ip, username) record. Behind a proxy all clients
    share its IP, so the per-IP limit is deliberately loose.
    """

    WINDOW = 300
    PER_KEY = 5
    PER_IP = 30
    BASE_DELAY = 30
    MAX_DELAY = 900
    MAX_KEYS = 10_000

    def __init__(self) -> None:
        self._fails: dict[tuple, list[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, key: tuple, now: float) -> list[float]:
        stamps = [t for t in self._fails.get(key, ()) if now - t < self.WINDOW]
        if stamps:
            self._fails[key] = stamps
        else:
            self._fails.pop(key, None)
        return stamps

    def retry_after(self, ip: str, username: str) -> int:
        """Seconds the caller must wait before another attempt (0 = go)."""
        now = time.time()
        with self._lock:
            wait = 0.0
            user_fails = self._recent(("u", ip, username), now)
            if len(user_fails) >= self.PER_KEY:
                delay = min(self.MAX_DELAY,
                            self.BASE_DELAY * 2 ** (len(user_fails) - self.PER_KEY))
                wait = max(wait, user_fails[-1] + delay - now)
            ip_fails = self._recent(("ip", ip), now)
            if len(ip_fails) >= self.PER_IP:
                wait = max(wait, ip_fails[0] + self.WINDOW - now)
            return max(0, int(wait + 0.999))

    def failure(self, ip: str, username: str) -> None:
        now = time.time()
        with self._lock:
            if len(self._fails) >= self.MAX_KEYS:
                for key in list(self._fails)[: self.MAX_KEYS // 10]:
                    del self._fails[key]
            for key in (("u", ip, username), ("ip", ip)):
                self._fails.setdefault(key, []).append(now)

    def success(self, ip: str, username: str) -> None:
        with self._lock:
            self._fails.pop(("u", ip, username), None)


class AuthStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()        # brief: state reads/swaps only
        self._write_lock = threading.Lock()  # serializes Secret writes
        self._status = UNKNOWN
        self._error = ""
        self._signing_key: bytes | None = None
        self._users: dict[str, dict] = {}   # username -> {role, password, tv}
        self._revoked: dict[str, float] = {}  # token signature -> expiry

    # -- k8s Secret persistence ------------------------------------------

    def _api(self):
        return client.CoreV1Api()

    def status(self) -> tuple[str, str]:
        """(state, last error) - state is UNKNOWN, ABSENT or READY."""
        with self._lock:
            return self._status, self._error

    def load(self) -> str:
        """Read state from the Secret. A 404 means first run (ABSENT); any
        other failure - API error, RBAC, malformed content - leaves the store
        UNKNOWN and raises, so nothing can mistake it for a fresh install."""
        try:
            sec = self._api().read_namespaced_secret(cfg.AUTH_SECRET_NAME, cfg.NAMESPACE)
        except client.ApiException as exc:
            if exc.status == 404:
                with self._lock:
                    self._signing_key, self._users = None, {}
                    self._status, self._error = ABSENT, ""
                log.info("no auth Secret yet - first-run setup required")
                return ABSENT
            self._fail(f"cannot read auth Secret {cfg.AUTH_SECRET_NAME!r}: "
                       f"{exc.reason} (HTTP {exc.status})")
            raise AuthUnavailable(self._error) from exc
        except Exception as exc:
            self._fail(f"cannot read auth Secret {cfg.AUTH_SECRET_NAME!r}: {exc}")
            raise AuthUnavailable(self._error) from exc
        try:
            blob = json.loads(base64.b64decode((sec.data or {})["state"]).decode())
            key = _b64d(blob["signing_key"])
            users = blob.get("users", {})
            if not isinstance(users, dict) or len(key) < 16:
                raise ValueError("unexpected structure")
        except Exception as exc:
            self._fail(f"auth Secret {cfg.AUTH_SECRET_NAME!r} is malformed ({exc}); "
                       "fix or delete it - TifEra will not overwrite it")
            raise AuthUnavailable(self._error) from exc
        with self._lock:
            self._signing_key, self._users = key, users
            self._status, self._error = READY, ""
        log.info("auth loaded: %d user(s)", len(users))
        return READY

    def _fail(self, message: str) -> None:
        with self._lock:
            if self._status != READY:   # a reload failure keeps working state
                self._status = UNKNOWN
            self._error = message
        log.error("%s", message)

    def _body(self, key: bytes, users: dict) -> client.V1Secret:
        blob = {"signing_key": _b64e(key), "users": users}
        return client.V1Secret(
            metadata=client.V1ObjectMeta(name=cfg.AUTH_SECRET_NAME,
                                         namespace=cfg.NAMESPACE,
                                         labels={"app.kubernetes.io/managed-by": "tifera"}),
            string_data={"state": json.dumps(blob)},
            type="Opaque")

    def _update(self, change) -> None:
        """Copy the user table, let `change` edit the copy (it may raise
        ValueError), persist the copy, and only then swap it in.

        _write_lock serializes writers and is held across the API call;
        _lock is only taken briefly, because verify_token() needs it on every
        request - from the event loop - and must never wait on the network."""
        with self._write_lock:
            with self._lock:
                self._require_ready()
                users = {n: dict(u) for n, u in self._users.items()}
                key = self._signing_key
            change(users)
            self._api().replace_namespaced_secret(
                cfg.AUTH_SECRET_NAME, cfg.NAMESPACE, self._body(key, users))
            with self._lock:
                self._users = users

    def _require_ready(self) -> None:
        if self._status != READY:
            raise AuthUnavailable(self._error or "authentication is not available yet")

    # -- state -----------------------------------------------------------

    def is_setup(self) -> bool:
        with self._lock:
            return self._status == READY

    def setup(self, username: str, password: str) -> None:
        """First-run: create the initial admin. Only allowed when the Secret
        is known not to exist, and done with create (never replace), so a
        Secret that does exist is never overwritten."""
        _validate_username(username)
        _validate_password(password)
        hashed = hash_password(password)
        with self._write_lock:
            with self._lock:
                if self._status == READY:
                    raise AlreadySetUp("already set up")
                if self._status != ABSENT:
                    raise AuthUnavailable(self._error or "authentication is not available yet")
            key = secrets.token_bytes(32)
            users = {username: {"role": "admin", "password": hashed, "tv": 0}}
            try:
                self._api().create_namespaced_secret(cfg.NAMESPACE, self._body(key, users))
            except client.ApiException as exc:
                if exc.status == 409:
                    # Exists after all (created meanwhile / missed earlier):
                    # the caller reloads instead of setting up.
                    with self._lock:
                        self._status = UNKNOWN
                    raise AlreadySetUp("already set up") from exc
                raise
            with self._lock:
                self._signing_key, self._users = key, users
                self._status = READY
        log.info("initial admin '%s' created", username)

    def verify(self, username: str, password: str) -> dict | None:
        with self._lock:
            self._require_ready()
            u = self._users.get(username)
            stored = u["password"] if u else None
        if stored and _checked_verify(password, stored) and u:
            return _public(username, u)
        if not stored:
            _checked_verify(password, None)   # same cost for SSO-only accounts
        return None

    def list_users(self) -> list[dict]:
        with self._lock:
            return [_public(n, u) for n, u in sorted(self._users.items())]

    def get_user(self, username: str) -> dict | None:
        with self._lock:
            rec = self._users.get(username)
            return _public(username, rec) if rec else None

    def add_user(self, username: str, password: str, role: str,
                 grants: dict | None = None, restrict: bool = False) -> None:
        _validate_username(username)
        _validate_password(password)
        if role not in ROLES:
            raise ValueError(f"invalid role: {role}")
        grants, restrict = normalize_scopes(role, grants, restrict)
        hashed = hash_password(password)

        def change(users: dict) -> None:
            if username in users:
                raise ValueError("user already exists")
            users[username] = {"role": role, "password": hashed, "tv": 0}
            if grants:
                users[username]["grants"] = grants
            if restrict:
                users[username]["restrict"] = True
        self._update(change)

    def set_role(self, username: str, role: str) -> None:
        if role not in ROLES:
            raise ValueError(f"invalid role: {role}")

        def change(users: dict) -> None:
            if username not in users:
                raise ValueError("no such user")
            if users[username]["role"] == "admin" and role != "admin" \
                    and sum(1 for u in users.values() if u["role"] == "admin") <= 1:
                raise ValueError("cannot demote the last admin")
            if role == "admin" and users[username].get("restrict"):
                raise ValueError("admins are cluster-wide; remove the namespace restriction first")
            users[username]["role"] = role
        self._update(change)

    def set_scopes(self, username: str, grants: dict | None, restrict: bool) -> None:
        """Replace a user's namespace grants. Takes effect on their next
        request (sessions read the record live); open consoles re-check
        within the revocation interval."""
        def change(users: dict) -> None:
            if username not in users:
                raise ValueError("no such user")
            clean, restricted = normalize_scopes(users[username]["role"], grants, restrict)
            users[username].pop("grants", None)
            users[username].pop("restrict", None)
            if clean:
                users[username]["grants"] = clean
            if restricted:
                users[username]["restrict"] = True
        self._update(change)

    def set_password(self, username: str, password: str) -> None:
        """Also revokes every existing session of that user."""
        _validate_password(password)
        hashed = hash_password(password)

        def change(users: dict) -> None:
            if username not in users:
                raise ValueError("no such user")
            if users[username].get("source", "local") != "local":
                raise ValueError("this account signs in through SSO and has no password")
            users[username]["password"] = hashed
            users[username]["tv"] = users[username].get("tv", 0) + 1
        self._update(change)

    def revoke_all(self, username: str) -> None:
        """Sign a user out everywhere: every token issued so far stops working."""
        def change(users: dict) -> None:
            if username not in users:
                raise ValueError("no such user")
            users[username]["tv"] = users[username].get("tv", 0) + 1
        self._update(change)

    def remove_user(self, username: str) -> None:
        def change(users: dict) -> None:
            if username not in users:
                raise ValueError("no such user")
            if users[username]["role"] == "admin" \
                    and sum(1 for u in users.values() if u["role"] == "admin") <= 1:
                raise ValueError("cannot remove the last admin")
            del users[username]
        self._update(change)

    def upsert_sso_user(self, username: str, role: str, grants: dict, restrict: bool,
                        source: str = "oidc") -> None:
        """Create or refresh an SSO account from the identity provider's
        groups (the provider is the source of truth for its role). Never
        takes over a local account of the same name: that would let anyone
        who controls the provider's usernames become a local admin."""
        _validate_username(username)
        if role not in ROLES:
            raise ValueError(f"invalid role: {role}")
        grants, restrict = normalize_scopes(role, grants, restrict)
        taken = f"a local account named {username!r} already exists - sign in with its password"
        with self._lock:
            rec = self._users.get(username)
        if rec is not None:
            if rec.get("source", "local") == "local":
                raise ValueError(taken)
            if rec["role"] == role and rec.get("grants", {}) == grants \
                    and bool(rec.get("restrict")) == restrict:
                return              # unchanged: no Secret write per sign-in

        def change(users: dict) -> None:
            cur = users.get(username)
            if cur is not None and cur.get("source", "local") == "local":
                raise ValueError(taken)
            new = {"role": role, "password": None, "tv": (cur or {}).get("tv", 0),
                   "source": source}
            if grants:
                new["grants"] = grants
            if restrict:
                new["restrict"] = True
            users[username] = new
        self._update(change)

    # -- sealed short-lived values (e.g. SSO sign-in state) ---------------------

    def seal(self, purpose: str, data: dict) -> str:
        """HMAC-protect `data`. `purpose` separates these MACs from session
        tokens, so one can never be replayed as the other."""
        payload = _b64e(json.dumps(data).encode())
        return f"{payload}.{self._mac(purpose, payload)}"

    def unseal(self, purpose: str, token: str | None) -> dict | None:
        if not token or "." not in token:
            return None
        payload, _, sig = token.partition(".")
        try:
            if not hmac.compare_digest(sig, self._mac(purpose, payload)):
                return None
            data = json.loads(_b64d(payload).decode())
        except (AuthUnavailable, ValueError):
            return None
        if not isinstance(data, dict) or data.get("exp", 0) < time.time():
            return None
        return data

    def _mac(self, purpose: str, payload: str) -> str:
        with self._lock:
            key = self._signing_key
        if key is None:
            raise AuthUnavailable("authentication is not available yet")
        return _b64e(hmac.new(key, f"{purpose}\x00{payload}".encode(), hashlib.sha256).digest())

    # -- session tokens (HMAC-signed) --------------------------------------

    def make_token(self, username: str, role: str) -> str:
        with self._lock:
            key = self._signing_key
            tv = (self._users.get(username) or {}).get("tv", 0) if username else 0
        if key is None:
            raise AuthUnavailable("authentication is not available yet")
        payload = _b64e(json.dumps({
            "u": username, "r": role, "v": tv,
            "exp": int(time.time()) + cfg.SESSION_TTL_SECONDS,
        }).encode())
        sig = _b64e(hmac.new(key, payload.encode(), hashlib.sha256).digest())
        return f"{payload}.{sig}"

    def _parse(self, token: str | None) -> tuple[dict, str] | None:
        with self._lock:
            key = self._signing_key
        if not token or "." not in token or not key:
            return None
        payload, _, sig = token.partition(".")
        expected = _b64e(hmac.new(key, payload.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected):
            return None
        try:
            data = json.loads(_b64d(payload).decode())
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(data, dict):
            return None
        return data, sig

    def verify_token(self, token: str | None) -> dict | None:
        parsed = self._parse(token)
        if parsed is None:
            return None
        data, sig = parsed
        if data.get("exp", 0) < time.time():
            return None
        role = data.get("r")
        if role not in ROLES:
            return None
        with self._lock:
            if sig in self._revoked:
                return None
        # Anonymous "continue as viewer" tokens carry no username (empty, not
        # a real account) and exist only while anonymous viewing is enabled.
        # Any named account - at any role - must still match an existing user
        # and token version, so removing a user, changing their role or
        # password, or "sign out everywhere" revokes access immediately.
        username = data.get("u") or ""
        if not username:
            if role != "viewer" or not cfg.ANONYMOUS_VIEWER:
                return None
            return {"username": "viewer", "role": role, "anonymous": True}
        with self._lock:
            rec = self._users.get(username)
        if rec is None or rec["role"] != role or data.get("v", 0) != rec.get("tv", 0):
            return None
        return _public(username, rec)

    def revoke_token(self, token: str | None) -> None:
        """Log out one session. Kept in memory until the token would expire
        anyway (a restart forgets it - "sign out everywhere" is persistent)."""
        parsed = self._parse(token)
        if parsed is None:
            return
        data, sig = parsed
        now = time.time()
        with self._lock:
            self._revoked = {s: e for s, e in self._revoked.items() if e > now}
            self._revoked[sig] = float(data.get("exp", now + cfg.SESSION_TTL_SECONDS))


def _validate_username(name: str) -> None:
    if not name or not _USERNAME_RE.match(name):
        raise ValueError("invalid username: use 1-64 letters, digits, '.', '_', '@' or '-'")


def _validate_password(pw: str) -> None:
    if not pw or len(pw) < 8:
        raise ValueError("password must be at least 8 characters")


store = AuthStore()
throttle = LoginThrottle()
