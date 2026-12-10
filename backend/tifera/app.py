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
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from kubernetes import client as k8s
from kubernetes.client import ApiClient

from . import __version__, auth, debug, fsops, incluster, kubeshell, recordings, resources, topology
from . import config as cfg
from .actionlog import actionlog, clamp_limit
from .auth import ROLE_LEVEL
from .broadcast import RESYNC, broadcaster
from .incluster import rbac_self_check
from .inventory import inventory
from .logs import LogStream
from .metrics import metrics_poller
from .presence import editors, presence, target_key
from .resources import resource_index
from .snippets import snippet_store
from .terminal import SessionLimit, ShellNotFound, sessions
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
    app.state.rbac_missing = None  # None = check still running
    app.state.event_clients = {}   # clientId -> open events-WS count
    _start_auth_loader()
    actionlog.open()
    snippet_store.open()
    inventory.start()
    sessions.start()
    kubeshell.shells.start()
    metrics_poller.start()
    threading.Thread(target=_run_rbac_check, args=(app,),
                     name="rbac-check", daemon=True).start()
    yield
    inventory.stop()
    metrics_poller.stop()
    sessions.stop()
    sessions.close_all("backend shutting down")
    kubeshell.shells.stop()
    kubeshell.shells.close_all("backend shutting down")
    snippet_store.close()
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
               "/api/auth/viewer", "/api/auth/logout"}
# GET paths a viewer may reach (Secret data is additionally filtered per-role
# inside the resources/describe/topology handlers).
_VIEWER_GET = {"/api/pods", "/api/metrics", "/api/metrics/history",
               "/api/topology", "/api/events", "/api/config", "/api/resources"}
_VIEWER_POST = {"/api/auth/signout-all"}


def _min_role(method: str, path: str) -> str:
    if path.startswith("/api/auth/users"):
        return "admin"
    if method == "GET" and (path in _VIEWER_GET or path.startswith("/api/describe/")):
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
    if ROLE_LEVEL[user["role"]] < ROLE_LEVEL[_min_role(request.method, path)]:
        return JSONResponse({"detail": "insufficient role"}, status_code=403)
    return await call_next(request)


def _set_session(resp: JSONResponse, username: str, role: str) -> None:
    try:
        token = auth.store.make_token(username, role)
    except auth.AuthUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    resp.set_cookie(cfg.SESSION_COOKIE, token,
                    max_age=cfg.SESSION_TTL_SECONDS, httponly=True,
                    samesite="strict", path="/")


def _ws_user(ws: WebSocket, min_role: str) -> dict | None:
    user = auth.store.verify_token(ws.cookies.get(cfg.SESSION_COOKIE))
    if user is None or ROLE_LEVEL[user["role"]] < ROLE_LEVEL[min_role]:
        return None
    return user


def _user(request: Request) -> dict:
    return getattr(request.state, "user", None) or {}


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
    if pod == cfg.POD_NAME:
        return True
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


async def _revocation_watch(ws: WebSocket, token: str | None, min_role: str) -> None:
    """Long-lived sockets outlive the request that authorized them: re-check
    the session periodically so revoking a user, changing their role or
    password, or signing them out also drops their open consoles."""
    while True:
        await asyncio.sleep(_REVOCATION_CHECK_SECONDS)
        user = auth.store.verify_token(token)
        if user is None or ROLE_LEVEL[user["role"]] < ROLE_LEVEL[min_role]:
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
    }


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
    _set_session(resp, username, "admin")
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
    _set_session(resp, user["username"], user["role"])
    return resp


@app.post("/api/auth/viewer")
async def auth_viewer():
    """Anonymous "continue as viewer" - only when TIFERA_ANONYMOUS_VIEWER is
    on. The token carries no username so it can never collide with (or hide
    the removal of) a real named account that has the viewer role."""
    if not cfg.ANONYMOUS_VIEWER:
        raise HTTPException(status_code=403,
                            detail="anonymous viewer access is disabled - sign in")
    resp = JSONResponse({"user": {"username": "viewer", "role": "viewer",
                                  "anonymous": True}})
    _set_session(resp, "", "viewer")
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
                      action="user_add", detail={"user": username, "role": role})
    return {"status": "created"}


@app.patch("/api/auth/users/{username}")
async def users_update(username: str, request: Request):
    d = await _json(request)
    if d.get("role"):
        await _user_admin(request, auth.store.set_role, username, d["role"],
                          action="user_role", detail={"user": username, "role": d["role"]})
    if d.get("password"):
        await _user_admin(request, auth.store.set_password, username, d["password"],
                          action="user_password", detail={"user": username})
    resp = JSONResponse({"status": "updated"})
    me = _user(request)
    if me.get("username") == username and (d.get("password") or d.get("role")):
        # Changing your own password/role revoked your current token.
        rec = next((u for u in auth.store.list_users() if u["username"] == username), None)
        if rec:
            _set_session(resp, username, rec["role"])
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
    ]
    return PlainTextResponse("\n".join(lines) + "\n",
                             media_type="text/plain; version=0.0.4; charset=utf-8")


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
        "kubectlAllowed": ROLE_LEVEL.get(user.get("role"), 0) >= ROLE_LEVEL[cfg.KUBECTL_MIN_ROLE],
        "anonymousViewer": cfg.ANONYMOUS_VIEWER,
    }


# -- inventory, metrics, topology, events -------------------------------------

@app.get("/api/pods")
def api_pods():
    return {"pods": inventory.snapshot()}


@app.get("/api/metrics")
def api_metrics():
    return metrics_poller.latest()


@app.get("/api/metrics/history")
def api_metrics_history(target: str):
    # target = "ns/pod/container"; samples are [ts, cpu_millicores, mem_bytes]
    return {"target": target, "samples": metrics_poller.history(target)}


@app.get("/api/topology")
def api_topology(request: Request, namespace: str = "", mounts: int = 0):
    # No namespace -> the per-namespace overview; with one -> its graph.
    try:
        if namespace:
            return topology.graph(namespace, include_mounts=bool(mounts),
                                  include_secrets=_user(request).get("role") != "viewer")
        return topology.summary()
    except k8s.ApiException as exc:
        raise HTTPException(status_code=502,
                            detail=f"K8s API error: {exc.reason} (HTTP {exc.status})") from None


@app.get("/api/resources")
def api_resources(request: Request):
    """Cached name index of non-pod resources for the command palette.
    Viewers never see Secrets (not even names)."""
    items = resource_index.list()
    if _user(request).get("role") == "viewer":
        items = [r for r in items if r["kind"] != "Secret"]
    return {"resources": items}


@app.get("/api/describe/{kind}/{namespace}/{name}")
def api_describe(kind: str, namespace: str, name: str, request: Request):
    """Read-only YAML for a resource. Secret values are always masked
    (last-applied annotation included); viewers cannot describe Secrets at
    all and get ConfigMap data and container env values redacted."""
    viewer = _user(request).get("role") == "viewer"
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
    data = resources.redact_for_viewer(data) if viewer else resources.mask_secret(data)
    editable = resources.writable(kind) and not viewer
    return PlainTextResponse(
        yaml.safe_dump(data, sort_keys=False), media_type="text/yaml",
        headers={"X-Tifera-Editable": "1" if editable else "0"})


@app.put("/api/describe/{kind}/{namespace}/{name}")
async def api_apply(kind: str, namespace: str, name: str, request: Request):
    """Apply edited YAML (feature 5). Full replace via the update verb; bounded
    by RBAC. Secrets/Pods are not editable here."""
    if not resources.writable(kind):
        raise HTTPException(status_code=400, detail=f"{kind} is not editable from the console")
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
    return _is_admin(user) or recordings.target_namespace(title) != cfg.NAMESPACE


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


@app.get("/api/events")
def api_events(namespace: str = "", name: str = ""):
    """Events feed per namespace/pod (newest first)."""
    key = (namespace, name)
    now = time.monotonic()
    with _events_lock:
        hit = _events_cache.get(key)
        if hit and now - hit[0] < _EVENTS_TTL:
            return {"events": hit[1]}
    try:
        events = _collect_events(namespace, name)
    except k8s.ApiException as exc:
        raise HTTPException(status_code=502,
                            detail=f"K8s API error: {exc.reason} (HTTP {exc.status})") from None
    with _events_lock:
        if len(_events_cache) > 64:
            _events_cache.clear()
        _events_cache[key] = (now, events)
    return {"events": events}


# -- quick actions ----------------------------------------------------

@app.delete("/api/pods/{namespace}/{pod}")
def api_pod_delete(namespace: str, pod: str, request: Request):
    """Restart = delete and let the controller reschedule. The frontend adds
    the extra self-termination confirmation for TifEra's own pod."""
    v1 = k8s.CoreV1Api()
    try:
        v1.delete_namespaced_pod(pod, namespace)
    except k8s.ApiException as exc:
        raise HTTPException(status_code=502,
                            detail=f"delete failed: {exc.reason} (HTTP {exc.status})") from None
    actionlog.record("pod_restart", namespace=namespace, pod=pod, **_client_of(request))
    return {"status": "deleted"}


@app.get("/api/pods/{namespace}/{pod}/yaml")
def api_pod_yaml(namespace: str, pod: str):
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
    _check_pod_access(_user(request), namespace, pod)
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
    _check_pod_access(_user(request), namespace, pod)
    return {"path": path, "entries": _fs(fsops.list_dir, namespace, pod, container, path)}


@app.get("/api/fs/{namespace}/{pod}/{container}/file")
def fs_read(namespace: str, pod: str, container: str, path: str, request: Request):
    _check_pod_access(_user(request), namespace, pod)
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
    await asyncio.to_thread(_check_pod_access, _user(request), namespace, pod)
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
    user = _user(request)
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
    _check_pod_access(_user(request), namespace, pod)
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
    await asyncio.to_thread(_check_pod_access, _user(request), namespace, pod)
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
    _check_pod_access(_user(request), namespace, pod)
    return {"filesystems": _fs(fsops.disk_usage, namespace, pod, container)}


# -- editor presence --------------------------------------------------

@app.post("/api/editor")
async def api_editor(request: Request):
    data = await _json(request)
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
def api_logs(namespace: str, pod: str, container: str,
             tailLines: int = 0, previous: int = 0, sinceSeconds: int = 0,
             timestamps: int = 0):
    """Download logs with tail/time-range selection. Streamed: a full log
    can be gigabytes, far beyond the pod's memory limit."""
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
                            detail=exc.reason) from None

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

@app.get("/api/actions")
def api_actions(limit: int = 200):
    return {"actions": actionlog.recent(limit=clamp_limit(limit))}


@app.get("/api/actions/export")
def api_actions_export():
    def lines():
        for line in actionlog.iter_jsonl():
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


# -- /ws/events: server-pushed inventory, presence, metrics, rbac deltas ----------

def _scrub_for_viewer(msg: dict) -> dict | None:
    """Viewers see that shells exist (badge counts), not who holds them or
    their session IDs, and never which files are open in an editor."""
    kind = msg.get("type")
    if kind == "editor":
        return None
    if kind == "presence":
        return {**msg, "sessions": [{"target": msg["target"]} for _ in msg.get("sessions", ())]}
    if kind == "hello":
        return {**msg, "presence": {t: [{"target": t} for _ in lst]
                                    for t, lst in (msg.get("presence") or {}).items()}}
    return msg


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
    viewer = user["role"] == "viewer"
    client_id = ws.query_params.get("clientId", "")
    counts: dict = app.state.event_clients
    if client_id:
        counts[client_id] = counts.get(client_id, 0) + 1
    q = broadcaster.subscribe()
    watcher = asyncio.create_task(
        _revocation_watch(ws, ws.cookies.get(cfg.SESSION_COOKIE), "viewer"))
    try:
        msg = _hello()
        while True:
            if msg is RESYNC or msg.get("type") == RESYNC["type"]:
                msg = {**_hello(), "resync": True}   # fell behind: start over
            out = _scrub_for_viewer(msg) if viewer else msg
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
    user = _ws_user(ws, "operator")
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
    if not _is_admin(user) and await asyncio.to_thread(_protected_pod, guard_ns, guard_pod):
        await fail(_PROTECTED_DETAIL)
        return

    if session is None:
        try:
            session = await asyncio.to_thread(
                sessions.create, namespace, pod, container,
                owner=username, client_id=client_id, client_ip=client_ip,
                shell=p.get("shell"))
        except ShellNotFound as exc:
            await fail(str(exc), shellNotFound=True)
            return
        except SessionLimit as exc:
            await fail(str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - pod gone, RBAC, ...
            await fail(f"exec failed: {exc}")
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
    watcher = asyncio.create_task(
        _revocation_watch(ws, ws.cookies.get(cfg.SESSION_COOKIE), "operator"))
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
    user = _ws_user(ws, cfg.KUBECTL_MIN_ROLE)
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
    watcher = asyncio.create_task(
        _revocation_watch(ws, ws.cookies.get(cfg.SESSION_COOKIE), cfg.KUBECTL_MIN_ROLE))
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
    if _ws_user(ws, "operator") is None:
        await ws.close(code=4401)
        return
    await ws.accept()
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
        await ws.send_json({"type": "error", "error": f"cannot read logs: {exc}"})
        await ws.close()
        return

    forward = asyncio.create_task(_pump_to_browser(ws, outbox, lambda: {"type": "eof"}))
    watcher = asyncio.create_task(
        _revocation_watch(ws, ws.cookies.get(cfg.SESSION_COOKIE), "operator"))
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
