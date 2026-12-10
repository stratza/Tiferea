---
paths:
  - "backend/static/**"
---

# Frontend rules (backend/static)

- Vanilla ES modules, **no build step, no npm, no CDN**. CSP is
  `default-src 'self'; style-src 'self' 'unsafe-inline'` — no inline scripts, no remote assets.
  Third-party code only vendored into `static/vendor/` (currently xterm.js + fit/search addons, and the Geist/Geist Mono woff2 fonts in `vendor/fonts/`) and only with good reason.
- Build DOM with `el(tag, attrs, ...children)` from `util.js`; avoid `innerHTML` with dynamic data.
  Use `api()` for fetch, `wsUrl()` for WebSockets, `qsClient()` to append clientId/clientName, `toast()` for feedback.
- Global state lives in `state.js` and is fed by `/ws/events`. Subscribe with `on(type, fn)`;
  any view that can be closed **must** call `off(type, fn)` on close (leaks fixed in 0.3.5).
- New views: export `openX()` that uses `tabs.js` `focusOrBlink(id)` / `addTab({...})`; register
  global-tab buttons in `app.js` `OPENERS`; add palette entries in `palette.js`; give it a
  `restore` descriptor if it should survive reload (workspace.js).
- Role gating in the UI (`canOperate()`, `isViewer()`, `isAdmin()`, `canKubectl()`, `body[data-role]`) is
  cosmetic — the server must enforce the same rule. Hide operator-only entry points for viewers in `app.js boot()`.
  `canKubectl()` follows the server's `kubectlRole` (from `/api/auth/state`, admin by default).
- Session ownership is by **username**: use `isMine(session)` (`session.owner === state.user.username`),
  never `clientId` (presence no longer carries it). `sessionLabel(s)` shows the owner.
- WS close codes: 4401 = not permitted / session revoked (don't auto-reconnect), 4403 = bad origin,
  4408 = terminal output backlog exceeded (auto-reattach with replay).
- Theming via CSS variables in `css/app.css` (`body[data-theme=dark|light]`); charts read colors at draw time.
- Design system ("Graphite", chosen from the G2 mockups): use the tokens, never literal colours
  (`--page/--panel/--card/--raised/--input`, `--line*`, `--fg/--fg-2/--muted/--faint`, `--accent*`,
  `--ok/--warn/--bad` with `-bg/-ink`, `--font-sans/--font-mono`, `--term-bg`). Icons come from
  `icons.js` `icon(name, size)` (no emoji); avatars from `initials()`/`avatarTone()`.
  Pod health comes from `pods.js` (`healthTone`, `isIssue`, `isFailing`…), not local copies.
  Full-page views use `.page > .page-head + .kpis/.card`; toolbars use `.term-toolbar`/`.fs-toolbar`.
- Home is a state in `tabs.js`, not a tab: `showHome()`, `isHomeVisible()`, `onViewChange(fn)`.
  `dashboard.js` renders only while Home is visible. Every tab passes an `icon` to `addTab`.
- No local run: to eyeball UI changes, serve `backend/static` with a stub `fetch`/`WebSocket`
  and screenshot it with headless Chrome. Don't commit the stub.
- localStorage keys are prefixed `tifera.`.
- Syntax check: `for f in backend/static/js/*.js; do node --input-type=module --check < "$f" || echo "FAIL $f"; done`
