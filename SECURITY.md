# Security Policy

## The trust model, stated plainly

TifEra requires **login**, with role-based access enforced server-side:

- On first run an admin sets a username + password. It is hashed with
  `scrypt` and stored, together with the session-signing key, in a
  Kubernetes Secret (`tifera-auth`) that TifEra manages in its own
  namespace - nothing sensitive is written to disk.
- Sessions are stateless HMAC-signed tokens in an HttpOnly, SameSite=Strict
  cookie (12h default TTL).
- Roles: **Admin** (full access + user management), **Operator** (shells,
  files, logs, apply, restarts - except on TifEra's own pods and namespace),
  **Viewer** (read-only, non-sensitive: inventory, metrics, topology, events,
  non-Secret YAML with ConfigMap data and env values redacted - no shells,
  files, kubectl, logs, Secrets, apply/delete or the action log). Every
  sensitive endpoint and WebSocket checks the role; the UI gating is
  convenience, not the boundary.
- **TifEra's own ServiceAccount is admin territory.** It can read every
  Secret the ClusterRole allows, including `tifera-auth` (password hashes and
  the session-signing key). So the kubectl console, which runs as that
  account, requires Admin by default (`TIFERA_KUBECTL_MIN_ROLE`). Non-admins
  cannot open shells, file browsers or debug containers in pods that run as
  it, apply YAML in TifEra's namespace, or play back recordings from it.
  Lowering `TIFERA_KUBECTL_MIN_ROLE` to `operator` gives every operator that
  power.
- **Roles can be scoped to namespaces.** A user has a cluster-wide role plus
  optional grants (`payments → operator`, `team-* → viewer`); a grant only
  ever raises the role inside matching namespaces. A user marked
  *Only these namespaces* has no role anywhere else: the server drops other
  namespaces from pods, events, metrics, presence, topology, the palette
  index, recordings and the action log, and refuses cluster-wide surfaces
  (nodes, the kubectl console, cluster-scoped kinds in the resource browser).
  Admin is cluster-wide only. Every route and WebSocket checks the role *in
  the namespace it touches*, not the user's highest role.
- **Single sign-on (OIDC)** is optional. TifEra uses the authorization code
  flow with PKCE and a sealed, HMAC-signed state cookie; the ID token comes
  straight from the token endpoint over TLS and is checked for issuer,
  audience, expiry and nonce. Roles come from the IdP's groups claim at
  every sign-in (`TIFERA_OIDC_ROLES`); users matching no rule are refused
  unless `TIFERA_OIDC_DEFAULT_ROLE` is set. An SSO identity never takes over
  a local account of the same name, and SSO accounts have no password to
  change. Keep one local admin as break-glass.
- **Node shell** (`TIFERA_NODE_SHELL`, Helm `nodeShell.enabled`, **off by
  default**) gives admins root on a node: TifEra creates a privileged pod with
  the host's PID, network and IPC namespaces in its own namespace and enters
  the host with `nsenter`. That is full control of the node and everything
  scheduled on it. The pod mounts no ServiceAccount token, is admin-only like
  every pod in TifEra's namespace, is deleted by a reaper about five minutes
  after its last shell closes, and has a 4 h hard deadline. Enable it only if your
  admins would otherwise SSH to nodes.
- **Workload and node actions** (restart, scale, pause, roll back, run/suspend
  CronJobs; cordon, drain) need the matching role in the namespace (operator),
  or admin for nodes, and are written to the action log. TifEra's own
  namespace stays admin-only. The RBAC behind them can be dropped with
  `rbac.allowWorkloadActions` / `rbac.allowNodeActions`.
- **Audit forwarding.** Every action-log entry is also written to stdout as a
  JSON line (`TIFERA_AUDIT_STDOUT`) for your log pipeline, and can be POSTed
  to a webhook. Entries carry who, what and where, never file contents,
  commands typed or Secret values.
- Anonymous "Continue as Viewer" is **off** unless `TIFERA_ANONYMOUS_VIEWER=1`.
- Sessions are revocable: sign-out revokes the token. A password change,
  **Sign out everywhere** (account menu), a role change or removing the
  user invalidates all of that user's tokens. Open consoles notice within
  15 s and disconnect.
- Failed sign-ins are throttled per IP and per username. Password hashing
  runs off the event loop with bounded concurrency, and unknown usernames
  cost the same hash as real ones.
- Until the first admin is created, whoever opens the console can create it.
  Do that right after installing. A transient failure to read `tifera-auth`
  never reopens setup: sign-in answers 503 until the state is known.

Two boundaries still matter alongside login:

- **Network exposure.** The shipped Service is `ClusterIP`; reach it via
  `kubectl port-forward`. Switching to `NodePort`/`LoadBalancer` exposes the
  login page more widely - do it only behind network controls you trust,
  and consider the sample NetworkPolicy shipped with the manifests.
- **TLS.** Traffic is plain HTTP/WS - TifEra terminates no TLS. Because
  session cookies and passwords cross the wire, **put a TLS proxy in front
  for any exposure beyond local `port-forward`.** The session cookie is not
  marked `Secure` (so it works over plain-HTTP port-forward); terminate TLS
  at your proxy.

An operator with the cluster's ServiceAccount RBAC still bounds what any
logged-in user can ultimately do - TifEra never exceeds its own RBAC.

## What *is* a vulnerability

Reports are very welcome for anything that breaks the model above or the
in-cluster invariants, for example:

- Bypassing the in-cluster-only enforcement, or a non-admin extracting the
  ServiceAccount token (or `tifera-auth`) via any API/UI surface. The
  kubectl console at its configured role is the documented exception.
- Cross-site abuse from other pages an operator has open (CSP or WebSocket
  `Origin` check bypass).
- One client affecting another client's sessions (session isolation).
- A namespace-scoped user reading or changing anything outside their
  namespaces, or an operator reaching TifEra's own namespace.
- Signing in through OIDC as someone else, or as a local account.
- Secret *values* appearing anywhere in the UI or API.
- Privilege escalation beyond the documented ClusterRole.
- Server crash/denial triggered through normal console traffic.

## Reporting

Please report privately via
[GitHub Security Advisories](https://docs.github.com/en/code-security/security-advisories)
("Report a vulnerability" on the repository's Security tab). Please do not
open public issues for unpatched vulnerabilities.

## Supported versions

Only the latest released minor version is supported; please upgrade before
reporting an issue against an older one.

| Version | Supported |
|---|---|
| 0.5.x | yes |
| < 0.5 | no |

## Hardening checklist for operators

- Keep the Service `ClusterIP`; prefer `kubectl port-forward` for access, and
  front any wider exposure with a TLS proxy (cookies/passwords cross the wire).
- Use strong admin/user passwords; grant Operator sparingly, prefer Viewer,
  and prefer namespace grants over cluster-wide Operator. With SSO, map
  groups to the narrowest role and leave `sso.defaultRole` empty.
- Keep `nodeShell.enabled: false` unless you need it; when on, TifEra's
  namespace must admit privileged pods, so keep that namespace for TifEra
  alone.
- Drop `rbac.allowWorkloadActions` / `rbac.allowNodeActions` for a read-mostly
  console, and ship `TIFERA_AUDIT_*` to a store your operators cannot edit.
- Apply (and adapt) the sample NetworkPolicy shipped with the manifests.
- Review the ClusterRole; drop the `delete pods` rule (or set
  `rbac.allowPodDelete: false` in the Helm chart) if you don't want the
  restart quick-action.
- Cluster-wide `get/list secrets` exists only so the palette can list Secret
  *names*, but RBAC cannot grant "names only": it is read access to every
  Secret value. Set `rbac.allowSecrets: false` (or remove `secrets` from the
  manifest's ClusterRole and set `TIFERA_LIST_SECRETS=0`) if you don't need
  that.
- Keep `TIFERA_KUBECTL_MIN_ROLE=admin` and anonymous viewing off unless you
  have a reason to change them.
- The action log records the authenticated username for each action and
  keeps 90 days by default (`TIFERA_ACTIONLOG_RETENTION_DAYS`). Anyone who
  can write to the PVC or the database can alter it, so it supports
  coordination and review, not tamper-proof forensics.
- Enable session recording (`TIFERA_RECORD_SESSIONS=1`) if you need an
  audit trail of terminal activity.
