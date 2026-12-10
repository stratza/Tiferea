<div align="center">

<img src="https://capsule-render.vercel.app/api?type=waving&color=2f2f2f&height=200&section=header&text=TifEra&fontSize=80&fontColor=ffffff&fontAlignY=45&desc=In-Cluster%20Kubernetes%20Operations%20Console&descSize=22&descColor=c0c0c0&descAlignY=70&animation=fadeIn" width="100%" />

<img src="https://readme-typing-svg.demolab.com?font=Fira+Code&size=24&duration=3000&pause=1000&color=8a8a8a&center=true&vCenter=true&width=640&lines=One-Click+Container+Shells+%E2%8C%A8;In-Cluster+Only+-+No+Kubeconfig+%F0%9F%94%92;Files+%C2%B7+Logs+%C2%B7+Metrics+%C2%B7+Topology+%F0%9F%93%8A;No+Agents+in+Target+Pods+%E2%9A%99%EF%B8%8F" alt="Typing SVG" />

<br/>

[![CI](https://img.shields.io/github/actions/workflow/status/stratza/tiferea/ci.yml?branch=main&style=for-the-badge&logo=github&label=CI&labelColor=1a1a1a)](https://github.com/stratza/tiferea/actions/workflows/ci.yml)
[![Version](https://img.shields.io/badge/version-0.3.5-6e6e6e?style=for-the-badge&labelColor=1a1a1a)](CHANGELOG.md)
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
- 👤 **Login + roles** - first run bootstraps an admin; users are **Admin / Operator / Viewer**, enforced server-side. A Viewer sees only non-sensitive data (no shells, files, kubectl, logs, Secrets or writes; ConfigMap data and env values redacted).

> [!IMPORTANT]
> TifEra terminates no TLS - keep the Service ClusterIP (`kubectl port-forward`) or front it with a TLS proxy. See [SECURITY.md](SECURITY.md).

<p align="center">
  <img src="docs/screenshots/home.png" alt="TifEra Home: pod health, CPU and memory, pods that need attention, live sessions, namespaces and recent activity" width="100%" />
</p>

---

## 💎 Features

| | | |
|:---:|:---|:---|
| 🏠 | **Home** | At-a-glance health: pods by status, CPU/memory vs allocatable, pods that need attention with one-click logs/shell/restart, live sessions, namespaces, recent activity |
| ⌨ | **Shell** | One-click PTY (xterm.js) into any container; tabs + split panes, reconnect-with-replay, debug container for distroless |
| 📂 | **Files** | Browse, drag-drop upload, download (dirs as tar.gz), edit/rename/chmod - all over exec, no agent |
| 📜 | **Logs** | Live follow with filter & highlighting, previous-instance, merged multi-container |
| 📊 | **Metrics** | CPU/mem sparklines vs requests/limits, node usage (via metrics-server; degrades without) |
| 🕸 | **Topology** | Namespace overview cards → workload-aggregated Services→Workloads graph → click-to-focus with pods; search, problems-only filter, readable at any cluster size |
| 👥 | **Multi-operator** | Presence badges, **shared sessions** (join a colleague's live shell), edit-conflict warnings |
| 🔍 | **Command palette** | `Ctrl+K` to find pods/containers/resources or jump to any view |
| ⎈ | **kubectl console** | Rancher-style in-cluster kubectl shell (bounded by TifEra's RBAC; admin-only by default) |
| 🔐 | **Auth** | First-run admin in a k8s Secret, scrypt passwords, HMAC sessions, roles enforced server-side |
| 🧾 | **Accountability** | Action log (JSONL export) + optional session recording with in-browser playback |
| 🛠 | **Tools** | Pod restart, bulk actions, YAML edit & apply (Secrets masked), events, snippets, broadcast input |
| ⚙️ | **Settings** | Dark and light themes, font size, workspace persistence, resizable and hideable inventory |

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/workspace.png" alt="Split panes: live logs of a crashing pod next to a shell in its caller" /></td>
    <td width="50%"><img src="docs/screenshots/pod-light.png" alt="Pod page in the light theme: containers with usage vs requests and limits, events" /></td>
  </tr>
  <tr>
    <td align="center"><sub>Logs and a shell side by side</sub></td>
    <td align="center"><sub>Pod page, light theme</sub></td>
  </tr>
</table>

---

## 🚀 Quick Start

**From a published release** (multi-arch image on GHCR):

```sh
kubectl apply -f https://github.com/stratza/tiferea/releases/latest/download/tifera-0.3.5.yaml
# …or Helm:  helm install tifera oci://ghcr.io/stratza/charts/tifera --version 0.3.5 -n tifera --create-namespace
kubectl -n tifera port-forward svc/tifera 8080:80   # → http://localhost:8080
```

**From source** (build into a local cluster):

```sh
docker build -t tifera:0.3.5 backend
kind load docker-image tifera:0.3.5   # or: k3d image import tifera:0.3.5
kubectl apply -f deploy/tifera.yaml
kubectl -n tifera port-forward svc/tifera 8080:80
```

On first visit you create the admin account (do it right away - until then, whoever opens the console first claims it); after that, users sign in. Anonymous read-only viewing is opt-in (`TIFERA_ANONYMOUS_VIEWER=1`). Needs a default StorageClass (RWO PVC); `metrics-server` is optional.

<details>
<summary><b>⚙️ Configuration (env vars)</b></summary>

| Var | Default | Purpose |
|:---|:---|:---|
| `TIFERA_LISTEN_PORT` | `8080` | listen port |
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

Helm exposes these via `values.yaml` (`config.*`, `persistence.*`, `rbac.*`, `networkPolicy.*`).
</details>

<details>
<summary><b>🛰️ Air-gapped install</b></summary>

At runtime TifEra pulls nothing (kubectl, xterm.js and fonts are baked in); only the build and image distribution need internet.

1. **Build** on a connected machine: `docker build -t tifera:0.3.5 backend` (kubectl is pinned and checksum-verified; for another version pass `KUBECTL_VERSION` plus `KUBECTL_SHA256_AMD64`/`KUBECTL_SHA256_ARM64`; `docker buildx --platform ...` for other arches).
2. **Move it in** - push to an internal registry, or `docker save … | ` copy `| sudo k3s ctr images import …` (or `kind load image-archive`).
3. **Mirror the one runtime image** - the debug container (default `busybox:1.36`); mirror it and set `TIFERA_DEBUG_IMAGE` / Helm `config.debugImage`, or skip it.
4. **Deploy** with the image rewritten: `sed 's#image: tifera:0.3.5#image: registry.internal/tifera:0.3.5#' deploy/tifera.yaml | kubectl apply -f -`, or Helm `--set image.repository=…,image.tag=0.3.5`.
</details>

<details>
<summary><b>📁 Repository layout</b></summary>

```
backend/tifera/   Python 3.12 backend (FastAPI + official kubernetes client)
                  auth · terminal · kubeshell · fsops · inventory · metrics ·
                  topology · resources · recordings · logs · presence ·
                  broadcast · wsbridge · uploads · actionlog · snippets ·
                  debug · incluster · app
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

Login required with server-enforced Admin/Operator/Viewer roles; TifEra never exceeds its own least-privilege ClusterRole; hardened pod (non-root, read-only rootfs, all caps dropped). Full model, reporting and hardening in [SECURITY.md](SECURITY.md).

## 🤝 Contributing

Contributions welcome - see [CONTRIBUTING.md](CONTRIBUTING.md). MIT licensed; see [`LICENSE`](LICENSE).

<div align="center">

---

*TifEra Project © 2026 Stratza Labs*

<img src="https://capsule-render.vercel.app/api?type=waving&color=2f2f2f&height=100&section=footer" width="100%" />

</div>
