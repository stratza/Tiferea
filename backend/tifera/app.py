"""TifEra backend application.

FastAPI app serving the REST API, the /ws/events broadcast channel, the
per-session terminal and log WebSockets, and the static frontend bundle.
The in-cluster check runs in __main__ *before* this module is
imported, so every handler here can assume a configured in-cluster client.

Event-loop rule: async handlers never call anything that can wait on the
network, a disk or a CPU-heavy hash inline - that goes through
asyncio.to_thread (or a sync route, which runs in the worker pool).
"""

import asyncio
import heapq
import hmac
import json
import logging
import mimetypes
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from urllib.parse import quote, urlparse

import anyio
import yaml
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from kubernetes import client as k8s
from kubernetes.client import ApiClient

from . import (
    __version__,
    auth,
    browse,
    debug,
    diagnose,
    fsops,
    gitops,
    incluster,
    kubeshell,
    nodes,
    nodeshell,
    oidc,
    recordings,
    resources,
    topology,
    workloads,
)
from . import config as cfg
from .actionlog import actionlog, clamp_limit
from .audit import forwarder as audit_forwarder
from .auth import ROLE_LEVEL
from .broadcast import RESYNC, broadcaster
from .incluster import rbac_self_check
from .inventory import inventory
from .logs import LogStream, describe_log_error
from .metrics import metrics_poller
from .presence import editors, presence, target_key
from .resources import resource_index
from .runbooks import runbook_store
from .snippets import snippet_store
from .terminal import SessionLimit, ShellNotFound, describe_exec_error, sessions
from .uploads import UploadTooLarge, uploads
from .wsbridge import OVERFLOW, Outbox

log = logging.getLogger("tifera.app")

_APPLY_MAX_BYTES = 2 * 1024 * 1024
_REVOCATION_CHECK_SECONDS = 15


def _run_rbac_check(app: FastAPI) -> None:
    missing = rbac_self_check()
    app.state.rbac_missing = missing
    # Surfaced as a status banner in the UI, not a crash.
    broadcaster.publish({"type": "rbac", "missing": missing})


# -- auth state loader -------------------------------------------------------

_auth_loader_lock = threading.Lock()
_auth_loader_running = False


def _start_auth_loader() -> None:
    """Load the auth Secret in the background, retrying with backoff until
    its state is known. Until then setup and login answer 503 - a failed
    read is never mistaken for a first run."""
    global _auth_loader_running
    with _auth_loader_lock:
        if _auth_loader_running:
            return
        _auth_loader_running = True

    def run() -> None:
        global _auth_loader_running
        delay = 1.0
        try:
            while True:
                try:
                    auth.store.load()
                    return
                except auth.AuthUnavailable:
                    pass   # the store logged why
                except Exception:
                    log.exception("auth state load failed")
                time.sleep(delay)
                delay = min(delay * 2, 30.0)
        finally:
            with _auth_loader_lock:
                _auth_loader_running = False

    threading.Thread(target=run, name="auth-loader", daemon=True).start()


@asynccontextmanager
async def lifespan(app: FastAPI):
    loop = asyncio.get_running_loop()
    # Blocking work goes to worker threads; size the pools explicitly (the
    # defaults derive from the node's CPU count and starve under load).
    loop.set_default_executor(ThreadPoolExecutor(max_workers=cfg.THREADPOOL_SIZE,
                                                 thread_name_prefix="worker"))
    anyio.to_thread.current_default_thread_limiter().total_tokens = cfg.THREADPOOL_SIZE
    broadcaster.bind_loop(loop)
    oidc.check()                   # a bad TIFERA_OIDC_ROLES fails startup, not sign-in
    app.state.rbac_missing = None  # None = check still running
    app.state.event_clients = {}   # clientId -> open events-WS count
    _start_auth_loader()
    audit_forwarder.start()
    actionlog.open()
    snippet_store.open()
    runbook_store.open()
    inventory.start()
    sessions.start()
    kubeshell.shells.start()
    metrics_poller.start()
    nodeshell.reaper.start()
    threading.Thread(target=_run_rbac_check, args=(app,),
                     name="rbac-check", daemon=True).start()
    yield
    inventory.stop()
    metrics_poller.stop()
    nodeshell.reaper.stop()
    sessions.stop()
    sessions.close_all("backend shutting down")
    kubeshell.shells.stop()
    kubeshell.shells.close_all("backend shutting down")
    snippet_store.close()
    runbook_store.close()
    actionlog.close()


# No /docs, /redoc or /openapi.json: they sat outside the /api/ auth gate
# and published the full API surface to anyone who could reach the Service.
app = FastAPI(title="TifEra", version=__version__, lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(Exception)
async def log_unhandled_exception(request: Request, exc: Exception):
    """Unhandled errors otherwise vanish into uvicorn's default 500 response
    with no context on which route/client triggered them - log it here before
    falling back to the generic response."""
    log.exception("unhandled error on %s %s (client=%s)",
                  request.method, request.url.path,
                  request.client.host if request.client else "?")
    return JSONResponse({"detail": "internal error"}, status_code=500)


@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data:; "
        "style-src 'self' 'unsafe-inline'; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


# -- authentication & role enforcement --------------------------------------

# Public API paths (no session required). Everything else under /api/ needs at
# least a viewer session; role is enforced by path/method below.
_PUBLIC_API = {"/api/auth/state", "/api/auth/setup", "/api/auth/login",
               "/api/auth/viewer", "/api/auth/logout",
               "/api/auth/oidc/login", "/api/auth/oidc/callback"}
# GET paths a viewer may reach (Secret data is additionally filtered per-role
# inside the resources/describe/topology handlers).
_VIEWER_GET = {"/api/pods", "/api/metrics", "/api/metrics/history",
               "/api/topology", "/api/events", "/api/config", "/api/resources"}
# Read-only views whose handlers check the namespace themselves (_need).
_VIEWER_GET_PREFIXES = ("/api/describe/", "/api/diagnose/", "/api/workloads", "/api/nodes",
                        "/api/browse/")
_VIEWER_POST = {"/api/auth/signout-all"}


def _min_role(method: str, path: str) -> str:
    if path.startswith("/api/auth/users"):
        return "admin"
    if method != "GET" and path.startswith("/api/nodes/"):
        return "admin"      # cordon, drain, node shell: cluster-wide blast radius
    if method == "GET" and (path in _VIEWER_GET or path.startswith(_VIEWER_GET_PREFIXES)):
        return "viewer"
    if method == "POST" and path in _VIEWER_POST:
        return "viewer"
    return "operator"   # anything else that reaches here is sensitive


@app.middleware("http")
async def auth_gate(request: Request, call_next):
    path = request.url.path
    # Static assets, /healthz, /readyz, /metrics and the public auth
    # endpoints are open; the login page itself must load unauthenticated.
    if not path.startswith("/api/") or path in _PUBLIC_API:
        return await call_next(request)
    user = auth.store.verify_token(request.cookies.get(cfg.SESSION_COOKIE))
    request.state.user = user
    if user is None:
        return JSONResponse({"detail": "authentication required"}, status_code=401)
    # The route-level check uses the highest role the user holds anywhere;
    # handlers that touch a namespace then check the role *there* (_need).
    top = auth.max_role(user)
    if top is None or ROLE_LEVEL[top] < ROLE_LEVEL[_min_role(request.method, path)]:
        return JSONResponse({"detail": "insufficient role"}, status_code=403)
    return await call_next(request)


def _https(request: Request) -> bool:
    """Served over HTTPS, directly or (with TIFERA_TRUSTED_PROXIES) behind a
    TLS-terminating proxy. Cookies then get Secure, so a later plain-HTTP
    request (e.g. one a proxy only redirects) never carries the session."""
    return request.url.scheme == "https"


def _set_session(resp: JSONResponse | RedirectResponse, request: Request,
                 username: str, role: str) -> None:
    try:
        token = auth.store.make_token(username, role)
    except auth.AuthUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    resp.set_cookie(cfg.SESSION_COOKIE, token,
                    max_age=cfg.SESSION_TTL_SECONDS, httponly=True,
                    samesite="strict", path="/", secure=_https(request))


def _allowed(user: dict | None, min_role: str, namespace: str | None = None,
             cluster: bool = False) -> bool:
    """cluster: the role must hold cluster-wide (grants don't count);
    namespace: the role must hold there; neither: anywhere."""
    if user is None:
        return False
    if cluster:
        return auth.cluster_wide(user, min_role)
    if namespace is not None:
        return auth.role_at_least(user, namespace, min_role)
    top = auth.max_role(user)
    return top is not None and ROLE_LEVEL[top] >= ROLE_LEVEL[min_role]


def _ws_user(ws: WebSocket, min_role: str, namespace: str | None = None,
             cluster: bool = False) -> dict | None:
    user = auth.store.verify_token(ws.cookies.get(cfg.SESSION_COOKIE))
    return user if _allowed(user, min_role, namespace, cluster) else None


def _user(request: Request) -> dict:
    return getattr(request.state, "user", None) or {}


def _need(request: Request, namespace: str, minimum: str = "operator") -> dict:
    """Every handler that reads or acts inside a namespace calls this: the
    route gate only proved the user holds `minimum` *somewhere*."""
    user = _user(request)
    if not auth.role_at_least(user, namespace, minimum):
        raise HTTPException(403, f"no {minimum} access to namespace {namespace!r}")
    return user


def _sees(user: dict, namespace: str) -> bool:
    return auth.effective_role(user, namespace) is not None


def _is_admin(user: dict) -> bool:
    return user.get("role") == "admin"


def _client_ip(conn: Request | WebSocket) -> str:
    return conn.client.host if conn.client else ""


async def _json(request: Request) -> dict:
    try:
        data = await request.json()
    except ValueError as exc:
        raise HTTPException(400, "request body must be JSON") from exc
    if not isinstance(data, dict):
        raise HTTPException(400, "request body must be a JSON object")
    return data


async def _read_body(request: Request, limit: int, what: str = "request body") -> bytes:
    """Read a body with a hard cap, refusing early on Content-Length."""
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > limit:
        raise HTTPException(413, f"{what} exceeds the {limit} byte limit")
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > limit:
            raise HTTPException(413, f"{what} exceeds the {limit} byte limit")
    return bytes(buf)


# -- TifEra's own pods are admin-only ---------------------------------------
# A shell, file access or debug container in a pod that runs as TifEra's
# ServiceAccount exposes that account's token - and with it the auth Secret's
# signing key (forge any session) and every Secret the ClusterRole can read.

def _protected_pod(namespace: str, pod: str) -> bool:
    """True if `pod` runs as TifEra's own ServiceAccount. Blocking."""
    if namespace != cfg.NAMESPACE:
        return False
    if pod == cfg.POD_NAME or nodeshell.is_node_shell(namespace, pod):
        return True                     # node shells are root on a node
    own = incluster.own_service_account()
    try:
        obj = k8s.CoreV1Api().read_namespaced_pod(pod, namespace)
    except k8s.ApiException as exc:
        # 404: the exec fails anyway. Anything else is unknown: fail closed.
        return exc.status != 404
    sa = obj.spec.service_account_name or "default"
    return own is None or (own[0] == namespace and own[1] == sa)


_PROTECTED_DETAIL = ("TifEra's own pods are admin-only: they hold its ServiceAccount "
                     "token (which can read TifEra's auth Secret)")


def _check_pod_access(user: dict, namespace: str, pod: str) -> None:
    """Sync guard for operator routes that exec into a pod."""
    if not _is_admin(user) and _protected_pod(namespace, pod):
        raise HTTPException(403, _PROTECTED_DETAIL)


async def _revocation_watch(ws: WebSocket, token: str | None, allowed,
                            holder: dict | None = None) -> None:
    """Long-lived sockets outlive the request that authorized them: re-check
    the session periodically so revoking a user, changing their role, grants
    or password, or signing them out also drops their open consoles.
    `allowed(user)` is the socket's own access rule; `holder["user"]` (if
    given) is refreshed so per-subscriber filters follow grant changes."""
    while True:
        await asyncio.sleep(_REVOCATION_CHECK_SECONDS)
        user = auth.store.verify_token(token)
        if holder is not None and user is not None:
            holder["user"] = user
        if user is None or not allowed(user):
            try:
                await ws.close(code=4401, reason="session revoked")
            except Exception:  # noqa: BLE001 - already closing
                pass
            return


# -- auth endpoints ---------------------------------------------------------

@app.get("/api/auth/state")
async def auth_state(request: Request):
    status, _ = auth.store.status()
    user = auth.store.verify_token(request.cookies.get(cfg.SESSION_COOKIE))
    return {
        "status": status,                     # unknown | absent | ready
        "setup": status == auth.READY,
        "user": user,
        "anonymousViewer": cfg.ANONYMOUS_VIEWER,
        "kubectlRole": cfg.KUBECTL_MIN_ROLE,
        "sso": {"enabled": oidc.enabled(), "label": cfg.OIDC_LABEL},
        "clusterName": cfg.CLUSTER_NAME,
    }


# -- single sign-on (OIDC) ------------------------------------------------------
# The sign-in state cookie is SameSite=Lax (it must survive the identity
# provider's redirect back) and scoped to the callback path; the session
# cookie set at the end stays Strict.

_OIDC_COOKIE = "tifera_oidc"
_OIDC_COOKIE_PATH = "/api/auth/oidc/"


def _redirect_uri(request: Request) -> str:
    if cfg.OIDC_REDIRECT_URL:
        return cfg.OIDC_REDIRECT_URL
    return str(request.base_url).rstrip("/") + "/api/auth/oidc/callback"


def _sso_fail(message: str) -> RedirectResponse:
    resp = RedirectResponse("/?sso_error=" + quote(message[:200]), status_code=303)
    resp.delete_cookie(_OIDC_COOKIE, path=_OIDC_COOKIE_PATH)
    return resp


@app.get("/api/auth/oidc/login")
async def oidc_login(request: Request):
    if not oidc.enabled():
        raise HTTPException(status_code=404, detail="single sign-on is not configured")
    flow = oidc.new_flow()
    try:
        url = await asyncio.to_thread(oidc.authorize_url, flow, _redirect_uri(request))
        sealed = auth.store.seal("oidc-flow", flow)
    except (oidc.OIDCError, auth.AuthUnavailable) as exc:
        return _sso_fail(str(exc))
    resp = RedirectResponse(url, status_code=302)
    resp.set_cookie(_OIDC_COOKIE, sealed, max_age=oidc.FLOW_TTL_SECONDS, httponly=True,
                    samesite="lax", path=_OIDC_COOKIE_PATH, secure=_https(request))
    return resp


@app.get("/api/auth/oidc/callback")
async def oidc_callback(request: Request, code: str = "", state: str = "",
                        error: str = "", error_description: str = ""):
    if not oidc.enabled():
        raise HTTPException(status_code=404, detail="single sign-on is not configured")
    if error:
        return _sso_fail(f"identity provider: {error_description or error}")
    flow = auth.store.unseal("oidc-flow", request.cookies.get(_OIDC_COOKIE))
    if flow is None or not code or not hmac.compare_digest(state, str(flow.get("state", ""))):
        return _sso_fail("sign-in expired or was started in another browser - try again")
    ip = _client_ip(request)
    try:
        claims = await asyncio.to_thread(oidc.exchange, code, flow, _redirect_uri(request))
        username = oidc.username_from(claims)
        groups = oidc.groups_from(claims) or []
        account = oidc.map_groups(groups, oidc.role_rules(), cfg.OIDC_DEFAULT_ROLE)
        if account is None:
            log.warning("SSO sign-in by %r from %s refused: no group maps to a role (%s)",
                        username, ip, ", ".join(groups[:20]) or "no groups")
            return _sso_fail(f"{username} has no TifEra role - ask an admin to map "
                             "one of your groups")
        await asyncio.to_thread(auth.store.upsert_sso_user, username, account["role"],
                                account["grants"], account["restrict"])
    except oidc.OIDCError as exc:
        return _sso_fail(str(exc))
    except (ValueError, auth.AuthUnavailable) as exc:
        return _sso_fail(str(exc))
    except k8s.ApiException as exc:
        return _sso_fail(f"cannot write auth Secret: {exc.reason}")
    actionlog.record("login", client_name=username, client_ip=ip,
                     detail=json.dumps({"via": "oidc", "groups": groups[:20]}))
    resp = RedirectResponse("/", status_code=303)
    resp.delete_cookie(_OIDC_COOKIE, path=_OIDC_COOKIE_PATH)
    _set_session(resp, request, username, account["role"])
    return resp


@app.post("/api/auth/setup")
async def auth_setup(request: Request):
    data = await _json(request)
    username = (data.get("username") or "").strip()
    try:
        await asyncio.to_thread(auth.store.setup, username, data.get("password") or "")
    except auth.AlreadySetUp:
        _start_auth_loader()
        raise HTTPException(status_code=409, detail="already set up") from None
    except auth.AuthUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except k8s.ApiException as exc:
        raise HTTPException(status_code=502,
                            detail=f"cannot write auth Secret: {exc.reason}") from None
    actionlog.record("auth_setup", client_name=username, client_ip=_client_ip(request))
    resp = JSONResponse({"user": {"username": username, "role": "admin"}})
    _set_session(resp, request, username, "admin")
    return resp


@app.post("/api/auth/login")
async def auth_login(request: Request):
    data = await _json(request)
    username = (data.get("username") or "").strip()[:128]
    ip = _client_ip(request)
    wait = auth.throttle.retry_after(ip, username)
    if wait:
        raise HTTPException(status_code=429, headers={"Retry-After": str(wait)},
                            detail=f"too many failed sign-ins - try again in {wait}s")
    try:
        # scrypt: tens of ms of CPU - never on the event loop.
        user = await asyncio.to_thread(auth.store.verify, username,
                                       data.get("password") or "")
    except auth.AuthUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    except auth.Busy as exc:
        raise HTTPException(status_code=503, headers={"Retry-After": "5"},
                            detail=str(exc)) from None
    if user is None:
        auth.throttle.failure(ip, username)
        log.warning("failed sign-in for %r from %s", username, ip)
        raise HTTPException(status_code=401, detail="invalid username or password")
    auth.throttle.success(ip, username)
    actionlog.record("login", client_name=user["username"], client_ip=ip)
    resp = JSONResponse({"user": user})
    _set_session(resp, request, user["username"], user["role"])
    return resp


@app.post("/api/auth/viewer")
async def auth_viewer(request: Request):
    """Anonymous "continue as viewer" - only when TIFERA_ANONYMOUS_VIEWER is
    on. The token carries no username so it can never collide with (or hide
    the removal of) a real named account that has the viewer role."""
    if not cfg.ANONYMOUS_VIEWER:
        raise HTTPException(status_code=403,
                            detail="anonymous viewer access is disabled - sign in")
    resp = JSONResponse({"user": {"username": "viewer", "role": "viewer",
                                  "anonymous": True}})
    _set_session(resp, request, "", "viewer")
    return resp


@app.post("/api/auth/logout")
async def auth_logout(request: Request):
    auth.store.revoke_token(request.cookies.get(cfg.SESSION_COOKIE))
    resp = JSONResponse({"status": "ok"})
    resp.delete_cookie(cfg.SESSION_COOKIE, path="/")
    return resp


@app.post("/api/auth/signout-all")
async def auth_signout_all(request: Request):
    """Revoke every session of the calling user (all browsers)."""
    user = _user(request)
    if user.get("anonymous"):
        raise HTTPException(status_code=400, detail="anonymous sessions have no account")
    try:
        await asyncio.to_thread(auth.store.revoke_all, user["username"])
    except (ValueError, auth.AuthUnavailable) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except k8s.ApiException as exc:
        raise HTTPException(status_code=502, detail=f"cannot write auth Secret: {exc.reason}") from None
    actionlog.record("signout_all", client_name=user["username"], client_ip=_client_ip(request))
    resp = JSONResponse({"status": "ok"})
    resp.delete_cookie(cfg.SESSION_COOKIE, path="/")
    return resp


@app.get("/api/auth/users")
async def users_list():
    return {"users": auth.store.list_users()}


async def _user_admin(request: Request, fn, *args, action: str, detail: dict):
    try:
        await asyncio.to_thread(fn, *args)
    except (ValueError, auth.AuthUnavailable) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except k8s.ApiException as exc:
        raise HTTPException(status_code=502,
                            detail=f"cannot write auth Secret: {exc.reason}") from None
    actionlog.record(action, client_name=_user(request).get("username", ""),
                     client_ip=_client_ip(request), detail=json.dumps(detail))


@app.post("/api/auth/users")
async def users_add(request: Request):
    d = await _json(request)
    username = (d.get("username") or "").strip()
    role = d.get("role") or "viewer"
    await _user_admin(request, auth.store.add_user, username, d.get("password") or "", role,
                      d.get("grants") or {}, bool(d.get("restrict")),
                      action="user_add", detail={"user": username, "role": role,
                                                 "grants": d.get("grants") or {},
                                                 "restrict": bool(d.get("restrict"))})
    return {"status": "created"}


@app.patch("/api/auth/users/{username}")
async def users_update(username: str, request: Request):
    d = await _json(request)
    if d.get("role"):
        await _user_admin(request, auth.store.set_role, username, d["role"],
                          action="user_role", detail={"user": username, "role": d["role"]})
    if "grants" in d or "restrict" in d:
        current = auth.store.get_user(username) or {}
        grants = d["grants"] if "grants" in d else current.get("grants", {})
        restrict = d["restrict"] if "restrict" in d else current.get("restrict", False)
        await _user_admin(request, auth.store.set_scopes, username, grants, restrict,
                          action="user_scopes", detail={"user": username, "grants": grants,
                                                        "restrict": bool(restrict)})
    if d.get("password"):
        await _user_admin(request, auth.store.set_password, username, d["password"],
                          action="user_password", detail={"user": username})
    resp = JSONResponse({"status": "updated"})
    me = _user(request)
    if me.get("username") == username and (d.get("password") or d.get("role")):
        # Changing your own password/role revoked your current token.
        rec = next((u for u in auth.store.list_users() if u["username"] == username), None)
        if rec:
            _set_session(resp, request, username, rec["role"])
    return resp


@app.delete("/api/auth/users/{username}")
async def users_delete(username: str, request: Request):
    await _user_admin(request, auth.store.remove_user, username,
                      action="user_delete", detail={"user": username})
    return {"status": "deleted"}


def _origin_ok(ws: WebSocket) -> bool:
    """WebSocket Origin check - same host, or a non-browser client."""
    origin = ws.headers.get("origin")
    if not origin:
        return True
    return urlparse(origin).netloc == ws.headers.get("host", "")


def _identity() -> dict:
    # Who/where we are, from the Downward API.
    return {"namespace": cfg.NAMESPACE, "pod": cfg.POD_NAME,
            "node": cfg.NODE_NAME, "version": __version__}


def _client_of(request: Request) -> dict:
    # Attribution is always the authenticated username; the browser's own
    # clientId is kept only to correlate entries from one browser.
    return {
        "client_id": request.query_params.get("clientId", ""),
        "client_name": _user(request).get("username", ""),
        "client_ip": _client_ip(request),
    }


def _fs(fn, *args, **kwargs):
    """Run an fsops call, mapping failures onto HTTP errors."""
    try:
        return fn(*args, **kwargs)
    except fsops.ExecError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except k8s.ApiException as exc:
        raise HTTPException(status_code=502,
                            detail=f"K8s API error: {exc.reason} (HTTP {exc.status})") from None


def _close_quietly(resp) -> None:
    try:
        resp.close()
    except Exception:  # noqa: BLE001
        pass


# -- health & self-observability --------------------------------------
# async on purpose: sync routes share the worker pool with long exec and
# download work, and a starved liveness probe gets the pod killed.

@app.get("/healthz")
async def healthz():
    return {"status": "ok", **_identity()}


@app.get("/readyz")
async def readyz():
    missing = app.state.rbac_missing
    return {
        "status": "ok",
        "rbac": "checking" if missing is None else ("ok" if not missing else "degraded"),
        "missingPermissions": missing or [],
        "metricsAvailable": metrics_poller.available,
        "auth": auth.store.status()[0],
        **_identity(),
    }


@app.get("/metrics")
async def prometheus_metrics():
    """Prometheus exposition of TifEra's own state."""
    missing = app.state.rbac_missing
    lines = [
        "# HELP tifera_sessions_active Active terminal sessions.",
        "# TYPE tifera_sessions_active gauge",
        f"tifera_sessions_active {sessions.count()}",
        "# HELP tifera_pods_watched Pods in the inventory snapshot.",
        "# TYPE tifera_pods_watched gauge",
        f"tifera_pods_watched {inventory.count()}",
        "# HELP tifera_consoles_connected Connected /ws/events consoles.",
        "# TYPE tifera_consoles_connected gauge",
        f"tifera_consoles_connected {broadcaster.subscriber_count()}",
        "# HELP tifera_rbac_missing_permissions Permissions the ServiceAccount lacks.",
        "# TYPE tifera_rbac_missing_permissions gauge",
        f"tifera_rbac_missing_permissions {len(missing) if missing else 0}",
        "# HELP tifera_metrics_api_available 1 when metrics.k8s.io responds.",
        "# TYPE tifera_metrics_api_available gauge",
        f"tifera_metrics_api_available {1 if metrics_poller.available else 0}",
        "# HELP tifera_audit_webhook_total Audit entries by webhook outcome.",
        "# TYPE tifera_audit_webhook_total counter",
        f'tifera_audit_webhook_total{{outcome="sent"}} {audit_forwarder.sent}',
        f'tifera_audit_webhook_total{{outcome="failed"}} {audit_forwarder.failed}',
        f'tifera_audit_webhook_total{{outcome="dropped"}} {audit_forwarder.dropped}',
    ]
    return PlainTextResponse("\n".join(lines) + "\n",
                             media_type="text/plain; version=0.0.4; charset=utf-8")


def _other_consoles() -> list[dict]:
    """TIFERA_OTHER_CONSOLES "name=https://url, ..." -> [{name, url}];
    only http(s) URLs (they become links)."""
    out = []
    for item in cfg.OTHER_CONSOLES.split(","):
        name, sep, url = item.strip().partition("=")
        url = url.strip()
        if sep and name.strip() and urlparse(url).scheme in ("http", "https") \
                and urlparse(url).netloc:
            out.append({"name": name.strip()[:60], "url": url})
    return out


@app.get("/api/config")
async def api_config(request: Request):
    user = _user(request)
    return {
        "maxUploadBytes": cfg.MAX_UPLOAD_BYTES,
        "uploadChunkLimit": cfg.UPLOAD_CHUNK_LIMIT,
        "editMaxBytes": cfg.EDIT_MAX_BYTES,
        "debugImage": cfg.DEBUG_IMAGE,
        "recordSessions": cfg.RECORD_SESSIONS,
        "idleTimeoutSeconds": cfg.IDLE_TIMEOUT_SECONDS,
        "reconnectGraceSeconds": cfg.RECONNECT_GRACE_SECONDS,
        "kubectlConsole": kubeshell.available()[0],
        "kubectlRole": cfg.KUBECTL_MIN_ROLE,
        "kubectlAllowed": auth.cluster_wide(user, cfg.KUBECTL_MIN_ROLE),
        "clusterName": cfg.CLUSTER_NAME,
        "otherConsoles": _other_consoles(),
        "nodeShell": cfg.NODE_SHELL,
        "anonymousViewer": cfg.ANONYMOUS_VIEWER,
    }


# -- inventory, metrics, topology, events -------------------------------------

@app.get("/api/pods")
def api_pods(request: Request):
    user = _user(request)
    return {"pods": [p for p in inventory.snapshot() if _sees(user, p["namespace"])]}


def _metrics_view(user: dict, data: dict) -> dict:
    pods = data.get("pods")
    if not pods or auth.cluster_wide(user, "viewer"):
        return data
    return {**data, "pods": {t: v for t, v in pods.items()
                             if _sees(user, t.partition("/")[0])}}


@app.get("/api/metrics")
def api_metrics(request: Request):
    return _metrics_view(_user(request), metrics_poller.latest())


@app.get("/api/metrics/history")
def api_metrics_history(target: str, request: Request):
    # target = "ns/pod/container"; samples are [ts, cpu_millicores, mem_bytes]
    _need(request, target.partition("/")[0], "viewer")
    return {"target": target, "samples": metrics_poller.history(target)}


@app.get("/api/topology")
def api_topology(request: Request, namespace: str = "", mounts: int = 0):
    # No namespace -> the per-namespace overview; with one -> its graph.
    user = _user(request)
    try:
        if namespace:
            _need(request, namespace, "viewer")
            return topology.graph(namespace, include_mounts=bool(mounts),
                                  include_secrets=auth.role_at_least(user, namespace, "operator"))
        data = topology.summary()
        if not auth.cluster_wide(user, "viewer"):
            data = {**data, "namespaces": [n for n in data["namespaces"]
                                           if _sees(user, n["name"])]}
        return data
    except k8s.ApiException as exc:
        raise HTTPException(status_code=502,
                            detail=f"K8s API error: {exc.reason} (HTTP {exc.status})") from None


@app.get("/api/resources")
def api_resources(request: Request):
    """Cached name index of non-pod resources for the command palette.
    Viewers never see Secrets (not even names)."""
    user = _user(request)
    if auth.cluster_wide(user, "operator"):
        return {"resources": resource_index.list()}
    return {"resources": [
        r for r in resource_index.list()
        if (role := auth.effective_role(user, r["namespace"])) is not None
        and (r["kind"] != "Secret" or role != "viewer")]}


@app.get("/api/describe/{kind}/{namespace}/{name}")
def api_describe(kind: str, namespace: str, name: str, request: Request):
    """Read-only YAML for a resource. Secret values are always masked
    (last-applied annotation included); viewers cannot describe Secrets at
    all and get ConfigMap data and container env values redacted."""
    viewer = auth.effective_role(_need(request, namespace, "viewer"), namespace) == "viewer"
    if kind == "Secret" and viewer:
        raise HTTPException(status_code=403, detail="viewers cannot read Secrets")
    try:
        obj = resources.read_object(kind, namespace, name)
    except k8s.ApiException as exc:
        raise HTTPException(status_code=404 if exc.status == 404 else 502,
                            detail=exc.reason) from None
    if obj is None:
        raise HTTPException(status_code=400, detail=f"unsupported kind: {kind}")
    data = ApiClient().sanitize_for_serialization(obj)
    data.get("metadata", {}).pop("managedFields", None)
    owner = gitops.managed_by(data)
    data = resources.redact_for_viewer(data) if viewer else resources.mask_secret(data)
    editable = resources.writable(kind) and not viewer
    if request.query_params.get("meta"):
        return {"yaml": yaml.safe_dump(data, sort_keys=False), "editable": editable,
                "managedBy": owner}
    return PlainTextResponse(
        yaml.safe_dump(data, sort_keys=False), media_type="text/yaml",
        headers={"X-Tifera-Editable": "1" if editable else "0"})


@app.put("/api/describe/{kind}/{namespace}/{name}")
async def api_apply(kind: str, namespace: str, name: str, request: Request):
    """Apply edited YAML (feature 5). Full replace via the update verb; bounded
    by RBAC. Secrets/Pods are not editable here."""
    if not resources.writable(kind):
        raise HTTPException(status_code=400, detail=f"{kind} is not editable from the console")
    _need(request, namespace)
    if namespace == cfg.NAMESPACE and not _is_admin(_user(request)):
        # Editing a workload here could run it as TifEra's ServiceAccount.
        raise HTTPException(status_code=403,
                            detail="objects in TifEra's own namespace are admin-only")
    raw = await _read_body(request, _APPLY_MAX_BYTES, "YAML")
    try:
        obj = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise HTTPException(status_code=400, detail=f"invalid YAML: {exc}") from None
    if not isinstance(obj, dict) or "metadata" not in obj:
        raise HTTPException(status_code=400, detail="YAML is not a Kubernetes object")
    meta = obj.get("metadata") or {}
    if meta.get("name") != name or (meta.get("namespace") or namespace) != namespace:
        raise HTTPException(status_code=400,
                            detail="name/namespace in the YAML must match the resource")
    try:
        result = await asyncio.to_thread(resources.replace_object, kind, namespace, name, obj)
    except k8s.ApiException as exc:
        status = 409 if exc.status == 409 else (403 if exc.status == 403 else 400)
        raise HTTPException(status_code=status,
                            detail=f"{exc.reason}: {(exc.body or '')[:400]}") from None
    actionlog.record("resource_apply", namespace=namespace, container="",
                     detail=json.dumps({"kind": kind, "name": name}),
                     **_client_of(request))
    version = (ApiClient().sanitize_for_serialization(result)
               .get("metadata", {}).get("resourceVersion"))
    return {"status": "applied", "resourceVersion": version}


# -- session recordings (feature 1) -----------------------------------------
# Recordings of sessions in TifEra's own namespace are admin-only, like the
# pods themselves (an admin may have printed the ServiceAccount token).

def _recording_visible(user: dict, title: str) -> bool:
    if _is_admin(user):
        return True
    ns = recordings.target_namespace(title)
    return ns != cfg.NAMESPACE and auth.role_at_least(user, ns or "", "operator")


def _check_recording(request: Request, name: str) -> None:
    head = recordings.header(name)
    if head is None or not _recording_visible(_user(request), head.get("title", "")):
        raise HTTPException(status_code=404, detail="recording not found")


@app.get("/api/recordings")
def api_recordings(request: Request):
    user = _user(request)
    return {"recordings": [r for r in recordings.list_recordings()
                           if _recording_visible(user, r["title"])],
            "recordingEnabled": cfg.RECORD_SESSIONS}


@app.get("/api/recordings/{name}")
def api_recording(name: str, request: Request):
    _check_recording(request, name)
    cast = recordings.read_recording(name)
    if cast is None:
        raise HTTPException(status_code=404, detail="recording not found")
    return PlainTextResponse(cast, media_type="application/x-asciicast")


@app.delete("/api/recordings/{name}")
def api_recording_delete(name: str, request: Request):
    _check_recording(request, name)
    if not recordings.delete_recording(name):
        raise HTTPException(status_code=404, detail="recording not found")
    actionlog.record("recording_delete", detail=json.dumps({"name": name}),
                     **_client_of(request))
    return {"status": "deleted"}


# -- events feed ----------------------------------------------------------

_EVENTS_MAX = 500          # newest N returned
_EVENTS_PAGE = 500
_EVENTS_MAX_PAGES = 40     # 20k events scanned at most per request
_EVENTS_TTL = 10           # seconds; the feed view polls every 10 s
_events_cache: dict[tuple[str, str], tuple[float, list]] = {}
_events_lock = threading.Lock()


def _event_ts(e) -> float:
    ts = e.last_timestamp or e.event_time or e.metadata.creation_timestamp
    return ts.timestamp() if ts else 0.0


def _collect_events(namespace: str, name: str) -> list[dict]:
    """The newest events, not the first page: a LIST is ordered by
    namespace/name, so limit=500 alone returned an arbitrary 500."""
    v1 = k8s.CoreV1Api()
    if namespace:
        fn, args = v1.list_namespaced_event, (namespace,)
    else:
        fn, args = v1.list_event_for_all_namespaces, ()
    kwargs: dict = {"limit": _EVENTS_PAGE}
    if namespace and name:
        kwargs["field_selector"] = f"involvedObject.name={name}"
    items: list = []
    cont = None
    for _ in range(_EVENTS_MAX_PAGES):
        resp = fn(*args, **kwargs, **({"_continue": cont} if cont else {}))
        items.extend(resp.items)
        cont = resp.metadata._continue
        if not cont:
            break
    else:
        log.warning("events listing truncated after %d items", len(items))
    events = []
    for e in heapq.nlargest(_EVENTS_MAX, items, key=_event_ts):
        ts = e.last_timestamp or e.event_time or e.metadata.creation_timestamp
        events.append({
            "type": e.type or "",
            "reason": e.reason or "",
            "message": e.message or "",
            "count": e.count or 1,
            "time": ts.isoformat() if ts else None,
            "kind": e.involved_object.kind or "",
            "name": e.involved_object.name or "",
            "namespace": e.involved_object.namespace or "",
        })
    return events


def _events_cached(namespace: str, name: str) -> list[dict]:
    key = (namespace, name)
    now = time.monotonic()
    with _events_lock:
        hit = _events_cache.get(key)
        if hit and now - hit[0] < _EVENTS_TTL:
            return hit[1]
    try:
        events = _collect_events(namespace, name)
    except k8s.ApiException as exc:
        raise HTTPException(status_code=502,
                            detail=f"K8s API error: {exc.reason} (HTTP {exc.status})") from None
    with _events_lock:
        if len(_events_cache) > 64:
            _events_cache.clear()
        _events_cache[key] = (now, events)
    return events


# -- workloads and nodes ---------------------------------------------------------

def _api_error(exc: k8s.ApiException) -> HTTPException:
    """Map a Kubernetes error for the browser: not-found, conflicts and
    validation keep their status; everything else (including TifEra's own
    ServiceAccount lacking a verb) is a 502 with the API's message."""
    message = exc.reason or "error"
    try:
        message = json.loads(exc.body or "{}").get("message") or message
    except (TypeError, ValueError):
        pass
    status = exc.status if exc.status in (404, 409, 422) else 502
    if exc.status == 403:
        message = f"TifEra's ServiceAccount is not allowed to do this ({message})"
    return HTTPException(status_code=status, detail=f"K8s API: {message}")


def _workload_pod_selector(kind: str, d: dict, jobs: list[dict]) -> dict:
    if kind == "CronJob":
        names = [j["name"] for j in jobs]
        return {"matchExpressions": [{"key": "job-name", "operator": "In", "values": names}]} \
            if names else {}
    return (d.get("spec") or {}).get("selector") or {}


@app.get("/api/workloads")
def api_workloads(request: Request, namespace: str = ""):
    user = _user(request)
    if namespace:
        _need(request, namespace, "viewer")
    items, errors = workloads.list_all(namespace)
    if not namespace and not auth.cluster_wide(user, "viewer"):
        items = [w for w in items if _sees(user, w["namespace"])]
    return {"workloads": items, "errors": errors}


@app.get("/api/workloads/{kind}/{namespace}/{name}")
def api_workload(kind: str, namespace: str, name: str, request: Request):
    _need(request, namespace, "viewer")
    try:
        d = workloads.read(kind, namespace, name)
    except workloads.ActionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except k8s.ApiException as exc:
        raise _api_error(exc) from None
    out = workloads.summarize(kind, d)
    out["managedBy"] = gitops.managed_by(d)
    out["history"], out["jobs"], out["warnings"] = [], [], []
    try:
        if kind == "CronJob":
            out["jobs"] = workloads.cronjob_jobs(d)
        else:
            out["history"] = workloads.history(kind, d)
    except k8s.ApiException as exc:
        out["warnings"].append(f"history unavailable: {exc.reason} (HTTP {exc.status})")
    out["podSelector"] = _workload_pod_selector(kind, d, out["jobs"])
    out["events"] = _events_cached(namespace, name)[:50]
    return out


@app.post("/api/workloads/{kind}/{namespace}/{name}/{action}")
async def api_workload_action(kind: str, namespace: str, name: str, action: str,
                              request: Request):
    user = _need(request, namespace)
    if namespace == cfg.NAMESPACE and not _is_admin(user):
        raise HTTPException(status_code=403, detail="TifEra's own namespace is admin-only")
    raw = await _read_body(request, 4096)
    try:
        params = json.loads(raw) if raw.strip() else {}
    except ValueError:
        raise HTTPException(status_code=400, detail="request body must be JSON") from None
    if not isinstance(params, dict):
        raise HTTPException(status_code=400, detail="request body must be a JSON object")
    try:
        what = await asyncio.to_thread(workloads.act, kind, namespace, name, action, params)
    except workloads.ActionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except k8s.ApiException as exc:
        raise _api_error(exc) from None
    actionlog.record(f"workload_{action}", **_client_of(request), namespace=namespace,
                     detail=json.dumps({"kind": kind, "name": name, "what": what}))
    return {"status": "ok", "message": f"{kind} {name}: {what}"}


def _need_cluster(request: Request, minimum: str = "viewer") -> dict:
    user = _user(request)
    if not auth.cluster_wide(user, minimum):
        raise HTTPException(status_code=403,
                            detail=f"nodes are cluster-wide: this needs a cluster-wide {minimum} role")
    return user


def _node_usage() -> dict:
    return {n["name"]: n for n in metrics_poller.latest().get("nodes") or ()}


@app.get("/api/nodes")
def api_nodes(request: Request):
    _need_cluster(request)
    try:
        items = nodes.list_nodes()
    except k8s.ApiException as exc:
        raise _api_error(exc) from None
    counts: dict[str, int] = {}
    for p in inventory.snapshot():
        counts[p["node"]] = counts.get(p["node"], 0) + 1
    usage = _node_usage()
    for n in items:
        n["pods"] = counts.get(n["name"], 0)
        n["usage"] = usage.get(n["name"])
    return {"nodes": items, "nodeShell": cfg.NODE_SHELL}


@app.get("/api/nodes/{name}")
def api_node(name: str, request: Request):
    _need_cluster(request)
    try:
        out = nodes.read(name)
        out["events"] = nodes.node_events(name)
    except k8s.ApiException as exc:
        raise _api_error(exc) from None
    out["pods"] = [p for p in inventory.snapshot() if p["node"] == name]
    out["usage"] = _node_usage().get(name)
    out["nodeShell"] = cfg.NODE_SHELL
    return out


@app.post("/api/nodes/{name}/{action}")
def api_node_action(name: str, action: str, request: Request):
    if action not in ("cordon", "uncordon", "drain", "shell"):
        raise HTTPException(status_code=404, detail=f"unknown node action {action!r}")
    try:
        if action == "shell":
            if not cfg.NODE_SHELL:
                raise HTTPException(status_code=404,
                                    detail="node shell is disabled (Helm nodeShell.enabled)")
            try:
                result = nodeshell.create(name, _user(request).get("username", ""))
            except nodeshell.NodeShellError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None
            detail = {"pod": result["pod"]}
        elif action == "drain":
            q = request.query_params
            force = q.get("force") in ("1", "true")
            if q.get("dryRun") in ("1", "true"):    # preview: nothing changes, nothing logged
                return {"status": "ok", **nodes.drain(name, force=force, dry_run=True)}
            result = nodes.drain(name, force=force)
            detail = {"evicted": len(result["evicted"]), "failed": len(result["failed"]),
                      "skipped": len(result["skipped"]), "force": force}
        else:
            nodes.cordon(name, action == "cordon")
            result, detail = {"node": name}, {}
    except k8s.ApiException as exc:
        raise _api_error(exc) from None
    actionlog.record(f"node_{action}", **_client_of(request),
                     detail=json.dumps({"node": name, **detail}))
    return {"status": "ok", **result}


# -- generic resource browser (read-only) -------------------------------------------

def _browse_need(user: dict, k: dict) -> str:
    # Custom resources can hold anything (credentials in specs are common):
    # operators only. Built-in kinds: viewers, with viewer redaction.
    return "viewer" if k["builtin"] else "operator"


def _browse_kind(group: str, version: str, plural: str) -> dict:
    try:
        return browse.discovery.find(group, version, plural)
    except browse.BrowseError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except k8s.ApiException as exc:
        raise _api_error(exc) from None


@app.get("/api/browse/kinds")
def api_browse_kinds(request: Request):
    user = _user(request)
    try:
        kinds = browse.discovery.kinds()
    except k8s.ApiException as exc:
        raise _api_error(exc) from None
    top = auth.max_role(user)
    out = []
    for k in kinds:
        need = _browse_need(user, k)
        if not k["namespaced"] and not auth.cluster_wide(user, need):
            continue
        if ROLE_LEVEL[top] < ROLE_LEVEL[need]:
            continue
        out.append(k)
    return {"kinds": out}


@app.get("/api/browse/list")
def api_browse_list(request: Request, group: str = "", version: str = "", plural: str = "",
                    namespace: str = ""):
    user = _user(request)
    k = _browse_kind(group, version, plural)
    need = _browse_need(user, k)
    if not k["namespaced"] or not namespace:
        everything = auth.cluster_wide(user, need)
        if not k["namespaced"] and not everything:
            raise HTTPException(status_code=403, detail="cluster-scoped: needs a cluster-wide role")
    else:
        _need(request, namespace, need)
        everything = True
    try:
        data = browse.list_objects(k, namespace if k["namespaced"] else "")
    except browse.BrowseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except k8s.ApiException as exc:
        raise _api_error(exc) from None
    if not everything:
        data["items"] = [i for i in data["items"]
                         if auth.role_at_least(user, i["namespace"], need)]
    return {"kind": k, **data}


@app.get("/api/browse/object")
def api_browse_object(request: Request, group: str = "", version: str = "", plural: str = "",
                      namespace: str = "", name: str = ""):
    user = _user(request)
    k = _browse_kind(group, version, plural)
    need = _browse_need(user, k)
    if k["namespaced"]:
        _need(request, namespace, need)
        viewer = auth.effective_role(user, namespace) == "viewer"
    else:
        if not auth.cluster_wide(user, need):
            raise HTTPException(status_code=403, detail="cluster-scoped: needs a cluster-wide role")
        viewer = user.get("role") == "viewer"
    try:
        obj = browse.get_object(k, namespace if k["namespaced"] else "", name)
    except browse.BrowseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except k8s.ApiException as exc:
        raise _api_error(exc) from None
    owner = gitops.managed_by(obj)
    obj = resources.redact_for_viewer(obj) if viewer else resources.mask_secret(obj)
    return {"yaml": yaml.safe_dump(obj, sort_keys=False), "managedBy": owner, "kind": k}


@app.get("/api/diagnose/{namespace}/{pod}")
def api_diagnose(namespace: str, pod: str, request: Request):
    """Rule-based "why is this pod unhealthy" with fix hints. Viewers get
    no termination messages (application-written, may hold anything)."""
    user = _need(request, namespace, "viewer")
    try:
        obj = k8s.CoreV1Api().read_namespaced_pod(pod, namespace)
    except k8s.ApiException as exc:
        raise HTTPException(status_code=404 if exc.status == 404 else 502,
                            detail=f"K8s API error: {exc.reason} (HTTP {exc.status})") from None
    raw = ApiClient().sanitize_for_serialization(obj)
    operator = auth.role_at_least(user, namespace, "operator")
    findings = diagnose.diagnose(raw, _events_cached(namespace, pod), messages=operator)
    return {"pod": pod, "namespace": namespace, "findings": findings}


@app.get("/api/events")
def api_events(request: Request, namespace: str = "", name: str = ""):
    """Events feed per namespace/pod (newest first)."""
    user = _user(request)
    if namespace:
        _need(request, namespace, "viewer")
        return {"events": _events_cached(namespace, name)}
    events = _events_cached("", "")
    if not auth.cluster_wide(user, "viewer"):
        events = [e for e in events if _sees(user, e["namespace"])]
    return {"events": events}


# -- quick actions ----------------------------------------------------

@app.delete("/api/pods/{namespace}/{pod}")
def api_pod_delete(namespace: str, pod: str, request: Request):
    """Restart = delete and let the controller reschedule. The frontend adds
    the extra self-termination confirmation for TifEra's own pod."""
    _need(request, namespace)
    _check_pod_access(_user(request), namespace, pod)
    v1 = k8s.CoreV1Api()
    try:
        v1.delete_namespaced_pod(pod, namespace)
    except k8s.ApiException as exc:
        raise HTTPException(status_code=502,
                            detail=f"delete failed: {exc.reason} (HTTP {exc.status})") from None
    actionlog.record("pod_restart", namespace=namespace, pod=pod, **_client_of(request))
    return {"status": "deleted"}


@app.get("/api/pods/{namespace}/{pod}/yaml")
def api_pod_yaml(namespace: str, pod: str, request: Request):
    _need(request, namespace)
    v1 = k8s.CoreV1Api()
    try:
        obj = v1.read_namespaced_pod(pod, namespace)
    except k8s.ApiException as exc:
        raise HTTPException(status_code=404 if exc.status == 404 else 502,
                            detail=exc.reason) from None
    data = ApiClient().sanitize_for_serialization(obj)
    data.get("metadata", {}).pop("managedFields", None)
    return PlainTextResponse(yaml.safe_dump(data, sort_keys=False),
                             media_type="text/yaml")


@app.post("/api/debug/{namespace}/{pod}")
def api_debug(namespace: str, pod: str, request: Request, container: str = ""):
    """Attach an ephemeral debug container; the console then opens a
    normal terminal session on the returned container name."""
    _check_pod_access(_need(request, namespace), namespace, pod)
    try:
        name = debug.create_debug_container(namespace, pod, container)
    except k8s.ApiException as exc:
        raise HTTPException(status_code=502,
                            detail=f"ephemeral container failed: {exc.reason}") from None
    except (RuntimeError, TimeoutError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    actionlog.record("debug_attach", namespace=namespace, pod=pod,
                     container=container, detail=json.dumps({"debugContainer": name}),
                     **_client_of(request))
    return {"debugContainer": name}


# -- file browser & transfer --------------------------------------

@app.get("/api/fs/{namespace}/{pod}/{container}/list")
def fs_list(namespace: str, pod: str, container: str, request: Request, path: str = "/"):
    _check_pod_access(_need(request, namespace), namespace, pod)
    return {"path": path, "entries": _fs(fsops.list_dir, namespace, pod, container, path)}


@app.get("/api/fs/{namespace}/{pod}/{container}/file")
def fs_read(namespace: str, pod: str, container: str, path: str, request: Request):
    _check_pod_access(_need(request, namespace), namespace, pod)
    data = _fs(fsops.read_file, namespace, pod, container, path, cfg.EDIT_MAX_BYTES)
    mtime = _fs(fsops.stat_mtime, namespace, pod, container, path)
    return {"path": path, "text": data.decode("utf-8", "replace"),
            "size": len(data), "mtime": mtime}


@app.put("/api/fs/{namespace}/{pod}/{container}/file")
async def fs_write(namespace: str, pod: str, container: str, request: Request,
                   path: str, mtime: int = -1, force: int = 0):
    """Save from the built-in editor. Last-write-wins, but the second writer
    is told the file changed underneath them first: pass the mtime
    from load time; a mismatch returns 409 unless force=1."""
    await asyncio.to_thread(_check_pod_access, _need(request, namespace), namespace, pod)
    body = await _read_body(request, cfg.EDIT_MAX_BYTES, "file")
    if mtime >= 0 and not force:
        current = await asyncio.to_thread(
            _fs, fsops.stat_mtime, namespace, pod, container, path)
        if current is not None and current != mtime:
            raise HTTPException(409, "file changed since it was loaded")
    await asyncio.to_thread(_fs, fsops.write_file, namespace, pod, container, path, body)
    new_mtime = await asyncio.to_thread(
        _fs, fsops.stat_mtime, namespace, pod, container, path)
    actionlog.record("file_edit", namespace=namespace, pod=pod, container=container,
                     detail=json.dumps({"path": path, "bytes": len(body)}),
                     **_client_of(request))
    return {"status": "saved", "mtime": new_mtime}


@app.post("/api/fs/{namespace}/{pod}/{container}/upload")
async def fs_upload(namespace: str, pod: str, container: str, request: Request,
                    path: str, append: int = 0, final: int = 1, total: int = 0):
    """Chunked upload - the client slices the file and sends sequential
    requests with append=1 after the first. The size limit is enforced on
    the bytes actually received, not on the client's claimed `total`."""
    user = _need(request, namespace)
    await asyncio.to_thread(_check_pod_access, user, namespace, pod)
    if total and total > cfg.MAX_UPLOAD_BYTES:
        raise HTTPException(413, "file exceeds the configured upload limit")
    body = await _read_body(request, cfg.UPLOAD_CHUNK_LIMIT, "upload chunk")
    key = (user.get("username", ""), target_key(namespace, pod, container), path)
    current = None
    if append and uploads.known(key) is None:
        current = await asyncio.to_thread(
            _fs, fsops.stat_size, namespace, pod, container, path)
    try:
        received = uploads.add(key, len(body), append=bool(append),
                               limit=cfg.MAX_UPLOAD_BYTES, current_size=current)
    except UploadTooLarge as exc:
        raise HTTPException(413, str(exc)) from None
    try:
        await asyncio.to_thread(_fs, fsops.write_file, namespace, pod, container,
                                path, body, append=bool(append))
    except BaseException:
        uploads.finish(key)
        raise
    if final:
        uploads.finish(key)
        actionlog.record("file_upload", namespace=namespace, pod=pod,
                         container=container,
                         detail=json.dumps({"path": path, "bytes": received}),
                         **_client_of(request))
    return {"status": "ok", "bytes": len(body)}


@app.get("/api/fs/{namespace}/{pod}/{container}/download")
def fs_download(namespace: str, pod: str, container: str, request: Request,
                path: str, dir: int = 0):
    """Stream a file, or a directory as tar.gz. Logged when the transfer
    ends, with the bytes actually sent and whether it completed."""
    _check_pod_access(_need(request, namespace), namespace, pod)
    generator = _fs(fsops.download, namespace, pod, container, path, as_tar=bool(dir))
    name = path.rstrip("/").rpartition("/")[2] or "root"
    filename = f"{name}.tar.gz" if dir else name
    who = _client_of(request)

    def logged():
        sent, completed = 0, False
        try:
            for chunk in generator:
                sent += len(chunk)
                yield chunk
            completed = True
        finally:
            actionlog.record("file_download", namespace=namespace, pod=pod,
                             container=container,
                             detail=json.dumps({"path": path, "dir": bool(dir),
                                                "bytes": sent, "completed": completed}),
                             **who)

    return StreamingResponse(
        logged(),
        media_type="application/gzip" if dir else "application/octet-stream",
        headers={"Content-Disposition":
                 f"attachment; filename*=UTF-8''{quote(filename)}"})


@app.post("/api/fs/{namespace}/{pod}/{container}/op")
async def fs_op(namespace: str, pod: str, container: str, request: Request):
    """Inline actions: {"op": mkdir|rename|delete|chmod, "path", ...}."""
    await asyncio.to_thread(_check_pod_access, _need(request, namespace), namespace, pod)
    data = await _json(request)
    op, path = data.get("op"), data.get("path", "")
    if not path or not isinstance(path, str):
        raise HTTPException(400, "path is required")
    if op == "mkdir":
        await asyncio.to_thread(_fs, fsops.mkdir, namespace, pod, container, path)
    elif op == "rename":
        if not data.get("to"):
            raise HTTPException(400, "'to' is required for rename")
        await asyncio.to_thread(_fs, fsops.rename, namespace, pod, container,
                                path, data["to"])
    elif op == "delete":
        await asyncio.to_thread(_fs, fsops.delete, namespace, pod, container, path)
    elif op == "chmod":
        if not data.get("mode"):
            raise HTTPException(400, "'mode' is required for chmod")
        await asyncio.to_thread(_fs, fsops.chmod, namespace, pod, container,
                                path, data["mode"])
    else:
        raise HTTPException(400, f"unknown op: {op}")
    actionlog.record(f"file_{op}", namespace=namespace, pod=pod, container=container,
                     detail=json.dumps({k: v for k, v in data.items() if k != "op"}),
                     **_client_of(request))
    return {"status": "ok"}


@app.get("/api/fs/{namespace}/{pod}/{container}/df")
def fs_df(namespace: str, pod: str, container: str, request: Request):
    """Opt-in disk usage sampling via exec `df`."""
    _check_pod_access(_need(request, namespace), namespace, pod)
    return {"filesystems": _fs(fsops.disk_usage, namespace, pod, container)}


# -- editor presence --------------------------------------------------

@app.post("/api/editor")
async def api_editor(request: Request):
    data = await _json(request)
    _need(request, str(data.get("namespace", "")))
    target = target_key(data.get("namespace", ""), data.get("pod", ""),
                        data.get("container", ""))
    path = data.get("path", "")
    client_id = data.get("clientId", "")
    if data.get("action") == "open":
        others = editors.open(target, path, client_id, _user(request).get("username", ""))
        return {"others": others}
    editors.close(target, path, client_id)
    return {"others": []}


# -- logs: REST download + WS follow -------------------------------------

@app.get("/api/logs/{namespace}/{pod}/{container}")
def api_logs(namespace: str, pod: str, container: str, request: Request,
             tailLines: int = 0, previous: int = 0, sinceSeconds: int = 0,
             timestamps: int = 0):
    """Download logs with tail/time-range selection. Streamed: a full log
    can be gigabytes, far beyond the pod's memory limit."""
    _need(request, namespace)
    _check_pod_access(_user(request), namespace, pod)   # its log names failed sign-ins
    v1 = k8s.CoreV1Api()
    kwargs: dict = {"container": container, "previous": bool(previous),
                    "timestamps": bool(timestamps), "_preload_content": False}
    if tailLines > 0:
        kwargs["tail_lines"] = tailLines
    if sinceSeconds > 0:
        kwargs["since_seconds"] = sinceSeconds
    try:
        resp = v1.read_namespaced_pod_log(pod, namespace, **kwargs)
    except k8s.ApiException as exc:
        raise HTTPException(status_code=404 if exc.status in (400, 404) else 502,
                            detail=describe_log_error(exc)) from None

    def stream():
        try:
            yield from resp.stream(64 * 1024, decode_content=True)
        finally:
            # Possibly finalized on the event loop (abandoned download).
            threading.Thread(target=_close_quietly, args=(resp,),
                             name="log-close", daemon=True).start()

    return StreamingResponse(stream(), media_type="text/plain; charset=utf-8", headers={
        "Content-Disposition":
        f"attachment; filename*=UTF-8''{quote(f'{pod}-{container}.log')}"})


# -- action log ---------------------------------------------------------

def _action_visible(user: dict, entry: dict) -> bool:
    """Cluster-wide operators see the whole log; namespace-scoped users see
    actions in namespaces where they are operators."""
    ns = entry.get("namespace") or ""
    return bool(ns) and auth.role_at_least(user, ns, "operator")


@app.get("/api/actions")
def api_actions(request: Request, limit: int = 200):
    user = _user(request)
    if auth.cluster_wide(user, "operator"):
        return {"actions": actionlog.recent(limit=clamp_limit(limit))}
    return {"actions": actionlog.recent(limit=clamp_limit(limit),
                                        keep=lambda e: _action_visible(user, e))}


@app.get("/api/actions/export")
def api_actions_export(request: Request):
    user = _user(request)
    everything = auth.cluster_wide(user, "operator")

    def lines():
        for line in actionlog.iter_jsonl():
            if everything or _action_visible(user, json.loads(line)):
                yield line + "\n"
    return StreamingResponse(lines(), media_type="application/x-ndjson", headers={
        "Content-Disposition": "attachment; filename=tifera-actions.jsonl"})


# -- snippets ------------------------------------------------------------

@app.get("/api/snippets")
def snippets_list():
    return {"snippets": snippet_store.list()}


@app.post("/api/snippets")
async def snippets_add(request: Request):
    data = await _json(request)
    if not data.get("name") or not data.get("command"):
        raise HTTPException(400, "name and command are required")
    return await asyncio.to_thread(snippet_store.add, data["name"], data["command"])


@app.delete("/api/snippets/{snippet_id}")
def snippets_delete(snippet_id: int):
    snippet_store.delete(snippet_id)
    return {"status": "deleted"}


# -- runbooks ---------------------------------------------------------------

@app.get("/api/runbooks")
def runbooks_list(tag: str = ""):
    return {"runbooks": runbook_store.list(tag)}


async def _runbook_save(request: Request, runbook_id: int | None):
    data = await _json(request)
    user = _user(request).get("username", "")
    try:
        rb = await asyncio.to_thread(runbook_store.save, data, user, runbook_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except KeyError:
        raise HTTPException(status_code=404, detail="no such runbook") from None
    actionlog.record("runbook_save", **_client_of(request),
                     detail=json.dumps({"id": rb["id"], "title": rb["title"]}))
    return rb


@app.post("/api/runbooks")
async def runbooks_add(request: Request):
    return await _runbook_save(request, None)


@app.put("/api/runbooks/{runbook_id}")
async def runbooks_update(runbook_id: int, request: Request):
    return await _runbook_save(request, runbook_id)


@app.delete("/api/runbooks/{runbook_id}")
def runbooks_delete(runbook_id: int, request: Request):
    if not runbook_store.delete(runbook_id):
        raise HTTPException(status_code=404, detail="no such runbook")
    actionlog.record("runbook_delete", **_client_of(request),
                     detail=json.dumps({"id": runbook_id}))
    return {"status": "deleted"}


# -- /ws/events: server-pushed inventory, presence, metrics, rbac deltas ----------

def _view_for(user: dict, msg: dict, cache: dict | None = None) -> dict | None:
    """One subscriber's view of a broadcast. Namespaces the user cannot see
    are dropped entirely. Where they are only a viewer they see that shells
    exist (badge counts), not who holds them or their session IDs, and never
    which files are open in an editor."""
    if cache is None:
        cache = {}

    def role_in(ns: str) -> str | None:
        if ns not in cache:
            cache[ns] = auth.effective_role(user, ns)
        return cache[ns]

    def presence_view(target: str, sessions: list) -> list | None:
        role = role_in(target.partition("/")[0])
        if role is None:
            return None
        return sessions if role != "viewer" else [{"target": target} for _ in sessions]

    kind = msg.get("type")
    if kind == "editor":
        return msg if role_in(msg.get("target", "").partition("/")[0]) not in (None, "viewer") \
            else None
    if kind == "presence":
        sessions = presence_view(msg["target"], msg.get("sessions", ()))
        return None if sessions is None else {**msg, "sessions": sessions}
    if kind == "pod":
        return msg if role_in((msg.get("pod") or {}).get("namespace", "")) else None
    if kind == "metrics":
        return _metrics_view(user, msg)
    if kind in ("hello", "snapshot"):
        out = {**msg, "pods": [p for p in msg.get("pods") or () if role_in(p["namespace"])]}
        if kind == "hello":
            out["presence"] = {t: v for t, lst in (msg.get("presence") or {}).items()
                               if (v := presence_view(t, lst)) is not None}
            out["metrics"] = _metrics_view(user, msg.get("metrics") or {})
        return out
    return msg


def _scrub_for_viewer(msg: dict) -> dict | None:
    return _view_for({"username": "", "role": "viewer"}, msg)


def _unfiltered(user: dict) -> bool:
    """Cluster-wide operators and admins without grants see broadcasts as-is."""
    return auth.cluster_wide(user, "operator") and not user.get("grants")


def _hello() -> dict:
    return {
        "type": "hello",
        "identity": _identity(),
        "pods": inventory.snapshot(),
        "presence": presence.snapshot(),
        "metrics": metrics_poller.latest(),
        "rbacMissing": app.state.rbac_missing,
    }


@app.websocket("/ws/events")
async def ws_events(ws: WebSocket):
    if not _origin_ok(ws):
        await ws.close(code=4403)
        return
    user = _ws_user(ws, "viewer")
    if user is None:
        await ws.close(code=4401)
        return
    await ws.accept()
    client_id = ws.query_params.get("clientId", "")
    counts: dict = app.state.event_clients
    if client_id:
        counts[client_id] = counts.get(client_id, 0) + 1
    q = broadcaster.subscribe()
    holder = {"user": user}
    watcher = asyncio.create_task(_revocation_watch(
        ws, ws.cookies.get(cfg.SESSION_COOKIE), lambda u: _allowed(u, "viewer"), holder))
    seen_user, cache = None, {}
    try:
        msg = _hello()
        while True:
            if msg is RESYNC or msg.get("type") == RESYNC["type"]:
                msg = {**_hello(), "resync": True}   # fell behind: start over
            current = holder["user"]
            if current is not seen_user:
                seen_user, cache = current, {}    # grants may have changed
            out = msg if _unfiltered(current) else _view_for(current, msg, cache)
            if out is not None:
                await ws.send_json(out)
            msg = await q.get()
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        watcher.cancel()
        broadcaster.unsubscribe(q)
        if client_id:
            counts[client_id] = counts.get(client_id, 1) - 1
            if counts[client_id] <= 0:
                counts.pop(client_id, None)
                editors.drop_client(client_id)  # clear their editor warnings


async def _pump_to_browser(ws: WebSocket, outbox: Outbox, end_message) -> None:
    """Forward an Outbox to the browser; release budget as chunks are sent."""
    try:
        while True:
            item = await outbox.get()
            if item is None:
                if end_message is not None:
                    await ws.send_json(end_message())
                await ws.close()
                return
            if item is OVERFLOW:
                await ws.close(code=4408, reason="output backlog exceeded")
                return
            await ws.send_bytes(item)
            outbox.done(item)
    except Exception:  # noqa: BLE001 - browser went away mid-send
        pass


# -- /ws/terminal: one console tab = one PTY session ----------------

@app.websocket("/ws/terminal/{namespace}/{pod}/{container}")
async def ws_terminal(ws: WebSocket, namespace: str, pod: str, container: str):
    """Binary frames carry terminal bytes both ways; text frames carry JSON
    control messages: in {"type":"resize"|"close"|"share"}, out {"type":
    "ready"|"error"|"exit"}. Query: clientId, shell, sessionId (reattach
    within the reconnect grace - own sessions only), join (attach to a
    session its owner has shared, feature 1)."""
    if not _origin_ok(ws):
        await ws.close(code=4403)
        return
    user = _ws_user(ws, "operator", namespace)
    if user is None:
        await ws.close(code=4401)
        return
    await ws.accept()
    p = ws.query_params
    username = user["username"]
    client_id = p.get("clientId", "")
    client_ip = _client_ip(ws)

    async def fail(error: str, **extra) -> None:
        await ws.send_json({"type": "error", "error": error, **extra})
        await ws.close()

    joined = False
    if join_id := p.get("join"):
        session = sessions.get_joinable(join_id, username)
        if session is None:
            await fail("that shared session is no longer available")
            return
        joined = session.owner != username
    elif reattach_id := p.get("sessionId"):
        session = sessions.get(reattach_id, username)
        if session is None:
            await fail("session expired or not yours - open a new one")
            return
    else:
        session = None

    # The guard checks the pod actually being attached to (a join names its
    # session, not the URL's target).
    guard_ns, guard_pod = (session.namespace, session.pod) if session else (namespace, pod)
    if not auth.role_at_least(user, guard_ns, "operator"):
        await fail(f"no operator access to namespace {guard_ns!r}")
        return
    if not _is_admin(user) and await asyncio.to_thread(_protected_pod, guard_ns, guard_pod):
        await fail(_PROTECTED_DETAIL)
        return

    if session is None:
        try:
            session = await asyncio.to_thread(
                sessions.create, namespace, pod, container,
                owner=username, client_id=client_id, client_ip=client_ip,
                shell=nodeshell.COMMAND if nodeshell.is_node_shell(namespace, pod)
                else p.get("shell"))
        except ShellNotFound as exc:
            await fail(str(exc), shellNotFound=True)
            return
        except SessionLimit as exc:
            await fail(str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - pod gone, RBAC, ...
            log.info("terminal exec into %s/%s/%s failed: %s", namespace, pod, container, exc)
            await fail(f"could not open a shell: {describe_exec_error(exc)}")
            return
    elif joined:
        actionlog.record(
            "shell_join", client_id=client_id, client_name=username, client_ip=client_ip,
            namespace=session.namespace, pod=session.pod, container=session.container,
            detail=json.dumps({"sessionId": session.id, "owner": session.owner}))

    # Tell the joining client who already has a shell here; the
    # existing clients learn about this session from the presence broadcast.
    await ws.send_json({
        "type": "ready",
        "sessionId": session.id,
        "shell": session.shell,
        "target": session.target,
        "others": presence.others_on(session.target, username),
        "shared": session.shared,
        "joined": joined,
        "owner": session.owner,
    })

    # Overflow mode: one slow browser must not stall a shared PTY. Past the
    # backlog budget it is disconnected and reattaches with the replay.
    outbox = Outbox(asyncio.get_running_loop(), max_bytes=cfg.WS_BACKLOG_BYTES, block=False)
    handle, replay = session.attach(outbox.put)
    if replay:
        await ws.send_bytes(replay)

    forward = asyncio.create_task(_pump_to_browser(
        ws, outbox, lambda: {"type": "exit", "message": session.exit_message}))
    watcher = asyncio.create_task(_revocation_watch(
        ws, ws.cookies.get(cfg.SESSION_COOKIE),
        lambda u: auth.role_at_least(u, guard_ns, "operator")))
    try:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            if (data := msg.get("bytes")) is not None:
                await asyncio.to_thread(session.write_stdin, data)
            elif (text := msg.get("text")) is not None:
                try:
                    ctrl = json.loads(text)
                    if ctrl.get("type") == "resize":
                        await asyncio.to_thread(session.resize,
                                                int(ctrl["cols"]), int(ctrl["rows"]))
                    elif ctrl.get("type") == "close":
                        session.close("closed by client")
                    elif ctrl.get("type") == "share" and not joined:
                        # Only the owner may toggle sharing (feature 1).
                        session.set_shared(bool(ctrl.get("on")), by=username)
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        forward.cancel()
        watcher.cancel()
        outbox.close()
        if not session.closed.is_set():
            session.detach(handle)  # keep the PTY for reconnect / collaborators


# -- /ws/kubectl: in-cluster kubectl console (Rancher-style) ----------------

@app.websocket("/ws/kubectl")
async def ws_kubectl(ws: WebSocket):
    """Interactive shell in TifEra's own container (kubectl authenticates as
    TifEra's ServiceAccount, so it requires KUBECTL_MIN_ROLE - admin by
    default). Binary frames both ways; JSON control in
    {"type":"resize"|"close"}. The shell is killed on disconnect (no
    reattach). Query: clientId, cols, rows."""
    if not _origin_ok(ws):
        await ws.close(code=4403)
        return
    user = _ws_user(ws, cfg.KUBECTL_MIN_ROLE, cluster=True)
    if user is None:
        await ws.close(code=4401)
        return
    await ws.accept()
    p = ws.query_params
    ok, why = kubeshell.available()
    if not ok:
        await ws.send_json({"type": "error", "error": f"kubectl console unavailable: {why}"})
        await ws.close()
        return

    # Block mode: a single consumer, so a slow browser simply slows the PTY.
    outbox = Outbox(asyncio.get_running_loop(), max_bytes=cfg.WS_BACKLOG_BYTES, block=True)
    try:
        shell = await asyncio.to_thread(
            kubeshell.shells.create, outbox.put,
            owner=user["username"], client_id=p.get("clientId", ""),
            client_ip=_client_ip(ws),
            cols=int(p.get("cols", "80") or 80), rows=int(p.get("rows", "24") or 24))
    except Exception as exc:  # noqa: BLE001 - ConsoleLimit, spawn failure
        await ws.send_json({"type": "error", "error": f"cannot start kubectl console: {exc}"})
        await ws.close()
        return

    await ws.send_json({"type": "ready", "sessionId": shell.id})

    forward = asyncio.create_task(_pump_to_browser(
        ws, outbox, lambda: {"type": "exit", "message": shell.exit_message}))
    watcher = asyncio.create_task(_revocation_watch(
        ws, ws.cookies.get(cfg.SESSION_COOKIE),
        lambda u: auth.cluster_wide(u, cfg.KUBECTL_MIN_ROLE)))
    try:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            if (data := msg.get("bytes")) is not None:
                await asyncio.to_thread(shell.write_stdin, data)
            elif (text := msg.get("text")) is not None:
                try:
                    ctrl = json.loads(text)
                    if ctrl.get("type") == "resize":
                        await asyncio.to_thread(shell.resize,
                                                int(ctrl["cols"]), int(ctrl["rows"]))
                    elif ctrl.get("type") == "close":
                        shell.close("closed by client")
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        forward.cancel()
        watcher.cancel()
        outbox.close()
        shell.close("console disconnected")


# -- /ws/logs: live-follow and previous-instance logs ----------------------

@app.websocket("/ws/logs/{namespace}/{pod}/{container}")
async def ws_logs(ws: WebSocket, namespace: str, pod: str, container: str):
    """Binary frames carry raw log chunks. Query: follow (default 1),
    tailLines (default 500), previous, timestamps."""
    if not _origin_ok(ws):
        await ws.close(code=4403)
        return
    user = _ws_user(ws, "operator", namespace)
    if user is None:
        await ws.close(code=4401)
        return
    await ws.accept()
    if not _is_admin(user) and await asyncio.to_thread(_protected_pod, namespace, pod):
        await ws.send_json({"type": "error", "error": _PROTECTED_DETAIL})
        await ws.close()
        return
    p = ws.query_params
    # Block mode: backpressure on the log stream instead of buffering it.
    outbox = Outbox(asyncio.get_running_loop(), max_bytes=cfg.WS_BACKLOG_BYTES, block=True)

    try:
        logstream = await asyncio.to_thread(
            LogStream, namespace, pod, container, sink=outbox.put,
            follow=p.get("follow", "1") not in ("0", "false"),
            tail_lines=int(p.get("tailLines", "500")),
            previous=p.get("previous") in ("1", "true"),
            timestamps=p.get("timestamps") in ("1", "true"))
    except Exception as exc:  # noqa: BLE001
        await ws.send_json({"type": "error", "error": describe_log_error(exc)})
        await ws.close()
        return

    forward = asyncio.create_task(_pump_to_browser(ws, outbox, lambda: {"type": "eof"}))
    watcher = asyncio.create_task(_revocation_watch(
        ws, ws.cookies.get(cfg.SESSION_COOKIE),
        lambda u: auth.role_at_least(u, namespace, "operator")))
    try:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        forward.cancel()
        watcher.cancel()
        outbox.close()        # release a pump thread blocked on backpressure
        logstream.close()


# -- static frontend bundle --------------------------------------------------------

# Python 3.12's table has no .woff2 (and slim images ship no /etc/mime.types),
# so the vendored fonts would otherwise go out as text/plain.
mimetypes.add_type("font/woff2", ".woff2")

if os.path.isdir(cfg.STATIC_DIR):
    app.mount("/", StaticFiles(directory=cfg.STATIC_DIR, html=True), name="console")
else:
    @app.get("/")
    def index():
        return {"app": "TifEra", "version": __version__,
                "note": "frontend bundle not present; API and WebSockets are live"}
