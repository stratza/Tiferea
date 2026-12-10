# TifEra code review: v0.3.5

**Scope:** the whole repository at commit `449da33`: `backend/tifera` (all modules), `backend/static` (frontend), `backend/tests`, `deploy/` (manifest and Helm chart), the `Dockerfile` and `.github/workflows`.
**Method:** I read the code by hand against the project's own invariants and threat model (`CONTRIBUTING.md`, `SECURITY.md`). Each finding has a concrete scenario. Unless a finding says otherwise, it was verified by reading the code, not by running against a cluster. The unit tests could not run on this machine because the dependencies are not installed.
**Date:** 2026-12-10
**Status:** all 27 findings are fixed in commit `0d898d8` on `main`, not yet released (see `CHANGELOG.md`, `## [Unreleased]`). The fixes are verified by unit tests, ruff, the JS syntax check and CI (helm lint, RBAC drift check, image refusal test). They have not yet been tested on a cluster. For #2 the chosen fix is: kubectl console admin-only by default (`TIFERA_KUBECTL_MIN_ROLE`), and TifEra's own pods, namespace and recordings admin-only. The signing key still lives in `tifera-auth`.

Severity scale:
- **Critical / High:** breaks a documented security boundary, or can take the console down.
- **Medium:** a real bug or resource risk under plausible conditions.
- **Low:** an edge case, a hardening gap or a correctness nit.
- **Info:** documentation drift and maintainability.

---

## Summary

| # | Severity | Area | Finding |
|---|---|---|---|
| 1 | **Critical** | auth | A transient error reading the auth Secret at startup reopens first-run setup to anyone, who can then overwrite every account |
| 2 | **High** | auth / kubectl | Any Operator can read the auth Secret's signing key and mint Admin tokens (privilege escalation) |
| 3 | **High** | terminal | Terminal sessions are bound to a client-chosen `clientId` that is broadcast to everyone, so any Operator can hijack another user's private shell |
| 4 | **High** | auth / availability | Unauthenticated `/api/auth/login` runs scrypt on the event loop, so login spam freezes every console and trips the liveness probe |
| 5 | **High** | secrets | Secret values leak through the `kubectl.kubernetes.io/last-applied-configuration` annotation in the describe view |
| 6 | Medium | accountability | Shell, kubectl-console and editor action-log entries use the self-declared `clientName`, not the authenticated user |
| 7 | Medium | event loop | Other blocking calls on the event loop: ptyprocess `terminate()`, the auth Secret writes, SQLite commits, PTY `write_stdin` |
| 8 | Medium | availability | `/healthz` is a sync route that shares the anyio threadpool with long exec, download and debug work, so pool exhaustion gets the pod killed |
| 9 | Medium | memory | Unbounded per-connection queues and a scrollback buffer bounded by chunk count rather than bytes allow OOM on chatty output |
| 10 | Medium | memory | `GET /api/logs` with `tailLines=0` loads an entire container log into memory |
| 11 | Medium | RBAC | Unused `pods/attach` and `pods/portforward` grants, plus cluster-wide `get/list secrets`, give operators more than least privilege |
| 12 | Medium | auth | Sessions cannot be revoked: logout and password changes leave existing tokens valid for up to 12 hours |
| 13 | Medium | auth | Anonymous "continue as viewer" cannot be disabled and exposes ConfigMaps and workload env values to anyone who can reach the Service |
| 14 | Medium | correctness | The cluster-wide events feed shows an arbitrary 500 events, not the newest 500 |
| 15 | Medium | perf | The inventory watch does a full cluster LIST and broadcasts a full snapshot every 5 minutes |
| 16 | Medium | correctness | A dropped `/ws/events` message permanently desyncs a client, with no resync signal |
| 17 | Medium | auth | In-memory auth state is mutated before the Secret write, so a failed `_save()` leaves memory and storage disagreeing |
| 18 | Medium | supply chain | kubectl is downloaded with no checksum; kubectl, Python dependencies and base images are unpinned |
| 19 | Low | fsops | Paths starting with `-` are parsed as options (no `--` separator) |
| 20 | Low | upload | The server checks the upload size limit only against the client-supplied `total` |
| 21 | Low | privacy | Viewers receive presence and editor events (session IDs, client IDs, names, file paths) and Secret names through topology mounts |
| 22 | Low | terminal | UTF-8 is decoded per frame, so multibyte characters split across frames are corrupted |
| 23 | Low | fsops | Exec exit status falls back to "success" when the status channel is missing; failed downloads stream a truncated 200 |
| 24 | Low | storage | The action log has no retention, so the 1 GiB PVC eventually fills; JSONL export silently caps at 100k rows |
| 25 | Low | misc | Smaller items: `/docs` and `/openapi.json` are public, username enumeration by timing, negative `limit`, recording header size fixed at 80x24, `_owner` heuristic, Helm gaps |
| 26 | Info | docs | Stale "no authentication" statements in the startup log, docstrings and chart comments |
| 27 | Info | tests / CI | No tests for the role gate, session ownership or Secret masking; no lint, no `helm lint`, no manifest-vs-chart drift check |

**What's done well:** the in-cluster check and its CI enforcement are solid. Starting the k8s client only after verification is cleanly ordered. The frontend never uses `innerHTML`; all DOM goes through `el()` and `textContent`, so I found no XSS sinks. The CSP is strict. The WebSocket `Origin` check plus `SameSite=Strict` cookies hold up well against CSRF. Recording names are strictly validated with defence in depth. `LogStream.close()` and the per-session reaper isolation show real lessons from incidents. Viewer filtering of Secrets in `/api/resources` and `/api/describe` matches kind names exactly, and I found no case-variant bypass.

---

## Critical / High

### 1. A transient auth-load failure reopens first-run setup to anyone (Critical)

**Where:** `backend/tifera/auth.py:77-94`, `backend/tifera/app.py:55-58`, `app.py:160-175`

`AuthStore.load()` re-raises any non-404 `ApiException`, and also `KeyError`/`JSONDecodeError` on a malformed blob. `lifespan` catches the exception, logs it and keeps serving. At that point `_signing_key is None` and `_users == {}`, so `is_setup()` returns `False`. `/api/auth/setup` is in `_PUBLIC_API`.

**Scenario:** at pod start the API server is briefly unavailable, or returns 429/5xx during a control-plane upgrade or node reboot. TifEra comes up in "setup mode". The first unauthenticated visitor creates an admin. `_save()` then calls `replace_namespaced_secret` and **overwrites the real `tifera-auth` Secret**, which destroys every existing account and the signing key. That visitor now owns the console. No retry ever happens; `_loaded` is set but never read.

**Fix:** treat "could not load" as distinct from "not set up". Keep a tri-state (`unknown / not_setup / ready`). Retry `load()` with backoff in a background thread. Refuse `/api/auth/setup` (503) and all logins until the state is known. In `setup()`, call `create_namespaced_secret` only, never replace, so a 409 means "already set up". Add a unit test.

### 2. Operator → Admin escalation through the auth Secret (High)

**Where:** `deploy/tifera.yaml:37-39` (cluster-wide `get/list secrets`), the `tifera-auth` Role (`get` on `tifera-auth`), `backend/tifera/kubeshell.py` (local shell as TifEra's ServiceAccount)

The kubectl console runs inside TifEra's own container with TifEra's ServiceAccount. It needs only the Operator role. From it an operator can run:

```sh
kubectl -n tifera get secret tifera-auth -o jsonpath='{.data.state}' | base64 -d
```

That reveals `signing_key` and every password hash. With the key, the operator can mint a cookie for any username and role, including `admin` and other named users. That breaks role separation and action-log attribution. The same token is also readable with `cat /var/run/secrets/kubernetes.io/serviceaccount/token`, which SECURITY.md explicitly lists as a vulnerability ("extracting the ServiceAccount token via any API/UI surface"). Opening a terminal on TifEra's own pod gives the same access; the backend does not block exec into its own pod, and the frontend only warns before restarting it.

**Fix (pick a combination):**
- Keep the signing key out of anything the ServiceAccount can read back. Options: derive it from a mounted Secret that the ServiceAccount has no RBAC on (`volume`, not API), or store only the user table in the Secret and keep the key in a file on the PVC with mode 0600 owned by a different UID from the kubectl shell.
- Run the kubectl console as a separate UID with no read access to the ServiceAccount token. Better: give it a separate, narrower ServiceAccount token obtained via TokenRequest.
- Reject terminal, file and log access to TifEra's own pod on the server side.
- At minimum, make the kubectl console admin-only and document that kubectl-console users can read every Secret value the ClusterRole allows.

### 3. Any Operator can hijack another user's private terminal session (High)

**Where:** `backend/tifera/terminal.py:305-322`, `backend/tifera/app.py:776-803`, `backend/tifera/presence.py:23-31`

Session ownership is `session.client_id == client_id`, where `client_id` is a random string the browser picks and sends as a query parameter. It is not tied to the authenticated user. Each session's `sessionId` and `clientId` are broadcast in every `presence` event to every `/ws/events` subscriber, including anonymous viewers.

**Scenario:** Operator B watches presence. They then open `/ws/terminal/ns/pod/ctr?clientId=<A's id>&sessionId=<A's session>`, or use `join=<id>` with A's clientId. B receives A's scrollback replay (which may contain secrets typed or printed) and gets live keyboard control. Because B presents A's clientId, `joined` is `False`. As a result no `shell_join` action is logged, and B can also toggle `share`. SECURITY.md lists "One client affecting another client's sessions" as a vulnerability.

**Fix:** store the authenticated username on the `Session` when it is created. Require `user["username"] == session.owner` for reattach. For `join`, require `session.shared`, and log the join under the authenticated name. Stop broadcasting `clientId`; it is only needed to suppress self-warnings, which the server can compute per subscriber. Add tests for `get()` and `get_joinable()` across users.

### 4. Unauthenticated login requests can freeze the whole server (High)

**Where:** `backend/tifera/app.py:178-186` (`async def auth_login`), `backend/tifera/auth.py:54-60`

`auth_login` is `async def`, so `auth.store.verify()` and its scrypt call (N=2^14, r=8, about 16 MiB) run **on the event loop**. Measured at about 54 ms per call on this dev machine; it will be slower under the pod's 1-CPU limit. Login has no rate limiting. When the username exists (try `admin`), about 20 requests per second keep the loop permanently busy. Every terminal, log stream and `/ws/events` client stalls, and the liveness probe (`timeoutSeconds: 3`) starts failing, so kubelet restarts the pod. This is the "never block the event loop" rule from CONTRIBUTING, reachable without authentication.

**Fix:** use `await asyncio.to_thread(auth.store.verify, ...)`, or make the route a sync `def`, and do the same for setup and the user-management routes. Add per-IP and per-username throttling with backoff, for example a small in-memory token bucket. Also run a dummy scrypt for unknown usernames to remove the timing difference (#25).

### 5. Secret values leak through the `last-applied-configuration` annotation (High)

**Where:** `backend/tifera/resources.py:128-134`, `backend/tifera/app.py:393-398`

`mask_secret` masks only `data` and `stringData`. A Secret created or updated with `kubectl apply` carries `metadata.annotations["kubectl.kubernetes.io/last-applied-configuration"]`, which is the full original manifest **including all base64 values**. `GET /api/describe/Secret/<ns>/<name>` returns that annotation unmasked to every Operator. SECURITY.md says "Secret *values* appearing anywhere in the UI or API" is a vulnerability.

**Fix:** for Secrets, drop or redact `last-applied-configuration`, or parse it and mask its `data` and `stringData`. Defensively, strip all annotations whose values look like JSON manifests. Add a unit test. (Finding #2 undermines masking for operators anyway, but the API should still honour its contract, especially if #2 is fixed by restricting the kubectl console.)

---

## Medium

### 6. The action log records self-declared names for shells and the kubectl console
`app.py:793`, `app.py:808`, `app.py:915` and `app.py:656` pass `p.get("clientName")` and `data.get("clientName")`, which the browser supplies, into `sessions.create`, `kubeshell.shells.create`, `shell_join` and the editor registry. REST routes correctly prefer the authenticated username (`_client_of`, `app.py:258-267`). The highest-risk actions (`shell_open`, `kubectl_open`) are therefore attributed to whatever name the client sends. **Fix:** have `_ws_user()` return the user and pass `user["username"]` everywhere. Treat `clientName` as display-only, or drop it.

### 7. More blocking work on the event loop
- `app.py:958` and `app.py:951`: `shell.close()` → `PtyProcess.terminate(force=True)` sleeps `delayafterterminate` (0.1 s) up to four times, inside an async handler, on every kubectl-console disconnect. Run it in a thread, as `terminal.Session.close` already does.
- `app.py:160-241`: setup and user management call `_save()` (a k8s API round trip) and scrypt inside `async def`.
- `actionlog.record()` (SQLite `INSERT` plus `commit`, which fsyncs on the PVC, possibly network storage) runs on the loop from `api_apply`, `fs_write`, `fs_upload`, `fs_op` and `ws_terminal`'s join path.
- `app.py:863`: `session.write_stdin()` does a synchronous websocket-client `send` under a lock. A large paste into a slow exec stream blocks the loop until the socket drains.

### 8. `/healthz` shares the threadpool with long-running work
`healthz`/`readyz` are sync `def` routes, so they run in Starlette's anyio threadpool (40 tokens by default). The same pool runs every sync fsops route (exec timeouts of 30-300 s), `api_debug` (polls up to 30 s), the topology summary, and **every streaming download**, because sync generators are iterated in that pool for the whole transfer. Enough concurrent downloads or slow execs exhaust the pool, `/healthz` queues behind them, the liveness probe fails, and kubelet kills the pod with every live session. **Fix:** make `healthz`/`readyz`/`metrics` `async def` (they do no I/O). Consider async generators for downloads, or a dedicated executor.

### 9. Output can grow without bound in memory
- `app.py:835`, `app.py:907` and `app.py:976`: each terminal, kubectl and log WebSocket uses an **unbounded** `asyncio.Queue`. If the PTY or log produces faster than the browser drains (`cat` of a big file, a chatty `-f` log on a slow link), the queue grows until OOM. `broadcast.py` already uses `maxsize`; apply backpressure here (bounded queue, and drop or pause the pump when full).
- `terminal.py:86`: scrollback is `deque(maxlen=SCROLLBACK_CHUNKS=2000)` counted in *chunks*, and a chunk is whatever accumulated in one `update(timeout=1)`, which can be hundreds of KB. One session can pin tens to hundreds of MB, against a 512 Mi pod limit. Bound the buffer by total bytes.

### 10. Log download is unbounded
`app.py:664-683`: `read_namespaced_pod_log` without `tail_lines`/`limit_bytes` (the frontend sends `tailLines=0`, `logsview.js:58`) materializes the entire log in memory and then sends it as a single string. A multi-GB log OOMs the pod. **Fix:** stream with `_preload_content=False` through a `StreamingResponse`, and/or set `limit_bytes`.

### 11. RBAC wider than needed
`deploy/tifera.yaml:51` and `helm/.../rbac.yaml:40` grant `pods/attach` and `pods/portforward` (`get` and `create`), but no code attaches or port-forwards (`incluster.py:99` even self-checks `portforward`). Port-forward to any pod in the cluster is a strong lateral-movement primitive once #2 applies. Cluster-wide `get/list secrets` exists only to list Secret *names* for the palette. **Fix:** remove `attach` and `portforward` from all three places. Put Secret listing behind a chart flag (`rbac.allowSecrets`), and document it plainly: RBAC cannot grant "names only", so this means read access to every Secret.

### 12. Sessions cannot be revoked
Tokens are stateless (`auth.py:184-217`). `logout` only deletes the cookie, and `set_password` does not invalidate existing tokens, so a stolen cookie stays valid for up to `SESSION_TTL` (12 h) after the victim logs out or changes password. **Fix:** add a per-user `token_version` (or `pw_changed_at`) to the user record and the token payload, and compare it in `verify_token`. Bump it on password change and on an explicit "sign out everywhere".

### 13. Anonymous viewer access is always on
`POST /api/auth/viewer` hands a viewer session to anyone with network access. Viewers can `GET /api/describe/{ConfigMap,Deployment,StatefulSet,DaemonSet,...}`, which shows ConfigMap contents and plaintext `env:` values in pod templates. Those commonly hold credentials, even though they shouldn't. This is documented as "non-sensitive", but it is often not. **Fix:** add `TIFERA_ANONYMOUS_VIEWER` (default **off**) and/or a viewer-mode setting that hides ConfigMap data and container `env` values.

### 14. The cluster-wide events feed is not "latest"
`app.py:467-486`: `list_event_for_all_namespaces(limit=500)` returns the first 500 events in the API's key order (namespace/name), *then* sorts them by time. On any non-trivial cluster the feed misses the newest events entirely. The per-namespace branch is unbounded. **Fix:** page through everything (or use a field selector or watch) and keep the newest N, or serve the feed from a short-lived cached watch.

### 15. The inventory does a full LIST every 5 minutes
`inventory.py:88-110`: when the watch ends normally (`timeout_seconds=300`), the loop calls `_resync()` again. That is a full cluster pod LIST plus a `snapshot` broadcast of every pod to every client, every 5 minutes, on exactly the large clusters that 0.3.4 was fixing. **Fix:** keep the last seen `resourceVersion` (`w.resource_version`) and re-watch from it, enable `allow_watch_bookmarks=True`, and resync only on 410.

### 16. Dropped broadcast events desync clients silently
`broadcast.py:47-54`: on `QueueFull` the message is dropped with a warning. If that message was a pod `delete` or a presence change, the client's state stays wrong until the next full snapshot (up to 5 minutes, or never once #15 is fixed). **Fix:** on overflow, mark the subscriber as dirty, clear its queue and enqueue one fresh `snapshot`/`hello`, or close the socket so the client reconnects and gets `hello`.

### 17. Auth state is mutated before persistence
`auth.py:117-180`: `setup`, `add_user`, `set_role`, `set_password` and `remove_user` change `self._users` (and `setup` sets the key) and *then* call `_save()`. If `_save()` raises (RBAC, API down), memory and the Secret disagree. For example, setup "succeeds" in memory, `is_setup()` returns True and a session cookie is not issued, but the next restart is back in setup mode. A deleted user also comes back after a restart. **Fix:** build the new state as a copy, persist it, then swap it in.

### 18. Supply chain and reproducibility
- `backend/Dockerfile:11-12`: kubectl comes from `dl.k8s.io` with **no sha256 verification**. Without `KUBECTL_VERSION` it fetches "latest stable" at build time, so two arches in the same release can differ. Verify against the published `.sha256` and pin a default version.
- `requirements.txt` uses only `>=` lower bounds and CI and the image install the newest versions, so a breaking FastAPI, Starlette or kubernetes-client release changes behaviour without any code change. Add a constraints/lock file (`pip-compile`) for the image and CI.
- Base images (`python:3.12-slim`, `curlimages/curl:8.11.0`) are not pinned by digest.

---

## Low

**19. Option injection in fsops.** `fsops.py:159`, `:171`, `:193`, `:217`, `:237-253`: user paths go straight into argv (`ls -lnA PATH`, `rm -rf PATH`, `mv SRC DST`, `cat`, `head`, `stat`, `chmod MODE PATH`) with no `--`. A file named `-r` or `--help` cannot be listed, read or deleted correctly, and `mv`/`rm` may act on the wrong thing. Operators already have shells, so impact is low, but behaviour is wrong. Insert `--` before path arguments (supported by both busybox and GNU), or normalize relative paths to `./-name`.

**20. Upload size limit enforced only on the client-supplied `total`.** `app.py:582` checks `total` from the query string; omit it (or send 0) and `append=1` chunks are unlimited. Track bytes per upload on the server, or check the file size with `stat` before appending. Also note that each chunk (up to `UPLOAD_CHUNK_LIMIT` = 64 MiB) is fully buffered in memory; several parallel uploads near that size approach the pod limit. Consider lowering it to match the client's 8 MiB.

**21. Viewer information exposure.** `/ws/events` sends viewers `presence` (session IDs, client IDs, names, which containers have shells) and `editor` events (file paths being edited). `/api/topology?mounts=1` returns Secret *names* (`topology.py:128`), which contradicts "Viewers never see Secrets (not even names)" (`app.py:371`). Filter both by role.

**22. Per-frame UTF-8 decoding in terminals.** `terminal.py:154` decodes each browser frame as UTF-8 with `replace` before writing it to the exec stream. The exec stream is not opened with `binary=True` (`terminal.py:46-49`), so output is decoded per WebSocket frame too. Multibyte characters split across frame boundaries become U+FFFD, and binary pastes are corrupted. Use `binary=True` and pass bytes through unchanged, the way kubeshell already does.

**23. Lost exit status counts as success.** `fsops._exit_info` returns `(0, "")` when the status channel is missing or unparseable (`fsops.py:57-66`), so a write cut off mid-stream can report success. `download()` ignores stderr and exit status, so a failing `tar` or `cat` produces a truncated 200 that looks like a valid file. At least log stderr, and for tar, consider buffering the first chunk to detect an early failure.

**24. Action log growth.** `actionlog.py` has no retention or vacuum. On the 1 GiB PVC it eventually fills, and then the action log *and* snippets (same file) start failing. `export_jsonl` silently truncates to 100k rows (`actionlog.py:86`). `api_actions(limit=-1)` becomes `LIMIT -1`, which means unlimited in SQLite (`app.py:690`); clamp the lower bound too. Two connections write to the same database with no WAL; enable `PRAGMA journal_mode=WAL` and a `busy_timeout`.

**25. Smaller items:**
- `/docs`, `/redoc` and `/openapi.json` are public, because the auth gate only covers `/api/` (`app.py:126`). They disclose the full API surface, and Swagger UI's CDN assets are blocked by the CSP anyway. Set `docs_url=None, redoc_url=None, openapi_url=None`, or put them behind the gate.
- Username enumeration: `verify()` skips scrypt for unknown users (`auth.py:130-135`), so response time reveals valid usernames. Run a dummy hash.
- `_validate_username` allows control characters, spaces and very unusual Unicode. Restrict it to `[A-Za-z0-9._@-]{1,64}`.
- Recording header is always `width: 80, height: 24` (`terminal.py:98`), and resizes are not recorded (`"r"` events), so playback of wide sessions wraps incorrectly.
- `topology._owner` maps any ReplicaSet with a `-` to a Deployment by stripping the last segment (`topology.py:37-40`). A standalone ReplicaSet such as `my-rs` gets the bogus Deployment name `my`. Check `pod-template-hash` in the labels.
- `debug.create_debug_container` only looks at the pod-level `runAsNonRoot`. In Pod Security Admission `restricted` namespaces, or with container-level `runAsNonRoot`, the root debug container is still rejected.
- Helm: `TIFERA_AUTH_SECRET` and `TIFERA_SESSION_TTL` are not exposed, although the README says Helm exposes all env vars. The `-auth` Role hardcodes `resourceNames: ["tifera-auth"]`, so two releases in one namespace share, and overwrite, one auth Secret. Template the name from the release.
- `fs_download` records the action before streaming starts, so failed or cancelled downloads are logged as downloads.
- Unbounded number of kubectl consoles, each a bash process, and terminal sessions per user. Add a per-user cap.
- The client ID in `localStorage` survives logout, so a different user on the same browser inherits it. That matters until #3 is fixed. Rotate it on login.

---

## Info

### 26. Documentation drift (stale "no auth" statements)
- `backend/tifera/__main__.py:37-40` logs *"TifEra has no console authentication by design: anyone who can reach the Service holds the full power of this pod's ServiceAccount"* at every startup. That is now false and alarming for anyone reading the logs.
- `backend/tifera/config.py:1-6`: "no auth-related configuration", yet `AUTH_SECRET_NAME`, `SESSION_TTL_SECONDS` and `SESSION_COOKIE` live in that file.
- `backend/tifera/actionlog.py:3-5` and SECURITY.md's checklist: identities "self-declared", which is now true only because of #6.
- `deploy/helm/tifera/templates/networkpolicy.yaml:2`: "the only access control TifEra has".
- `deploy/helm/tifera/values.yaml:16` and the Service comment in `deploy/tifera.yaml`: "widens who holds full operator power".

### 27. Test and CI gaps
- No test pins invariant #2. Add a parametrized test that walks `app.routes` and asserts the required role for every REST path and method (via `_min_role`) and every WebSocket (by calling it with a viewer cookie, using FastAPI's `TestClient` with the lifespan disabled). That would catch a new route that is accidentally reachable.
- No tests for `mask_secret` (#5), session ownership (#3), auth load and setup failure modes (#1, #17), `fsops` argv construction (#19), or `_owner`.
- CI runs no linter (ruff would catch, for example, the redundant `[shell, "-i"] if ... else [shell, "-i"]` at `kubeshell.py:72`). It runs no `helm lint` / `helm template` and has no check that the manifest's ClusterRole, the chart's ClusterRole and `REQUIRED_ACCESS` agree. A drift check is easy to script.
- `release.yml` only *warns* when Chart `appVersion` does not match the tag; make it fail, and also check `__init__.__version__` and the manifest image tag.

---

## Suggested order of work

1. **#1, #4, #3, #5.** Small, contained fixes that close real boundary breaks, each with a unit test.
2. **#2.** Needs a design decision (where the signing key lives, and what the kubectl console may read). Decide that first, then implement it together with #11 (trim RBAC).
3. **#6, #7, #8, #9, #10.** Accountability, event-loop and memory hardening. These matter most during long shifts on big clusters.
4. **#12-#18.** Then the Low and Info items opportunistically. Add the route-role test from #27 early so later work can't regress invariant #2.
