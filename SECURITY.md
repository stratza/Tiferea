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
| 0.3.x | yes |
| < 0.3 | no |

## Hardening checklist for operators

- Keep the Service `ClusterIP`; prefer `kubectl port-forward` for access, and
  front any wider exposure with a TLS proxy (cookies/passwords cross the wire).
- Use strong admin/user passwords; grant Operator sparingly, prefer Viewer.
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
