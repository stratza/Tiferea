// Pod detail page: header with status and actions, containers with live usage
// and 60-minute charts, requests/limits comparison, events, opt-in disk usage
// and the pod YAML.

import { api, cpuToMillicores, el, fmtAge, fmtBytes, fmtCpu, memToBytes,
         qsClient, toast } from './util.js';
import { canOperateIn, isSelfPod, off, on, state } from './state.js';
import { addTab, focusOrBlink } from './tabs.js';
import { openTerminal } from './terminal.js';
import { openFiles } from './files.js';
import { openLogs } from './logsview.js';
import { timeChart } from './chart.js';
import { icon } from './icons.js';
import { healthTone, statusText } from './pods.js';
import { loadDiagnosis } from './diagnosis.js';
import { loadRunbooks } from './runbooks.js';
import { confirmDialog } from './dialog.js';

function usageCell(usage, requestQ, limitQ, fmt, toNumber) {
  const cell = el('div');
  if (usage === null || usage === undefined) {
    cell.textContent = '–';
    return cell;
  }
  const req = toNumber(requestQ);
  const lim = toNumber(limitQ);
  let cls = 'usage-ok';
  if (lim !== null && usage > lim * 0.9) cls = 'usage-over';
  else if (req !== null && usage > req) cls = 'usage-warn';
  else if (req !== null && usage < req * 0.2) cls = 'usage-under';
  cell.append(
    el('span', { class: cls, text: fmt(usage) }),
    el('div', { class: 'pct', text: `req ${requestQ || '–'} · limit ${limitQ || '–'}` }));
  cell.title = 'Usage, with the request and limit below';
  return cell;
}

// What deleting this pod leads to, in one sentence (pod.controller is
// "Kind/name" or "" from the inventory).
export function restartOutcome(pod) {
  const [kind] = (pod.controller || '').split('/');
  if (!pod.controller) return 'It has no controller, so nothing recreates it.';
  if (kind === 'Job') return 'Its Job may start a new pod, depending on its retry settings.';
  return `Its ${kind === 'ReplicaSet' ? 'Deployment' : kind} starts a fresh copy right away, usually on the same node.`;
}

// Delete a pod so its controller reschedules it. Shared by the pod page and Home.
export async function restartPod(pod) {
  const { namespace, name } = pod;
  const self = isSelfPod(namespace, name);
  const bare = !pod.controller;
  if (!await confirmDialog({
    title: bare ? `Delete ${name} for good?` : `Restart ${name}?`, danger: true,
    message: [`The pod is deleted. ${restartOutcome(pod)}`,
      self ? 'This is the TifEra console itself: your console and every open session stop until it is back.' : null,
      bare ? 'Recreating it would need its original manifest.' : 'Anything stored only inside the pod (not on a volume) is lost.']
      .filter(Boolean),
    confirmText: bare ? 'Delete pod' : 'Restart pod',
    // Losing it for good, or cutting off this console, needs the name typed.
    typeToConfirm: bare || self ? name : '' })) return;
  try {
    await api(`/api/pods/${namespace}/${name}?${qsClient()}`, { method: 'DELETE' });
    toast(bare ? `Pod ${name} deleted.` : `Pod ${name} deleted. A fresh copy is starting.`, 'info');
  } catch (e) {
    toast(`Restart failed: ${e.message}`, 'error');
  }
}

function card(title, body, { extra = null, cls = '' } = {}) {
  return el('section', { class: `card ${cls}`, 'aria-label': title },
    el('div', { class: 'card-head' }, el('h2', { class: 'card-title', text: title }), extra),
    body);
}

export function openPod(pod) {
  const tabId = `pod-${pod.uid}`;
  if (focusOrBlink(tabId)) return;
  const { namespace, name } = pod;
  const self = isSelfPod(namespace, name);
  const op = canOperateIn(namespace);

  const header = el('div', { class: 'page-head' });
  const containersBox = el('div', { class: 'table-wrap' });
  const dfBox = el('div', { class: 'df-box muted',
    text: 'Sample a container\'s filesystems with the disk button in its row.' });
  const eventsBox = el('div', { class: 'events-box' });
  const diagBox = el('div', { class: 'findings', text: 'Diagnosing…' });
  const yamlBox = el('pre', { class: 'yaml-box hidden' });
  const sparks = new Map();  // container -> {cpu: chart, mem: chart, spec}

  const yamlBtn = el('button', { onclick: async () => {
    try {
      yamlBox.textContent = await api(`/api/pods/${namespace}/${name}/yaml`);
      yamlBox.classList.remove('hidden');
      yamlBtn.remove();
    } catch (err) { toast(`YAML failed: ${err.message}`, 'error'); }
  } }, icon('file', 14), 'Load YAML');

  const root = el('div', { class: 'scroll-page' }, el('div', { class: 'page' },
    header,
    card('Diagnosis', diagBox, {
      extra: el('button', { class: 'card-link', onclick: () => diagnose() }, 'Re-check'),
    }),
    card('Containers', containersBox, { cls: 'flush' }),
    el('div', { class: 'row2' },
      card('Events', eventsBox, {
        cls: 'wide',
        extra: el('button', { class: 'card-link', onclick: () => loadEvents() }, 'Refresh'),
      }),
      op ? card('Disk usage', dfBox, { cls: 'narrow' }) : null),
    // Pod YAML is operator-only on the server (it can carry env values).
    op ? card('Pod YAML', el('div', {}, yamlBtn, yamlBox)) : null));

  function current() {
    return state.pods.get(pod.uid)
      || [...state.pods.values()].find((p) => p.namespace === namespace && p.name === name)
      || null;
  }

  function renderHeader(p) {
    const tone = p ? healthTone(p) : 'done';
    header.replaceChildren(
      el('div', {},
        el('div', { class: 'eyebrow', text: `Pod · ${namespace}` }),
        el('h1', { class: 'page-title mono', text: name }),
        el('div', { class: 'page-sub' },
          el('span', { class: `status-pill ${tone}`, text: p ? statusText(p) : 'Deleted' }),
          self ? el('span', { class: 'self-badge', text: 'this console' }) : null,
          p ? el('span', { text: `node ${p.node || '–'}` }) : null,
          p ? el('span', { text: `age ${fmtAge(p.createdAt)}` }) : null,
          p ? el('span', { text: `${p.restarts} restart${p.restarts === 1 ? '' : 's'}` }) : null)),
      el('div', { class: 'page-actions' },
        op ? el('button', { onclick: () => {
          const cp = current();
          if (cp) openLogs(namespace, name, cp.containers.map((c) => c.name));
        } }, icon('logs', 15), 'Merged logs') : null,
        op ? el('button', { class: 'danger', onclick: () => restartPod(current() || pod) },
          icon('restart', 15), 'Restart pod') : null));
  }

  function destroySparks() {
    for (const s of sparks.values()) { s.cpu.destroy(); s.mem.destroy(); }
    sparks.clear();
  }

  function rowAction(ico, title, fn) {
    return el('button', { title, 'aria-label': title, onclick: fn }, icon(ico, 15));
  }

  function renderContainers(p) {
    if (!p) {
      destroySparks();
      containersBox.replaceChildren(el('div', { class: 'pad muted', text: 'This pod no longer exists.' }));
      return;
    }
    destroySparks();
    const rows = p.containers.map((c) => {
      const cpuChart = timeChart({ fmtY: fmtCpu, height: 44, compact: true });
      const memChart = timeChart({ fmtY: fmtBytes, height: 44, compact: true });
      sparks.set(c.name, { cpu: cpuChart, mem: memChart, spec: c });
      const usage = state.metrics.pods[`${namespace}/${name}/${c.name}`] || {};
      return el('tr', {},
        el('td', {}, el('span', { style: 'display:inline-flex;align-items:center;gap:8px' },
          el('span', { class: `dot state-${c.state}` }), el('span', { style: 'font-weight:500', text: c.name }))),
        el('td', { class: 'mono muted' }, el('div', { class: 'cell-trunc', title: c.image, text: c.image })),
        el('td', {}, el('span', { class: 'nowrap', text: c.state }),
          el('div', { class: 'pct', text: `${c.ready ? 'ready' : 'not ready'} · ${c.restarts} restart${c.restarts === 1 ? '' : 's'}` })),
        el('td', { class: 'nowrap' }, usageCell(usage.cpu, c.requests?.cpu, c.limits?.cpu, fmtCpu, cpuToMillicores)),
        el('td', { class: 'nowrap' }, usageCell(usage.mem, c.requests?.memory, c.limits?.memory, fmtBytes, memToBytes)),
        el('td', {}, el('div', { class: 'chart-pair compact' }, cpuChart.el, memChart.el)),
        el('td', {}, el('div', { class: 'fs-actions' }, ...(op ? [
          rowAction('terminal', `Shell in ${c.name}`, () => openTerminal(namespace, name, c.name)),
          rowAction('logs', `Logs of ${c.name}`, () => openLogs(namespace, name, [c.name])),
          rowAction('history', 'Logs of the previous instance', () => openLogs(namespace, name, [c.name], { previous: true })),
          rowAction('folder', `Files in ${c.name}`, () => openFiles(namespace, name, c.name)),
          rowAction('disk', 'Sample disk usage', () => loadDf(c.name)),
        ] : [el('span', { class: 'muted', text: 'Read-only' })]))));
    });
    containersBox.replaceChildren(el('table', { class: 'fs-table' },
      el('thead', {}, el('tr', {},
        el('th', { text: 'Container' }), el('th', { text: 'Image' }),
        el('th', { text: 'State' }), el('th', { text: 'CPU' }),
        el('th', { text: 'Memory' }), el('th', { text: 'Last 60 min (CPU, memory)' }),
        el('th', { text: '' }))),
      el('tbody', {}, ...rows)));
    drawSparks();
  }

  async function drawSparks() {
    const ref = (value, label, tone) => (value !== null ? { label, value, tone } : null);
    for (const [cname, s] of sparks) {
      try {
        const r = await api(`/api/metrics/history?target=${encodeURIComponent(`${namespace}/${name}/${cname}`)}`);
        if (!sparks.has(cname) || sparks.get(cname) !== s) continue;  // re-rendered meanwhile
        s.cpu.set(r.samples.map((x) => [x[0], x[1]]),
          [ref(cpuToMillicores(s.spec.requests?.cpu), 'request', 'warn'),
           ref(cpuToMillicores(s.spec.limits?.cpu), 'limit', 'bad')].filter(Boolean));
        s.mem.set(r.samples.map((x) => [x[0], x[2]]),
          [ref(memToBytes(s.spec.requests?.memory), 'request', 'warn'),
           ref(memToBytes(s.spec.limits?.memory), 'limit', 'bad')].filter(Boolean));
      } catch { /* metrics may be unavailable */ }
    }
  }

  async function loadDf(cname) {
    dfBox.classList.add('muted');
    dfBox.textContent = `Sampling df in ${cname}…`;
    try {
      const r = await api(`/api/fs/${namespace}/${name}/${cname}/df`);
      dfBox.classList.remove('muted');
      dfBox.replaceChildren(
        el('div', { class: 'card-meta', style: 'margin-bottom:6px', text: `Container ${cname}` }),
        el('table', { class: 'fs-table' },
          el('thead', {}, el('tr', {},
            el('th', { text: 'Mount' }), el('th', { text: 'Used' }),
            el('th', { text: 'Size' }), el('th', { text: '%' }))),
          el('tbody', {}, ...r.filesystems.map((f) => el('tr', { title: f.filesystem },
            el('td', { class: 'mono', text: f.mount }),
            el('td', { text: fmtBytes(f.usedKb * 1024) }),
            el('td', { text: fmtBytes(f.sizeKb * 1024) }),
            el('td', { text: f.sizeKb ? `${Math.round(100 * f.usedKb / f.sizeKb)}%` : '–' }))))));
    } catch (e) {
      dfBox.textContent = `df failed: ${e.message}`;
    }
  }

  async function loadEvents() {
    try {
      const r = await api(`/api/events?namespace=${namespace}&name=${name}`);
      eventsBox.replaceChildren(...r.events.slice(0, 50).map((ev) => el('div', {
        class: `event-line ${ev.type === 'Warning' ? 'lvl-warn' : ''}`, title: `[${ev.type}]`,
      },
      el('span', { class: 'ev-time', text: ev.time ? new Date(ev.time).toLocaleTimeString() : '' }),
      el('span', { class: 'ev-reason', text: ev.reason }),
      el('span', { class: 'ev-msg', text: ev.message }),
      el('span', { class: 'ev-count', text: `×${ev.count}` }))));
      if (r.events.length === 0) eventsBox.append(el('div', { class: 'muted', text: 'No events.' }));
    } catch (e) {
      eventsBox.textContent = `Events failed: ${e.message}`;
    }
  }

  let diagTimer = null;
  let lastStatus = '';
  async function diagnose() {
    const books = op ? await loadRunbooks() : [];
    return loadDiagnosis(diagBox, namespace, name, (f) => {
      const matched = books.filter((rb) => rb.tags.some((t) => t.toLowerCase() === f.code.toLowerCase()));
      if (!matched.length) return null;
      const cp = current();
      const ctr = f.container || cp?.containers.find((c) => c.state === 'running')?.name || cp?.containers[0]?.name;
      if (!ctr) return null;
      return el('div', { class: 'finding-extra' }, ...matched.map((rb) => el('button', {
        class: 'sm soft', title: `Open a shell in ${ctr} with this runbook`,
        onclick: () => openTerminal(namespace, name, ctr, { runbook: rb.id }),
      }, icon('book', 12), rb.title)));
    });
  }

  const rerender = () => { const p = current(); renderHeader(p); renderContainers(p); };
  const onPods = (m) => {
    if (!m.pod || (m.pod.namespace === namespace && m.pod.name === name)) {
      rerender();
      // Re-diagnose when the pod's status changes, at most every 3 s.
      const p = current();
      const status = p ? `${statusText(p)}|${p.restarts}|${p.containers.map((c) => c.state + c.ready).join()}` : 'gone';
      if (status !== lastStatus && p) {
        lastStatus = status;
        clearTimeout(diagTimer);
        diagTimer = setTimeout(diagnose, 3000);
      }
    }
  };
  const onMetrics = () => rerender();
  on('pods', onPods);
  on('metrics', onMetrics);

  addTab({ id: tabId, title: name, icon: 'box', kind: 'pod', el: root,
           restore: { kind: 'pod', ns: namespace, name },
           onClose: () => {
             off('pods', onPods); off('metrics', onMetrics); destroySparks(); clearTimeout(diagTimer);
           } });
  rerender();
  { const p = current(); lastStatus = p ? `${statusText(p)}|${p.restarts}|${p.containers.map((c) => c.state + c.ready).join()}` : ''; }
  diagnose();
  loadEvents();
}
