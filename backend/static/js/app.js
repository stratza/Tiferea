// TifEra console bootstrap. Authentication runs first; the rest of the app is
// wired only after a session exists (boot), and gated by role.

import { $, api, el, setClientName, toast } from './util.js';
import { canKubectl, canOperate, canOperateIn, connect, isMine, isViewer, on, state } from './state.js';
import * as tree from './tree.js';
import { broadcastLine, refreshThemes } from './terminal.js';
import { openMetrics } from './metricsview.js';
import { openTopology } from './topologyview.js';
import { openActions, openEventsFeed, openSnippets } from './toolsview.js';
import { openKubectl } from './kubectl.js';
import { openRecordings } from './recordings.js';
import { openWorkloads } from './workloads.js';
import { openNodes } from './nodes.js';
import { openBrowser } from './browser.js';
import { openPodsTable } from './podstable.js';
import { openRunbooks } from './runbooks.js';
import { initDashboard } from './dashboard.js';
import { initPalette, openPalette } from './palette.js';
import { initSettings, openSettings } from './settings.js';
import { initWorkspace, restoreWorkspace } from './workspace.js';
import { initAuth, userMenu } from './auth.js';
import { currentView, onViewChange, showHome } from './tabs.js';
import { SCREENS, initHelp, openHelp, setHelpActions } from './help.js';
import { icon, logoMark } from './icons.js';
import { isIssue } from './pods.js';

// -- static chrome (works on the login screen too) ---------------------

for (const node of document.querySelectorAll('[data-icon]')) {
  node.prepend(icon(node.dataset.icon, node.classList.contains('rail-btn') ? 18 : 15));
  if (node.tagName === 'SPAN' && node.childElementCount === 1 && !node.textContent) {
    node.style.display = 'contents';
  }
}
$('#brand-mark').replaceWith(logoMark(22));

function applyTheme(theme) {
  document.body.dataset.theme = theme;
  localStorage.setItem('tifera.theme', theme);
  $('#theme-btn').replaceChildren(icon(theme === 'dark' ? 'sun' : 'moon', 17));
  refreshThemes();
}
applyTheme(localStorage.getItem('tifera.theme') || 'dark');
$('#theme-btn').addEventListener('click', () =>
  applyTheme(document.body.dataset.theme === 'dark' ? 'light' : 'dark'));
$('#settings-btn').addEventListener('click', openSettings);
$('#help-btn').addEventListener('click', () => openHelp());
initHelp();

// The sidebar shows labels; collapsed it is the icon rail. Narrow windows
// start collapsed unless the user chose otherwise.
function setNavCollapsed(on, remember = true) {
  document.body.classList.toggle('nav-collapsed', on);
  $('#nav-collapse .nav-label').textContent = on ? 'Expand menu' : 'Collapse menu';
  $('#nav-collapse').setAttribute('aria-expanded', String(!on));
  if (remember) localStorage.setItem('tifera.navCollapsed', on ? '1' : '0');
}
{
  const saved = localStorage.getItem('tifera.navCollapsed');
  setNavCollapsed(saved === null ? window.innerWidth < 1280 : saved === '1', false);
  $('#nav-collapse').addEventListener('click', () =>
    setNavCollapsed(!document.body.classList.contains('nav-collapsed')));
}
// Each sidebar entry explains its page on hover (same text as the page intro).
for (const btn of document.querySelectorAll('#rail .nav-item')) {
  const key = btn.dataset.open || (btn.dataset.view === 'home' ? 'home' : null)
    || { 'inv-btn': 'inventory', 'bcast-toggle': 'broadcast' }[btn.id];
  if (key && SCREENS[key]) btn.title = SCREENS[key].text;
}

// -- the app, wired once a session exists ------------------------------

const OPENERS = { kubectl: openKubectl, metrics: openMetrics, topology: openTopology,
                  events: openEventsFeed, actions: openActions,
                  snippets: openSnippets, recordings: openRecordings,
                  pods: openPodsTable, workloads: openWorkloads, nodes: openNodes,
                  browser: openBrowser, runbooks: openRunbooks };
// rail button -> the tab id its view opens as (for the active highlight)
const VIEW_TAB = { kubectl: 'kubectl', metrics: 'metrics', topology: 'topology',
                   events: 'eventsfeed', actions: 'actions', snippets: 'snippets',
                   recordings: 'recordings', pods: 'podstable', workloads: 'workloads',
                   nodes: 'nodes', browser: 'browser', runbooks: 'runbooks' };

function boot(user) {
  document.body.dataset.role = user.role;
  setClientName(user.username);   // presence/collab show the real username
  $('#account').replaceChildren(userMenu(user));

  // Viewers cannot use operator-only features; hide the entry points (the
  // server enforces the real boundary regardless).
  if (isViewer()) {
    for (const v of ['kubectl', 'recordings', 'actions', 'snippets', 'runbooks']) {
      document.querySelector(`[data-open="${v}"]`)?.classList.add('hidden');
    }
    $('#bcast-toggle')?.classList.add('hidden');
    $('#search-trigger .search-text').textContent = 'Jump to a pod or view';
  }
  // The kubectl console runs as TifEra's ServiceAccount: admin-only unless
  // the server lowers TIFERA_KUBECTL_MIN_ROLE.
  if (!canKubectl()) document.querySelector('[data-open="kubectl"]')?.classList.add('hidden');
  // Users limited to some namespaces get no cluster-scoped views.
  if (user.restrict) document.querySelector('[data-open="nodes"]')?.classList.add('hidden');
  hideEmptyNavGroups();
  initCluster();
  registerHelpActions();

  initRail();
  initSidebar();

  $('#filter').addEventListener('input', (e) => tree.setFilter(e.target.value));
  $('#search-trigger').addEventListener('click', openPalette);

  if (canOperate()) {
    $('#bcast-toggle').addEventListener('click', toggleBroadcast);
    $('#bcast-input').addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && e.target.value) { broadcastLine(e.target.value); e.target.value = ''; }
    });
  }

  wireChrome();
  updateConn();
  tree.init();
  initDashboard();
  initPalette();
  initSettings();
  initWorkspace();
  connect();
}

// A group heading whose every entry is hidden for this role goes too.
function hideEmptyNavGroups() {
  for (const head of document.querySelectorAll('#rail .nav-group')) {
    let n = head.nextElementSibling;
    let any = false;
    while (n && !n.classList.contains('nav-group') && !n.classList.contains('rail-spacer')) {
      if (!n.classList.contains('hidden')) any = true;
      n = n.nextElementSibling;
    }
    head.classList.toggle('hidden', !any);
  }
}

function revealInventory() {
  if (document.body.classList.contains('inv-hidden')) $('#inv-btn').click();
  $('#filter')?.focus();
}

// What the help center's buttons may open: only what this user can use.
function registerHelpActions() {
  const allowed = (v) => {
    const btn = document.querySelector(`[data-open="${v}"]`);
    return btn && !btn.classList.contains('hidden') ? OPENERS[v] : undefined;
  };
  setHelpActions({
    palette: openPalette, home: showHome, inventory: revealInventory,
    ...Object.fromEntries(Object.keys(OPENERS).map((v) => [v, allowed(v)]).filter(([, f]) => f)),
    broadcast: canOperate() ? toggleBroadcast : undefined,
  });
}

function toggleBroadcast() {
  const bar = $('#bcast-bar');
  bar.classList.toggle('hidden');
  const open = !bar.classList.contains('hidden');
  $('#bcast-toggle').setAttribute('aria-pressed', String(open));
  if (open) $('#bcast-input').focus();
}

// -- cluster name + switcher to other TifEra consoles -------------------------

async function initCluster() {
  let cfg;
  try { cfg = await api('/api/config'); } catch { return; }
  const box = $('#cluster');
  const others = cfg.otherConsoles || [];
  if (!cfg.clusterName && !others.length) return;
  if (cfg.clusterName) document.title = `${cfg.clusterName} · TifEra`;
  const menu = el('div', { class: 'menu hidden', role: 'menu' },
    el('div', { class: 'menu-label', text: 'Other clusters' }),
    ...others.map((o) => el('a', { class: 'menu-item', role: 'menuitem', href: o.url, rel: 'noopener' },
      icon('server', 14), el('span', { class: 'grow', text: o.name }), icon('external', 13))));
  const btn = el('button', { class: 'cluster-btn', title: others.length ? 'Switch cluster' : 'Cluster',
    'aria-haspopup': others.length ? 'menu' : null,
    onclick: (e) => { if (!others.length) return; e.stopPropagation(); menu.classList.toggle('hidden'); } },
  el('span', { class: 'cluster-dot' }),
  el('span', { class: 'cluster-name', text: cfg.clusterName || 'this cluster' }),
  others.length ? icon('chevronDown', 12) : null);
  document.addEventListener('mousedown', (e) => { if (!box.contains(e.target)) menu.classList.add('hidden'); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') menu.classList.add('hidden'); });
  box.replaceChildren(btn, others.length ? menu : '');
  box.classList.remove('hidden');
}

// -- rail ----------------------------------------------------------------

function initRail() {
  for (const btn of document.querySelectorAll('#rail [data-open]')) {
    btn.addEventListener('click', () => OPENERS[btn.dataset.open]());
  }
  $('#rail [data-view="home"]').addEventListener('click', showHome);
  onViewChange(markRail);
  markRail();
}

function markRail() {
  const view = currentView();
  $('#rail [data-view="home"]').classList.toggle('active', view === 'home');
  for (const btn of document.querySelectorAll('#rail [data-open]')) {
    btn.classList.toggle('active', view === VIEW_TAB[btn.dataset.open]);
  }
}

// -- inventory panel: show/hide + resize -----------------------------------

function initSidebar() {
  const invBtn = $('#inv-btn');
  const setHidden = (hidden) => {
    document.body.classList.toggle('inv-hidden', hidden);
    invBtn.setAttribute('aria-pressed', String(!hidden));
    localStorage.setItem('tifera.inventoryHidden', hidden ? '1' : '0');
  };
  setHidden(localStorage.getItem('tifera.inventoryHidden') === '1');
  invBtn.addEventListener('click', () => setHidden(!document.body.classList.contains('inv-hidden')));

  const sidebar = $('#sidebar');
  const saved = parseInt(localStorage.getItem('tifera.sidebarWidth') || '', 10);
  if (saved >= 240 && saved <= 640) sidebar.style.width = `${saved}px`;
  let dragging = false;
  $('#sidebar-resize').addEventListener('mousedown', (e) => {
    dragging = true; e.preventDefault(); document.body.classList.add('resizing');
  });
  window.addEventListener('mousemove', (e) => {
    if (!dragging) return;
    const left = sidebar.getBoundingClientRect().left;
    sidebar.style.width = `${Math.min(640, Math.max(240, e.clientX - left))}px`;
  });
  window.addEventListener('mouseup', () => {
    if (!dragging) return;
    dragging = false;
    document.body.classList.remove('resizing');
    localStorage.setItem('tifera.sidebarWidth', String(parseInt(getComputedStyle(sidebar).width, 10)));
  });
}

// -- connection pill, home badge, banners -----------------------------------

function updateBadge() {
  let issues = 0;
  for (const p of state.pods.values()) if (isIssue(p)) issues++;
  const badge = $('#home-badge');
  badge.textContent = issues > 99 ? '99+' : String(issues);
  badge.classList.toggle('hidden', !issues);
  $('#rail [data-view="home"]').setAttribute('aria-label',
    issues ? `Home, ${issues} pod${issues > 1 ? 's' : ''} need attention` : 'Home');
}

function updateConn() {
  const ok = state.connected;
  const pill = $('#conn-pill');
  pill.classList.toggle('online', ok);
  pill.classList.toggle('offline', !ok);
  $('#conn-text').textContent = ok ? 'Live' : 'Reconnecting…';
  const id = state.identity;
  pill.title = id.pod
    ? `${ok ? 'Connected' : 'Reconnecting'} · console pod ${id.namespace}/${id.pod} `
      + `on ${id.node || '?'} · TifEra v${id.version}`
    : (ok ? 'Connected' : 'Reconnecting');
}

function wireChrome() {
  on('hello', () => {
    $('#conn-version').textContent = state.identity.version ? `v${state.identity.version}` : '';
    updateConn();
    updateBadge();
    restoreWorkspace();
  });
  on('pods', updateBadge);

  const knownShared = new Set();
  on('presence', (m) => {
    const shared = (m.sessions || []).filter((s) => s.shared && !isMine(s));
    const ids = new Set(shared.map((s) => s.sessionId));
    for (const s of shared) {
      if (!knownShared.has(s.sessionId) && canOperateIn(m.target.split('/')[0])) {
        toast(`${s.owner || s.clientName || 'someone'} is sharing a shell in ${m.target}. `
              + 'Join it from Home or from the inventory.', 'info', 6000);
      }
    }
    for (const id of [...knownShared]) {
      if ((m.sessions || []).some((s) => s.sessionId === id) && !ids.has(id)) knownShared.delete(id);
    }
    ids.forEach((id) => knownShared.add(id));
  });

  on('rbac', () => {
    const banner = $('#rbac-banner');
    if (!state.rbac || !state.rbac.length) { banner.classList.add('hidden'); return; }
    banner.replaceChildren(icon('warning', 15),
      `The ServiceAccount is missing permissions: ${state.rbac.join(', ')}. `
      + 'Some features will fail until the ClusterRole in deploy/tifera.yaml is fixed.');
    banner.classList.remove('hidden');
  });
  on('metrics', () => {
    $('#metrics-banner').classList.toggle('hidden', state.metrics.available !== false);
  });
  on('conn', () => {
    document.body.classList.toggle('disconnected', !state.connected);
    updateConn();
    if (!state.connected) toast('Events connection lost. Reconnecting…', 'warn', 2500);
  });
}

// -- entry -------------------------------------------------------------

initAuth(boot);
