// Pods table: every pod you can see in one sortable, filterable table with
// live status and usage (the inventory tree's flat sibling).

import { el, fmtAge, fmtBytes, fmtCpu } from './util.js';
import { off, on, state } from './state.js';
import { activate, addTab, findTab } from './tabs.js';
import { icon } from './icons.js';
import { healthTone, isFinished, isIssue, isRunning, statusText } from './pods.js';
import { openPod } from './podpanel.js';

const MAX_ROWS = 1000;
const TONE_RANK = { bad: 0, warn: 1, ok: 2, done: 3 };

function usage(p) {
  let cpu = 0; let mem = 0; let any = false;
  for (const c of p.containers) {
    const m = state.metrics.pods[`${p.namespace}/${p.name}/${c.name}`];
    if (m) { cpu += m.cpu || 0; mem += m.mem || 0; any = true; }
  }
  return any ? { cpu, mem } : null;
}

const COLUMNS = [
  { key: 'status', label: 'Status', sort: (p) => TONE_RANK[healthTone(p)] },
  { key: 'name', label: 'Pod', sort: (p) => p.name },
  { key: 'namespace', label: 'Namespace', sort: (p) => p.namespace },
  { key: 'ready', label: 'Ready', sort: (p) => p.containers.filter((c) => c.ready).length / (p.containers.length || 1) },
  { key: 'restarts', label: 'Restarts', sort: (p) => -p.restarts },
  { key: 'cpu', label: 'CPU', sort: (p) => -(usage(p)?.cpu ?? -1) },
  { key: 'mem', label: 'Memory', sort: (p) => -(usage(p)?.mem ?? -1) },
  { key: 'node', label: 'Node', sort: (p) => p.node || '' },
  { key: 'age', label: 'Age', sort: (p) => -(Date.parse(p.createdAt || 0) || 0) },
];

export function openPodsTable() {
  const TAB_ID = 'podstable';
  if (findTab(TAB_ID)) { activate(TAB_ID); return; }
  let sortKey = 'status';
  let asc = true;
  let show = 'all';
  let frame = 0;

  const nsSel = el('select', { 'aria-label': 'Namespace', onchange: () => schedule() });
  const filter = el('input', { class: 'log-filter', placeholder: 'Filter pods, nodes, images', oninput: () => schedule() });
  const seg = el('div', { class: 'seg', role: 'tablist' });
  const thead = el('thead');
  const tbody = el('tbody');
  const note = el('span', { class: 'toolbar-note' });

  const SHOW = { all: () => true, issues: isIssue, running: isRunning, finished: isFinished };

  function renderHead() {
    thead.replaceChildren(el('tr', {}, ...COLUMNS.map((c) => el('th', {
      class: `sortable ${sortKey === c.key ? 'sorted' : ''}`, tabindex: '0',
      'aria-sort': sortKey === c.key ? (asc ? 'ascending' : 'descending') : 'none',
      onclick: () => { if (sortKey === c.key) asc = !asc; else { sortKey = c.key; asc = true; } renderHead(); schedule(); },
      onkeydown: (e) => { if (e.key === 'Enter') e.target.click(); },
    }, c.label, sortKey === c.key ? icon(asc ? 'arrowUp' : 'chevronDown', 11) : null))));
  }

  function renderSeg(all) {
    seg.replaceChildren(...[['all', 'All'], ['issues', 'Issues'], ['running', 'Running'], ['finished', 'Finished']]
      .map(([k, label]) => el('button', { class: `seg-btn ${show === k ? 'active' : ''}`, role: 'tab',
        'aria-selected': String(show === k), onclick: () => { show = k; schedule(); } },
      label, el('span', { class: 'seg-count', text: String(all.filter(SHOW[k]).length) }))));
  }

  function fillNamespaces(all) {
    const names = [...new Set(all.map((p) => p.namespace))].sort();
    const cur = nsSel.value;
    if (nsSel.options.length === names.length + 1) return;
    nsSel.replaceChildren(el('option', { value: '', text: 'All namespaces' }),
      ...names.map((n) => el('option', { value: n, text: n, selected: n === cur || null })));
  }

  function render() {
    frame = 0;
    const all = [...state.pods.values()];
    fillNamespaces(all);
    renderSeg(all);
    const f = filter.value.trim().toLowerCase();
    const col = COLUMNS.find((c) => c.key === sortKey);
    const rows = all
      .filter((p) => !nsSel.value || p.namespace === nsSel.value)
      .filter(SHOW[show])
      .filter((p) => !f || p.name.toLowerCase().includes(f) || p.namespace.includes(f)
        || (p.node || '').includes(f) || p.containers.some((c) => c.image.toLowerCase().includes(f)))
      .sort((a, b) => {
        const x = col.sort(a); const y = col.sort(b);
        const d = typeof x === 'string' ? x.localeCompare(y) : x - y;
        return (asc ? d : -d) || a.name.localeCompare(b.name);
      });
    note.textContent = rows.length > MAX_ROWS ? `showing ${MAX_ROWS} of ${rows.length} - narrow the filter`
      : `${rows.length} pod${rows.length === 1 ? '' : 's'}`;
    tbody.replaceChildren(...rows.slice(0, MAX_ROWS).map((p) => {
      const u = usage(p);
      const tone = healthTone(p);
      return el('tr', { class: 'click-row', tabindex: '0', onclick: () => openPod(p),
        onkeydown: (e) => { if (e.key === 'Enter') openPod(p); } },
      el('td', {}, el('span', { class: `status-pill ${tone}`, text: statusText(p) })),
      el('td', { class: 'mono strong' }, el('div', { class: 'cell-trunc wide', text: p.name, title: p.name })),
      el('td', { class: 'mono muted', text: p.namespace }),
      el('td', { class: 'mono', text: `${p.containers.filter((c) => c.ready).length}/${p.containers.length}` }),
      el('td', { class: `mono ${p.restarts ? 'usage-warn' : ''}`, text: String(p.restarts) }),
      el('td', { class: 'mono', text: u ? fmtCpu(u.cpu) : '–' }),
      el('td', { class: 'mono', text: u ? fmtBytes(u.mem) : '–' }),
      el('td', { class: 'mono muted', text: p.node || '–' }),
      el('td', { class: 'muted nowrap', text: fmtAge(p.createdAt) }));
    }));
  }

  function schedule() { if (!frame) frame = requestAnimationFrame(render); }

  const root = el('div', { class: 'tools-root' },
    el('div', { class: 'term-toolbar' },
      el('span', { class: 'toolbar-title', text: 'Pods' }), nsSel, seg, note,
      el('span', { class: 'grow' }), filter),
    el('div', { class: 'fs-scroll' }, el('table', { class: 'fs-table' }, thead, tbody)));

  const onChange = () => schedule();
  on('pods', onChange);
  on('metrics', onChange);
  addTab({ intro: 'pods', id: TAB_ID, title: 'Pods', icon: 'table', kind: 'tools', el: root, restore: { kind: 'podstable' },
           onClose: () => { off('pods', onChange); off('metrics', onChange); cancelAnimationFrame(frame); } });
  renderHead();
  render();
}
