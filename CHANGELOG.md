# Changelog

All notable changes to TifEra are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project
adheres to [Semantic Versioning](https://semver.org/).

## [0.5.1] - 2026-12-11

### Fixed
- **Log errors were shown as raw API dumps.** Opening the logs of a
  container that has none yet (image pull failing, missing ConfigMap,
  volume not mounted), asking for the previous run of a container that never
  restarted, or naming a container that does not exist made the log
  WebSocket send `str(ApiException)`: the status, every response header and
  the JSON body. The download button saved `{"detail": "Bad Request"}` as
  the log file. Both now say what happened in a sentence, from the API
  server's message: "this container has not restarted, so there is no
  previous run to show; clear "Previous" to see the current log", "the
  container has not started yet: its image cannot be pulled", "the pod no
  longer exists", "needs pods/log". The log view writes it into the pane
  instead of a toast (a merged workload view can have several sources
  failing at once), and the download button checks first and explains a
  refusal instead of saving it.

### Security
- **The session cookie is marked `Secure` over HTTPS.** It was set without
  the flag, so behind a TLS-terminating proxy that redirects plain HTTP, the
  browser still sent the session in clear text on the first `http://`
  request. TifEra now sets `Secure` (on the OIDC flow cookie too) whenever
  the request arrived over HTTPS. Behind a proxy that needs
  `TIFERA_TRUSTED_PROXIES`, which is what lets TifEra trust the proxy's
  `X-Forwarded-Proto`.

## [0.5.0] - 2026-12-11

### Added
- **TifEra explains itself.** New users had to guess what an icon rail of
  15 unlabelled buttons led to, what a container chip did when clicked, and
  what their role allowed; feedback was "not self-explained, hard to
  navigate". Now:
  - the sidebar is labelled and grouped (Cluster, Observe, Tools, History),
    with Help and Settings at the bottom. Each entry describes its page on
    hover. "Collapse menu" turns it back into the icon rail (remembered;
    windows under 1280 px start collapsed). A group whose entries the role
    hides disappears with them;
  - every list page (Pods, Workloads, Nodes, Resources, Metrics, Topology,
    Events, Action log, Runbooks, Snippets, Recordings) opens with a
    one-line intro saying what it is for, dismissible per page; Help → Pages
    can bring them all back;
  - a help center opens on `?` or `F1`, from the sidebar or the account
    menu. It has five topics. *Start here* covers the everyday tasks, with
    buttons that open the right page. *Your access* says what the signed-in
    user's role and namespace grants allow and don't. The others are the
    pages, the keyboard shortcuts, and a Kubernetes glossary (cordon, drain,
    PodDisruptionBudget, CrashLoopBackOff, requests and limits...). Its
    buttons only offer what the user can open;
  - Home shows a first-visit welcome card with four starting points
    (search, what is broken, open a shell or, for viewers, watch usage,
    help), and the inventory a tip that clicking a container opens a shell.
    The account menu gains "What can I do here?".
- **Drain shows what it will do before doing it.** `POST
  /api/nodes/{name}/drain?dryRun=1` returns the plan (pods to evict, pods
  left in place and why) without cordoning or logging anything. The console
  shows it in the drain dialog, which needs the node name typed. Pods
  without a controller are listed apart with an "Also delete these pods"
  box, which sends `force=1`.
- **The inventory names each pod's controller** (`controller`:
  `"ReplicaSet/web-5bbd"`, or `""` for a bare pod), so the console can say
  what a restart leads to.
- **`TIFERA_TRUSTED_PROXIES`** (Helm `config.trustedProxies`): the ingress
  controller's pod IPs or CIDR whose `X-Forwarded-For` is trusted. See Fixed.

### Changed
- **Confirmations say what will happen.** All 24 browser `confirm()` and
  `prompt()` boxes became in-app dialogs. Before, they asked "delete user
  x?" or "Restart pod?" and were clicked through by reflex. Each dialog now
  states the consequence and whether it can be undone. Dangerous ones focus
  Cancel, not the action. What cannot be undone needs the name typed:
  deleting a user or a folder, draining, scaling to 0, deleting a pod
  nothing recreates, restarting TifEra's own pod. Prompts validate as you
  type: replicas must be a whole number from 0 to 1000, chmod modes must be
  octal or symbolic, and folder names cannot contain `/`. The roll-back
  dialog lists the images the workload goes back to. On objects managed by
  Argo CD, Flux or Helm, the GitOps warning is part of the same dialog
  instead of a second pop-up.
- **Restarting a pod says what replaces it.** "Its Deployment starts a
  fresh copy" for a managed pod. For a bare pod, "Delete crashy for good?",
  with the name typed, because nothing recreates it. Bulk restarts list the
  pods and call out the ones without a controller.
- **Tabs stay on one row.** The tab bar used to wrap into several rows.
  Now Home has a fixed chip in front and only the tabs scroll, with faded
  edges where more tabs are out of sight. The mouse wheel scrolls them.
  With two or more tabs a "Close all" button appears. Right-clicking a tab
  offers close, close others, close to the right and close all. Closing
  several tabs asks first when that ends live shells.
- **Errors read as sentences.** API failures map to plain messages: "Your
  session has ended. Sign in again.", "Not allowed: ...", "Too many
  attempts. Wait a minute...", "TifEra cannot be reached..."; Kubernetes
  errors read "Kubernetes: ...". Error toasts stay until closed (each has a
  ×), the same message is never stacked twice, and at most five show at
  once. A kind the resource browser cannot list now explains why, in place.
  When TifEra's ServiceAccount lacks the permission, it names the Helm
  `rbac.extraReadResources` rule to add.
- **Drain leaves pods without a controller alone unless forced.** Like
  `kubectl drain`, see Fixed. The message after a drain says how many such
  pods stayed. It stays on screen when some evictions were refused, and
  says to drain again once the replacements are running.

### Fixed
- **Draining a node deleted pods for good.** Drain evicted every pod that
  wasn't a DaemonSet, static or finished pod, including pods no controller
  manages. Nothing recreates those, so they were gone; on the test cluster
  6 of 7 such pods were lost. `kubectl drain` refuses this without
  `--force`, and TifEra's dialog did not mention it. Such pods are now
  skipped with the reason "not managed by a controller: evicting it deletes
  it for good". The drain dialog lists them and deletes them only when asked
  (`force=1`).
- **Operators could read TifEra's own logs and delete its pod.** TifEra's
  pods are admin-only by default because they hold its ServiceAccount
  token. Shells and files enforced that, but the log download, the live log
  WebSocket and pod deletion did not. Those logs include the usernames of
  failed sign-ins. All three now apply the same check: 403, and an error
  frame on the WebSocket.
- **Behind an ingress, every client had the ingress's IP.** Uvicorn only
  trusted `X-Forwarded-For` from 127.0.0.1, so the action log recorded the
  ingress pod for everyone. The per-IP sign-in limit (30 failures in 5
  minutes) then locked everyone out at once. Set `TIFERA_TRUSTED_PROXIES`
  to the ingress pods' CIDR to use the forwarded address. The load balancer
  must also keep the client IP, for example `externalTrafficPolicy: Local`
  on the ingress Service; with k3s's ServiceLB and the default policy every
  client is the ServiceLB address. A client-sent `X-Forwarded-For` is still
  overwritten by Traefik, as tested.
- **Turning node shell off left node-shell pods running.** The reaper only
  ran while the feature was on, so a privileged node-shell pod from before
  the switch could stay for up to 4 hours. It now always runs, and with the
  feature off it removes every node-shell pod at the next sweep. If it
  cannot delete one, it logs the `kubectl delete` command, once.
- **Opening a shell that fails showed a raw API dump.** A shell on a
  deleted pod printed the WebSocket handshake with every response header.
  The message is now a sentence. "The pod no longer exists" for a deleted
  pod. "That container does not exist" for a wrong container name. "The
  container is not running (still starting, or failing to start)" while an
  image pull fails. "The pod is still waiting for a node" for a Pending
  pod. "Needs pods/exec" when TifEra's ServiceAccount lacks it.

## [0.4.1] - 2026-12-11

A fix release from the first run on a live cluster (k3s 1.37, containerd 2.3).
**Upgrade if you use file uploads or the editor:** on containerd 2.x, 0.1.0
through 0.4.0 can save files truncated while reporting success.

### Fixed
- **Uploads and editor saves could be silently truncated.** A file write ran
  `sh -c "head -c <n> > file"`, so the shell exec'd `head` with its stdout on
  the file and the exec's stdout stream closed at once. On containerd 2.x
  (k3s 1.37, for example) the runtime then ends the session while stdin is
  still arriving. Files above roughly 200 KB were cut to a multiple of
  32/64 KiB while the API answered 200, and a 16 MiB upload chunk failed with
  a 500 (connection reset). Found on a live k3s cluster, where 0.1.0 through
  0.4.0 all lose data this way. The shell now stays alive until the copy
  ends and reports the file's size before and after, and TifEra compares it
  with the bytes sent: a short write is an error ("incomplete write: X of
  Y bytes"), not a success. Containers without `stat` and `wc` skip the
  comparison. A cut exec stream is now a 400 "exec stream lost" instead of
  an unhandled 500. Uploads of 1 KB to 16 MiB, 3-chunk uploads and 900 KB
  editor saves were checksummed intact on the same cluster.
- **Scoped users saw an empty or short action log.** `/api/actions` took the
  newest *N* entries cluster-wide and only then dropped those outside the
  user's namespaces. A user with an operator grant on one namespace often
  got nothing: the Home page's *Recent activity* read "No actions recorded
  yet" while that namespace had entries. The namespace filter now runs
  inside the newest-first scan, before the limit, so scoped users get their
  newest *N*. Cluster-wide operators and admins see no change.

## [0.4.0] - 2026-12-11

The biggest release so far. TifEra goes from "a shell and logs for any pod"
to a console you can run a cluster from: it explains why a pod is unhealthy,
manages workloads and nodes, browses every kind (CRDs included), and walks
you through fixes with runbooks beside the terminal. Access grows up too:
single sign-on over OIDC, roles scoped to namespaces, and audit forwarding.
It also carries every fix from the code review in `CODE_REVIEW.md` and the
Graphite redesign, which were never released on their own.

**Upgrading from 0.3.x.** Re-apply `deploy/tifera.yaml` or upgrade the chart:
the ClusterRole gains read access to more kinds plus the rollout, CronJob and
node verbs (see **Changed**); with old RBAC the new views show the startup
permission banner and their actions fail with 403. Several defaults are now
stricter (anonymous viewer off, kubectl console admin-only; see **Changed**).
Existing users keep their roles and get no namespace grants. Node shell, SSO
and the audit webhook are all off until you configure them.

### Added
- **Namespace-scoped roles.** Before, a role applied to the whole cluster:
  the only way to let a team restart its own pods was to make it Operator
  everywhere. A user now has a cluster-wide role plus **grants** per
  namespace pattern (`payments → operator`, `team-* → viewer`; `*` and `?`
  are wildcards), edited by admins in *Manage users*. A grant only raises the
  role inside matching namespaces. **Only these namespaces** makes the grants
  the whole picture: the server drops every other namespace from pods,
  events, metrics, presence, topology, the palette index, recordings and the
  action log (per subscriber on `/ws/events`), and refuses cluster-wide
  surfaces (nodes, the kubectl console, cluster-scoped kinds). Every REST
  route and WebSocket now checks the role *in the namespace it touches*; the
  gate checks the highest role held anywhere. Admin stays cluster-wide.
  `PATCH /api/auth/users/{name}` accepts `grants` and `restrict`.
- **Single sign-on with OpenID Connect.** Before, every user had to be
  created by hand in TifEra with a separate password. Set
  `TIFERA_OIDC_ISSUER`, `TIFERA_OIDC_CLIENT_ID` and `TIFERA_OIDC_CLIENT_SECRET`
  (Helm `sso.*`) and the sign-in page offers **Sign in with …** (Keycloak,
  Dex, Okta, Entra ID, Google…). It is the authorization code flow with PKCE;
  state, nonce and verifier live in a sealed, HMAC-signed cookie scoped to the
  callback path; the ID token, fetched from the token endpoint over TLS, is
  checked for issuer, audience, expiry and nonce. `TIFERA_OIDC_ROLES` maps
  groups to roles (`platform=admin,sre=operator,payments=operator@payments`)
  at every sign-in, so the IdP stays the source of truth; groups that only
  map to `…@namespace` grants give a namespace-restricted user. Users that
  match no rule are refused unless `TIFERA_OIDC_DEFAULT_ROLE` is set. SSO
  users appear in *Manage users* with an OIDC badge and have no password.
  A malformed `TIFERA_OIDC_ROLES` or `TIFERA_OIDC_DEFAULT_ROLE` fails startup
  instead of the first sign-in.
- **Pod diagnosis.** Before, finding out why a pod was unhealthy meant
  reading container states, events and exit codes yourself. The pod page now
  opens with a **Diagnosis** card that names the problem in plain words with
  a hint: OOMKilled, crash loops with the meaning of the exit code (1, 126,
  127, 137, 139, 143…), image pull errors (missing tag or image, registry
  credentials), missing ConfigMaps, Secrets or keys, container start
  errors, init containers failing or stuck, unschedulable pods with the
  scheduler's reason (resources, taints, affinity, anti-affinity, unbound
  PVC), failing
  readiness/liveness probes, volume mount and sandbox failures, evictions,
  lost nodes, pods stuck terminating or pending. It re-checks when the pod
  changes. Each finding offers matching runbooks, and Home's attention rows
  gain a **Why?** button. `GET /api/diagnose/{ns}/{pod}` (viewer; viewers do
  not get the application's termination messages).
- **Workloads.** Before, TifEra only knew pods: restarting a Deployment or
  rolling one back needed kubectl. A **Workloads** view lists Deployments,
  StatefulSets, DaemonSets and CronJobs with health, readiness, images and
  ownership. Each opens a page with live pods, revision history and events,
  and the actions operators need: **rollout restart**, **scale**,
  **pause/resume**, **roll back** to any revision (Deployments via their
  ReplicaSets, StatefulSets and DaemonSets via ControllerRevisions), and for
  CronJobs **run now**, **suspend** and **resume**. Every action is written to
  the action log (`workload_<action>`); TifEra's own namespace is admin-only.
  Routes: `GET /api/workloads`, `GET /api/workloads/{kind}/{ns}/{name}`,
  `POST /api/workloads/{kind}/{ns}/{name}/{action}`.
- **Merged workload logs.** A workload's **Logs** button streams every
  matching pod (up to 12) into one view, each line tagged with its pod's
  suffix, using the existing per-pod log sockets.
- **Nodes.** A **Nodes** view shows each node's status, roles, CPU and memory
  usage against allocatable, pod count, kubelet version and zone; a node page
  adds conditions, taints, system info, its pods and events. Admins can
  **cordon**, **uncordon** and **drain** (evictions that respect
  PodDisruptionBudgets; DaemonSet, mirror and finished pods are skipped, and
  pods blocked by a PDB are reported, not forced). Routes `GET /api/nodes`,
  `GET /api/nodes/{name}` (cluster-wide viewer), `POST
  /api/nodes/{name}/{action}` (admin).
- **Node shell** (optional, admin-only, off by default). `TIFERA_NODE_SHELL=1`
  (Helm `nodeShell.enabled`) adds **Node shell** to the node page: TifEra
  starts a privileged pod pinned to the node, with the host's PID, network
  and IPC namespaces, in its own namespace, and opens a terminal that enters
  the host with `nsenter`. The pod mounts no ServiceAccount token, tolerates
  every taint, has a 4 h hard deadline and is deleted by a reaper about five
  minutes after its last shell closes. Helm grants the extra pod
  create/delete Role only when enabled. Image: `TIFERA_NODE_SHELL_IMAGE`
  (default `busybox:1.36`).
- **Resource browser.** Before, only a fixed list of kinds was reachable, and
  custom resources not at all. **Resources** discovers every kind the API
  server serves, CRDs included (cached 10 minutes, refreshed on a miss), lists
  objects per namespace with a status column, and opens read-only YAML.
  Secrets are excluded, as are Pods and Events (they have their own views),
  Leases and metrics.
  Built-in kinds are viewer-readable; custom resources need Operator (their
  contents are unknown), and cluster-scoped kinds need a cluster-wide role.
  Add read RBAC for your CRDs with Helm `rbac.extraReadResources`.
- **Pods table.** A sortable, filterable table of every pod (status, ready,
  restarts, CPU, memory, node, age) with All / Issues / Running / Finished
  segments, next to the tree inventory.
- **Runbooks.** Before, the fix for a known problem lived in a wiki tab.
  Runbooks are step-by-step guides with `{{parameters}}` (`namespace`, `pod`
  and `container` fill in themselves) shown in a drawer beside the terminal:
  fill the parameters, then **Paste** or **Run** each step. Four starters
  ship (crash loops, out of memory, failing probes, DNS and connectivity),
  diagnosis findings suggest runbooks by tag, and operators edit the library
  in **Runbooks**. Stored in SQLite on the PVC (`/api/runbooks`, operator).
- **GitOps and Helm awareness.** Before, editing an object managed by Argo CD
  or Flux looked like it worked until the next sync silently reverted it.
  Workload pages, the YAML view and the editor now show who manages an
  object (Argo CD tracking annotation or instance label, Flux kustomize/helm
  labels, Helm release annotations, or any `app.kubernetes.io/managed-by`)
  with a hint, and applying a change to such an object asks first.
- **Audit forwarding.** Before, the action log lived only in SQLite on the
  PVC. Every entry is now also written to stdout as one JSON line (logger
  `tifera.audit`, `TIFERA_AUDIT_STDOUT`, on by default) for your log
  pipeline, and can be POSTed to a webhook (`TIFERA_AUDIT_WEBHOOK_URL`,
  `json` or Slack-compatible `slack` format, filtered with
  `TIFERA_AUDIT_WEBHOOK_ACTIONS`, e.g. `workload_*,node_*`). Delivery runs on
  a worker thread with a bounded queue and retries, never on the request
  path; `/metrics` exports `tifera_audit_webhook_total{outcome=sent|failed|dropped}`.
- **Cluster name and console switcher.** `TIFERA_CLUSTER_NAME` puts the
  cluster's name in the top bar and the browser tab, and prefixes webhook
  messages, so prod is never mistaken for staging. `TIFERA_OTHER_CONSOLES`
  (`name=https://url,…`; Helm `otherConsoles`) lists the TifEra consoles of
  other clusters in a menu on that name: one in-cluster console per cluster,
  still no kubeconfig.
- **Air-gapped installer, `deploy/tifera-airgap.sh`** (also a release
  asset). Before, an offline install was a page of manual steps (save the
  image, remember the busybox helper, rewrite the manifest, set the debug
  image) where a missed step only showed up later as an ImagePullBackOff.
  `bundle` runs on a connected machine with docker, podman or skopeo: it
  pulls (or `--build`s) the TifEra image and the helper image for debug
  containers and the node shell, per platform (`linux/amd64`,
  `linux/arm64`), and packs them with the manifest, the Helm chart, the
  script and `SHA256SUMS` into one archive. Inside the air gap, `up` runs
  `verify` (checksums), `load` (push to a registry, `--insecure` for plain
  HTTP, or `--import` into k3s, containerd, kind, k3d, minikube or docker)
  and `install` (manifest or `--helm`, image references rewritten,
  `TIFERA_DEBUG_IMAGE`/`TIFERA_NODE_SHELL_IMAGE` pointed at the mirrored
  helper, rollout awaited). It warns about a missing default StorageClass or
  nodes of another architecture, has `install --dry-run`, and runs on bash
  3.2 (macOS). CI builds a bundle from the CI image, pushes it to a local
  registry with docker and skopeo, and checks that a modified file fails
  `verify`.
- **Command palette:** Pods, Workloads, Resources, Nodes and Runbooks
  entries; Deployments, StatefulSets and DaemonSets open their workload page.
- Helm values `sso.*`, `audit.*`, `nodeShell.*`, `clusterName`,
  `otherConsoles`, `rbac.allowWorkloadActions`, `rbac.allowNodeActions` and
  `rbac.extraReadResources`. The OIDC client secret and webhook URL go into a
  chart-managed `<release>-config` Secret, or reference your own with
  `sso.existingSecret` / `audit.existingSecret`.
- Tests for namespace scoping (REST, WebSockets, the event stream), OIDC
  (role mapping, claims, the callback flow, local-account protection), audit
  formatting and delivery, every diagnosis rule, workload summaries, history
  and rollback templates, drain planning, GitOps detection, discovery
  parsing, the node shell manifest and reaper rule, and runbooks (72 → 138
  tests).
- `POST /api/auth/signout-all` and **Sign out everywhere** in the account menu.
- **Home.** Before, the empty workspace showed a static welcome message. Home
  now answers "is anything wrong?" without opening a view. It shows a status
  line with pod and issue counts, then summary cards: pods by health, CPU and
  memory as a share of allocatable (each with a sparkline since the page
  opened), and live sessions. Below are Needs attention (failing and
  not-ready pods, with Logs, Shell and Restart for operators), Live sessions
  (Join or Open), a namespace table with health and usage, and recent
  activity (operators; viewers get tips instead). It redraws at most every
  300 ms, and only while visible.
- **The inventory panel can be hidden** from the rail. The choice is kept per
  browser (`tifera.inventoryHidden`).
- **Vendored Geist and Geist Mono fonts** (variable woff2, SIL OFL 1.1,
  license in `static/vendor/fonts/`). They are served from the pod like
  xterm.js, so nothing is fetched at runtime. Python 3.12's MIME table has no
  `.woff2` entry, so the server now registers `font/woff2`; without it the
  fonts went out as `text/plain`.
- Helm values `config.anonymousViewer`, `kubectlMinRole`, `authSecretName`
  (the auth Role's `resourceNames` now follows it), `sessionTTLSeconds`,
  `maxSessionsPerUser`, `maxKubectlPerUser`, `actionLogRetentionDays`, and
  `rbac.allowSecrets`.
- CI runs ruff, `helm lint`/`helm template`, an RBAC drift check (manifest
  vs chart vs `REQUIRED_ACCESS`) and a version-consistency check. The release
  now fails, instead of warning, on any version mismatch. New tests cover
  route roles, auth failure modes, terminal ownership, fsops argv, masking,
  the inventory watch and broadcaster resync (19 → 71 tests).

### Changed
- **The ClusterRole grows** for the new views. Read (`get`, `list`):
  ControllerRevisions, PersistentVolumeClaims, PersistentVolumes,
  ServiceAccounts, ResourceQuotas, LimitRanges, ReplicationControllers, Jobs,
  CronJobs, Ingresses, IngressClasses, NetworkPolicies,
  PodDisruptionBudgets, HorizontalPodAutoscalers, StorageClasses and
  CustomResourceDefinitions. Write: `patch` Deployments, StatefulSets,
  DaemonSets and CronJobs, `create` Jobs (rollouts and CronJob actions;
  Helm `rbac.allowWorkloadActions`), `patch` nodes and `create`
  `pods/eviction` (cordon and drain; `rbac.allowNodeActions`).
  `REQUIRED_ACCESS`, the manifest and the chart change together, as always.
- **The rail** gains Pods, Workloads, Nodes and Resources after the
  inventory, and Runbooks (operators). Restricted users don't see Nodes.
- **Per-namespace checks in the UI.** Pod and container actions are shown
  according to the role in that pod's namespace (`canOperateIn(ns)`), so a
  viewer with an operator grant gets shells, logs and files where the grant
  applies. The account menu shows the user's grants, and the role chip says
  SCOPED for restricted users.
- `GET /api/describe/{kind}/{ns}/{name}?meta=1` returns `{yaml, editable,
  managedBy}`; without `meta` the response is unchanged.
  `/api/auth/state` adds `sso` (enabled, label) and `clusterName`;
  `/api/config` adds `clusterName`, `otherConsoles` and `nodeShell`.
- Terminal sessions accept a fixed command instead of the shell probe (used
  by the node shell).
- **Anonymous "Continue as Viewer" is off by default.** It was always on, so
  anyone who could reach the Service could read workload specs without an
  account. It is now opt-in with `TIFERA_ANONYMOUS_VIEWER=1` (Helm
  `config.anonymousViewer: true`). With it off, the login page hides the
  button and the server refuses anonymous tokens, including ones issued
  before the upgrade.
- **The kubectl console is admin-only by default.** It runs as TifEra's
  ServiceAccount, which can read every Secret the ClusterRole allows,
  including TifEra's own `tifera-auth` Secret with the session-signing key.
  Any Operator could therefore mint an Admin cookie. The minimum role is now
  `TIFERA_KUBECTL_MIN_ROLE` (Helm `config.kubectlMinRole`): `admin` by
  default, or `operator` to restore the old behaviour knowingly. The server
  enforces it on `/ws/kubectl`, and the UI hides the console from roles that
  lack it.
- **TifEra's own pods, namespace and recordings are admin-only.** A shell,
  file browser or debug container in a pod that runs as TifEra's
  ServiceAccount exposes the same token. Operators now get 403 for:
  terminals, joins and reattaches, file operations and debug containers on
  such pods; YAML apply in TifEra's namespace; and recordings of sessions in
  that namespace.
- **Viewers see less.** Describe output for viewers redacts ConfigMap
  `data`/`binaryData` and literal container `env[].value`, including inside
  the last-applied annotation. Presence no longer tells viewers who holds a
  shell or what its session ID is, only that one exists. Viewers no longer
  receive editor events (file paths), and the topology mounts view no longer
  shows them Secret volume names.
- **RBAC trimmed.** The ClusterRole no longer grants `pods/attach` or
  `pods/portforward`: nothing used them, and port-forward to any pod is a
  lateral-movement primitive. The auth Role no longer grants `patch`. The new
  Helm `rbac.allowSecrets: false` (env `TIFERA_LIST_SECRETS=0`) drops
  cluster-wide Secret access. RBAC cannot grant "names only", so leaving it on
  means read access to every Secret value; with it off the palette lists no
  Secrets.
- **`TIFERA_REPLAY_CHUNKS` is replaced by `TIFERA_REPLAY_BYTES`** (default
  2 MiB). The reattach replay buffer is now bounded in bytes.
  `TIFERA_UPLOAD_CHUNK_LIMIT` is now configurable, and its default dropped
  from 64 MiB to 16 MiB (the UI sends 8 MiB chunks).
- **`/docs`, `/redoc` and `/openapi.json` are gone.** They sat outside the
  `/api/` auth gate and published the whole API surface to anyone who could
  reach the Service. Swagger UI never rendered under the CSP anyway.
- **New interface ("Graphite" design).** The old frame was a strip of emoji
  buttons, dense toolbars and a status bar, set in whatever system fonts the
  browser had, with no shared spacing or colour scale. Screens were crowded
  and status was hard to read at a glance. Every screen now uses one set of
  design tokens for surfaces, lines, text, accent and status colours, in dark
  and light themes. Text is set in Geist and Geist Mono, and line icons
  replace emoji. The frame is a top bar (connection status, search, theme,
  account), a rail of views, the inventory panel and the workspace.
  Terminals, the kubectl console and recordings use matching ANSI palettes.
  The pod page is a header with cards for containers, events, disk usage and
  YAML. Metrics opens with summary cards. The command palette groups results
  into Views, Open a shell, Pods and Resources, with an icon per kind.
- **Account controls are in an account menu** at the top right (avatar, name,
  role). It holds Manage users (admins), Sign out everywhere and Sign out,
  and closes on Escape or an outside click.

### Removed
- **The status bar.** Its items moved: the connection state and version to
  the pill in the top bar (the console pod's identity is in its tooltip), the
  pod and issue counts to the inventory header and a badge on Home, the
  signed-in user to the account menu. The version is also in the Settings
  footer.

### Security
- **CronJob env values were shown to viewers.** Viewer redaction walked the
  pod template of Deployments, StatefulSets, DaemonSets and Jobs, but not a
  CronJob's `jobTemplate`, so a Viewer opening a CronJob's YAML saw its
  literal env values (often credentials passed as plain env). The CronJob
  job template is now redacted like the others.
- **The console switcher only links `http(s)` URLs.** `TIFERA_OTHER_CONSOLES`
  entries with any other scheme (`javascript:`, `data:`…) are dropped server
  side, so a bad value cannot turn the menu into script execution.
- **Node shell pods are protected like TifEra's own pod.** They run in
  TifEra's namespace, so only admins can open a terminal, files or a debug
  container in them, and they carry no ServiceAccount token.
- **A transient error reading the auth Secret reopened first-run setup.**
  Any read failure (API timeout, RBAC hiccup, malformed Secret) left the store
  "not set up". The first visitor could then create an admin, and that write
  replaced the real user table. Auth now has three states: unknown, absent
  and ready. Only a 404 means "absent". Setup only creates the Secret, never
  replaces it, and a 409 resolves to "already set up". Until the state is
  known, setup and login return 503 while a background loader retries with
  backoff. The UI shows a "sign-in temporarily unavailable" screen instead of
  the setup form.
- **Operators could take over other users' terminals.** Reattach and join
  checked a browser-chosen client ID that every console receives in presence
  broadcasts. Sessions are now owned by the authenticated username. Reattach
  is owner-only. Join works only while the owner shares the session.
  Presence no longer carries client IDs.
- **Unauthenticated login requests could freeze the server.** scrypt ran on
  the event loop, so a burst of logins stalled every console. Hashing now
  runs on worker threads with bounded concurrency (busy → 503). Failed
  sign-ins are throttled per IP and per username with growing delays (429 +
  `Retry-After`). Unknown usernames cost a dummy hash, so response time no
  longer reveals which accounts exist.
- **Secret values leaked through `last-applied-configuration`.** Describe
  masked `data`/`stringData` but returned the kubectl annotation that holds
  the same values in plain JSON. The annotation is now parsed and masked, or
  replaced entirely if it cannot be parsed.
- **Sessions could not be revoked.** Tokens stayed valid until they expired,
  even after sign-out. Sign-out now revokes the token. Changing a password,
  or using the new **Sign out all**, invalidates every token of that user,
  as do role changes and removal. Open terminal, kubectl, log and event
  sockets re-check their session every 15 s and close with code 4401 once it
  is revoked.
- **File paths starting with `-` were parsed as options.** `ls`, `cat`,
  `rm`, `mv`, `chmod` and `tar` received user paths without `--`, so a file
  named `-r` could not be handled correctly. Every path is now passed after
  `--`, and `chmod` modes are validated.
- **The upload size limit trusted the client.** It checked only the `total`
  query parameter; omitting it allowed unlimited appends. The server now
  counts the bytes it actually received per upload (starting from the
  existing file size when it resumes) and caps each request body.
- **The action log attributed shells and kubectl consoles to self-declared
  names.** It now records the authenticated username, and logs logins and
  shared-session joins.
- **Supply chain.** kubectl is pinned (v1.37.4) and verified against
  checksums committed in the Dockerfile. It used to be "latest stable" and
  unverified. Base images are pinned by digest. The image and CI install from
  a hashed lock file (`backend/requirements.lock`). Dependabot keeps all three
  current.
- Usernames are restricted to `[A-Za-z0-9._@-]{1,64}`. The CSP adds
  `frame-ancestors 'none'; base-uri 'none'; form-action 'self'`. The server
  sends `Referrer-Policy: no-referrer` and `Cache-Control: no-store` on
  `/api/`. The browser's client ID is rotated at every sign-in.

### Fixed
- **Auth changes were applied in memory before they were saved.** A failed
  Secret write left users, roles or passwords changed in memory but not in
  the cluster, and the change was lost on restart. Changes are now written
  first and swapped in only after the write succeeds. Writes are serialized
  without blocking token checks.
- **More blocking work on the event loop.** Action-log writes (SQLite commit
  per entry), killing a kubectl shell, terminal stdin and resize, and Secret
  writes in user management all ran on the loop. Action-log writes are now
  queued to a writer thread, and the rest run on worker threads.
- **Liveness probes could fail under load.** `/healthz`, `/readyz` and
  `/metrics` were sync routes that shared the default thread pool (sized
  from the node's CPU count) with long downloads and execs, so a busy
  console could get the pod killed. The probes are now async. The pool is
  sized explicitly (`TIFERA_THREADPOOL`, default 100).
- **Terminal output could exhaust memory.** The replay buffer was bounded by
  chunk count, not bytes, and the per-browser output queue was unbounded.
  Now the replay buffer is byte-bounded and each socket has an 8 MiB backlog
  (`TIFERA_WS_BACKLOG_BYTES`). A browser that falls behind on a terminal is
  disconnected (4408) and reattaches automatically with the replay, so it
  cannot stall a shared PTY. Logs and the kubectl console apply backpressure
  instead. Reattaching also clears the screen before the replay, which
  removes the duplicated output.
- **Log download loaded the whole log into memory.** It is now streamed.
- **The cluster-wide events feed was not the latest.** It returned the first
  500 events in name order. It now pages through events (up to 20k), returns
  the newest 500 and caches results for 10 s.
- **The pod inventory re-listed the whole cluster every 5 minutes.** The
  watch now resumes from its resource version with bookmarks. It re-lists
  only after 410 Gone or an error.
- **Dropped broadcast events desynced consoles silently.** A slow `/ws/events`
  subscriber whose queue overflowed lost pod deletes or presence changes for
  good. Overflow now clears its queue and sends a fresh snapshot.
- **Terminals corrupted multibyte characters and binary pastes.** Input and
  output were decoded per WebSocket frame. Bytes now pass through unchanged
  (`binary=True`).
- **A lost exec status counted as success.** A write cut off mid-stream
  could report "saved". A missing exit status is now a failure. A download
  that fails before sending anything returns an error instead of an empty
  200, and a stream that ends with a non-zero exit is logged.
- **The action log grew without bound.** Entries older than 90 days are
  pruned (`TIFERA_ACTIONLOG_RETENTION_DAYS`). Export streams every row; it
  used to stop silently at 100k. `limit` is clamped, since `-1` meant
  unlimited. SQLite waits for locks instead of failing.
- Recordings store terminal resizes, so playback of wide sessions no longer
  wraps. Topology no longer invents a Deployment for a standalone ReplicaSet
  (it now checks `pod-template-hash`). Debug containers detect container-level
  `runAsNonRoot` and namespaces that enforce Pod Security `restricted`.
  Downloads are logged when they end, with the bytes sent and whether they
  completed. Per-user caps apply to terminal sessions (32) and kubectl
  consoles (4).
- Stale "no authentication" statements removed from the startup log, the
  config docstring and deploy comments.
- **The Action log column "Client" showed usernames.** Actions have been
  attributed to the signed-in user since accounts arrived, so the label was
  wrong. The column is now "User", with a note saying so.
- **Inventory container chips nested buttons inside a button.** That is
  invalid HTML: browsers and screen readers handled the inner shell, logs and
  files actions inconsistently. The actions are now focusable
  `role="button"` elements that respond to Enter and Space.

## [0.3.5] - 2026-07-22

### Fixed
- **A named viewer-role account kept access after removal.** Session-token
  verification skipped the "does this user still exist" check for any token
  with role `viewer`, on the assumption that only the anonymous "continue as
  viewer" flow used that role. A real account created with the Viewer role
  was skipped by the same check, so deleting that user (or changing their
  role) did not revoke their already-issued session until it expired on its
  own (up to the 12h default TTL). The anonymous flow now carries no
  username at all, and every named account - at any role - is checked
  against the user table on every request.
- **Memory leaks in the terminal, pod, metrics and files views.** These tabs
  subscribe to the shared `/ws/events` handler bus but never unsubscribed on
  close, so every terminal opened/closed, every pod panel viewed, every
  reopen of the Metrics tab, and every file opened in the built-in editor
  left a dead handler (and everything its closure held onto - DOM nodes,
  xterm instances, charts) permanently in memory. Long-running console
  sessions (this is an ops console meant to stay open for a shift) would
  accumulate these indefinitely. Added `off()` to the event bus and wired up
  unsubscription in all four views.
- **Upload progress bar was frozen at "0%" for most uploads.** The percentage
  was computed from the byte offset *before* the current chunk was sent, so
  a single-chunk upload (any file ≤ 8MB, the common case) showed 0% for its
  entire duration, and the last chunk of a larger upload never reached 100%.
  Progress is now computed from bytes actually sent after each chunk
  completes.

## [0.3.4] - 2026-07-22

### Fixed
- **Crashes on large clusters, most likely OOM kills.** TifEra keeps
  in-memory, cluster-wide snapshots (pod inventory, the command palette's
  resource index, per-container metrics history) whose size scales with
  cluster size rather than with TifEra's own footprint - the fixed 256Mi
  memory limit could not hold that on a large cluster. The default request/
  limit is raised to 192Mi/512Mi in both the plain manifest and the Helm
  chart, and every full-cluster listing operation (pod inventory resync, the
  resource index rebuild, topology summary, metrics history) now logs its
  item count and timing so future incidents can be correlated against actual
  memory usage instead of guessed at.
- **A single bad session could permanently kill the session/kubectl-console
  reaper.** Idle-timeout and reconnect-grace cleanup ran with no exception
  handling around each session; one failure (e.g. a thread that could not be
  spawned under load) stopped the reaper forever, silently leaking PTYs and
  exec streams until the pod ran out of memory. Reaping is now isolated
  per-session so one failure just gets logged and skipped.
- **The metrics poller could die silently and never recover** if a single
  poll iteration raised - now the poll loop logs and keeps going.
- **Container had no username for its numeric UID** (65532), which broke
  tools that look up the current user (visible as `I have no name!` in the
  in-cluster kubectl console's shell prompt). The image now creates a
  `tifera` user/group at that UID/GID with `HOME=/tmp`.

### Changed
- **Better diagnosability.** Unhandled exceptions on any HTTP route are now
  logged with a full traceback, method, path and client IP before returning
  the generic 500 (previously they vanished into uvicorn's default handling).
  Uncaught exceptions in any background thread (watch loops, pollers,
  reapers) are now logged with the thread name instead of only appearing as
  an unlabeled traceback on stderr.

## [0.3.3] - 2026-07-14

### Changed
- **Topology rebuilt for large clusters** (a 900-service cluster rendered as
  an unreadable force-directed hairball). It is now three levels of
  progressive disclosure: (1) an **overview** of namespace cards with health
  counts - a cluster-wide graph is never drawn; (2) a per-namespace,
  **workload-aggregated graph** - pods roll up into their owning workload
  with a ready/total badge, per-pod Service endpoints collapse into one
  Service → Workload edge carrying endpoint counts, laid out in deterministic
  layered columns (stable across refreshes, no physics, no random jitter,
  barycenter-ordered to keep edges short; unconnected nodes sink to the
  bottom); (3) a **focus mode** - click a service or workload to isolate its
  neighborhood and expand the pods behind it (click a pod for details, click
  a mount for its YAML). Plus search, an "Only problems" filter that reduces
  every level to unhealthy things and their neighbors, hover highlighting
  that dims everything but the hovered node's connections, label halos for
  readability, and unhealthy edges annotated with ready/total endpoint
  counts. The old 400-node render refusal is gone - it is no longer needed.
- `/api/topology` now returns the namespace summary (no `namespace` param)
  or the aggregated per-namespace graph - payloads shrink by roughly the
  replica count of the cluster.

## [0.3.2] - 2026-07-14

### Added
- **Metrics dashboard upgrade.** Headline cards on the Metrics tab (cluster
  CPU/memory used vs allocatable with meters, pod/container counts, and
  governance counters for containers missing requests or limits). A new
  dependency-free time-series chart component (`chart.js`: axes, hover
  crosshair + tooltip, dashed request/limit reference lines, theme-aware)
  replaces the bare pod-panel sparklines. The container table gained a filter
  box, sorting by usage or % of request/limit, near-limit row highlighting,
  "no req"/"no lim" badges, and click-to-expand 60-minute CPU/memory history
  charts per container (pod details moved to a dedicated button).

### Fixed
- **Cramped Add-user form in the admin Users dialog** - three fields plus the
  button were squeezed into one row of the 520px modal, and the text inputs
  (which keep an intrinsic ~195px width) overflowed their shrunken labels
  until the boxes visually touched. The form is now a two-column grid
  (Username | Password, Role | Add) and `.auth-field` inputs are pinned to
  their label's width so they can never overflow it.

## [0.3.1] - 2026-07-14

### Changed
- All visible control labels (buttons, tooltips, dropdown options, table
  headers, placeholders, checkbox labels) start with a capital letter and got
  clearer names where they were terse (e.g. "dir" → "New dir").
- Curated, colorful emoji icons restored across the UI (each action/view gets
  a distinct, meaningful glyph); fixed leftover de-emoji artifacts in several
  toolbars and dropped the grayscale filter on nav/palette icons.
- Welcome-screen trust card updated to describe the login/roles model.

### Fixed
- **Native dropdown lists rendered bright white in dark mode** - the `<select>`
  control itself was themed but the browser-drawn popup follows `color-scheme`,
  which was never set. Each theme now declares its `color-scheme` (plus explicit
  `option` colors for browsers that paint options from CSS).

## [0.2.0] - 2026-07-05

Authentication lands - a breaking change to the trust model (TifEra was
previously no-auth by design).

### Added
- **Authentication & roles.** First-run admin setup stored in a managed
  `tifera-auth` Kubernetes Secret; scrypt passwords; HMAC-signed session
  cookies (HttpOnly, SameSite=Strict). Roles **Admin / Operator / Viewer**
  are enforced server-side on every sensitive REST endpoint and WebSocket. A
  read-only Viewer (login or anonymous "Continue as Viewer") sees only
  inventory, metrics, topology, events and non-Secret YAML - no shells,
  files, kubectl, logs, Secrets or writes. Admins manage users from the UI.
  A namespaced Role lets TifEra manage its own auth Secret.

### Changed
- The action log now records the authenticated username.
- Trust-model documentation rewritten across README/SECURITY/CONTRIBUTING and
  the manifests: login is now required, and a TLS proxy is recommended for
  any exposure beyond local port-forward (session cookies/passwords cross the
  wire; the cookie is not marked `Secure` so port-forward still works).

## [0.1.3] - 2026-07-04

### Added
- **Settings dialog** (gear button): theme, terminal font size (live-applied
  to open terminals), display name, and **workspace persistence** - an opt-in
  "restore open tabs on reload" that reopens the same views next visit
  (terminals/kubectl return as fresh sessions).
- **Resizable sidebar** - drag the edge; the width persists.
- **YAML edit & apply**: the describe view can now edit and apply a
  resource's YAML (Services, ConfigMaps, Deployments, StatefulSets,
  DaemonSets). Secrets and Pods stay read-only. Gated by RBAC - a new
  `update` verb on those kinds (Helm `rbac.allowApply`, on by default).
- **Session-recording playback**: a Recordings view lists `.cast` files and
  replays them in an xterm terminal with play/pause, restart, speed (1x-4x)
  and click-to-seek. Recording itself stays off by default
  (`TIFERA_RECORD_SESSIONS` / Helm `config.recordSessions`).

## [0.1.2] - 2026-07-04

### Added
- **In-cluster kubectl console** (Rancher-style): an interactive shell in
  TifEra's own container, where `kubectl` authenticates via in-cluster
  config and is bounded by TifEra's ServiceAccount RBAC (not cluster-admin).
  kubectl is baked into the image per target arch.
- **Redesigned inventory navigator**: a segmented `All / Running / Issues`
  status filter with live counts, a "hide finished" toggle that strips
  completed jobs, helm hooks and evicted pods, sticky namespace groups, pod
  cards and container chips.
- **Middle-click** (scroll-wheel button) closes tabs, like a browser.

### Changed
- The command palette and inventory hide helm bookkeeping noise (completed
  hook pods and `sh.helm.release.v1.*` secrets).
- **Removed all emoji** from the UI and docs for a clean monochrome look;
  icon-only buttons became text labels. The per-container logs/files icons
  in the inventory are kept for at-a-glance clarity.

### Fixed
- **All open tabs rendered at once** after the split-pane change - a CSS
  cascade bug where component roots (`.term-root`, `.fs-root`, …) set
  `display:flex` and outranked the panel-hide rule. Non-visible panes are
  now reliably hidden, and split controls collapse back to plain tabs once
  a single tab remains.

## [0.1.1] - 2026-07-04

Collaboration, a command palette, split panes, a live dashboard, and a
monochrome UI - plus a batch of fixes found by running the app on a real
cluster.

### Added
- **Collaborative shared sessions**: a session owner can share their shell;
  other operators join the same PTY from the tree (or a broadcast toast) and
  everyone connected sees the output and can type (tmux-style shared
  control). Joins and shares are recorded in the action log.
- **Split-pane tiling**: the panel area can show 1, 2 or 4 tabs at once in a
  grid; click a pane to focus it. Controls appear only with 2+ tabs and
  collapse back to plain tabs automatically.
- **Command palette** (`Ctrl+K`): fuzzy search across pods and containers,
  plus Services, Deployments, StatefulSets, DaemonSets, ConfigMaps and
  Secrets (names only), and jump-to-view commands. Selecting a resource
  opens a read-only YAML view with Secret values masked.
- **Live dashboard** on the welcome screen: animated cluster stat cards
  (namespaces, pods, running, issues, nodes, sessions) fed by the event
  stream.
- **IDE-style status bar**: connection state, cluster identity, live pod
  counts, active session count, editable display name and version.
- **Bulk actions**: multi-select pods in the tree to restart them (with the
  self-pod guard) or open shells into all of them at once.
- **Topology map navigation**: drag-to-pan, wheel-zoom toward the cursor,
  double-click / "fit" to reset.
- Helm chart (`deploy/helm/tifera`) as an alternative to the plain manifest.

### Changed
- **Monochrome grey/white redesign** of the entire console (both themes):
  new surfaces, tabs, scrollbars, focus rings and typography; semantic
  status colours kept but desaturated.
- "MultiExec" broadcast input renamed to **Broadcast**.
- RBAC widened with `get`/`list` on ConfigMaps, Secrets and the `apps`
  workloads to power palette search + describe (Secret *values* are never
  exposed - masked server-side). Reflected in the manifest, Helm chart and
  the startup self-check.
- Documentation restructured around README/CONTRIBUTING/SECURITY; internal
  spec references, personal information and tool name-drops removed.

### Fixed
- **All open tabs rendered at once** - a CSS cascade bug where component
  roots (`.term-root`, `.fs-root`, …) set `display:flex` and outranked the
  panel-hide rule; masked by the old absolute stacking, exposed by the new
  split grid. Non-visible panes are now hidden with an ID-scoped rule.
- **File transfer/browsing on distroless containers** returned a raw OCI
  runtime error; now detects shell-less targets and shows a clear message
  pointing to the ephemeral debug container.
- **Ephemeral debug containers on `runAsNonRoot` pods** (e.g. cert-manager)
  failed with `CreateContainerConfigError`; TifEra now matches the pod's
  security context and fails fast with the real reason otherwise.
- **Black screen after closing the last tab** - the welcome panel was
  destroyed on first tab open instead of hidden; it now returns.
- Log viewer strips ANSI escape codes; duplicate tabs focus-and-blink the
  existing one; a banner shows when the console loses its backend.

## [0.1.0] - 2026-07-03

First working release: deployed and exercised end-to-end on a single-node
k3s cluster (v1.36).

### Added
- **In-cluster-only runtime**: startup verification of the pod environment
  with fail-fast refusal outside a cluster (< 5 s, no bypass), in-cluster
  K8s client only, Downward API identity, RBAC self-check surfaced via
  `/readyz` and a UI banner.
- **Interactive shells**: one-click PTY terminals (xterm.js) over
  `pods/exec`, shell auto-detection (`bash` → `sh` → `ash`), tabbed layout,
  10k scrollback, search-in-buffer, resize propagation, reconnect-on-drop
  with scrollback replay, idle timeout, ephemeral debug containers for
  shell-less images.
- **File transfer & browser**: agentless exec-based file operations
  (`tar`/`cat`/`head -c` pipes), chunked uploads with drag-and-drop, file
  and directory (tar.gz) downloads, small-file editor with conflict
  detection, rename/delete/chmod/mkdir, per-container bookmarks.
- **Logs**: live follow with pause, regex filter and level highlighting,
  previous-instance logs, merged multi-container view, downloads with
  tail/time-range selection.
- **Metrics**: metrics.k8s.io polling with 60-minute per-container history
  and sparklines, usage vs requests/limits indicators, node
  allocatable-vs-used, opt-in `df` disk sampling; degrades gracefully
  without metrics-server.
- **Topology**: Services → Pods and workload → Pods graph with optional
  ConfigMap/Secret mount edges, unhealthy paths highlighted, click-through
  to pod details.
- **Multi-client presence**: per-browser client identity, fully isolated
  sessions, presence badges, mutual same-container shell warnings, editor
  conflict warnings.
- **Accountability**: SQLite action log with client identity + IP and JSONL
  export; optional terminal session recording (.cast files) with retention
  policy.
- **Operator tools**: pod restart with self-termination protection for
  TifEra's own pod, pod YAML view, events feed, command snippets, broadcast
  input to multiple terminals.
- **Deployment**: single-file manifest (`deploy/tifera.yaml`) with
  least-privilege ClusterRole, Deployment, ClusterIP Service, PVC and a
  commented sample NetworkPolicy; Dockerfile; GitHub Actions CI including
  the outside-cluster refusal test.
- Frontend: dependency-free vanilla ES modules with vendored xterm.js.

### Fixed
- **Event-loop deadlock on log-stream close** - closing a followed logs tab
  called `resp.close()` on the asyncio event loop while the reader thread
  held the buffered-reader lock, freezing the entire server until the
  liveness probe killed the pod. Streams are now aborted via socket
  `shutdown()` and closed by their reader thread; terminal session closes
  also moved off the event loop.
- **403 on every exec-based feature** - the ClusterRole granted only
  `create` on `pods/exec`, but WebSocket clients connect with GET (verb
  `get`), breaking shells, file transfer and disk sampling. RBAC now grants
  `get`+`create` on `pods/exec`/`pods/portforward` and `patch` on
  `pods/ephemeralcontainers`; the startup RBAC self-check verifies the
  verbs actually used.
- **Env-var collision crash** - a Service named `tifera` makes kubelet
  inject `TIFERA_PORT=tcp://...`, which crashed config parsing at startup.
  The setting was renamed `TIFERA_LISTEN_PORT` and the pod sets
  `enableServiceLinks: false`.
- UI: duplicate tabs replaced by focus-and-blink deduplication (with an
  explicit ⊕ button for a second shell in the same container), panel
  stacking/z-order hardened, ANSI escape codes stripped from log views, a
  visible banner when the console loses its backend connection, probe
  timeouts hardened in the manifest.

[Unreleased]: https://github.com/stratza/tiferea/compare/v0.5.1...HEAD
[0.5.1]: https://github.com/stratza/tiferea/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/stratza/tiferea/compare/v0.4.1...v0.5.0
[0.4.1]: https://github.com/stratza/tiferea/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/stratza/tiferea/compare/v0.3.5...v0.4.0
[0.3.5]: https://github.com/stratza/tiferea/compare/v0.3.4...v0.3.5
[0.3.4]: https://github.com/stratza/tiferea/compare/v0.3.3...v0.3.4
[0.3.3]: https://github.com/stratza/tiferea/compare/v0.3.2...v0.3.3
[0.3.2]: https://github.com/stratza/tiferea/compare/v0.3.1...v0.3.2
[0.3.1]: https://github.com/stratza/tiferea/compare/v0.2.0...v0.3.1
[0.2.0]: https://github.com/stratza/tiferea/compare/v0.1.3...v0.2.0
[0.1.3]: https://github.com/stratza/tiferea/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/stratza/tiferea/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/stratza/tiferea/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/stratza/tiferea/releases/tag/v0.1.0
