// Nodes: a table of every node with live usage, and a page per node with its
// conditions, taints, capacity and pods. Admins can cordon/uncordon, drain
// (Eviction API, honours PodDisruptionBudgets) and, when the node shell is
// enabled, open a root shell on the node. The server enforces all of it.

import { api, cpuToMillicores, el, fmtAge, fmtBytes, fmtCpu, memToBytes, qsClient, toast } from './util.js';
import { isAdmin, off, on, state } from './state.js';
import { activate, addTab, findTab, focusOrBlink } from './tabs.js';
import { icon } from './icons.js';
import { healthTone, isIssue, statusText } from './pods.js';
import { openPod } from './podpanel.js';
import { openTerminal } from './terminal.js';
import { confirmDialog, itemList, showModal } from './dialog.js';

function usageBar(used, total, fmt) {
  if (used === null || used === undefined || !total) return el('span', { class: 'muted', text: '–' });
  const pct = Math.min(100, Math.round((100 * used) / total));
  return el('div', { class: 'mini-usage', title: `${fmt(used)} of ${fmt(total)}` },
    el('div', { class: 'meter' },
      el('div', { class: `meter-fill ${pct > 90 ? 'usage-over' : pct > 75 ? 'usage-warn' : ''}`,
                  style: `width:${pct}%` })),
    el('span', { class: 'mono', text: `${pct}%` }));
}

const ref = (p) => el('span', { class: 'mono', text: `${p.namespace}/${p.name}` });

// Drain: show what would happen (a server-side dry run) before doing it.
async function confirmDrain(name) {
  let plan;
  try {
    plan = await api(`/api/nodes/${encodeURIComponent(name)}/drain?dryRun=1&${qsClient()}`, { method: 'POST' });
  } catch (e) { toast(`Cannot plan the drain: ${e.message}`, 'error'); return null; }
  const unmanaged = plan.skipped.filter((p) => p.unmanaged);
  const kept = plan.skipped.filter((p) => !p.unmanaged);
  const force = el('input', { type: 'checkbox' });
  const typed = el('input', { class: 'mono', autocomplete: 'off', spellcheck: 'false', 'aria-label': `Type ${name} to confirm` });
  const content = [
    el('p', { class: 'modal-text' }, 'The node is cordoned (no new pods), then its pods are evicted: each ',
      'controller starts a replacement on another node. PodDisruptionBudgets are respected, so a pod that would ',
      'take its app below the minimum is left for a retry.'),
    itemList(`${plan.evict.length} pod${plan.evict.length === 1 ? '' : 's'} will move`, plan.evict.map(ref)),
    plan.evict.length ? null : el('p', { class: 'modal-text', text: 'No pod needs to move: draining only cordons the node.' }),
    unmanaged.length ? el('div', { class: 'modal-list bad' },
      el('div', { class: 'modal-list-label',
        text: `${unmanaged.length} pod${unmanaged.length === 1 ? ' has' : 's have'} no controller` }),
      el('div', { class: 'modal-text', text: 'Nothing would recreate them: evicting them deletes them for good. '
        + 'They are left on the node unless you include them.' }),
      el('ul', {}, ...unmanaged.slice(0, 8).map((p) => el('li', {}, ref(p)))),
      el('label', { class: 'modal-check' }, force,
        el('span', { text: `Also delete these ${unmanaged.length} pod${unmanaged.length === 1 ? '' : 's'} (like kubectl drain --force)` }))) : null,
    kept.length ? itemList(`${kept.length} stay where they are`, kept.map((p) => [ref(p), el('span', { class: 'muted', text: ` - ${p.reason}` })]), 5) : null,
    el('label', { class: 'modal-field' }, el('span', {}, 'Type ', el('b', { class: 'mono', text: name }), ' to drain it'), typed),
  ].filter(Boolean);
  const ok = await showModal({ title: `Drain ${name}?`, tone: 'danger', cancelValue: false, content,
    buttons: [{ label: 'Cancel', value: false },
      { label: 'Drain node', value: true, kind: 'danger solid', disabled: () => typed.value.trim() !== name }],
    initialFocus: () => typed });
  return ok ? { force: force.checked } : null;
}

async function nodeAction(name, action, after) {
  let query = '';
  if (action === 'drain') {
    const choice = await confirmDrain(name);
    if (!choice) return;
    if (choice.force) query = 'force=1&';
  } else if (!await confirmDialog(action === 'cordon'
    ? { title: `Cordon ${name}?`, confirmText: 'Cordon',
        message: 'No new pods are scheduled onto it. Pods already there keep running. Undo with Uncordon.' }
    : { title: `Uncordon ${name}?`, confirmText: 'Uncordon',
        message: 'It accepts new pods again.' })) return;
  try {
    const r = await api(`/api/nodes/${encodeURIComponent(name)}/${action}?${query}${qsClient()}`, { method: 'POST' });
    if (action === 'drain') {
      const left = r.skipped.filter((p) => p.unmanaged).length;
      const parts = [`${r.evicted.length} pod${r.evicted.length === 1 ? '' : 's'} evicted`];
      if (left) parts.push(`${left} without a controller left in place`);
      if (r.failed.length) {
        parts.push(`${r.failed.length} not yet: `
          + r.failed.slice(0, 3).map((f) => `${f.namespace}/${f.name} (${f.reason})`).join(', ')
          + '. Drain again once their replacements are running.');
      }
      // A partial drain must not fade away unnoticed.
      toast(`Drain ${name}: ${parts.join(' · ')}`, r.failed.length ? 'error' : 'info', 12000);
    } else {
      toast(`${name} ${action}ed`, 'info');
    }
    after?.();
  } catch (e) { toast(`${action} failed: ${e.message}`, 'error', 8000); }
}

async function nodeShell(name) {
  if (!await confirmDialog({ title: `Open a root shell on ${name}?`, danger: true, confirmText: 'Open root shell',
    message: ['A privileged pod starts on the node and you get a root shell on the machine itself, outside any '
      + 'container. A mistake here can break the node and everything running on it.',
    'The pod is removed a few minutes after you close the terminal. Opening it is recorded in the action log.'] })) return;
  toast(`Starting a node shell on ${name}…`, 'info', 4000);
  try {
    const r = await api(`/api/nodes/${encodeURIComponent(name)}/shell?${qsClient()}`, { method: 'POST' });
    openTerminal(r.namespace, r.pod, r.container);
  } catch (e) { toast(`node shell failed: ${e.message}`, 'error', 9000); }
}

// -- list ---------------------------------------------------------------------

export function openNodes() {
  const TAB_ID = 'nodes';
  if (findTab(TAB_ID)) { activate(TAB_ID); return; }
  let nodes = [];
  let timer = null;
  const tbody = el('tbody');
  const note = el('span', { class: 'toolbar-note' });

  function render() {
    const usage = Object.fromEntries((state.metrics.nodes || []).map((n) => [n.name, n]));
    tbody.replaceChildren(...nodes.map((n) => {
      const u = usage[n.name] || n.usage;
      const cpuTotal = u?.cpuAlloc || cpuToMillicores(n.allocatable.cpu);
      const memTotal = u?.memAlloc || memToBytes(n.allocatable.memory);
      return el('tr', { class: 'click-row', tabindex: '0', onclick: () => openNode(n.name),
        onkeydown: (e) => { if (e.key === 'Enter') openNode(n.name); } },
      el('td', { class: 'mono strong' }, el('span', { class: 'kind-cell' }, icon('server', 14), n.name)),
      el('td', {}, el('span', { class: `status-pill ${n.tone}`, text: n.statusText })),
      el('td', { class: 'muted', text: n.roles.join(', ') || '–' }),
      el('td', {}, usageBar(u?.cpu, cpuTotal, fmtCpu)),
      el('td', {}, usageBar(u?.mem, memTotal, fmtBytes)),
      el('td', { class: 'mono', text: `${n.pods}/${n.allocatable.pods || '?'}` }),
      el('td', { class: 'mono muted', text: n.kubelet }),
      el('td', { class: 'muted', text: n.zone || '–' }),
      el('td', { class: 'muted nowrap', text: fmtAge(n.createdAt) }));
    }));
  }

  async function load() {
    try {
      const r = await api('/api/nodes');
      nodes = r.nodes.sort((a, b) => (a.tone === 'ok') - (b.tone === 'ok') || a.name.localeCompare(b.name));
      const notReady = nodes.filter((n) => !n.ready).length;
      const cordoned = nodes.filter((n) => n.unschedulable).length;
      note.textContent = `${nodes.length} nodes${notReady ? ` · ${notReady} not ready` : ''}`
        + `${cordoned ? ` · ${cordoned} cordoned` : ''}`;
      render();
    } catch (e) { toast(`nodes failed: ${e.message}`, 'error'); }
  }

  const root = el('div', { class: 'tools-root' },
    el('div', { class: 'term-toolbar' },
      el('span', { class: 'toolbar-title', text: 'Nodes' }), note,
      el('span', { class: 'grow' }),
      el('button', { class: 'icon-only', title: 'Refresh', 'aria-label': 'Refresh', onclick: load }, icon('refresh', 14))),
    el('div', { class: 'fs-scroll' },
      el('table', { class: 'fs-table' },
        el('thead', {}, el('tr', {},
          el('th', { text: 'Node' }), el('th', { text: 'Status' }), el('th', { text: 'Roles' }),
          el('th', { text: 'CPU' }), el('th', { text: 'Memory' }), el('th', { text: 'Pods' }),
          el('th', { text: 'Kubelet' }), el('th', { text: 'Zone' }), el('th', { text: 'Age' }))),
        tbody)));

  const onMetrics = () => render();
  on('metrics', onMetrics);
  addTab({ intro: 'nodes', id: TAB_ID, title: 'Nodes', icon: 'server', kind: 'tools', el: root, restore: { kind: 'nodes' },
           onClose: () => { off('metrics', onMetrics); clearInterval(timer); } });
  timer = setInterval(load, 30000);
  load();
}

// -- one node --------------------------------------------------------------------

export function openNode(name) {
  const tabId = `node-${name}`;
  if (focusOrBlink(tabId)) return;
  let n = null;
  const header = el('div', { class: 'page-head' });
  const kpis = el('div', { class: 'kpis' });
  const condBox = el('div', { class: 'table-wrap' });
  const infoBox = el('div', { class: 'kv-grid' });
  const podsBox = el('div', { class: 'table-wrap' });
  const eventsBox = el('div', { class: 'events-box' });

  const card = (title, body, cls = '') => el('section', { class: `card ${cls}`, 'aria-label': title },
    el('div', { class: 'card-head' }, el('h2', { class: 'card-title', text: title })), body);
  const root = el('div', { class: 'scroll-page' }, el('div', { class: 'page' },
    header, kpis,
    el('div', { class: 'row2' }, card('Conditions', condBox, 'wide flush'), card('System', infoBox, 'narrow')),
    card('Pods on this node', podsBox, 'flush'),
    card('Events', eventsBox)));

  function renderHeader() {
    const admin = isAdmin();
    const btns = [];
    if (admin && n.nodeShell) btns.push(el('button', { onclick: () => nodeShell(name) }, icon('terminal', 15), 'Node shell'));
    if (admin) {
      btns.push(n.unschedulable
        ? el('button', { onclick: () => nodeAction(name, 'uncordon', load) }, icon('play', 15), 'Uncordon')
        : el('button', { onclick: () => nodeAction(name, 'cordon', load) }, icon('ban', 15), 'Cordon'),
      el('button', { class: 'danger', onclick: () => nodeAction(name, 'drain', load) }, icon('download', 15), 'Drain'));
    }
    header.replaceChildren(
      el('div', {},
        el('div', { class: 'eyebrow', text: `Node${n.roles.length ? ` · ${n.roles.join(', ')}` : ''}` }),
        el('h1', { class: 'page-title mono', text: name }),
        el('div', { class: 'page-sub' },
          el('span', { class: `status-pill ${n.tone}`, text: n.statusText }),
          n.internalIP ? el('span', { class: 'mono', text: n.internalIP }) : null,
          n.instanceType ? el('span', { text: n.instanceType }) : null,
          n.zone ? el('span', { text: n.zone }) : null,
          el('span', { text: `age ${fmtAge(n.createdAt)}` }))),
      el('div', { class: 'page-actions' }, ...btns));
  }

  function kpi(label, value, note, used, total, fmt) {
    return el('div', { class: 'kpi' },
      el('div', { class: 'kpi-top' }, el('span', { text: label }), el('span', { text: note })),
      el('div', { class: 'kpi-num sm', text: value }),
      total ? usageBar(used, total, fmt) : null);
  }

  function renderKpis() {
    const u = (state.metrics.nodes || []).find((x) => x.name === name) || n.usage;
    const cpuTotal = u?.cpuAlloc || cpuToMillicores(n.allocatable.cpu);
    const memTotal = u?.memAlloc || memToBytes(n.allocatable.memory);
    const podsHere = [...state.pods.values()].filter((p) => p.node === name);
    kpis.replaceChildren(
      kpi('CPU in use', u ? fmtCpu(u.cpu) : '–', `of ${n.allocatable.cpu || '?'}`, u?.cpu, cpuTotal, fmtCpu),
      kpi('Memory in use', u ? fmtBytes(u.mem) : '–', `of ${fmtBytes(memTotal)}`, u?.mem, memTotal, fmtBytes),
      kpi('Pods', String(podsHere.length), `of ${n.allocatable.pods || '?'}`, podsHere.length, Number(n.allocatable.pods) || 0, String),
      kpi('Pods with issues', String(podsHere.filter(isIssue).length), '', null, 0, String));
  }

  function renderBody() {
    condBox.replaceChildren(el('table', { class: 'fs-table' },
      el('thead', {}, el('tr', {}, el('th', { text: 'Condition' }), el('th', { text: 'Status' }),
        el('th', { text: 'Reason' }), el('th', { text: 'Since' }))),
      el('tbody', {}, ...n.conditions.map((c) => {
        const good = c.type === 'Ready' ? c.status === 'True' : c.status === 'False';
        return el('tr', { title: c.message },
          el('td', { class: 'strong', text: c.type }),
          el('td', {}, el('span', { class: `status-pill ${good ? 'ok' : 'bad'}`, text: c.status })),
          el('td', { class: 'muted', text: c.reason }),
          el('td', { class: 'muted nowrap', text: c.since ? `${fmtAge(c.since)} ago` : '' }));
      }))));
    const kv = (k, v) => [el('div', { class: 'kv-k', text: k }), el('div', { class: 'kv-v mono', text: v || '–' })];
    infoBox.replaceChildren(
      ...kv('Kubelet', n.kubelet), ...kv('Runtime', n.runtime), ...kv('OS', n.os),
      ...kv('Kernel', n.kernel), ...kv('Arch', n.arch), ...kv('Hostname', n.hostname),
      ...kv('Taints', n.taints.map((t) => `${t.key}${t.value ? `=${t.value}` : ''}:${t.effect}`).join('\n')));
    eventsBox.replaceChildren(...n.events.slice(0, 30).map((ev) => el('div', {
      class: `event-line ${ev.type === 'Warning' ? 'lvl-warn' : ''}` },
    el('span', { class: 'ev-time', text: ev.time ? new Date(ev.time).toLocaleTimeString() : '' }),
    el('span', { class: 'ev-reason', text: ev.reason }),
    el('span', { class: 'ev-msg', text: ev.message }),
    el('span', { class: 'ev-count', text: `×${ev.count}` }))));
    if (!n.events.length) eventsBox.append(el('div', { class: 'muted', text: 'No recent events.' }));
  }

  function renderPods() {
    const list = [...state.pods.values()].filter((p) => p.node === name)
      .sort((a, b) => a.namespace.localeCompare(b.namespace) || a.name.localeCompare(b.name));
    podsBox.replaceChildren(list.length ? el('table', { class: 'fs-table' },
      el('thead', {}, el('tr', {}, el('th', { text: 'Pod' }), el('th', { text: 'Namespace' }),
        el('th', { text: 'Status' }), el('th', { text: 'Restarts' }), el('th', { text: 'CPU' }),
        el('th', { text: 'Memory' }), el('th', { text: 'Age' }))),
      el('tbody', {}, ...list.map((p) => {
        let cpu = 0; let mem = 0; let any = false;
        for (const c of p.containers) {
          const m = state.metrics.pods[`${p.namespace}/${p.name}/${c.name}`];
          if (m) { cpu += m.cpu || 0; mem += m.mem || 0; any = true; }
        }
        return el('tr', { class: 'click-row', tabindex: '0', onclick: () => openPod(p),
          onkeydown: (e) => { if (e.key === 'Enter') openPod(p); } },
        el('td', { class: 'mono strong', text: p.name }),
        el('td', { class: 'mono muted', text: p.namespace }),
        el('td', {}, el('span', { class: `status-pill ${healthTone(p)}`, text: statusText(p) })),
        el('td', { class: 'mono', text: String(p.restarts) }),
        el('td', { class: 'mono', text: any ? fmtCpu(cpu) : '–' }),
        el('td', { class: 'mono', text: any ? fmtBytes(mem) : '–' }),
        el('td', { class: 'muted nowrap', text: fmtAge(p.createdAt) }));
      }))) : el('div', { class: 'muted pad', text: 'No pods you can see run here.' }));
  }

  async function load() {
    try { n = await api(`/api/nodes/${encodeURIComponent(name)}`); }
    catch (e) {
      header.replaceChildren(el('div', {}, el('div', { class: 'eyebrow', text: 'Node' }),
        el('h1', { class: 'page-title mono', text: name }),
        el('div', { class: 'page-sub muted', text: `Failed: ${e.message}` })));
      return;
    }
    renderHeader(); renderKpis(); renderBody(); renderPods();
  }

  const onPods = (m) => { if (n && (!m.pod || m.pod.node === name)) { renderPods(); renderKpis(); } };
  const onMetrics = () => { if (n) { renderKpis(); renderPods(); } };
  on('pods', onPods);
  on('metrics', onMetrics);
  const timer = setInterval(load, 30000);
  addTab({ id: tabId, title: name, icon: 'server', kind: 'node', el: root, restore: { kind: 'node', name },
           onClose: () => { off('pods', onPods); off('metrics', onMetrics); clearInterval(timer); } });
  load();
}
