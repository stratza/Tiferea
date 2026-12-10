---
paths:
  - "backend/tifera/**/*.py"
  - "backend/tests/**/*.py"
---

# Backend rules (backend/tifera)

## Structure
- `app.py` holds every route and WebSocket; modules hold logic and singletons
  (`sessions`, `kubeshell.shells`, `inventory`, `metrics_poller`, `broadcaster`,
  `actionlog`, `snippet_store`, `runbook_store`, `presence`, `editors`, `resource_index`,
  `auth.store`, `audit.forwarder`, `nodeshell.reaper`, `browse.discovery`).
- Pure logic lives in pure functions (`diagnose.diagnose`, `workloads.summarize`/`rollback_template`,
  `nodes.drain_plan`, `gitops.managed_by`, `oidc.map_groups`) so it is unit-tested without a cluster.
- `actionlog.record()` also feeds `audit.forwarder.emit()` - never block or raise there.
  Singletons are started/stopped in `app.lifespan` — register new ones there.
- Every handler may assume an already-configured in-cluster k8s client
  (`verify_or_die()` ran before `app` was imported). Never call `config.load_*` elsewhere.
- Config comes only from env vars in `config.py`. Add new knobs there (`TIFERA_*`),
  then document them in README's config table and Helm `values.yaml`/deployment template.

## Async / threading
- Sync `def` routes run in FastAPI's threadpool — fine for blocking k8s calls.
- In `async def` routes and WebSocket handlers, wrap every blocking call in
  `await asyncio.to_thread(...)`. Never call `resp.close()` of a streaming urllib3
  response on the loop (see `logs.py::LogStream.close` — use `shutdown()`).
- Worker threads publish to the browser via `broadcaster.publish({...})` (thread-safe).
- Worker threads stream bytes to a WebSocket through `wsbridge.Outbox` (byte-bounded):
  `block=True` = backpressure (logs, kubectl), `block=False` = drop the slow client with 4408
  (shared terminal PTYs). Never use an unbounded queue per socket.
- Bodies: `_json(request)` (400 on bad JSON), `_read_body(request, limit)` (413 over the cap).
- `auth.store` mutations go through `_update(change)`: write the Secret first, swap memory after.
  Its states are UNKNOWN/ABSENT/READY - only ABSENT allows setup, never on a read error.
- Daemon threads have no supervisor: guard each loop iteration / per-session step
  with try/except + `log.exception`, or one error stops the worker forever.

## Security checklist for any new endpoint
1. Role: REST default is operator via `_min_role` (checked against `auth.max_role(user)`, the
   highest role anywhere); add to `_VIEWER_GET`/`_VIEWER_GET_PREFIXES` only for non-sensitive
   GETs (`_VIEWER_POST` for the few viewer-safe POSTs); admin-only: `/api/auth/users*` and non-GET
   `/api/nodes/*`. **Then the namespace:** `_need(request, ns, role)` in the handler (grants are
   per namespace; restricted users have no role outside them), `_need_cluster` for cluster-wide
   data, `_sees(user, ns)` to filter lists. WS: `_origin_ok(ws)` then
   `_ws_user(ws, role, namespace=ns)` (or `cluster=True`) *before* `ws.accept()`; close codes 4403
   (origin) / 4401 (auth); long-lived WS also run `_revocation_watch`. Anything broadcast on
   `/ws/events` must be namespace-filterable in `_view_for`. List the route in `tests/test_app.py`.
   Anything that execs into a pod calls `_check_pod_access(user, ns, pod)` (TifEra's own pods are
   admin-only: they hold its SA token, which can read the auth Secret's signing key).
   Viewer-visible data goes through `resources.redact_for_viewer` / `_scrub_for_viewer`.
2. Mutating or sensitive actions → `actionlog.record(...)` with `_client_of(request)`.
3. Secret values never leave the server (`resources.mask_secret`); names only in indexes/topology.
4. User-supplied file names/paths: validate strictly (see `recordings._safe_path`).
5. k8s errors → map to HTTP (`_fs` helper: ExecError→400, ApiException→502).

## fsops
- Exec protocol cannot half-close stdin: readers use `head -c <n>` with an exact byte count.
- No staging on TifEra's filesystem (rootfs is read-only; only `/data` and `/tmp` writable).

## Tests
- No cluster in tests. Construct objects directly (e.g. `AuthStore()` with `_signing_key` set);
  use `tmp_path` + monkeypatch `cfg.DATA_DIR` for SQLite stores.
- Run: `PYTHONPATH=backend python -m pytest backend/tests -q`.
