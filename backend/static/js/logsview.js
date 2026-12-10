// Live log viewer - follow/pause, regex filter, level highlighting,
// previous-instance logs, download, and a merged view across containers or
// across the pods of a workload (one stream per source, merged here).

import { el, qsClient, toast, wsUrl } from './util.js';
import { addTab, focusOrBlink } from './tabs.js';
import { icon } from './icons.js';

const MAX_LINES = 20000;   // ring buffer
const MAX_DOM = 4000;
export const MAX_WORKLOAD_SOURCES = 12;   // one log stream (server thread) each
// CSI sequences (colors, cursor) and OSC sequences (titles).
const ANSI_RE = /\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*\x07?|\x1b./g;

const LEVELS = [
  [/\b(FATAL|PANIC|ERROR|ERR|Traceback|Exception)\b/i, 'lvl-error'],
  [/\b(WARN|WARNING)\b/i, 'lvl-warn'],
  [/\b(DEBUG|TRACE)\b/i, 'lvl-debug'],
];

function levelClass(text) {
  for (const [re, cls] of LEVELS) if (re.test(text)) return cls;
  return '';
}

export function openLogs(namespace, pod, containers, opts = {}) {
  openLogView({
    tabId: `logs-${namespace}/${pod}/${[...containers].sort().join('+')}`,
    namespace,
    sources: containers.map((c) => ({ pod, container: c, label: c })),
    title: containers.length > 1 ? `${pod} · merged` : `${containers[0]} logs`,
    target: `${namespace}/${pod}${containers.length > 1 ? '' : '/' + containers[0]}`,
    restore: { kind: 'logs', ns: namespace, pod, ctrs: containers },
    downloads: true,
    previous: opts.previous,
  });
}

// Logs of several pods of one workload (e.g. a Deployment's replicas).
// pods: [{name, containers: [names]}]; container: which one to follow in each.
export function openWorkloadLogs(namespace, kind, name, pods, container) {
  const picked = pods.slice(0, MAX_WORKLOAD_SOURCES);
  if (pods.length > picked.length) {
    toast(`Following ${picked.length} of ${pods.length} pods (limit ${MAX_WORKLOAD_SOURCES}).`, 'info');
  }
  openLogView({
    tabId: `wlogs-${kind}/${namespace}/${name}/${container || ''}`,
    namespace,
    sources: picked.map((p) => {
      const c = container && p.containers.includes(container) ? container : p.containers[0];
      // Replica pods share a prefix: label them by the distinguishing suffix.
      const label = p.name.startsWith(`${name}-`) ? p.name.slice(name.length + 1) : p.name;
      return { pod: p.name, container: c, label };
    }),
    title: `${name} · ${picked.length} pods`,
    target: `${kind} ${namespace}/${name}`,
    restore: null,
    downloads: false,
    tail: 200,
  });
}

function openLogView({ tabId, namespace, sources, title, target, restore, downloads, previous, tail }) {
  if (focusOrBlink(tabId)) return;
  const merged = sources.length > 1;
  const lines = [];   // {text, container, cls}
  const sockets = [];
  let paused = false;
  let follow = true;
  let filterRe = null;

  const output = el('div', { class: 'log-output' });

  const tailSel = el('select', {},
    ...[200, 500, 2000, 10000].map((n) =>
      el('option', { value: n, text: `Tail ${n}`, selected: n === (tail || 500) || null })));
  const prevBox = el('input', { type: 'checkbox', checked: previous || null });
  const tsBox = el('input', { type: 'checkbox' });
  const followBox = el('input', { type: 'checkbox', checked: true });
  followBox.addEventListener('change', () => { follow = followBox.checked; });
  const pauseBtn = el('button', { onclick: () => {
    paused = !paused;
    pauseBtn.replaceChildren(icon(paused ? 'play' : 'pause', 13), paused ? 'Resume' : 'Pause');
    if (!paused) render();
  } }, icon('pause', 13), 'Pause');
  const filterInput = el('input', { placeholder: 'Filter (regex)', class: 'log-filter',
    oninput: () => {
      try {
        filterRe = filterInput.value ? new RegExp(filterInput.value, 'i') : null;
        filterInput.classList.remove('invalid');
      } catch { filterInput.classList.add('invalid'); return; }
      render(true);
    } });

  const links = downloads ? sources.map((s) =>
    el('a', { class: 'button', title: `Download the full log of ${s.container}`,
              href: `/api/logs/${namespace}/${s.pod}/${s.container}?tailLines=0&previous=0` },
      icon('download', 14), merged ? s.label : 'Download')) : [];

  const toolbar = el('div', { class: 'term-toolbar' },
    el('span', { class: 'target-label', text: target }),
    el('span', { class: 'grow' }),
    pauseBtn,
    el('label', {}, followBox, 'Follow'),
    el('label', { title: 'Previous instance' }, prevBox, 'Previous'),
    el('label', {}, tsBox, 'Timestamps'),
    tailSel, filterInput,
    el('button', { title: 'Reopen the stream with these options', onclick: reopen }, icon('refresh', 14), 'Reopen'),
    ...links);

  const root = el('div', { class: 'log-root' }, toolbar, output);

  function lineNode(l) {
    const div = el('div', { class: `log-line ${l.cls}` });
    if (merged) div.append(el('span', { class: `log-src src-${l.srcIdx % 6}`, text: `[${l.source}] ` }));
    div.append(l.text);
    return div;
  }

  function passes(l) {
    return !filterRe || filterRe.test(l.text) || (merged && filterRe.test(l.source));
  }

  function render(full = false) {
    if (paused) return;
    if (full) {
      const visible = lines.filter(passes).slice(-MAX_DOM);
      output.replaceChildren(...visible.map(lineNode));
    }
    if (follow) output.scrollTop = output.scrollHeight;
  }

  function push(source, srcIdx, text) {
    text = text.replace(ANSI_RE, '');   // raw ANSI codes garble the view
    const l = { text, source, srcIdx, cls: levelClass(text) };
    lines.push(l);
    if (lines.length > MAX_LINES) lines.splice(0, lines.length - MAX_LINES);
    if (paused || !passes(l)) return;
    output.append(lineNode(l));
    while (output.childElementCount > MAX_DOM) output.firstElementChild.remove();
    if (follow) output.scrollTop = output.scrollHeight;
  }

  function closeAll() {
    for (const s of sockets) { s.deliberate = true; try { s.ws.close(); } catch { /* gone */ } }
    sockets.length = 0;
  }

  function open(src, srcIdx) {
    const { pod, container, label } = src;
    const url = `/ws/logs/${namespace}/${pod}/${container}` +
      `?tailLines=${tailSel.value}&previous=${prevBox.checked ? 1 : 0}` +
      `&timestamps=${tsBox.checked ? 1 : 0}&${qsClient()}`;
    const ws = new WebSocket(wsUrl(url));
    ws.binaryType = 'arraybuffer';
    const entry = { ws, deliberate: false };
    sockets.push(entry);
    const decoder = new TextDecoder();
    let rest = '';
    ws.onmessage = (e) => {
      if (typeof e.data === 'string') {
        const m = JSON.parse(e.data);
        if (m.type === 'error') toast(`${label}: ${m.error}`, 'error');
        else if (m.type === 'eof') push(label, srcIdx, '── end of log stream ──');
        return;
      }
      rest += decoder.decode(e.data, { stream: true });
      const parts = rest.split('\n');
      rest = parts.pop();
      for (const p of parts) push(label, srcIdx, p);
    };
    ws.onclose = () => {
      if (!entry.deliberate) push(label, srcIdx, '── stream closed ──');
    };
  }

  function reopen() {
    closeAll();
    lines.length = 0;
    output.replaceChildren();
    sources.forEach((src, i) => open(src, i));
  }

  addTab({ id: tabId, title, icon: 'logs', kind: 'logs', el: root, restore, onClose: closeAll });
  reopen();
}
