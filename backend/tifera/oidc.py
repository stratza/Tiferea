"""Single sign-on with OpenID Connect (authorization code flow + PKCE).

TifEra is the relying party; the identity provider (Keycloak, Dex, Okta,
Google, Entra ID, ...) proves who the user is and which groups they belong
to, and TIFERA_OIDC_ROLES maps those groups onto TifEra roles and namespace
grants. SSO users are provisioned into the tifera-auth Secret on sign-in
(source "oidc", no password), so revocation, the action log and the users
dialog work the same for both kinds of account.

The ID token is taken straight from the token endpoint over a verified TLS
connection, which OpenID Connect Core 3.1.3.7 (6) accepts in place of
checking its signature - so no JOSE/crypto dependency is needed. Issuer,
audience, expiry and nonce are still checked.

Network calls here block: callers run them in a worker thread.
"""

import base64
import hashlib
import json
import logging
import secrets
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config as cfg
from .auth import GRANT_ROLES, ROLE_LEVEL, ROLES, normalize_scopes

log = logging.getLogger("tifera.oidc")

FLOW_TTL_SECONDS = 600          # sign-in must finish within 10 minutes
_HTTP_TIMEOUT = 10
_DISCOVERY_TTL = 3600
_MAX_BODY = 1024 * 1024


class OIDCError(Exception):
    """A sign-in failure whose message is safe to show the user."""


def enabled() -> bool:
    return bool(cfg.OIDC_ISSUER and cfg.OIDC_CLIENT_ID)


# -- group -> role mapping (pure) ----------------------------------------------

def parse_role_map(spec: str) -> list[tuple[str, str, str | None]]:
    """"admins=admin,sre=operator,payments-team=operator@payments" ->
    [(group, role, namespace pattern or None), ...]. Raises ValueError."""
    rules = []
    for raw in (spec or "").split(","):
        item = raw.strip()
        if not item:
            continue
        group, sep, target = item.rpartition("=")
        if not sep or not group.strip() or not target.strip():
            raise ValueError(f"bad TIFERA_OIDC_ROLES entry {item!r}: use group=role")
        role, _, pattern = target.strip().partition("@")
        if pattern:
            if role not in GRANT_ROLES:
                raise ValueError(f"bad TIFERA_OIDC_ROLES entry {item!r}: "
                                 "namespace grants are viewer@ns or operator@ns")
            normalize_scopes("viewer", {pattern: role}, False)   # validates the pattern
            rules.append((group.strip(), role, pattern))
        elif role in ROLES:
            rules.append((group.strip(), role, None))
        else:
            raise ValueError(f"bad TIFERA_OIDC_ROLES entry {item!r}: unknown role {role!r}")
    return rules


def map_groups(groups: list[str], rules, default_role: str = "") -> dict | None:
    """The account a member of `groups` gets, or None (no access).

    The highest cluster-wide role wins. Namespace grants from groups are
    added; a user whose groups give grants but no cluster-wide role sees only
    those namespaces (restricted). `default_role` applies to anyone signed in
    whose groups match nothing at all."""
    member = set(groups)
    role, grants = None, {}
    for group, grole, pattern in rules:
        if group not in member:
            continue
        if pattern is None:
            if role is None or ROLE_LEVEL[grole] > ROLE_LEVEL[role]:
                role = grole
        elif ROLE_LEVEL[grole] > ROLE_LEVEL.get(grants.get(pattern, ""), 0):
            grants[pattern] = grole
    if role is None and not grants:
        if default_role in ROLES:
            return {"role": default_role, "grants": {}, "restrict": False}
        return None
    if role is None:
        return {"role": "viewer", "grants": grants, "restrict": True}
    if role == "admin":
        grants = {}           # admins are cluster-wide
    return {"role": role, "grants": grants, "restrict": False}


# -- flow state, PKCE and claim checks (pure) -------------------------------------

def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def new_flow() -> dict:
    """Random state, nonce and PKCE verifier for one sign-in attempt."""
    return {"state": secrets.token_urlsafe(24), "nonce": secrets.token_urlsafe(24),
            "verifier": secrets.token_urlsafe(48),
            "exp": int(time.time()) + FLOW_TTL_SECONDS}


def code_challenge(verifier: str) -> str:
    return _b64(hashlib.sha256(verifier.encode()).digest())


def decode_jwt_payload(token: str) -> dict:
    try:
        payload = token.split(".")[1]
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError) as exc:
        raise OIDCError("the identity provider returned a malformed ID token") from exc
    if not isinstance(data, dict):
        raise OIDCError("the identity provider returned a malformed ID token")
    return data


def check_claims(claims: dict, issuer: str, client_id: str, nonce: str,
                 now: float | None = None) -> None:
    now = time.time() if now is None else now
    if claims.get("iss") != issuer:
        raise OIDCError("ID token issuer does not match the configured issuer")
    aud = claims.get("aud")
    audiences = aud if isinstance(aud, list) else [aud]
    if client_id not in audiences:
        raise OIDCError("ID token was not issued for this client")
    if len(audiences) > 1 and claims.get("azp") not in (None, client_id):
        raise OIDCError("ID token was issued to another party")
    if not isinstance(claims.get("exp"), (int, float)) or claims["exp"] < now - 60:
        raise OIDCError("ID token has expired")
    if not nonce or claims.get("nonce") != nonce:
        raise OIDCError("sign-in response did not match this browser's request")


def username_from(claims: dict) -> str:
    for claim in (cfg.OIDC_USERNAME_CLAIM, "preferred_username", "email", "sub"):
        value = claims.get(claim)
        if isinstance(value, str) and value:
            return value[:64]
    raise OIDCError("the identity provider sent no usable username claim")


def groups_from(claims: dict) -> list[str] | None:
    value = claims.get(cfg.OIDC_GROUPS_CLAIM)
    if value is None:
        return None
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(g) for g in value]
    return []


# -- talking to the identity provider (blocking) ---------------------------------

_discovery_lock = threading.Lock()
_discovery: tuple[float, dict] | None = None


def _ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=cfg.OIDC_CA_FILE or None)


def _http_json(url: str, data: bytes | None = None, headers: dict | None = None) -> dict:
    if not url.startswith("https://") and not cfg.OIDC_ALLOW_HTTP:
        raise OIDCError(f"refusing non-HTTPS identity provider URL {url}")
    # S310: the scheme is checked above (https, or http only when explicitly allowed).
    req = urllib.request.Request(url, data=data,  # noqa: S310
                                 headers={"Accept": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT,  # noqa: S310
                                    context=_ssl_context()) as resp:
            body = resp.read(_MAX_BODY + 1)
    except urllib.error.HTTPError as exc:
        detail = exc.read(2000).decode("utf-8", "replace")
        log.warning("identity provider %s answered HTTP %s: %s", url, exc.code, detail)
        raise OIDCError(f"the identity provider refused the request (HTTP {exc.code})") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        log.warning("identity provider %s unreachable: %s", url, exc)
        raise OIDCError("cannot reach the identity provider") from exc
    if len(body) > _MAX_BODY:
        raise OIDCError("identity provider response too large")
    try:
        out = json.loads(body)
    except ValueError as exc:
        raise OIDCError("identity provider sent invalid JSON") from exc
    if not isinstance(out, dict):
        raise OIDCError("identity provider sent unexpected JSON")
    return out


def discovery() -> dict:
    global _discovery
    with _discovery_lock:
        if _discovery and time.monotonic() - _discovery[0] < _DISCOVERY_TTL:
            return _discovery[1]
    url = cfg.OIDC_ISSUER.rstrip("/") + "/.well-known/openid-configuration"
    doc = _http_json(url)
    for key in ("issuer", "authorization_endpoint", "token_endpoint"):
        if not isinstance(doc.get(key), str):
            raise OIDCError(f"identity provider discovery lacks {key}")
    with _discovery_lock:
        _discovery = (time.monotonic(), doc)
    return doc


def authorize_url(flow: dict, redirect_uri: str) -> str:
    doc = discovery()
    query = urllib.parse.urlencode({
        "response_type": "code", "client_id": cfg.OIDC_CLIENT_ID,
        "redirect_uri": redirect_uri, "scope": cfg.OIDC_SCOPES,
        "state": flow["state"], "nonce": flow["nonce"],
        "code_challenge": code_challenge(flow["verifier"]),
        "code_challenge_method": "S256",
    })
    sep = "&" if "?" in doc["authorization_endpoint"] else "?"
    return f"{doc['authorization_endpoint']}{sep}{query}"


def exchange(code: str, flow: dict, redirect_uri: str) -> dict:
    """Trade the code for tokens; returns the verified ID token claims, with
    groups filled in from the userinfo endpoint when the ID token lacks them."""
    doc = discovery()
    basic = base64.b64encode(
        f"{urllib.parse.quote(cfg.OIDC_CLIENT_ID, safe='')}:"
        f"{urllib.parse.quote(cfg.OIDC_CLIENT_SECRET, safe='')}".encode()).decode()
    form = urllib.parse.urlencode({
        "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
        "code_verifier": flow["verifier"], "client_id": cfg.OIDC_CLIENT_ID,
    }).encode()
    tokens = _http_json(doc["token_endpoint"], data=form, headers={
        "Content-Type": "application/x-www-form-urlencoded",
        **({"Authorization": f"Basic {basic}"} if cfg.OIDC_CLIENT_SECRET else {})})
    if not isinstance(tokens.get("id_token"), str):
        raise OIDCError("the identity provider returned no ID token")
    claims = decode_jwt_payload(tokens["id_token"])
    check_claims(claims, doc["issuer"], cfg.OIDC_CLIENT_ID, flow["nonce"])
    if groups_from(claims) is None and doc.get("userinfo_endpoint") \
            and isinstance(tokens.get("access_token"), str):
        info = _http_json(doc["userinfo_endpoint"],
                          headers={"Authorization": f"Bearer {tokens['access_token']}"})
        if info.get("sub") == claims.get("sub") and cfg.OIDC_GROUPS_CLAIM in info:
            claims[cfg.OIDC_GROUPS_CLAIM] = info[cfg.OIDC_GROUPS_CLAIM]
    return claims


def role_rules():
    """Parsed TIFERA_OIDC_ROLES (validated at import of the app, see check())."""
    return parse_role_map(cfg.OIDC_ROLES)


def check() -> None:
    """Fail fast at startup on a bad mapping instead of on the first sign-in."""
    if enabled():
        parse_role_map(cfg.OIDC_ROLES)
        if cfg.OIDC_DEFAULT_ROLE and cfg.OIDC_DEFAULT_ROLE not in ROLES:
            raise ValueError(f"TIFERA_OIDC_DEFAULT_ROLE must be one of {sorted(ROLES)}")
