<div align="center">

<img src="https://capsule-render.vercel.app/api?type=waving&color=2f2f2f&height=200&section=header&text=TifEra&fontSize=80&fontColor=ffffff&fontAlignY=45&desc=In-Cluster%20Kubernetes%20Operations%20Console&descSize=22&descColor=c0c0c0&descAlignY=70&animation=fadeIn" width="100%" />

<img src="https://readme-typing-svg.demolab.com?font=Fira+Code&size=24&duration=3000&pause=1000&color=8a8a8a&center=true&vCenter=true&width=640&lines=One-Click+Container+Shells+%E2%8C%A8;In-Cluster+Only+-+No+Kubeconfig+%F0%9F%94%92;Files+%C2%B7+Logs+%C2%B7+Metrics+%C2%B7+Topology+%F0%9F%93%8A;No+Agents+in+Target+Pods+%E2%9A%99%EF%B8%8F" alt="Typing SVG" />

<br/>

[![CI](https://img.shields.io/github/actions/workflow/status/stratza/tiferea/ci.yml?branch=main&style=for-the-badge&logo=github&label=CI&labelColor=1a1a1a)](https://github.com/stratza/tiferea/actions/workflows/ci.yml)
[![Version](https://img.shields.io/badge/version-0.5.1-6e6e6e?style=for-the-badge&labelColor=1a1a1a)](CHANGELOG.md)
[![Kubernetes](https://img.shields.io/badge/kubernetes-%E2%89%A5%201.27-4a4a4a?style=for-the-badge&logo=kubernetes&logoColor=white&labelColor=1a1a1a)](deploy/)
[![License](https://img.shields.io/badge/license-MIT-9e9e9e?style=for-the-badge&labelColor=1a1a1a)](LICENSE)

<br />

<a href="#-quick-start"><b>Quick Start</b></a> • <a href="#-features"><b>Features</b></a> • <a href="SECURITY.md"><b>Security</b></a> • <a href="CONTRIBUTING.md"><b>Contributing</b></a> • <a href="CHANGELOG.md"><b>Changelog</b></a>

</div>

---

## ⚡ Overview

**TifEra** is a browser-based, terminal-first operations console for Kubernetes - "MobaXterm for K8s". It runs as a single pod *inside* the cluster and drives everything through the Kubernetes API with the pod's own ServiceAccount: no agents, no kubeconfig, no client CLI. Built with FastAPI + dependency-free vanilla JS, with xterm.js and the Geist fonts vendored.

Two invariants define it:

- 🔒 **In-cluster only** - all cluster credentials come from the pod environment; run the image anywhere else and it exits in 5s (no bypass, CI-enforced).
- 👤 **Login + roles** - first run bootstraps an admin (or sign in with your IdP over OIDC); users are **Admin / Operator / Viewer**, cluster-wide or per namespace, enforced server-side. A Viewer sees only non-sensitive data (no shells, files, kubectl, logs, Secrets or writes; ConfigMap data and env values redacted).

> [!IMPORTANT]
> TifEra terminates no TLS - keep the Service ClusterIP (`kubectl port-forward`) or front it with a TLS proxy. See [SECURITY.md](SECURITY.md).

<p align="center">
  <img src="docs/screenshots/home.png" alt="TifEra Home: pod health, CPU and memory, pods that need attention, live sessions, namespaces and recent activity" width="100%" />
</p>

---

## 💎 Features

| | | |
|:---:|:---|:---|
| 🏠 | **Home** | At-a-glance health: pods by status, CPU/memory vs allocatable, pods that need attention with one-click *Why?*/logs/shell/restart, live sessions, namespaces, recent activity |
| 🩺 | **Diagnosis** | Every pod page opens with a plain-language verdict: OOMKilled, crash loops with exit-code meaning, image pull errors, missing ConfigMaps/Secrets, unschedulable (and why), failing probes, mount errors, evictions, lost nodes - each with a hint and a matching runbook |
| 🚀 | **Workloads** | Deployments, StatefulSets, DaemonSets and CronJobs: rollout restart, scale, pause/resume, roll back to any revision, run a CronJob now, suspend; live pods, revision history, merged logs of every pod |
| 🖥 | **Nodes** | Capacity and usage, conditions, taints, pods per node; cordon, uncordon and PDB-aware drain with a preview of what moves (pods without a controller are kept unless you force it, like `kubectl drain`); optional root **node shell** (admin, off by default) |
| 🗂 | **Resource browser** | Every API kind the cluster serves, CRDs included, discovered live; read-only YAML with Secrets excluded |
| 📋 | **Pods table** | Sortable, filterable table of every pod: status, restarts, CPU/memory, node, age |
| 📖 | **Runbooks** | Step-by-step troubleshooting guides with `{{parameters}}` beside the terminal; paste or run each step; starters included, editable by operators |
| ⌨ | **Shell** | One-click PTY (xterm.js) into any container; tabs + split panes, reconnect-with-replay, debug container for distroless |
| 📂 | **Files** | Browse, drag-drop upload, download (dirs as tar.gz), edit/rename/chmod - all over exec, no agent |
| 📜 | **Logs** | Live follow with filter & highlighting, previous-instance, merged multi-container |
| 📊 | **Metrics** | CPU/mem sparklines vs requests/limits, node usage (via metrics-server; degrades without) |
| 🕸 | **Topology** | Namespace overview cards → workload-aggregated Services→Workloads graph → click-to-focus with pods; search, problems-only filter, readable at any cluster size |
| 👥 | **Multi-operator** | Presence badges, **shared sessions** (join a colleague's live shell), edit-conflict warnings |
| 🔍 | **Command palette** | `Ctrl+K` to find pods/containers/resources/workloads or jump to any view |
| 🧑‍🏫 | **Explains itself** | Labelled, grouped sidebar; a short intro on every page; a help center on `?` (tasks, what *your* role allows, shortcuts, glossary); confirmations that say what will happen, with the name typed for anything that cannot be undone |
| ⎈ | **kubectl console** | Rancher-style in-cluster kubectl shell (bounded by TifEra's RBAC; admin-only by default) |
| 🔐 | **Auth** | First-run admin in a k8s Secret, scrypt passwords, HMAC sessions; **OIDC single sign-on** with group → role mapping; **namespace-scoped roles** (e.g. operator in `payments`, viewer elsewhere) |
| 🧾 | **Accountability** | Action log (JSONL export), every entry also as JSON on stdout and optionally to a webhook (Slack-compatible); optional session recording with in-browser playback |
| 🧭 | **GitOps aware** | Objects managed by Argo CD, Flux or Helm carry a banner, and editing them asks first - the next sync would revert the change |
| 🌐 | **Multi-cluster** | Name each console (`TIFERA_CLUSTER_NAME`) and link the others in a top-bar switcher - one TifEra per cluster, no kubeconfig |
| 🛠 | **Tools** | Pod restart, bulk actions, YAML edit & apply (Secrets masked), events, snippets, broadcast input |
| ⚙️ | **Settings** | Dark and light themes, font size, workspace persistence, resizable and hideable inventory |

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/pod-light.png" alt="Pod page in the light theme: a diagnosis that explains the crash loop and the failing probe, with runbook buttons" /></td>
    <td width="50%"><img src="docs/screenshots/workload.png" alt="Deployment page: Argo CD banner, replica counts, live pods, revision history with roll back, events" /></td>
  </tr>
  <tr>
    <td align="center"><sub>Pod diagnosis, light theme</sub></td>
    <td align="center"><sub>A Deployment: rollout actions, history, GitOps banner</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/screenshots/runbooks.png" alt="A shell with the runbook drawer open: parameters filled in, each step with Paste and Run" /></td>
    <td width="50%"><img src="docs/screenshots/workspace.png" alt="Split panes: live logs of a crashing pod next to a shell in its caller" /></td>
  </tr>
  <tr>
    <td align="center"><sub>A runbook beside the shell</sub></td>
    <td align="center"><sub>Logs and a shell side by side</sub></td>
  </tr>
</table>

---

## 🚀 Quick Start

**From a published release** (multi-arch image on GHCR):

```sh
kubectl apply -f https://github.com/stratza/tiferea/releases/latest/download/tifera-0.5.1.yaml
# …or Helm:  helm install tifera oci://ghcr.io/stratza/charts/tifera --version 0.5.1 -n tifera --create-namespace
kubectl -n tifera port-forward svc/tifera 8080:80   # → http://localhost:8080
```

**From source** (build into a local cluster):

```sh
docker build -t tifera:0.5.1 backend
kind load docker-image tifera:0.5.1   # or: k3d image import tifera:0.5.1
kubectl apply -f deploy/tifera.yaml
kubectl -n tifera port-forward svc/tifera 8080:80
```

On first visit you create the admin account (do it right away - until then, whoever opens the console first claims it); after that, users sign in. Anonymous read-only viewing is opt-in (`TIFERA_ANONYMOUS_VIEWER=1`). Needs a default StorageClass (RWO PVC); `metrics-server` is optional.

<details>
<summary><b>⚙️ Configuration (env vars)</b></summary>

| Var | Default | Purpose |
|:---|:---|:---|
| `TIFERA_LISTEN_PORT` | `8080` | listen port |
| `TIFERA_TRUSTED_PROXIES` | - | behind an Ingress: the ingress controller's pod IPs or CIDR (comma-separated) whose `X-Forwarded-For` is trusted. Without it the action log and the per-IP sign-in limit see the ingress pod, so one client's failed sign-ins can lock everyone out. It also lets TifEra trust the proxy's `X-Forwarded-Proto`, so behind a TLS-terminating proxy the session cookie is marked `Secure`. The load balancer must keep the client IP too (e.g. `externalTrafficPolicy: Local` on the ingress Service) |
| `TIFERA_DATA_DIR` | `/data` | PVC mount for SQLite + recordings |
| `TIFERA_IDLE_TIMEOUT` | `1800` | terminal idle timeout, seconds |
| `TIFERA_RECONNECT_GRACE` | `10` | seconds a dropped session waits for reattach |
| `TIFERA_MAX_UPLOAD` | `2147483648` | max upload size in bytes |
| `TIFERA_DEBUG_IMAGE` | `busybox:1.36` | ephemeral debug container image |
| `TIFERA_RECORD_SESSIONS` | off | `1` = record sessions as playable .cast files |
| `TIFERA_METRICS_INTERVAL` | `15` | metrics poll seconds |
| `TIFERA_AUTH_SECRET` | `tifera-auth` | k8s Secret holding users + session key |
| `TIFERA_SESSION_TTL` | `43200` | login session lifetime, seconds |
| `TIFERA_ANONYMOUS_VIEWER` | off | `1` = allow "Continue as Viewer" without an account |
| `TIFERA_KUBECTL_MIN_ROLE` | `admin` | role needed for the kubectl console (`admin` or `operator`); it runs as TifEra's ServiceAccount |
| `TIFERA_LIST_SECRETS` | on | `0` = don't list Secret names (pair with Helm `rbac.allowSecrets: false`) |
| `TIFERA_MAX_SESSIONS_PER_USER` | `32` | open terminal sessions per user |
| `TIFERA_MAX_KUBECTL_PER_USER` | `4` | kubectl consoles per user |
| `TIFERA_REPLAY_BYTES` | `2097152` | per-session scrollback replayed on reattach, bytes |
| `TIFERA_WS_BACKLOG_BYTES` | `8388608` | unsent output per browser socket before it is cut off (terminals) or throttled (logs, kubectl) |
| `TIFERA_UPLOAD_CHUNK_LIMIT` | `16777216` | max body of one upload request, bytes |
| `TIFERA_EDIT_MAX` | `1048576` | largest file the built-in editor opens/saves, bytes |
| `TIFERA_ACTIONLOG_RETENTION_DAYS` | `90` | action-log entries older than this are pruned |
| `TIFERA_CAST_RETENTION_DAYS` | `14` | session recordings older than this are pruned |
| `TIFERA_THREADPOOL` | `100` | worker threads for blocking k8s/exec calls |
| `TIFERA_CLUSTER_NAME` | - | name shown in the top bar and tab title, prefixed to audit webhook messages |
| `TIFERA_OTHER_CONSOLES` | - | other TifEra consoles for the switcher: `prod-us=https://…,staging=https://…` (http/https only) |
| `TIFERA_NODE_SHELL` | off | `1` = admins may open a root shell on a node (privileged pod; see Security) |
| `TIFERA_NODE_SHELL_IMAGE` | `busybox:1.36` | image of the node shell pod (needs `nsenter`, which busybox has) |
| `TIFERA_AUDIT_STDOUT` | on | write every action-log entry to stdout as one JSON line (logger `tifera.audit`) |
| `TIFERA_AUDIT_WEBHOOK_URL` | - | also POST each entry here (retried, bounded queue; counters on `/metrics`) |
| `TIFERA_AUDIT_WEBHOOK_FORMAT` | `json` | `json` = `{text, event}`, `slack` = `{text}` (Slack/Mattermost/Teams-compatible incoming webhooks) |
| `TIFERA_AUDIT_WEBHOOK_ACTIONS` | all | comma list of actions for the webhook; `*` suffix = prefix, e.g. `workload_*,node_*,pod_delete` |
| `TIFERA_OIDC_ISSUER` | - | OIDC issuer URL; SSO is on when this and the client ID are set |
| `TIFERA_OIDC_CLIENT_ID` / `_CLIENT_SECRET` | - | confidential client registered at the IdP |
| `TIFERA_OIDC_REDIRECT_URL` | from Host | `https://<host>/api/auth/oidc/callback`; set it behind a proxy |
| `TIFERA_OIDC_ROLES` | - | group → role: `platform=admin,sre=operator,payments=operator@payments` |
| `TIFERA_OIDC_DEFAULT_ROLE` | - (refuse) | role for users whose groups match nothing |
| `TIFERA_OIDC_SCOPES` | `openid profile email` | requested scopes (add `groups` if your IdP needs it) |
| `TIFERA_OIDC_USERNAME_CLAIM` / `_GROUPS_CLAIM` | `preferred_username` / `groups` | claims used for the username and groups |
| `TIFERA_OIDC_LABEL` | `Single sign-on` | button text on the sign-in page |
| `TIFERA_OIDC_CA_FILE` | - | CA bundle for a private IdP |
| `TIFERA_OIDC_ALLOW_HTTP` | off | allow a plain-HTTP issuer (test clusters only) |

Helm exposes these via `values.yaml` (`config.*`, `persistence.*`, `rbac.*`, `networkPolicy.*`, `sso.*`, `audit.*`, `nodeShell.*`, `clusterName`, `otherConsoles`). The OIDC client secret and the webhook URL go into a chart-managed Secret, or name your own with `sso.existingSecret` / `audit.existingSecret`.
</details>

<details>
<summary><b>🔑 Single sign-on (OIDC)</b></summary>

Works with any OpenID Connect provider (Keycloak, Dex, Okta, Entra ID, Google, Authentik…). Register TifEra as a **confidential client** with the redirect URL `https://<your TifEra host>/api/auth/oidc/callback`, then:

```sh
helm upgrade --install tifera oci://ghcr.io/stratza/charts/tifera -n tifera \
  --set sso.enabled=true \
  --set sso.issuer=https://keycloak.example.com/realms/ops \
  --set sso.clientId=tifera --set sso.clientSecret=… \
  --set sso.redirectUrl=https://tifera.example.com/api/auth/oidc/callback \
  --set-string sso.roles='platform=admin,sre=operator,payments-team=operator@payments'
```

The sign-in page then shows **Sign in with …** above the local form. Roles come from the groups claim at every sign-in, so the IdP is the source of truth: change a group there and the next sign-in follows it. A group mapped to `operator@<pattern>` or `viewer@<pattern>` grants a role in matching namespaces only; a user whose groups map to grants alone sees nothing outside them. Local accounts keep working (keep one admin as break-glass), and an SSO login never takes over a local account of the same name. The flow is authorization code with PKCE; the ID token is checked for issuer, audience, expiry and nonce.
</details>

<details>
<summary><b>🧭 Namespace-scoped access</b></summary>

Every user has a cluster-wide role, and admins can add **grants** in *Manage users*: `payments → operator`, `team-* → operator` (`*` and `?` are wildcards). A grant raises the role in matching namespaces only. Tick **Only these namespaces** and the user sees nothing else: other namespaces' pods, events, metrics, sessions and action-log entries are filtered out server-side, and cluster-wide views (nodes, kubectl, cluster-scoped kinds) are closed. Admin is always cluster-wide. SSO users get the same model from `TIFERA_OIDC_ROLES`.

<p align="center"><img src="docs/screenshots/users.png" alt="Manage users: per-user namespace grants (payments and team-* as Operator), an OIDC badge, and a restricted user with one pattern" width="80%" /></p>
</details>

<details>
<summary><b>🛰️ Air-gapped install</b></summary>

At runtime TifEra pulls nothing (kubectl, xterm.js and fonts are baked in). [`deploy/tifera-airgap.sh`](deploy/tifera-airgap.sh), also attached to every release, carries everything else across the gap in one archive.

**1. On a machine with internet access** (docker, podman or skopeo):

```sh
curl -fsSLO https://github.com/stratza/tiferea/releases/download/v0.5.1/tifera-airgap.sh
bash tifera-airgap.sh bundle                       # add --platform linux/arm64, or linux/amd64,linux/arm64
# -> tifera-airgap-0.5.1-linux-amd64.tar.gz (+ .sha256)
```

The bundle holds the TifEra image, the helper image for debug containers and the node shell (`busybox:1.36`), the manifest, the Helm chart, the script and `SHA256SUMS`. From a checkout, `deploy/tifera-airgap.sh bundle --build` builds the image instead of pulling it.

**2. Inside the air gap**, with kubectl (or helm) and a registry:

```sh
sha256sum -c tifera-airgap-0.5.1-linux-amd64.tar.gz.sha256
tar xzf tifera-airgap-0.5.1-linux-amd64.tar.gz && cd tifera-airgap-0.5.1-linux-amd64
./tifera-airgap.sh up --registry registry.internal:5000            # verify + push + apply the manifest
./tifera-airgap.sh up --registry harbor.corp/ops --helm -f my-values.yaml   # or the Helm chart
./tifera-airgap.sh up --import k3s                                  # no registry: import into this node
```

`up` runs `verify` (checksums), `load` (push to the registry with docker/podman/skopeo, `--insecure` for plain HTTP, or `--import k3s|containerd|kind|k3d|minikube|docker`) and `install` (rewrites the image references, points `TIFERA_DEBUG_IMAGE`/`TIFERA_NODE_SHELL_IMAGE` at the mirrored helper, applies and waits for the rollout). Each step also runs on its own; `install --dry-run` prints what would be applied, and `./tifera-airgap.sh help` lists every option. It warns when the cluster has no default StorageClass or runs nodes of another architecture than the bundle.

<sub>By hand instead: `docker save` the image and `busybox:1.36`, load or push them inside, then `sed 's#image: tifera:0.5.1#image: registry.internal/tifera:0.5.1#' deploy/tifera.yaml | kubectl apply -f -` (Helm: `--set image.repository=…,image.tag=0.5.1,config.debugImage=…`).</sub>
</details>

<details>
<summary><b>📁 Repository layout</b></summary>

```
backend/tifera/   Python 3.12 backend (FastAPI + official kubernetes client)
                  auth · oidc · terminal · kubeshell · fsops · inventory ·
                  metrics · topology · resources · browse · workloads ·
                  nodes · nodeshell · diagnose · gitops · runbooks ·
                  recordings · logs · presence · broadcast · wsbridge ·
                  uploads · actionlog · audit · snippets · debug ·
                  incluster · app
backend/static/   frontend: dependency-free ES modules + vendored xterm.js and Geist fonts
backend/tests/    unit tests incl. the outside-cluster refusal test
deploy/           single-file manifest + Helm chart
docs/screenshots/ images used by this README
```
</details>

---

## 🧑‍💻 Development

```sh
pip install --require-hashes -r backend/requirements.lock && pip install pytest httpx ruff
PYTHONPATH=backend pytest backend/tests -q && ruff check backend .github/scripts
```

There's deliberately no way to run against a remote cluster from a workstation - develop against a local cluster (kind/k3d/k3s) by building and loading the image. See [CONTRIBUTING.md](CONTRIBUTING.md) (incl. building in-cluster with Kaniko when you have no local Docker).

## 🛡️ Security

Login (local or OIDC) required with server-enforced Admin/Operator/Viewer roles, cluster-wide or per namespace; TifEra never exceeds its own least-privilege ClusterRole; hardened pod (non-root, read-only rootfs, all caps dropped); the privileged node shell is off unless you enable it. Full model, reporting and hardening in [SECURITY.md](SECURITY.md).

## 🤝 Contributing

Contributions welcome - see [CONTRIBUTING.md](CONTRIBUTING.md). MIT licensed; see [`LICENSE`](LICENSE).

<div align="center">

---

*TifEra Project © 2026 Stratza Labs*

<img src="https://capsule-render.vercel.app/api?type=waving&color=2f2f2f&height=100&section=footer" width="100%" />

</div>
