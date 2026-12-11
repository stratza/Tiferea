// Home: the dashboard shown when no tab is in front - greeting, headline
// cards, what needs attention, live sessions, namespaces and recent activity.
// Everything comes from the /ws/events state except the activity card, which
// reads the action log (operators only; the server refuses it to viewers).

import { $, api, el, fmtBytes, fmtCpu } from './util.js';
import { canKubectl, canOperate, canOperateIn, isMine, on, state } from './state.js';
import { avatarTone, icon, initials } from './icons.js';
import { healthTone, isIssue } from './pods.js';
import { isHomeVisible, onViewChange } from './tabs.js';
import { openPalette } from './palette.js';
import { openKubectl } from './kubectl.js';
import { openMetrics } from './metricsview.js';
import { openPod, restartPod } from './podpanel.js';
import { openLogs } from './logsview.js';
import { joinSession, openTerminal } from './terminal.js';
import { openActions } from './toolsview.js';
import * as tree from './tree.js';
import { openHelp } from './help.js';

const MAX_ATTENTION = 6;
const MAX_SESSIONS = 6;
const MAX_NAMESPACES = 8;
const HIST_MAX = 120;            // cluster usage samples kept for the sparklines
const ACTIVITY_REFRESH_MS = 30000;

const hist = [];                 // [{ cpu, cpuAlloc, mem, memAlloc }], oldest first
let lastMetricsTs = null;
let activity = null;             // null until the first load
let activityAt = 0;
let activityTimer = null;
let pending = false;
let parts = null;                // section hosts, built once

// -- small helpers ---------------------------------------------------------

function avatar(name, cls = '') {
  return el('span', { class: `avatar ${avatarTone(name)} ${cls}`, text: initials(name), title: name });
}

function ago(tsSeconds) {
  const s = Math.max(0, Date.now() / 1000 - tsSeconds);
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

function plural(n, word) { return `${n} ${word}${n === 1 ? '' : 's'}`; }

function greeting() {
  const h = new Date().getHours();
  if (h >= 5 && h < 12) return 'Good morning';
  if (h >= 12 && h < 18) return 'Good afternoon';
  return 'Good evening';
}

function revealInventory() {
  if (document.body.classList.contains('inv-hidden')) $('#inv-btn')?.click();
}

function filterInventory(text) {
  revealInventory();
  const input = $('#filter');
  input.value = text;
  tree.setFilter(text);
  input.focus();
}

const SVGNS = 'http://www.w3.org/2000/svg';

// Relative-scaled line so small swings stay visible; flat data draws flat.
function sparkline(values, alt = false) {
  const svg = document.createElementNS(SVGNS, 'svg');
  svg.setAttribute('class', `spark${alt ? ' alt' : ''}`);
  svg.setAttribute('viewBox', '0 0 200 24');
  svg.setAttribute('preserveAspectRatio', 'none');
  svg.setAttribute('aria-hidden', 'true');
  if (values.length < 2) return svg;
  let lo = Math.min(...values);
  let hi = Math.max(...values);
  if (hi - lo < 2) { const mid = (hi + lo) / 2; lo = mid - 1; hi = mid + 1; }
  const pts = values.map((v, i) => {
    const x = (i / (values.length - 1)) * 200;
    const y = 21 - ((v - lo) / (hi - lo)) * 18;
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  const line = document.createElementNS(SVGNS, 'polyline');
  line.setAttribute('points', pts.join(' '));
  svg.append(line);
  return svg;
}

function hbar(segments, cls = '') {
  const shown = segments.filter((s) => s.n > 0);
  return el('div', { class: `hbar ${cls}` },
    ...(shown.length ? shown : [{ n: 1, tone: 'empty' }]).map((s) =>
      el('span', { class: s.tone, style: `flex:${s.n}` })));
}

// -- data ------------------------------------------------------------------

function recordUsage() {
  const m = state.metrics;
  if (m.available !== true || !m.nodes?.length || m.ts === lastMetricsTs) return;
  lastMetricsTs = m.ts;
  const sum = (k) => m.nodes.reduce((a, n) => a + (n[k] || 0), 0);
  hist.push({ cpu: sum('cpu'), cpuAlloc: sum('cpuAlloc'), mem: sum('mem'), memAlloc: sum('memAlloc') });
  if (hist.length > HIST_MAX) hist.shift();
}

function compute() {
  const pods = [...state.pods.values()];
  const tones = { ok: 0, warn: 0, bad: 0, done: 0 };
  const byNs = new Map();
  const issues = [];
  for (const p of pods) {
    const t = healthTone(p);
    tones[t]++;
    let ns = byNs.get(p.namespace);
    if (!ns) { ns = { name: p.namespace, total: 0, ok: 0, warn: 0, bad: 0, done: 0, cpu: 0, mem: 0 }; byNs.set(p.namespace, ns); }
    ns.total++;
    ns[t]++;
    if (isIssue(p)) issues.push(p);
  }
  if (state.metrics.available === true) {
    for (const [target, u] of Object.entries(state.metrics.pods || {})) {
      const bits = target.split('/');
      if (bits.length !== 3) continue;   // container-level entries only
      const ns = byNs.get(bits[0]);
      if (ns) { ns.cpu += u.cpu || 0; ns.mem += u.mem || 0; }
    }
  }
  issues.sort((a, b) => (healthTone(a) === 'bad' ? 0 : 1) - (healthTone(b) === 'bad' ? 0 : 1)
    || (b.restarts || 0) - (a.restarts || 0) || a.name.localeCompare(b.name));

  const sessions = [];
  for (const [target, list] of state.presence) {
    const [namespace, pod, container] = target.split('/');
    for (const s of list) sessions.push({ ...s, namespace, pod, container });
  }
  sessions.sort((a, b) => (isMine(b) - isMine(a)) || (b.shared - a.shared)
    || (b.startedAt || 0) - (a.startedAt || 0));

  return { pods, tones, byNs, issues, sessions, total: pods.length };
}

// -- sections --------------------------------------------------------------

function renderHead(d) {
  const user = state.user?.username || '';
  const sub = el('p', { class: 'page-sub' });
  if (!d.total) {
    sub.append(state.connected ? 'Waiting for the pod inventory…' : 'Connecting to the cluster…');
  } else {
    sub.append(`${plural(d.total, 'pod')} across ${plural(d.byNs.size, 'namespace')}. `);
    if (d.issues.length) {
      sub.append(el('span', { class: 'bad',
        text: `${plural(d.issues.length, 'pod')} need${d.issues.length === 1 ? 's' : ''} attention.` }));
    } else {
      sub.append('Everything is healthy.');
    }
  }
  const actions = el('div', { class: 'page-actions' },
    canOperate()
      ? el('button', { onclick: openPalette, title: 'Search for a container, then press Enter to open a shell in it' },
        icon('terminal', 15), 'Open a shell…')
      : el('button', { onclick: openPalette }, icon('search', 15), 'Find a pod'),
    el('button', { onclick: () => openHelp(), title: 'How to use TifEra (press ? any time)' }, icon('help', 15), 'Help'),
    canKubectl()
      ? el('button', { class: 'primary', onclick: openKubectl }, icon('code', 15), 'kubectl')
      : el('button', { class: 'primary', onclick: openMetrics }, icon('pulse', 15), 'Metrics'));

  parts.head.replaceChildren(
    el('div', {},
      el('div', { class: 'eyebrow',
        text: new Date().toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'long' }) }),
      el('h1', { class: 'page-title', text: user ? `${greeting()}, ${user}` : greeting() }),
      sub),
    actions);
}

// First visit: four things to know, until dismissed.
function renderWelcome() {
  if (localStorage.getItem('tifera.welcomeDone')) { parts.welcome.replaceChildren(); return; }
  const op = canOperate();
  const step = (ico, title, text, onclick) => el('button', { class: 'welcome-step', onclick },
    el('b', {}, icon(ico, 15), title), el('span', { text }));
  const dismiss = () => { localStorage.setItem('tifera.welcomeDone', '1'); parts.welcome.replaceChildren(); };
  parts.welcome.replaceChildren(el('section', { class: 'welcome-card', 'aria-label': 'Welcome' },
    el('div', { class: 'welcome-top' },
      el('div', {},
        el('h2', { text: 'Welcome to TifEra' }),
        el('p', { text: 'A console for this Kubernetes cluster, in your browser. Four things to know:' })),
      el('button', { class: 'sm ghost', onclick: dismiss }, 'Got it, hide this')),
    el('div', { class: 'welcome-steps' },
      step('search', 'Find anything', 'Press Ctrl K (or click the search bar) and type a pod, workload or page name.',
        openPalette),
      step('alert', 'See what is broken', '"Needs attention" below lists unhealthy pods. "Why?" explains each one '
        + 'and suggests a fix.', () => parts.attention.scrollIntoView({ behavior: 'smooth', block: 'start' })),
      op ? step('terminal', 'Open a shell', 'In the pod inventory on the left, click a container (the chip under a '
        + 'pod). It opens as a tab.', () => { revealInventory(); $('#filter')?.focus(); })
        : step('pulse', 'Watch usage', 'Metrics shows CPU and memory per node and container over the last hour.',
          openMetrics),
      step('help', 'Help is one key away', 'Press ? for what each page does, what your role allows, shortcuts '
        + 'and a glossary.', () => openHelp()))));
}

function usageCard(label, key, fmt, alt, summary) {
  const m = state.metrics;
  const card = el('div', { class: 'kpi' });
  if (m.available !== true) {
    card.append(
      el('div', { class: 'kpi-top' }, el('span', { text: label }),
        el('span', { text: m.available === false ? 'metrics-server not found' : 'first poll pending' })),
      el('div', { class: 'kpi-num tone-muted', text: '–' }),
      el('div', { class: 'kpi-note', text: m.available === false ? 'Install metrics-server to see usage.' : '' }));
    return card;
  }
  const used = m.nodes.reduce((a, n) => a + (n[key] || 0), 0);
  const alloc = m.nodes.reduce((a, n) => a + (n[`${key}Alloc`] || 0), 0);
  const pct = alloc ? Math.round((100 * used) / alloc) : 0;
  const series = hist.filter((h) => h[`${key}Alloc`]).map((h) => (100 * h[key]) / h[`${key}Alloc`]);
  card.title = `${label}: ${fmt(used)} used of ${fmt(alloc)} allocatable. `
    + 'The line covers the time since this page was opened.';
  card.append(
    el('div', { class: 'kpi-top' }, el('span', { text: label }),
      el('span', { text: summary(used, alloc) })),
    el('div', { class: `kpi-num ${pct > 90 ? 'tone-bad' : pct > 75 ? 'tone-warn' : ''}`, text: `${pct}%` }),
    sparkline(series, alt));
  return card;
}

function renderKpis(d) {
  const { tones } = d;
  const podsCard = el('div', {
    class: 'kpi',
    title: `${tones.ok} running · ${tones.warn} starting or not ready · ${tones.bad} failing · ${tones.done} finished`,
  },
  el('div', { class: 'kpi-top' }, el('span', { text: 'Pods' }), el('span', { text: `${tones.ok} healthy` })),
  el('div', { class: 'kpi-num', text: String(d.total) }),
  hbar([{ n: tones.ok, tone: 'ok' }, { n: tones.warn, tone: 'warn' },
        { n: tones.bad, tone: 'bad' }, { n: tones.done, tone: 'done' }]));

  const owners = [...new Set(d.sessions.map((s) => s.owner).filter(Boolean))];
  const shared = d.sessions.filter((s) => s.shared).length;
  const sessCard = el('div', { class: 'kpi' },
    el('div', { class: 'kpi-top' }, el('span', { text: 'Live sessions' }),
      el('span', { text: d.sessions.length ? `${shared} shared` : 'none open' })),
    el('div', { class: 'kpi-row' },
      el('div', { class: `kpi-num ${d.sessions.length ? '' : 'tone-muted'}`, style: 'margin-bottom:0',
                  text: String(d.sessions.length) }),
      el('span', { class: 'avatars' }, ...owners.slice(0, 4).map((o) => avatar(o)))));

  parts.kpis.replaceChildren(podsCard,
    usageCard('CPU', 'cpu', fmtCpu, false,
      (u, a) => `${(u / 1000).toFixed(1)} of ${Math.round(a / 1000)} cores`),
    usageCard('Memory', 'mem', fmtBytes, true,
      (u, a) => `${fmtBytes(u).replace(/ GiB$/, '')} of ${fmtBytes(a)}`),
    sessCard);
}

function attentionRow(p) {
  const tone = healthTone(p) === 'bad' ? 'bad' : 'warn';
  const reason = (p.reason || p.phase || '').toLowerCase();
  const ico = reason.includes('crash') ? 'restart'
    : (reason.includes('image') || reason.includes('pull')) ? 'download' : 'alert';
  const ready = p.containers.filter((c) => c.ready).length;
  const subBits = [p.namespace, p.reason || p.phase];
  if (tone === 'warn' && p.containers.length) subBits.push(`${ready} of ${p.containers.length} containers ready`);
  if (p.restarts) subBits.push(plural(p.restarts, 'restart'));
  // Prefer the container that is actually in trouble for logs/shell.
  const sick = p.containers.find((c) => !c.ready) || p.containers[0];
  const live = p.containers.find((c) => c.state === 'running');

  // "Why?" opens the pod page, which leads with the rule-based diagnosis.
  const why = el('button', { class: 'soft', title: 'Diagnose: why is this pod unhealthy?', onclick: () => openPod(p) },
    icon('target', 13), 'Why?');
  const actions = canOperateIn(p.namespace) ? [
    why,
    sick ? el('button', { onclick: () => openLogs(p.namespace, p.name, [sick.name]) }, 'Logs') : null,
    live ? el('button', { onclick: () => openTerminal(p.namespace, p.name, live.name) }, 'Shell') : null,
    el('button', { class: 'danger', onclick: () => restartPod(p) }, 'Restart'),
  ] : [why];

  return el('div', { class: 'att-row' },
    el('span', { class: `att-ico ${tone}` }, icon(ico, 16)),
    el('div', { class: 'att-main' },
      el('button', { class: 'att-name', text: p.name, title: 'Pod details', onclick: () => openPod(p) }),
      el('div', { class: 'att-sub', text: subBits.join(' · ') })),
    el('div', { class: 'att-actions' }, ...actions));
}

function renderAttention(d) {
  const showAll = () => { tree.setStatusFilter('issues'); revealInventory(); };
  const head = el('div', { class: 'card-head' },
    el('h2', { class: 'card-title', text: 'Needs attention' }),
    d.issues.length ? el('button', { class: 'card-link', onclick: showAll }, 'Show in inventory') : null);
  const body = d.issues.length
    ? [...d.issues.slice(0, MAX_ATTENTION).map(attentionRow),
       d.issues.length > MAX_ATTENTION
         ? el('div', { class: 'card-foot', text: `and ${d.issues.length - MAX_ATTENTION} more` }) : null]
    : [el('div', { class: 'empty-state' }, icon('check', 16),
        d.total ? 'Nothing needs attention. Every pod is running or finished.' : 'No pods to check yet.')];
  parts.attention.replaceChildren(head, ...body.filter(Boolean));
}

function sessionRow(s) {
  const mine = isMine(s);
  const who = mine ? 'You' : (s.owner || 'someone');
  const bits = [who, s.shared ? `shared · ${s.participants || 1} connected` : 'private'];
  if (s.startedAt) bits.push(`started ${ago(s.startedAt)}`);
  let action = null;
  const op = canOperateIn(s.namespace);
  if (op && s.shared && !mine) {
    action = el('button', { class: 'soft',
      onclick: () => joinSession(s.namespace, s.pod, s.container, s.sessionId, s.owner) }, 'Join');
  } else if (op && mine) {
    action = el('button', { onclick: () => openTerminal(s.namespace, s.pod, s.container) }, 'Open');
  }
  return el('div', { class: 'sess-row' },
    avatar(s.owner || '?', 'sm'),
    el('div', { class: 'sess-main' },
      el('div', { class: 'sess-target', title: `${s.namespace}/${s.pod}/${s.container}`,
                  text: `${s.pod} · ${s.container}` }),
      el('div', { class: 'sess-sub', text: bits.join(' · ') })),
    action);
}

function renderSessions(d) {
  const head = el('div', { class: 'card-head' },
    el('h2', { class: 'card-title', text: 'Live sessions' }),
    d.sessions.length ? el('span', { class: 'card-meta', text: plural(d.sessions.length, 'shell') }) : null);
  const body = d.sessions.length
    ? [el('div', { class: 'sess-list' }, ...d.sessions.slice(0, MAX_SESSIONS).map(sessionRow)),
       d.sessions.length > MAX_SESSIONS
         ? el('div', { class: 'card-foot', text: `and ${d.sessions.length - MAX_SESSIONS} more` }) : null]
    : [el('div', { class: 'empty-state' }, icon('terminal', 16),
        canOperate() ? 'No shells are open. Click a container in the inventory to start one.'
                     : 'No shells are open right now.')];
  parts.sessions.replaceChildren(head, ...body.filter(Boolean));
}

function renderNamespaces(d) {
  const metricsOn = state.metrics.available === true;
  const rows = [...d.byNs.values()].sort((a, b) =>
    b.bad - a.bad || b.warn - a.warn || b.total - a.total || a.name.localeCompare(b.name));
  const healthCell = (n) => {
    let label = 'healthy'; let cls = '';
    if (n.bad) { label = `${n.bad} failing`; cls = 'bad'; }
    else if (n.warn) { label = `${n.warn} not ready`; cls = 'warn'; }
    else if (n.done) { label = `${n.done} done`; }
    return el('div', { class: 'health' },
      hbar([{ n: n.ok, tone: 'ok' }, { n: n.warn, tone: 'warn' }, { n: n.bad, tone: 'bad' },
            { n: n.done, tone: 'done' }], 'thin'),
      el('span', { class: `health-label ${cls}`, text: label }));
  };
  const table = el('table', { class: 'nt' },
    el('thead', {}, el('tr', {},
      el('th', { scope: 'col', style: 'width:26%', text: 'Namespace' }),
      el('th', { scope: 'col', style: 'width:10%', text: 'Pods' }),
      el('th', { scope: 'col', style: 'width:36%', text: 'Health' }),
      el('th', { scope: 'col', style: 'width:14%', text: 'CPU' }),
      el('th', { scope: 'col', style: 'width:14%', text: 'Memory' }))),
    el('tbody', {}, ...rows.slice(0, MAX_NAMESPACES).map((n) => el('tr', {
      class: 'clickable', title: `Filter the inventory to ${n.name}`,
      onclick: () => filterInventory(n.name),
    },
    el('th', { scope: 'row' }, el('span', { style: 'font-weight:500', text: n.name })),
    el('td', { class: 'num', text: String(n.total) }),
    el('td', {}, healthCell(n)),
    el('td', { class: 'soft', text: metricsOn ? fmtCpu(n.cpu) : '–' }),
    el('td', { class: 'soft', text: metricsOn ? fmtBytes(n.mem) : '–' })))));
  parts.namespaces.replaceChildren(...[
    el('div', { class: 'card-head' },
      el('h2', { class: 'card-title', text: 'Namespaces' }),
      el('span', { class: 'card-meta', text: d.byNs.size ? plural(d.byNs.size, 'namespace') : '' })),
    rows.length
      ? el('div', { class: 'table-wrap' }, table)
      : el('div', { class: 'empty-state', style: 'padding-left:12px' }, 'No namespaces with pods yet.'),
    rows.length > MAX_NAMESPACES
      ? el('div', { class: 'card-foot', style: 'padding:0 12px', text: `and ${rows.length - MAX_NAMESPACES} more` })
      : null].filter(Boolean));
}

const ACTION_TEXT = {
  login: 'signed in', auth_setup: 'created the admin account', signout_all: 'signed out everywhere',
  user_add: 'added a user', user_role: 'changed a user role', user_password: 'reset a password',
  user_delete: 'deleted a user', resource_apply: 'applied a change in', recording_delete: 'deleted a recording',
  pod_restart: 'restarted', debug_attach: 'attached a debug container to',
  file_edit: 'edited a file in', file_upload: 'uploaded a file to', file_download: 'downloaded from',
  file_mkdir: 'created a folder in', file_rename: 'renamed a file in', file_chmod: 'changed permissions in',
  file_delete: 'deleted a file in',
  shell_open: 'opened a shell in', shell_close: 'closed a shell in', shell_share: 'shared a shell in',
  shell_unshare: 'stopped sharing a shell in', shell_join: 'joined a shell in',
  kubectl_open: 'opened the kubectl console', kubectl_close: 'closed the kubectl console',
};

function activityRow(a) {
  const who = a.clientName || 'someone';
  const verb = ACTION_TEXT[a.action] || a.action.replaceAll('_', ' ');
  const target = a.pod || a.namespace || '';
  return el('div', { class: 'act-row' },
    avatar(who, 'sm'),
    el('div', { class: 'act-text' },
      el('b', { text: who }), ` ${verb}`,
      target ? el('span', { class: 'mono', text: ` ${target}` }) : null,
      el('div', { class: 'act-time', text: ago(a.ts) })));
}

function renderActivity() {
  if (!canOperate()) {
    parts.activity.replaceChildren(
      el('div', { class: 'card-head' }, el('h2', { class: 'card-title', text: 'Getting started' })),
      el('ul', { class: 'tips' },
        el('li', {}, icon('search', 15), el('span', {}, 'Press ', el('kbd', { text: 'Ctrl K' }), ' to jump to any pod or view.')),
        el('li', {}, icon('topology', 15), el('span', { text: 'Open Topology to see how Services reach their pods.' })),
        el('li', {}, icon('shield', 15), el('span', {
          text: 'You are signed in as a viewer: read-only, with no shells, files, logs or Secrets.' }))));
    return;
  }
  const head = el('div', { class: 'card-head' },
    el('h2', { class: 'card-title', text: 'Recent activity' }),
    el('button', { class: 'card-link', onclick: openActions }, 'Action log'));
  let body;
  if (activity === null) body = el('div', { class: 'empty-state', text: 'Loading…' });
  else if (!activity.length) body = el('div', { class: 'empty-state', text: 'No actions recorded yet.' });
  else body = el('div', { class: 'act-list' }, ...activity.slice(0, 6).map(activityRow));
  parts.activity.replaceChildren(head, body);
}

async function loadActivity() {
  if (!canOperate()) return;
  try {
    activity = (await api('/api/actions?limit=6')).actions || [];
    activityAt = Date.now();
  } catch {
    activity = activity || [];
  }
  if (parts && isHomeVisible()) renderActivity();
}

// -- lifecycle ---------------------------------------------------------------

function build() {
  const host = $('#welcome');
  parts = {
    head: el('div', { class: 'page-head' }),
    welcome: el('div'),
    kpis: el('div', { class: 'kpis' }),
    attention: el('section', { class: 'card wide', 'aria-label': 'Needs attention' }),
    sessions: el('section', { class: 'card narrow', 'aria-label': 'Live sessions' }),
    namespaces: el('section', { class: 'card flush wide', 'aria-label': 'Namespaces' }),
    activity: el('section', { class: 'card narrow', 'aria-label': 'Recent activity' }),
  };
  host.replaceChildren(el('div', { class: 'page' },
    parts.head, parts.welcome, parts.kpis,
    el('div', { class: 'row2' }, parts.attention, parts.sessions),
    el('div', { class: 'row2' }, parts.namespaces, parts.activity)));
}

function render() {
  if (!parts) build();
  const d = compute();
  renderHead(d);
  renderWelcome();
  renderKpis(d);
  renderAttention(d);
  renderSessions(d);
  renderNamespaces(d);
  renderActivity();
}

function schedule() {
  if (pending || !isHomeVisible()) return;
  pending = true;
  setTimeout(() => { pending = false; if (isHomeVisible()) render(); }, 300);
}

function onVisibility() {
  clearInterval(activityTimer);
  activityTimer = null;
  if (!isHomeVisible()) return;
  render();
  if (canOperate()) {
    if (Date.now() - activityAt > ACTIVITY_REFRESH_MS) loadActivity();
    activityTimer = setInterval(loadActivity, ACTIVITY_REFRESH_MS);
  }
}

export function initDashboard() {
  on('metrics', () => { recordUsage(); schedule(); });
  on('pods', schedule);
  on('presence', schedule);
  on('hello', () => { recordUsage(); schedule(); });
  on('conn', schedule);
  onViewChange(onVisibility);
  onVisibility();
}
