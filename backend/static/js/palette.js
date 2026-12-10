// Command palette (Ctrl+K): fuzzy-ish search across pods & containers plus
// jump-to-view commands. Keyboard-driven, overlay, closes on Esc / click-out.

import { $, api, el } from './util.js';
import { canKubectl, canOperate, canOperateIn, state } from './state.js';
import { openTerminal } from './terminal.js';
import { openPod } from './podpanel.js';
import { KIND_ICON, openDescribe } from './describe.js';
import { openMetrics } from './metricsview.js';
import { openTopology } from './topologyview.js';
import { openActions, openEventsFeed, openSnippets } from './toolsview.js';
import { openKubectl } from './kubectl.js';
import { openRecordings } from './recordings.js';
import { openWorkload, openWorkloads } from './workloads.js';
import { openNodes } from './nodes.js';
import { openBrowser } from './browser.js';
import { openPodsTable } from './podstable.js';
import { openRunbooks } from './runbooks.js';
import { icon } from './icons.js';

const MAX = 40;
const WORKLOAD_KINDS = new Set(['Deployment', 'StatefulSet', 'DaemonSet']);
let items = [];
let sel = 0;

// Non-pod resource name index (feature 5), refreshed lazily on palette open.
let resources = [];
let resourcesAt = 0;

async function refreshResources() {
  if (Date.now() - resourcesAt < 15000 && resources.length) return;
  try {
    resources = (await api('/api/resources')).resources || [];
    resourcesAt = Date.now();
  } catch { /* RBAC or transient - palette still works for pods/views */ }
}

function views() {
  const v = [
    { icon: 'table', title: 'Pods', sub: 'all pods in a table', run: openPodsTable },
    { icon: 'stack', title: 'Workloads', sub: 'deployments, statefulsets, cronjobs', run: openWorkloads },
    { icon: 'grid', title: 'Resources', sub: 'browse every kind, CRDs included', run: openBrowser },
    { icon: 'pulse', title: 'Metrics', sub: 'cluster usage', run: openMetrics },
    { icon: 'topology', title: 'Topology', sub: 'services and workloads', run: openTopology },
    { icon: 'bell', title: 'Events', sub: 'cluster events', run: openEventsFeed },
  ];
  if (!state.user?.restrict) v.push({ icon: 'server', title: 'Nodes', sub: 'nodes, cordon and drain', run: openNodes });
  if (canKubectl()) {
    v.unshift({ icon: 'code', title: 'kubectl', sub: 'in-cluster console', run: openKubectl });
  }
  if (canOperate()) {
    v.push({ icon: 'list', title: 'Action log', sub: 'who did what', run: openActions },
           { icon: 'book', title: 'Runbooks', sub: 'step-by-step troubleshooting', run: openRunbooks },
           { icon: 'scissors', title: 'Snippets', sub: 'saved commands', run: openSnippets },
           { icon: 'record', title: 'Recordings', sub: 'session playback', run: openRecordings });
  }
  return v.map((x) => ({ ...x, group: 'Views' }));
}

function build(query) {
  const q = query.trim().toLowerCase();
  const out = [];
  for (const v of views()) {
    if (!q || v.title.toLowerCase().includes(q) || v.sub.includes(q)) out.push(v);
  }
  if (q) {
    for (const p of state.pods.values()) {
      if (out.length > MAX) break;
      const podHay = `${p.namespace}/${p.name}`.toLowerCase();
      let addedPod = false;
      if (canOperateIn(p.namespace)) {
        for (const c of p.containers) {
          const hay = `${podHay}/${c.name}`.toLowerCase();
          if (hay.includes(q)) {
            out.push({
              icon: 'terminal', title: c.name, group: 'Open a shell',
              sub: `${p.namespace}/${p.name}`,
              run: () => openTerminal(p.namespace, p.name, c.name),
            });
            addedPod = true;
          }
        }
      }
      if (!addedPod && podHay.includes(q)) {
        out.push({
          icon: 'box', title: p.name, sub: p.namespace, group: 'Pods',
          run: () => openPod(p),
        });
      }
    }
    for (const r of resources) {
      if (out.length > MAX) break;
      // Skip helm bookkeeping secrets - pure noise.
      if (r.kind === 'Secret' && r.name.startsWith('sh.helm.release.v1.')) continue;
      if (`${r.namespace}/${r.name}`.toLowerCase().includes(q) ||
          r.kind.toLowerCase().includes(q)) {
        out.push({
          icon: KIND_ICON[r.kind] || 'file', group: 'Resources',
          title: r.name, sub: `${r.kind} · ${r.namespace}`,
          // Workloads open their page (actions, pods, history); the rest their YAML.
          run: () => (WORKLOAD_KINDS.has(r.kind) ? openWorkload(r.kind, r.namespace, r.name)
            : openDescribe(r.kind, r.namespace, r.name)),
        });
      }
    }
  }
  // Keep each group together (containers and pods interleave while scanning).
  const order = ['Views', 'Open a shell', 'Pods', 'Resources'];
  return out.slice(0, MAX + 5)
    .map((it, i) => ({ it, i }))
    .sort((a, b) => order.indexOf(a.it.group) - order.indexOf(b.it.group) || a.i - b.i)
    .map((x) => x.it);
}

function renderList() {
  const list = $('#palette-list');
  const nodes = [];
  let group = null;
  items.forEach((it, i) => {
    if (it.group !== group) {
      group = it.group;
      nodes.push(el('div', { class: 'palette-group', text: group }));
    }
    nodes.push(el('div', {
      class: `palette-item ${i === sel ? 'sel' : ''}`, role: 'option',
      onmousemove: () => { if (sel !== i) { sel = i; paint(); } },
      onclick: () => choose(i),
    },
    el('span', { class: 'palette-ico' }, icon(it.icon, 15)),
    el('span', { class: it.group === 'Views' ? 'palette-title' : 'palette-title mono', text: it.title }),
    el('span', { class: 'palette-sub', text: it.sub })));
  });
  list.replaceChildren(...nodes);
  if (!items.length) {
    list.replaceChildren(el('div', { class: 'palette-empty', text: 'No matches' }));
  }
}

function paint() {
  const rows = $('#palette-list').querySelectorAll('.palette-item');
  for (let i = 0; i < rows.length; i++) rows[i].classList.toggle('sel', i === sel);
  rows[sel]?.scrollIntoView({ block: 'nearest' });
}

function refresh() {
  items = build($('#palette-input').value);
  sel = 0;
  renderList();
}

function choose(i) {
  const it = items[i];
  close();
  it?.run?.();
}

export function openPalette() {
  const p = $('#palette');
  p.classList.remove('hidden');
  const input = $('#palette-input');
  input.value = '';
  refresh();
  input.focus();
  refreshResources().then(() => {
    if (!p.classList.contains('hidden')) refresh();
  });
}

export function close() {
  $('#palette').classList.add('hidden');
}

export function initPalette() {
  const overlay = $('#palette');
  const input = $('#palette-input');

  input.addEventListener('input', refresh);
  input.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown') { e.preventDefault(); sel = Math.min(sel + 1, items.length - 1); paint(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); sel = Math.max(sel - 1, 0); paint(); }
    else if (e.key === 'Enter') { e.preventDefault(); choose(sel); }
    else if (e.key === 'Escape') { e.preventDefault(); close(); }
  });
  overlay.addEventListener('mousedown', (e) => {
    if (e.target === overlay) close();
  });

  document.addEventListener('keydown', (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      if (overlay.classList.contains('hidden')) openPalette();
      else close();
    }
  });
}
