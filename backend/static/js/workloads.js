// Workloads: a list of Deployments, StatefulSets, DaemonSets and CronJobs,
// and a page per workload with its live pods, rollout state, revision
// history and the incident actions (restart, scale, pause/resume, roll back;
// run now / suspend for CronJobs). The server enforces who may act.

import { api, el, fmtAge, qsClient, toast } from './util.js';
import { canOperateIn, off, on, state } from './state.js';
import { activate, addTab, findTab, focusOrBlink } from './tabs.js';
import { icon } from './icons.js';
import { healthTone, selectorMatches, statusText } from './pods.js';
import { openPod } from './podpanel.js';
import { openDescribe } from './describe.js';
import { openWorkloadLogs } from './logsview.js';
import { confirmManaged, managedBanner, managedNote } from './managed.js';
import { confirmDialog, itemList, promptDialog } from './dialog.js';

export const WORKLOAD_ICON = { Deployment: 'box', StatefulSet: 'stack', DaemonSet: 'satellite', CronJob: 'history' };
const KIND_ORDER = ['Deployment', 'StatefulSet', 'DaemonSet', 'CronJob'];
const PILL = { ok: 'ok', warn: 'warn', bad: 'bad', progress: 'progress', paused: 'done', idle: 'done' };
const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;

function readyText(w) {
  if (w.kind === 'CronJob') return w.suspended ? 'suspended' : (w.active ? `${w.active} running` : '–');
  return `${w.ready}/${w.desired}`;
}

// -- list ---------------------------------------------------------------------

export function openWorkloads(opts = {}) {
  const TAB_ID = 'workloads';
  if (findTab(TAB_ID)) { activate(TAB_ID); return; }
  let items = [];
  let kind = opts.kind || '';
  let timer = null;

  const nsSel = el('select', { 'aria-label': 'Namespace', onchange: load });
  const filter = el('input', { class: 'log-filter', placeholder: 'Filter name or image', oninput: render });
  const seg = el('div', { class: 'seg', role: 'tablist' });
  const tbody = el('tbody');
  const note = el('span', { class: 'toolbar-note' });

  function fillNamespaces() {
    const current = nsSel.value;
    const names = [...new Set([...state.pods.values()].map((p) => p.namespace))].sort();
    nsSel.replaceChildren(el('option', { value: '', text: 'All namespaces' }),
      ...names.map((n) => el('option', { value: n, text: n, selected: n === current || null })));
  }

  function renderSeg() {
    const count = (k) => items.filter((w) => !k || w.kind === k).length;
    seg.replaceChildren(...[['', 'All'], ...KIND_ORDER.map((k) => [k, `${k}s`])].map(([k, label]) =>
      el('button', { class: `seg-btn ${kind === k ? 'active' : ''}`, role: 'tab',
                     'aria-selected': String(kind === k),
                     onclick: () => { kind = k; renderSeg(); render(); } },
        label, el('span', { class: 'seg-count', text: String(count(k)) }))));
  }

  function render() {
    const q = filter.value.trim().toLowerCase();
    const rows = items
      .filter((w) => !kind || w.kind === kind)
      .filter((w) => !q || w.name.toLowerCase().includes(q) || w.namespace.includes(q)
        || w.images.some((i) => i.toLowerCase().includes(q)))
      .sort((a, b) => (a.tone === 'ok') - (b.tone === 'ok') || a.namespace.localeCompare(b.namespace)
        || a.name.localeCompare(b.name));
    tbody.replaceChildren(...rows.map((w) => el('tr', {
      class: 'click-row', tabindex: '0',
      onclick: () => openWorkload(w.kind, w.namespace, w.name),
      onkeydown: (e) => { if (e.key === 'Enter') openWorkload(w.kind, w.namespace, w.name); },
    },
    el('td', {}, el('span', { class: 'kind-cell' }, icon(WORKLOAD_ICON[w.kind], 14), w.kind)),
    el('td', { class: 'mono strong' }, el('div', { class: 'cell-trunc', text: w.name, title: w.name })),
    el('td', { class: 'mono muted', text: w.namespace }),
    el('td', {}, el('span', { class: `status-pill ${PILL[w.tone] || ''}`, text: w.statusText })),
    el('td', { class: 'mono nowrap', text: readyText(w) }),
    el('td', { class: 'mono muted' }, el('div', { class: 'cell-trunc', text: w.images.join(', '), title: w.images.join('\n') })),
    el('td', {}, w.managedBy ? el('span', { class: 'tag-soft', title: w.managedBy.source, text: w.managedBy.tool }) : null),
    el('td', { class: 'muted nowrap', text: fmtAge(w.createdAt) }))));
    if (!rows.length) {
      tbody.append(el('tr', {}, el('td', { colspan: 8, class: 'muted pad', text: items.length ? 'Nothing matches.' : 'No workloads.' })));
    }
  }

  async function load() {
    try {
      const r = await api(`/api/workloads${nsSel.value ? `?namespace=${encodeURIComponent(nsSel.value)}` : ''}`);
      items = r.workloads;
      note.textContent = r.errors.length ? `Not listed: ${r.errors.join('; ')}` : '';
      renderSeg();
      render();
    } catch (e) { toast(`workloads failed: ${e.message}`, 'error'); }
  }

  const root = el('div', { class: 'tools-root' },
    el('div', { class: 'term-toolbar' },
      el('span', { class: 'toolbar-title', text: 'Workloads' }), nsSel, seg, note,
      el('span', { class: 'grow' }), filter,
      el('button', { class: 'icon-only', title: 'Refresh', 'aria-label': 'Refresh', onclick: load }, icon('refresh', 14))),
    el('div', { class: 'fs-scroll' },
      el('table', { class: 'fs-table' },
        el('thead', {}, el('tr', {},
          el('th', { text: 'Kind' }), el('th', { text: 'Name' }), el('th', { text: 'Namespace' }),
          el('th', { text: 'Status' }), el('th', { text: 'Ready' }), el('th', { text: 'Images' }),
          el('th', { text: 'Managed by' }), el('th', { text: 'Age' }))),
        tbody)));

  fillNamespaces();
  addTab({ intro: 'workloads', id: TAB_ID, title: 'Workloads', icon: 'stack', kind: 'tools', el: root,
           restore: { kind: 'workloads' },
           onShow: () => { if (!timer) timer = setInterval(load, 15000); },
           onHide: () => { clearInterval(timer); timer = null; },
           onClose: () => { clearInterval(timer); timer = null; } });
  timer = setInterval(load, 15000);
  load();
}

// -- one workload --------------------------------------------------------------

export function openWorkload(kind, namespace, name) {
  const tabId = `workload-${kind}/${namespace}/${name}`;
  if (focusOrBlink(tabId)) return;
  const op = canOperateIn(namespace);
  let w = null;
  let timer = null;

  const header = el('div', { class: 'page-head' });
  const banner = el('div');
  const kpis = el('div', { class: 'kpis' });
  const podsBox = el('div', { class: 'table-wrap' });
  const historyBox = el('div', { class: 'table-wrap' });
  const eventsBox = el('div', { class: 'events-box' });
  const warnBox = el('div');

  const root = el('div', { class: 'scroll-page' }, el('div', { class: 'page' },
    header, banner, kpis, warnBox,
    card('Pods', podsBox, 'flush'),
    card(kind === 'CronJob' ? 'Jobs' : 'Revision history', historyBox, 'flush'),
    card('Events', eventsBox)));

  function card(title, body, cls = '') {
    return el('section', { class: `card ${cls}`, 'aria-label': title },
      el('div', { class: 'card-head' }, el('h2', { class: 'card-title', text: title })), body);
  }

  function pods() {
    if (!w || !w.podSelector) return [];
    return [...state.pods.values()]
      .filter((p) => p.namespace === namespace && selectorMatches(w.podSelector, p.labels))
      .sort((a, b) => a.name.localeCompare(b.name));
  }

  async function act(action, params = {}, what = action) {
    try {
      const r = await api(`/api/workloads/${kind}/${encodeURIComponent(namespace)}/${encodeURIComponent(name)}/${action}?${qsClient()}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(params) });
      toast(r.message, 'info');
      load();
    } catch (e) { toast(`${what} failed: ${e.message}`, 'error', 8000); }
  }

  function actions() {
    if (!w) return [];
    const has = (a) => op && w.actions.includes(a);
    const btn = (ico, label, fn, cls = '') => el('button', { class: cls, onclick: fn }, icon(ico, 15), label);
    const out = [];
    const live = pods().filter((p) => p.containers.length);
    if (op && live.length) {
      out.push(btn('logs', 'Logs', () => openWorkloadLogs(namespace, kind, name,
        live.map((p) => ({ name: p.name, containers: p.containers.map((c) => c.name) })))));
    }
    if (has('run')) {
      out.push(btn('play', 'Run now', async () => {
        if (await confirmDialog({ title: `Run ${name} now?`, confirmText: 'Start the job',
          message: 'A Job starts right away, outside the schedule. The schedule itself does not change, '
            + 'and the next scheduled run still happens.' })) act('run', {}, 'run now');
      }));
    }
    if (has('suspend') && !w.suspended) out.push(btn('pause', 'Suspend', () => act('suspend')));
    if (kind === 'CronJob' && has('resume') && w.suspended) out.push(btn('play', 'Resume', () => act('resume')));
    if (has('scale')) {
      out.push(btn('scale', 'Scale', async () => {
        const v = await promptDialog({ title: `Scale ${name}`, label: 'Number of replicas (pods)', type: 'number',
          message: [`It runs ${w.desired} now. Each replica is one more copy of the pod.`, managedNote(w.managedBy)]
            .filter(Boolean),
          value: String(w.desired), confirmText: 'Scale',
          validate: (s) => (!/^\d+$/.test(s) ? 'Enter a whole number.' : Number(s) > 1000 ? 'At most 1000.'
            : Number(s) === w.desired ? `It already runs ${w.desired}.` : null) });
        if (v === null) return;
        const n = Number(v);
        if (n === 0 && !await confirmDialog({ title: `Stop every pod of ${name}?`, danger: true,
          message: 'Scaling to 0 removes all of its pods: whatever it serves is down until you scale it up again.',
          confirmText: 'Scale to 0', typeToConfirm: name })) return;
        act('scale', { replicas: n }, 'scale');
      }));
    }
    if (kind === 'Deployment' && has('pause') && !w.paused) {
      out.push(btn('pause', 'Pause rollout', async () => {
        if (await confirmManaged(w.managedBy, 'Pause the rollout')) act('pause');
      }));
    }
    if (kind === 'Deployment' && has('resume') && w.paused) out.push(btn('play', 'Resume rollout', () => act('resume')));
    if (['Deployment', 'StatefulSet', 'DaemonSet'].includes(kind)) {
      out.push(btn('file', 'YAML', () => openDescribe(kind, namespace, name)));
    }
    if (has('restart')) {
      out.push(btn('restart', 'Restart', async () => {
        const single = (w.desired ?? 0) <= 1 && kind !== 'DaemonSet';
        if (await confirmDialog({ title: `Restart ${name}?`, danger: true, confirmText: 'Restart',
          message: [`Every pod of this ${kind} is replaced with a fresh one, one at a time, following its update `
            + 'strategy. Use it to pick up a changed ConfigMap or Secret, or to clear a stuck state.',
          single ? 'It has a single replica, so expect a short interruption while the new pod starts.'
            : 'With more than one replica it stays available throughout.'] })) act('restart', {}, 'restart');
      }, 'danger'));
    }
    return out;
  }

  function renderHeader() {
    const sub = [el('span', { class: `status-pill ${PILL[w.tone] || ''}`, text: w.statusText })];
    if (w.revision && kind === 'Deployment') sub.push(el('span', { text: `revision ${w.revision}` }));
    if (w.strategy) sub.push(el('span', { text: w.strategy }));
    if (w.schedule) sub.push(el('span', { class: 'mono', text: w.schedule + (w.timeZone ? ` (${w.timeZone})` : '') }));
    sub.push(el('span', { text: `age ${fmtAge(w.createdAt)}` }));
    header.replaceChildren(
      el('div', {},
        el('div', { class: 'eyebrow', text: `${kind} · ${namespace}` }),
        el('h1', { class: 'page-title mono', text: name }),
        el('div', { class: 'page-sub' }, ...sub)),
      el('div', { class: 'page-actions' }, ...actions()));
    banner.replaceChildren(...[managedBanner(w.managedBy)].filter(Boolean));
    warnBox.replaceChildren(...(w.warnings || []).map((t) => el('div', { class: 'muted pad', text: t })));
  }

  function kpi(label, value, note = '', tone = '') {
    return el('div', { class: 'kpi' },
      el('div', { class: 'kpi-top' }, el('span', { text: label })),
      el('div', { class: `kpi-num sm ${tone}`, text: String(value) }),
      note ? el('div', { class: 'kpi-note', text: note }) : null);
  }

  function renderKpis() {
    if (kind === 'CronJob') {
      kpis.replaceChildren(
        kpi('Schedule', w.schedule, w.suspended ? 'suspended' : 'active'),
        kpi('Last scheduled', w.lastSchedule ? fmtAge(w.lastSchedule) : '–', w.lastSchedule ? 'ago' : 'never'),
        kpi('Last success', w.lastSuccess ? fmtAge(w.lastSuccess) : '–', w.lastSuccess ? 'ago' : ''),
        kpi('Running now', w.active, plural(w.active, 'job')));
      return;
    }
    const tone = (v) => (v < w.desired ? 'tone-warn' : '');
    kpis.replaceChildren(
      kpi('Desired', w.desired, kind === 'DaemonSet' ? 'nodes it should run on' : 'replicas'),
      kpi('Ready', w.ready, '', tone(w.ready)),
      kpi('Up to date', w.updated, 'on the newest template', tone(w.updated)),
      kpi('Available', w.available, '', tone(w.available)));
  }

  function renderPods() {
    const list = pods();
    if (!list.length) {
      podsBox.replaceChildren(el('div', { class: 'muted pad', text: 'No pods right now.' }));
      return;
    }
    podsBox.replaceChildren(el('table', { class: 'fs-table' },
      el('thead', {}, el('tr', {}, el('th', { text: 'Pod' }), el('th', { text: 'Status' }),
        el('th', { text: 'Ready' }), el('th', { text: 'Restarts' }), el('th', { text: 'Images' }),
        el('th', { text: 'Node' }), el('th', { text: 'Age' }))),
      el('tbody', {}, ...list.map((p) => el('tr', { class: 'click-row', tabindex: '0', onclick: () => openPod(p),
        onkeydown: (e) => { if (e.key === 'Enter') openPod(p); } },
      el('td', { class: 'mono strong', text: p.name }),
      el('td', {}, el('span', { class: `status-pill ${healthTone(p)}`, text: statusText(p) })),
      el('td', { class: 'mono', text: `${p.containers.filter((c) => c.ready).length}/${p.containers.length}` }),
      el('td', { class: 'mono', text: String(p.restarts) }),
      el('td', { class: 'mono muted' }, el('div', { class: 'cell-trunc', text: p.containers.map((c) => c.image).join(', ') })),
      el('td', { class: 'mono muted', text: p.node || '–' }),
      el('td', { class: 'muted nowrap', text: fmtAge(p.createdAt) }))))));
  }

  function renderHistory() {
    if (kind === 'CronJob') {
      historyBox.replaceChildren(w.jobs.length ? el('table', { class: 'fs-table' },
        el('thead', {}, el('tr', {}, el('th', { text: 'Job' }), el('th', { text: 'Started' }),
          el('th', { text: 'Result' }), el('th', { text: '' }))),
        el('tbody', {}, ...w.jobs.map((j) => {
          const tone = j.failed ? 'bad' : j.active ? 'progress' : j.succeeded ? 'ok' : 'warn';
          const text = j.failed ? `${j.failed} failed` : j.active ? 'running' : j.succeeded ? 'succeeded' : 'pending';
          return el('tr', {},
            el('td', { class: 'mono strong', text: j.name }),
            el('td', { class: 'muted nowrap', text: `${fmtAge(j.createdAt)} ago` }),
            el('td', {}, el('span', { class: `status-pill ${tone}`, text })),
            el('td', {}, j.manual ? el('span', { class: 'tag-soft', text: 'manual' }) : null));
        }))) : el('div', { class: 'muted pad', text: 'No jobs kept.' }));
      return;
    }
    if (!w.history.length) {
      historyBox.replaceChildren(el('div', { class: 'muted pad', text: 'No revision history.' }));
      return;
    }
    historyBox.replaceChildren(el('table', { class: 'fs-table' },
      el('thead', {}, el('tr', {}, el('th', { text: 'Revision' }), el('th', { text: 'Images' }),
        el('th', { text: 'Change cause' }), el('th', { text: 'Created' }), el('th', { text: '' }))),
      el('tbody', {}, ...w.history.map((h) => el('tr', {},
        el('td', { class: 'mono strong' }, String(h.revision), h.current ? el('span', { class: 'tag-soft ok', text: 'current' }) : null),
        el('td', { class: 'mono muted' }, el('div', { class: 'cell-trunc', text: h.images.join(', '), title: h.images.join('\n') })),
        el('td', { class: 'muted', text: h.changeCause || '–' }),
        el('td', { class: 'muted nowrap', text: `${fmtAge(h.createdAt)} ago` }),
        el('td', {}, op && !h.current && w.actions.includes('undo')
          ? el('button', { class: 'sm', onclick: async () => {
            if (!await confirmDialog({ title: `Roll ${name} back to revision ${h.revision}?`, danger: true,
              confirmText: 'Roll back',
              message: `Its pods are replaced, one by one, with the version from revision ${h.revision} `
                + `(${fmtAge(h.createdAt)} old). This becomes a new revision, so you can roll forward again later.`,
              details: itemList('Images after the roll-back', h.images.map((i) => el('span', { class: 'mono', text: i }))),
              extra: managedNote(w.managedBy) })) return;
            act('undo', { revision: h.revision }, 'roll back');
          } }, icon('undo', 13), 'Roll back') : null))))));
  }

  function renderEvents() {
    eventsBox.replaceChildren(...w.events.slice(0, 30).map((ev) => el('div', {
      class: `event-line ${ev.type === 'Warning' ? 'lvl-warn' : ''}` },
    el('span', { class: 'ev-time', text: ev.time ? new Date(ev.time).toLocaleTimeString() : '' }),
    el('span', { class: 'ev-reason', text: ev.reason }),
    el('span', { class: 'ev-msg', text: ev.message }),
    el('span', { class: 'ev-count', text: `×${ev.count}` }))));
    if (!w.events.length) eventsBox.append(el('div', { class: 'muted', text: 'No recent events.' }));
  }

  async function load() {
    try {
      w = await api(`/api/workloads/${kind}/${encodeURIComponent(namespace)}/${encodeURIComponent(name)}`);
    } catch (e) {
      header.replaceChildren(el('div', {}, el('div', { class: 'eyebrow', text: `${kind} · ${namespace}` }),
        el('h1', { class: 'page-title mono', text: name }),
        el('div', { class: 'page-sub muted', text: e.status === 404 ? 'This workload no longer exists.' : `Failed: ${e.message}` })));
      return;
    }
    renderHeader(); renderKpis(); renderPods(); renderHistory(); renderEvents();
    clearTimeout(timer);
    // Poll faster while a rollout is moving.
    timer = setTimeout(load, w.tone === 'progress' ? 4000 : 20000);
  }

  const onPods = (m) => {
    if (!w) return;
    if (!m.pod || m.pod.namespace === namespace) { renderPods(); renderHeader(); }
  };
  on('pods', onPods);

  addTab({ id: tabId, title: name, icon: WORKLOAD_ICON[kind] || 'box', kind: 'workload', el: root,
           restore: { kind: 'workload', k: kind, ns: namespace, name },
           onClose: () => { off('pods', onPods); clearTimeout(timer); } });
  load();
}
