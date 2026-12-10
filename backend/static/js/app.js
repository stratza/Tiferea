// TifEra console bootstrap. Authentication runs first; the rest of the app is
// wired only after a session exists (boot), and gated by role.

import { $, el, setClientName, toast } from './util.js';
import { canKubectl, canOperate, connect, isMine, isViewer, on, state } from './state.js';
import * as tree from './tree.js';
import { broadcastLine, refreshThemes } from './terminal.js';
import { openMetrics } from './metricsview.js';
import { openTopology } from './topologyview.js';
import { openActions, openEventsFeed, openSnippets } from './toolsview.js';
import { openKubectl } from './kubectl.js';
import { openRecordings } from './recordings.js';
import { initDashboard } from './dashboard.js';
import { initPalette, openPalette } from './palette.js';
import { initSettings, openSettings } from './settings.js';
import { initWorkspace, restoreWorkspace } from './workspace.js';
import { initAuth, userMenu } from './auth.js';

// -- theme (works on the login screen too) -----------------------------

function applyTheme(theme) {
  document.body.dataset.theme = theme;
  localStorage.setItem('tifera.theme', theme);
  refreshThemes();
}
applyTheme(localStorage.getItem('tifera.theme') || 'dark');
$('#theme-btn').addEventListener('click', () =>
  applyTheme(document.body.dataset.theme === 'dark' ? 'light' : 'dark'));
$('#settings-btn').addEventListener('click', openSettings);

// -- the app, wired once a session exists ------------------------------

function boot(user) {
  document.body.dataset.role = user.role;
  setClientName(user.username);   // presence/collab show the real username
  $('#sb-user').replaceChildren(userMenu(user));

  // Viewers cannot use operator-only features; hide the entry points (the
  // server enforces the real boundary regardless).
  if (isViewer()) {
    for (const v of ['kubectl', 'recordings', 'actions', 'snippets']) {
      document.querySelector(`[data-open="${v}"]`)?.classList.add('hidden');
    }
    $('#bcast-toggle')?.classList.add('hidden');
    $('#search-trigger')?.querySelector('.search-text')
      ?.replaceChildren(document.createTextNode('Search pods & views…'));
  }
  // The kubectl console runs as TifEra's ServiceAccount: admin-only unless
  // the server lowers TIFERA_KUBECTL_MIN_ROLE.
  if (!canKubectl()) document.querySelector('[data-open="kubectl"]')?.classList.add('hidden');

  initSidebarResize();

  const OPENERS = { kubectl: openKubectl, metrics: openMetrics, topology: openTopology,
                    events: openEventsFeed, actions: openActions,
                    snippets: openSnippets, recordings: openRecordings };
  for (const btn of document.querySelectorAll('#global-tabs [data-open]')) {
    btn.addEventListener('click', () => OPENERS[btn.dataset.open]());
  }
  $('#filter').addEventListener('input', (e) => tree.setFilter(e.target.value));
  $('#search-trigger').addEventListener('click', openPalette);

  if (canOperate()) {
    $('#bcast-toggle').addEventListener('click', () => {
      const bar = $('#bcast-bar');
      bar.classList.toggle('hidden');
      if (!bar.classList.contains('hidden')) $('#bcast-input').focus();
    });
    $('#bcast-input').addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && e.target.value) { broadcastLine(e.target.value); e.target.value = ''; }
    });
  }

  wireStatusBar();
  updateConn();
  tree.init();
  initDashboard();
  initPalette();
  initSettings();
  initWorkspace();
  connect();
}

// -- resizable sidebar (feature 6) -------------------------------------

function initSidebarResize() {
  const saved = parseInt(localStorage.getItem('tifera.sidebarWidth') || '', 10);
  if (saved >= 240 && saved <= 640) $('#sidebar').style.width = `${saved}px`;
  let dragging = false;
  $('#sidebar-resize').addEventListener('mousedown', (e) => { dragging = true; e.preventDefault(); document.body.classList.add('resizing'); });
  window.addEventListener('mousemove', (e) => {
    if (!dragging) return;
    $('#sidebar').style.width = `${Math.min(640, Math.max(240, e.clientX))}px`;
  });
  window.addEventListener('mouseup', () => {
    if (!dragging) return;
    dragging = false;
    document.body.classList.remove('resizing');
    localStorage.setItem('tifera.sidebarWidth', String(parseInt(getComputedStyle($('#sidebar')).width, 10)));
  });
}

// -- status bar --------------------------------------------------------

function podBad(p) {
  const r = (p.reason || p.phase || '').toLowerCase();
  if (p.phase === 'Failed' || r.includes('crash') || r.includes('error') || r.includes('backoff')) return true;
  if (p.phase === 'Running' && !p.containers.every((c) => c.ready)) return true;
  return false;
}
function updateCounts() {
  const pods = [...state.pods.values()];
  const running = pods.filter((p) => p.phase === 'Running' && p.containers.every((c) => c.ready)).length;
  const issues = pods.filter(podBad).length;
  $('#sb-counts').replaceChildren(
    el('span', { class: 'sb-metric', title: 'Pods' }, el('span', { class: 'sb-dot ok' }), `${running} running`),
    el('span', { class: `sb-metric ${issues ? 'warn' : ''}`, title: 'Pods with issues' },
       el('span', { class: `sb-dot ${issues ? 'bad' : 'muted'}` }), `${issues} issues`),
    el('span', { class: 'sb-metric', title: 'Total pods' }, `${pods.length} pods`));
  let sessions = 0;
  for (const list of state.presence.values()) sessions += list.length;
  $('#sb-sessions').textContent = sessions ? `${sessions} session${sessions > 1 ? 's' : ''}` : '';
}
function updateConn() {
  const ok = state.connected;
  $('#sb-conn').classList.toggle('online', ok);
  $('#sb-conn').classList.toggle('offline', !ok);
  $('#sb-conn-text').textContent = ok ? 'Connected' : 'Reconnecting…';
}

function wireStatusBar() {
  on('hello', () => {
    const id = state.identity;
    $('#sb-cluster').textContent = `${id.namespace}/${id.pod} @ ${id.node || '?'}`;
    $('#sb-version').textContent = `v${id.version}`;
    updateCounts();
    restoreWorkspace();
  });
  on('pods', updateCounts);
  on('presence', updateCounts);

  const knownShared = new Set();
  on('presence', (m) => {
    const shared = (m.sessions || []).filter((s) => s.shared && !isMine(s));
    const ids = new Set(shared.map((s) => s.sessionId));
    for (const s of shared) {
      if (!knownShared.has(s.sessionId) && canOperate()) {
        toast(`${s.owner || s.clientName || 'someone'} is sharing a shell in ${m.target} - `
              + 'click "join" in the tree to collaborate', 'info', 6000);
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
    banner.textContent = `ServiceAccount is missing permissions: ${state.rbac.join(', ')} - `
      + 'some features will fail. Fix the ClusterRole in deploy/tifera.yaml.';
    banner.classList.remove('hidden');
  });
  on('metrics', () => {
    $('#metrics-banner').classList.toggle('hidden', state.metrics.available !== false);
  });
  on('conn', () => {
    document.body.classList.toggle('disconnected', !state.connected);
    updateConn();
    if (!state.connected) toast('events connection lost - reconnecting…', 'warn', 2500);
  });
}

// -- entry -------------------------------------------------------------

initAuth(boot);
