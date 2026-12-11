"""Runtime configuration.

Everything comes from the pod environment (Downward API env vars in the
manifest) or defaults. There is deliberately no kubeconfig and no API-server
URL override - the in-cluster invariant. Authentication is configured here
(which Secret holds the user table, session lifetime, whether anonymous
viewers are allowed), but it cannot be switched off.
"""

import os


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, str(default)))


def _flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


SA_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"
SA_TOKEN_PATH = os.path.join(SA_DIR, "token")
SA_CA_PATH = os.path.join(SA_DIR, "ca.crt")

# Downward API identity
NAMESPACE = os.environ.get("TIFERA_NAMESPACE", "")
POD_NAME = os.environ.get("TIFERA_POD_NAME", "")
NODE_NAME = os.environ.get("TIFERA_NODE_NAME", "")

# Named LISTEN_PORT (not TIFERA_PORT) on purpose: a Service called "tifera"
# makes kubelet inject TIFERA_PORT=tcp://<ip>:<port> as a legacy service link.
LISTEN_PORT = _int("TIFERA_LISTEN_PORT", 8080)
DATA_DIR = os.environ.get("TIFERA_DATA_DIR", "/data")

# Worker threads for blocking work (k8s calls, exec streams, downloads).
# Sized independently of os.cpu_count(), which reports the node's CPUs, not
# the pod's limit.
THREADPOOL_SIZE = _int("TIFERA_THREADPOOL", 100)

# Proxies (IPs or CIDRs, comma-separated) whose X-Forwarded-For is believed.
# Behind an Ingress every request comes from the ingress pod; without this the
# action log and the per-IP sign-in throttle see that pod, not the client.
# Empty keeps uvicorn's default (127.0.0.1 only). Never "*" on a reachable port.
TRUSTED_PROXIES = os.environ.get("TIFERA_TRUSTED_PROXIES", "").strip()

# Terminal behaviour
IDLE_TIMEOUT_SECONDS = _int("TIFERA_IDLE_TIMEOUT", 30 * 60)
# Grace ≤ 10 s so presence clears promptly after a drop.
RECONNECT_GRACE_SECONDS = _int("TIFERA_RECONNECT_GRACE", 10)
# Scrollback kept per session for reattach replay, bounded in bytes (a chunk
# count says nothing about memory: one chunk can be hundreds of KB).
REPLAY_BYTES = _int("TIFERA_REPLAY_BYTES", 2 * 1024 * 1024)
# Output buffered for one slow browser connection before TifEra stops
# queueing: terminals are disconnected (the client reattaches and replays),
# kubectl consoles and log streams are paused (backpressure).
WS_BACKLOG_BYTES = _int("TIFERA_WS_BACKLOG_BYTES", 8 * 1024 * 1024)
SHELL_CANDIDATES = ("bash", "sh", "ash")
MAX_SESSIONS_PER_USER = _int("TIFERA_MAX_SESSIONS_PER_USER", 32)
MAX_KUBECTL_PER_USER = _int("TIFERA_MAX_KUBECTL_PER_USER", 4)

# The kubectl console is a shell in TifEra's own container running as its
# ServiceAccount - whoever uses it can read every Secret that account can
# (including TifEra's own auth Secret). Admin-only unless explicitly lowered.
KUBECTL_MIN_ROLE = os.environ.get("TIFERA_KUBECTL_MIN_ROLE", "admin").strip().lower()
if KUBECTL_MIN_ROLE not in ("operator", "admin"):
    raise ValueError("TIFERA_KUBECTL_MIN_ROLE must be 'operator' or 'admin'")

# Metrics polling
METRICS_INTERVAL_SECONDS = _int("TIFERA_METRICS_INTERVAL", 15)

# File transfer / editor
MAX_UPLOAD_BYTES = _int("TIFERA_MAX_UPLOAD", 2 * 1024**3)
# Per-request cap; the browser sends 8 MiB chunks. Each chunk is held in
# memory while it is piped into the container.
UPLOAD_CHUNK_LIMIT = _int("TIFERA_UPLOAD_CHUNK_LIMIT", 16 * 1024 * 1024)
EDIT_MAX_BYTES = _int("TIFERA_EDIT_MAX", 1024 * 1024)

# Ephemeral debug containers for shell-less targets
DEBUG_IMAGE = os.environ.get("TIFERA_DEBUG_IMAGE", "busybox:1.36")

# Optional terminal session recording (.cast files)
RECORD_SESSIONS = _flag("TIFERA_RECORD_SESSIONS")
CAST_RETENTION_DAYS = _int("TIFERA_CAST_RETENTION_DAYS", 14)

# Action log retention (0 = keep forever; the PVC is small).
ACTIONLOG_RETENTION_DAYS = _int("TIFERA_ACTIONLOG_RETENTION_DAYS", 90)

# Authentication (multi-user; state stored in a managed k8s Secret)
AUTH_SECRET_NAME = os.environ.get("TIFERA_AUTH_SECRET", "tifera-auth")
SESSION_TTL_SECONDS = _int("TIFERA_SESSION_TTL", 12 * 3600)
SESSION_COOKIE = "tifera_session"
# List Secret names in the palette. Needs cluster-wide get/list on secrets,
# which RBAC cannot narrow to names - it is read access to every value.
# Helm rbac.allowSecrets=false grants no Secret access and sets this to 0.
LIST_SECRETS = _flag("TIFERA_LIST_SECRETS", True)
# "Continue as Viewer" without an account. Off by default: viewers can read
# workload specs, and anyone who can reach the Service could use it.
ANONYMOUS_VIEWER = _flag("TIFERA_ANONYMOUS_VIEWER")

# Single sign-on (OpenID Connect): on when issuer and client ID are set.
OIDC_ISSUER = os.environ.get("TIFERA_OIDC_ISSUER", "").strip()
OIDC_CLIENT_ID = os.environ.get("TIFERA_OIDC_CLIENT_ID", "").strip()
OIDC_CLIENT_SECRET = os.environ.get("TIFERA_OIDC_CLIENT_SECRET", "")
# The callback URL registered at the identity provider. Unset = derived from
# the request's Host, which is wrong behind most proxies - set it there.
OIDC_REDIRECT_URL = os.environ.get("TIFERA_OIDC_REDIRECT_URL", "").strip()
OIDC_SCOPES = os.environ.get("TIFERA_OIDC_SCOPES", "openid profile email").strip()
OIDC_USERNAME_CLAIM = os.environ.get("TIFERA_OIDC_USERNAME_CLAIM", "preferred_username").strip()
OIDC_GROUPS_CLAIM = os.environ.get("TIFERA_OIDC_GROUPS_CLAIM", "groups").strip()
# "group=role" pairs; role is admin|operator|viewer or operator@ns / viewer@ns.
OIDC_ROLES = os.environ.get("TIFERA_OIDC_ROLES", "")
# Role for signed-in users whose groups match nothing ("" = no access).
OIDC_DEFAULT_ROLE = os.environ.get("TIFERA_OIDC_DEFAULT_ROLE", "").strip().lower()
OIDC_CA_FILE = os.environ.get("TIFERA_OIDC_CA_FILE", "").strip()
OIDC_LABEL = os.environ.get("TIFERA_OIDC_LABEL", "Single sign-on").strip()
OIDC_ALLOW_HTTP = _flag("TIFERA_OIDC_ALLOW_HTTP")   # plain-HTTP IdP, test clusters only

# Audit forwarding (copies of action-log entries; see audit.py).
AUDIT_STDOUT = _flag("TIFERA_AUDIT_STDOUT", True)
AUDIT_WEBHOOK_URL = os.environ.get("TIFERA_AUDIT_WEBHOOK_URL", "").strip()
AUDIT_WEBHOOK_FORMAT = os.environ.get("TIFERA_AUDIT_WEBHOOK_FORMAT", "json").strip().lower()
AUDIT_WEBHOOK_ACTIONS = os.environ.get("TIFERA_AUDIT_WEBHOOK_ACTIONS", "")

# Node shell: admin-only privileged pod on a node (see nodeshell.py). Off by
# default; Helm nodeShell.enabled also grants the pod-create RBAC it needs.
NODE_SHELL = _flag("TIFERA_NODE_SHELL")
NODE_SHELL_IMAGE = os.environ.get("TIFERA_NODE_SHELL_IMAGE", "busybox:1.36")

# Shown in the top bar and the tab title, and prefixed to webhook messages.
CLUSTER_NAME = os.environ.get("TIFERA_CLUSTER_NAME", "").strip()
# Other TifEra consoles for the switcher: "Name=https://url, Name2=https://url2".
OTHER_CONSOLES = os.environ.get("TIFERA_OTHER_CONSOLES", "")

# Static frontend bundle (baked into the image)
STATIC_DIR = os.environ.get(
    "TIFERA_STATIC_DIR",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static"),
)
