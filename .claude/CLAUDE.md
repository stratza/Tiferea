# TifEra — project memory

Browser-based, terminal-first **Kubernetes operations console** ("MobaXterm for K8s").
Runs as a single pod *inside* the cluster, talks to the K8s API with its own
ServiceAccount. No agents in target pods, no kubeconfig, no client CLI.
Repo: `github.com/stratza/tiferea` · MIT · current version **0.4.0**.
Spelling: product is **TifEra**, Python package / image / chart is **`tifera`**, repo dir is `Tiferea`.

## The two invariants (non-negotiable — PRs violating them are declined)

1. **In-cluster only.** `incluster.verify_or_die()` runs in `__main__` *before* `app` is
   imported or a port is bound; outside a cluster it exits non-zero in < 5 s with
   "must run inside a Kubernetes cluster … no way to bypass". Never add kubeconfig
   loading, an API-server URL override, a standalone mode or a bypass flag.
   Enforced by `backend/tests/test_incluster.py` and the CI image job.
2. **Login + roles, enforced server-side.** viewer < operator < admin (`auth.ROLE_LEVEL`),
   cluster-wide plus optional per-namespace grants (`auth.effective_role(user, ns)`).
   The boundary is `auth_gate` middleware + `_min_role()` (on the user's *highest* role) for
   REST, then `_need(request, ns, role)` in every handler that touches a namespace, and
   `_ws_user(ws, role, namespace=…)` per WebSocket in `app.py`. UI hiding (`state.js`
   `canOperateIn(ns)/isViewer()`) is convenience only.
   Viewers must never reach shells, files, kubectl, logs, Secrets, the action log or any write.

## Layout

```
backend/tifera/        Python 3.12, FastAPI + official kubernetes client (no ORM, no extra deps)
  __main__.py          entry: logging, thread excepthook, verify_or_die(), uvicorn
  app.py   (~2000 L)   ALL routes + WebSockets, auth gate, security headers, lifespan wiring,
                       per-subscriber /ws/events filtering (_view_for)
  wsbridge.py uploads.py   byte-bounded thread→WS Outbox; server-side upload byte accounting
  auth.py              AuthStore: users {role, grants, restrict, source} + HMAC key in k8s Secret
                       `tifera-auth`; scrypt; stateless tokens; effective_role(); seal()/unseal()
  oidc.py              OIDC SSO: discovery, PKCE code flow, claim checks, group→role map (TIFERA_OIDC_ROLES)
  config.py            every env var (TIFERA_*) with defaults
  incluster.py         verify_or_die() + REQUIRED_ACCESS + rbac_self_check() (SelfSubjectAccessReview)
  terminal.py          Session/SessionManager: pods/exec PTY, scrollback replay, reconnect grace, idle reaper, sharing
  kubeshell.py         in-pod kubectl console (local PTY via ptyprocess — Linux only, lazily imported)
  fsops.py             file ops as short non-TTY execs (ls/cat/tar/head -c); parse_ls_line
  inventory.py         pod watch → deltas over /ws/events
  metrics.py           metrics.k8s.io poller, ~60 min history; parse_cpu/parse_mem
  topology.py          summary() per-namespace counts; graph(ns) workload-aggregated
  resources.py         palette name index, read/replace object, mask_secret
  logs.py              LogStream (worker-thread pump; see close() war story)
  presence.py          in-memory terminal presence + editor conflict registry
  broadcast.py         thread-safe fan-out to /ws/events subscribers
  actionlog.py snippets.py   SQLite on the PVC (DATA_DIR, same db file, separate connections)
  recordings.py debug.py     asciinema .cast index/playback; ephemeral debug containers
  audit.py             action-log entries → stdout JSON + optional webhook (bounded queue, worker thread)
  diagnose.py          pure rules: pod JSON + events → findings {code, severity, title, detail, hint}
  workloads.py         Deployments/StatefulSets/DaemonSets/CronJobs: summarize, history, rollback, act()
  nodes.py             node summaries, cordon, PDB-aware drain (evictions)
  nodeshell.py         opt-in privileged node-shell pods in TifEra's ns + reaper
  browse.py            API discovery (CRDs too, 10-min cache) + raw list/get for the resource browser
  gitops.py            managed_by(obj): Argo CD / Flux / Helm / managed-by label detection
  runbooks.py          RunbookStore (SQLite, same db), starters seeded once, {{param}} fill
backend/static/        frontend: vanilla ES modules, NO build step, vendored xterm.js + Geist fonts in vendor/
  js/app.js            bootstrap: initAuth(boot) → boot(user) wires views, then state.connect()
  js/state.js          global state from /ws/events, on()/off() event bus, role helpers
  js/tabs.js           tab manager + split panes; each view module exports open*();
                       Home is a state here (showHome/isHomeVisible/onViewChange), not a tab
  js/dashboard.js      Home page; js/icons.js line icons; js/pods.js shared pod-health helpers
  js/workloads.js nodes.js browser.js podstable.js runbooks.js   0.4.0 full-page views
  js/diagnosis.js managed.js   pod diagnosis card; GitOps banner + confirm-before-apply
  css/app.css          "Graphite" design tokens (dark/light) + every component style
backend/tests/         pytest, no cluster needed (auth tokens, parsing, presence, stores, in-cluster refusal)
deploy/tifera.yaml     single-file manifest (Namespace, SA, ClusterRole, Role for auth Secret, PVC, Deployment, Service)
deploy/helm/tifera/    Helm chart, same contract; values: config.*, persistence.*, rbac.*, networkPolicy.*,
                       sso.*, audit.*, nodeShell.*, clusterName, otherConsoles (+ config-secret.yaml)
.github/workflows/     ci.yml (tests + JS check + image refusal test), release.yml (tag vX.Y.Z → GHCR image+chart+release)
```

Main channels: `/ws/events` (hello snapshot then deltas: pod, presence, metrics, rbac, editor),
`/ws/terminal/{ns}/{pod}/{container}` (binary = tty bytes, text = JSON control),
`/ws/kubectl`, `/ws/logs/{ns}/{pod}/{container}`. REST under `/api/*`; `/healthz`, `/readyz`, `/metrics`
and `/api/auth/oidc/login|callback` are open. 0.4.0 REST: `/api/diagnose`, `/api/workloads`,
`/api/nodes` (POST = admin), `/api/browse/kinds|list|object`, `/api/runbooks`.

## Commands

```sh
pip install --require-hashes -r backend/requirements.lock && pip install pytest httpx ruff   # use a venv
PYTHONPATH=backend python -m pytest backend/tests -q     # must pass
ruff check backend .github/scripts                       # must pass (ruff.toml)
PYTHONPATH=backend python .github/scripts/check_rbac.py deploy/tifera.yaml && python .github/scripts/check_versions.py
# JS syntax check (works on Windows too, no temp files):
for f in backend/static/js/*.js; do node --input-type=module --check < "$f" || echo "FAIL $f"; done
docker build -t tifera:dev backend                       # real testing = kind/k3d + kubectl apply
```

There is deliberately no way to run the backend against a cluster from a workstation.
The app cannot be "run" locally for a smoke test; only unit tests + syntax check run locally.

## Rules of thumb (from CONTRIBUTING + past incidents)

- **Never block the event loop.** Anything touching the network (exec streams, log reads,
  websocket-client calls, urllib3 `close()`) goes on a worker thread or `asyncio.to_thread`.
  A `resp.close()` on the loop once froze the whole server — see `logs.py::LogStream.close`.
- **RBAC changes come in threes:** ClusterRole in `deploy/tifera.yaml`, `deploy/helm/tifera/templates/rbac.yaml`,
  and `incluster.py::REQUIRED_ACCESS`. WebSocket exec needs `get pods/exec`, SPDY needs `create`.
  `.github/scripts/check_rbac.py` fails CI on drift.
- **New route/WS ⇒ decide its role.** REST: add to `_VIEWER_GET`/`_VIEWER_GET_PREFIXES` only if
  truly non-sensitive, otherwise it defaults to operator; `/api/auth/users*` and non-GET
  `/api/nodes/*` are admin. Then check the role *in the namespace* with `_need(...)`
  (cluster-wide data: `_need_cluster`), and filter lists with `_sees`. WS: `_origin_ok(ws)` and
  `_ws_user(ws, "<role>", namespace=…)` before `accept()`. Add it to `EXPECTED_ROLES`/`EXPECTED_WS`.
- **Never expose Secret values** — names only; `resources.mask_secret`; Secrets not editable.
- **Frontend stays dependency-free**: no npm, no CDN (CSP `default-src 'self'`), build DOM with `util.el()`.
- **Views opened/closed repeatedly must `off()` their `on()` handlers** on tab close (0.3.5 leak fix).
- **Background threads are unsupervised daemons**: wrap per-iteration/per-item work in try/except
  and log, so one failure doesn't kill a poller/reaper forever (0.3.4 fixes).
- **Memory scales with cluster size** (inventory, resource index, metrics history) — avoid new
  cluster-wide in-memory caches; log item counts/timings for full listings.
- Pure-logic changes need a unit test in `backend/tests`; cluster behaviour needs a documented manual check.
- Comments explain *constraints*, not narration. Match existing style.
- Every user-visible change → `CHANGELOG.md` under `## [Unreleased]` (Keep a Changelog format;
  create the heading at the top if it's absent — it's removed at each release). Entries are
  detailed: bold one-line summary, then cause → impact → fix.

## Releasing (version lives in 4 places — keep in sync)

`backend/tifera/__init__.py`, `deploy/helm/tifera/Chart.yaml` (`version` + `appVersion`),
`deploy/tifera.yaml` (image tag), README (badge + quickstart commands, several occurrences).
Move Unreleased → `## [X.Y.Z] - YYYY-MM-DD` (exact format; release.yml greps it), commit, tag `vX.Y.Z`, push tag.
Use the `/release` skill in `.claude/skills/release`.

## Known drift / gotchas

- `CODE_REVIEW.md` (review of 0.3.5) — all 27 findings fixed in `0d898d8` (unreleased);
  see CHANGELOG. The UI redesign ("Graphite", from the G2 mockups) landed in `175854c`. Security-relevant defaults: anonymous viewer OFF, kubectl console admin-only,
  TifEra's own pods/namespace admin-only, viewers get redacted ConfigMap data/env values.
- Terminal sessions are owned by the authenticated username (not the browser clientId).
- `TIFERA_LISTEN_PORT`, not `TIFERA_PORT`: kubelet injects `TIFERA_PORT=tcp://…` for a Service named `tifera`.
- Pod runs as UID/GID 65532 (`tifera` user), read-only rootfs, `HOME=/tmp`, writable data only on `/data` PVC.
- Single replica (RWO PVC). Auth state is in the `tifera-auth` Secret, not on disk.
- Dev machine is Windows; `ptyprocess`/kubeshell is Linux-only (imported lazily so tests still import).
- Python 3.12's MIME table lacks `.woff2`; `app.py` registers `font/woff2` for the vendored fonts.
  Check `mimetypes.guess_type` before vendoring any other new static file type.
- Commits and PRs carry no `Co-Authored-By`/Claude attribution (owner's rule).

More detail per area lives in `.claude/rules/` (auto-loaded when touching matching paths).
