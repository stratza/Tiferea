// Inventory navigator: a modern, filterable list of namespaces → pods →
// containers. Segmented status filter (All / Running / Issues) and a
// "hide finished" toggle strip completed jobs, helm hooks and evicted pods.
// Containers render as chips; presence, join-shared, bulk-select all live here.

import { $, api, el, fmtAge, qsClient, sessionLabel, toast } from './util.js';
import { canOperate, canOperateIn, isMine, isSelfPod, on, state } from './state.js';
import { joinSession, openTerminal } from './terminal.js';
import { openLogs } from './logsview.js';
import { openFiles } from './files.js';
import { openPod } from './podpanel.js';
import { icon } from './icons.js';
import { healthTone, isFinished, isIssue, isRunning } from './pods.js';
import { confirmDialog, itemList } from './dialog.js';

let filter = '';
let statusFilter = localStorage.getItem('tifera.statusFilter') || 'all';
let hideFinished = localStorage.getItem('tifera.hideFinished') !== '0';  // default on
const collapsed = new Set();
const selected = new Set();
let pending = false;

export function setFilter(value) {
  filter = value.trim().toLowerCase();
  render();
}

export function init() {
  on('pods', schedule);
  on('presence', schedule);
  on('hello', schedule);
}

function schedule() {
  if (pending) return;
  pending = true;
  setTimeout(() => { pending = false; render(); }, 150);
}

// -- filtering -----------------------------------------------------------

function podMatches(p) {
  if (!filter) return true;
  const labelStr = Object.entries(p.labels || {}).map(([k, v]) => `${k}=${v}`).join(' ');
  const hay = `${p.namespace} ${p.name} ${p.node} ${labelStr} ` +
              p.containers.map((c) => c.name).join(' ');
  return filter.split(/\s+/).every((term) => hay.toLowerCase().includes(term));
}

function visible(p) {
  if (!podMatches(p)) return false;
  if (statusFilter === 'running') return isRunning(p);
  if (statusFilter === 'issues') return isIssue(p);
  if (hideFinished && isFinished(p)) return false;
  return true;
}

function phaseClass(p) {
  return `st-${healthTone(p)}`;
}

// -- bulk actions --------------------------------------------------------

function selectedPods() {
  return [...selected].map((uid) => state.pods.get(uid)).filter(Boolean);
}
function clearSelection() { selected.clear(); render(); }

async function bulkRestart() {
  const pods = selectedPods();
  if (!pods.length) return;
  const bare = pods.filter((p) => !p.controller);
  const self = pods.some((p) => isSelfPod(p.namespace, p.name));
  if (!await confirmDialog({
    title: `Restart ${pods.length} pod${pods.length === 1 ? '' : 's'}?`, danger: true,
    message: ['Each pod is deleted and its controller starts a fresh copy.',
      self ? 'One of them is the TifEra console itself: your console and every open session stop until it is back.' : null]
      .filter(Boolean),
    details: itemList('Pods', pods.map((p) => el('span', { class: 'mono', text: `${p.namespace}/${p.name}` }))),
    extra: bare.length ? itemList(`${bare.length} have no controller and will be gone for good`,
      bare.map((p) => el('span', { class: 'mono', text: `${p.namespace}/${p.name}` }))) : null,
    confirmText: `Restart ${pods.length}`,
    typeToConfirm: bare.length || self || pods.length > 5 ? String(pods.length) : '' })) return;
  let ok = 0; let fail = 0;
  for (const p of pods) {
    try { await api(`/api/pods/${p.namespace}/${p.name}?${qsClient()}`, { method: 'DELETE' }); ok++; }
    catch { fail++; }
  }
  toast(`restarted ${ok} pod(s)${fail ? `, ${fail} failed` : ''}`, fail ? 'warn' : 'info');
  clearSelection();
}

async function bulkShells() {
  const pods = selectedPods();
  if (pods.length > 8 && !await confirmDialog({ title: `Open ${pods.length} shells at once?`,
    message: 'One terminal tab opens per pod, in its first container.', confirmText: `Open ${pods.length} shells` })) return;
  for (const p of pods) { const c = p.containers[0]; if (c) openTerminal(p.namespace, p.name, c.name); }
  clearSelection();
}

function renderBulkBar() {
  const bar = $('#bulkbar');
  if (!bar) return;
  if (!selected.size) { bar.classList.add('hidden'); return; }
  bar.classList.remove('hidden');
  bar.replaceChildren(
    el('span', { class: 'bulk-count', text: `${selected.size} selected` }),
    el('button', { onclick: bulkShells }, icon('terminal', 14), 'Open shells'),
    el('button', { class: 'danger', onclick: bulkRestart }, icon('restart', 14), 'Restart'),
    el('button', { class: 'ghost', onclick: clearSelection }, 'Clear'));
}

// -- controls ------------------------------------------------------------

function setStatus(v) {
  statusFilter = v;
  localStorage.setItem('tifera.statusFilter', v);
  render();
}
export function setStatusFilter(v) { setStatus(v); }
function toggleFinished() {
  hideFinished = !hideFinished;
  localStorage.setItem('tifera.hideFinished', hideFinished ? '1' : '0');
  render();
}

function renderControls(counts) {
  const seg = (v, label, n) => el('button', {
    class: `seg-btn ${statusFilter === v ? 'active' : ''}`,
    onclick: () => setStatus(v),
  }, label, n != null ? el('span', { class: 'seg-count', text: String(n) }) : null);

  // How to use the list, until dismissed: the container chips are the
  // shell buttons, which is not obvious from looking at them.
  const hint = localStorage.getItem('tifera.invHintDone') ? null : el('div', { class: 'inv-hint' },
    icon('info', 14),
    el('span', { text: canOperate()
      ? 'Click a container (the chip under a pod) to open a shell. Hover it for logs and files. '
        + 'Click a pod name for its details.'
      : 'Click a pod name for its details: status, diagnosis, usage and events.' }),
    el('button', { class: 'ib', title: 'Hide this tip', 'aria-label': 'Hide this tip',
      onclick: () => { localStorage.setItem('tifera.invHintDone', '1'); render(); } }, icon('close', 12)));
  $('#inv-controls').replaceChildren(
    ...(hint ? [hint] : []),
    el('div', { class: 'seg' },
      seg('all', 'All', counts.total),
      seg('running', 'Running', counts.running),
      seg('issues', 'Issues', counts.issues)),
    el('button', {
      class: 'inv-toggle', 'aria-pressed': String(hideFinished),
      title: 'Hide completed jobs, helm hooks and evicted pods',
      onclick: toggleFinished,
    }, el('span', { class: 'switch' }), 'Hide finished pods',
    counts.finished ? el('span', { class: 'seg-count', text: String(counts.finished) }) : null));
}

// -- rendering -----------------------------------------------------------

function containerChip(p, c) {
  const target = `${p.namespace}/${p.name}/${c.name}`;
  const sessions = state.presence.get(target) || [];
  const shared = sessions.find((x) => x.shared && !isMine(x));
  const op = canOperateIn(p.namespace);
  // Viewers get a static chip (no shell/logs/files/join).
  // Spans, not buttons: they sit inside the chip <button>, and nested buttons are invalid.
  const act = (ico, title, fn) => el('span', {
    class: 'chip-act', role: 'button', tabindex: '0', title, 'aria-label': title,
    onclick: (e) => { e.stopPropagation(); fn(); },
    onkeydown: (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); e.stopPropagation(); fn(); } },
  }, icon(ico, 13));
  const actions = op ? el('span', { class: 'chip-actions' },
    act('logs', `Logs of ${c.name}`, () => openLogs(p.namespace, p.name, [c.name])),
    act('folder', `Files in ${c.name}`, () => openFiles(p.namespace, p.name, c.name)),
    shared ? act('link', `Join ${sessionLabel(shared)}'s shared session`,
      () => joinSession(p.namespace, p.name, c.name, shared.sessionId, sessionLabel(shared))) : null) : null;
  return el(op ? 'button' : 'span', {
    class: `ctr-chip state-${c.state} ${op ? '' : 'readonly'}`,
    title: op ? `${c.name} · ${c.state}${c.ready ? '' : ' (not ready)'} - click to open a shell`
              : `${c.name} · ${c.state}`,
    onclick: op ? () => openTerminal(p.namespace, p.name, c.name) : null,
  },
  el('span', { class: `dot state-${c.state}` }),
  el('span', { class: 'chip-name', text: c.name }),
  c.restarts ? el('span', { class: 'chip-meta', text: `${c.restarts}↻` }) : null,
  sessions.length ? el('span', { class: `chip-badge ${shared ? 'shared' : ''}`,
                                 text: `${sessions.length} sh` }) : null,
  actions);
}

function podCard(p) {
  const self = isSelfPod(p.namespace, p.name);
  const check = canOperateIn(p.namespace) ? el('input', {
    type: 'checkbox', class: 'pod-check', title: 'Select for bulk actions',
    checked: selected.has(p.uid) || null,
    onclick: (e) => {
      e.stopPropagation();
      if (e.target.checked) selected.add(p.uid); else selected.delete(p.uid);
      renderBulkBar();
    },
  }) : null;
  const tone = healthTone(p);
  return el('div', { class: 'pod-card' },
    el('div', { class: 'pod-line' },
      check,
      el('span', { class: `dot ${phaseClass(p)}`, title: p.reason || p.phase }),
      el('button', { class: 'pod-name', text: p.name, title: `${p.name} - pod details`,
                     onclick: () => openPod(p) }),
      self ? el('span', { class: 'self-badge', title: 'The TifEra console pod', text: 'console' }) : null,
      el('span', { class: `pod-meta ${tone === 'bad' ? 'bad' : ''}`,
                   text: (tone === 'ok' ? '' : `${p.reason || p.phase} · `) + fmtAge(p.createdAt)
                         + (p.restarts ? ` · ${p.restarts}↻` : '') })),
    el('div', { class: 'ctr-chips' }, ...p.containers.map((c) => containerChip(p, c))));
}

function render() {
  for (const uid of [...selected]) if (!state.pods.has(uid)) selected.delete(uid);

  const all = [...state.pods.values()];
  const counts = {
    total: all.filter(podMatches).length,
    running: all.filter((p) => podMatches(p) && isRunning(p)).length,
    issues: all.filter((p) => podMatches(p) && isIssue(p)).length,
    finished: all.filter((p) => podMatches(p) && isFinished(p)).length,
  };
  renderControls(counts);
  const allIssues = all.filter(isIssue).length;
  $('#inv-summary').textContent = `${all.length} pod${all.length === 1 ? '' : 's'}`
    + (allIssues ? ` · ${allIssues} issue${allIssues === 1 ? '' : 's'}` : '');

  const byNs = new Map();
  let shown = 0;
  for (const p of all) {
    if (!visible(p)) continue;
    shown++;
    if (!byNs.has(p.namespace)) byNs.set(p.namespace, []);
    byNs.get(p.namespace).push(p);
  }

  const sections = [...byNs.keys()].sort().map((ns) => {
    const pods = byNs.get(ns).sort((a, b) => a.name.localeCompare(b.name));
    const isCollapsed = collapsed.has(ns) && !filter;
    const issues = pods.filter(isIssue).length;
    return el('div', { class: 'ns-group' },
      el('button', {
        class: `ns-head ${isCollapsed ? 'collapsed' : ''}`,
        'aria-expanded': String(!isCollapsed),
        onclick: () => {
          if (collapsed.has(ns)) collapsed.delete(ns); else collapsed.add(ns);
          render();
        },
      },
      icon('chevronDown', 12, 'ns-caret'),
      el('span', { class: 'ns-name', text: ns }),
      el('span', { class: 'ns-count', text: String(pods.length) }),
      issues ? el('span', { class: 'ns-issue dot st-bad', title: `${issues} with issues` }) : null),
      isCollapsed ? null : el('div', { class: 'ns-body' }, ...pods.map(podCard)));
  });

  $('#tree').replaceChildren(...(sections.length ? sections
    : [el('div', { class: 'muted pad', text: state.pods.size
        ? (shown === 0 && (statusFilter !== 'all' || hideFinished)
            ? 'Nothing matches this filter. Try All, or show finished pods.'
            : 'Nothing matches the filter.')
        : 'No pods visible yet (waiting for the watch stream…)' })]));
  renderBulkBar();
}
