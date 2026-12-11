// Operator tools: action log, cluster events feed and
// the snippets library.

import { api, el, fmtTime, toast } from './util.js';
import { state } from './state.js';
import { activate, addTab, findTab } from './tabs.js';
import { invalidateSnippets, pasteToActive } from './terminal.js';
import { icon } from './icons.js';

export function openActions() {
  const TAB_ID = 'actions';
  if (findTab(TAB_ID)) { activate(TAB_ID); return; }
  const tbody = el('tbody');
  const root = el('div', { class: 'tools-root' },
    el('div', { class: 'term-toolbar' },
      el('span', { class: 'toolbar-title', text: 'Action log' }),
      el('span', { class: 'toolbar-note',
                   text: 'Every action is attributed to the signed-in user.' }),
      el('span', { class: 'grow' }),
      el('button', { onclick: load }, icon('refresh', 14), 'Refresh'),
      el('a', { class: 'button', href: '/api/actions/export', download: 'tifera-actions.jsonl' },
        icon('download', 14), 'Export JSONL')),
    el('div', { class: 'fs-scroll' },
      el('table', { class: 'fs-table' },
        el('thead', {}, el('tr', {},
          el('th', { text: 'Time' }), el('th', { text: 'Action' }),
          el('th', { text: 'User' }), el('th', { text: 'IP' }),
          el('th', { text: 'Target' }), el('th', { text: 'Detail' }))),
        tbody)));

  async function load() {
    try {
      const r = await api('/api/actions?limit=500');
      tbody.replaceChildren(...r.actions.map((a) => el('tr', {},
        el('td', { text: fmtTime(a.ts) }),
        el('td', { class: 'mono', text: a.action }),
        el('td', { text: a.clientName || (a.clientId || '').slice(0, 6) || '–' }),
        el('td', { class: 'mono', text: a.clientIp || '–' }),
        el('td', { class: 'mono',
                   text: [a.namespace, a.pod, a.container].filter(Boolean).join('/') || '–' }),
        el('td', { class: 'muted', text: a.detail || '' }))));
    } catch (e) {
      toast(`action log failed: ${e.message}`, 'error');
    }
  }
  addTab({ intro: 'actions', id: TAB_ID, title: 'Action log', icon: 'list', kind: 'tools', el: root, restore: { kind: 'actions' } });
  load();
}

export function openEventsFeed() {
  const TAB_ID = 'eventsfeed';
  if (findTab(TAB_ID)) { activate(TAB_ID); return; }
  const nsSel = el('select', { onchange: () => load() });
  const tbody = el('tbody');
  let timer = null;

  const root = el('div', { class: 'tools-root' },
    el('div', { class: 'term-toolbar' },
      el('span', { class: 'toolbar-title', text: 'Cluster events' }), nsSel,
      el('span', { class: 'toolbar-note', text: 'Refreshes every 10 s while open' }),
      el('span', { class: 'grow' }),
      el('button', { onclick: () => load() }, icon('refresh', 14), 'Refresh')),
    el('div', { class: 'fs-scroll' },
      el('table', { class: 'fs-table' },
        el('thead', {}, el('tr', {},
          el('th', { text: 'Time' }), el('th', { text: 'Type' }),
          el('th', { text: 'Object' }), el('th', { text: 'Reason' }),
          el('th', { text: 'Message' }), el('th', { text: '×' }))),
        tbody)));

  function fillNamespaces() {
    const namespaces = [...new Set([...state.pods.values()].map((p) => p.namespace))].sort();
    const cur = nsSel.value;
    nsSel.replaceChildren(el('option', { value: '', text: 'All namespaces' }),
      ...namespaces.map((ns) => el('option', { value: ns, text: ns })));
    nsSel.value = cur;
  }

  const when = (t) => new Date(t).toLocaleString(undefined, {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' });

  async function load() {
    try {
      const r = await api(`/api/events?namespace=${nsSel.value}`);
      tbody.replaceChildren(...r.events.map((ev) => el('tr', {},
        el('td', { class: 'nowrap muted', text: ev.time ? when(ev.time) : '–' }),
        el('td', {}, ev.type === 'Warning'
          ? el('span', { class: 'status-pill warn', text: 'Warning' })
          : el('span', { class: 'muted', text: ev.type })),
        el('td', { class: 'mono', text: `${ev.kind}/${ev.namespace}/${ev.name}` }),
        el('td', { class: ev.type === 'Warning' ? 'lvl-warn nowrap' : 'nowrap', text: ev.reason }),
        el('td', { text: ev.message }),
        el('td', { text: String(ev.count) }))));
    } catch (e) {
      toast(`events failed: ${e.message}`, 'error');
    }
  }

  addTab({
    intro: 'events', id: TAB_ID, title: 'Events', icon: 'bell', kind: 'tools', el: root, restore: { kind: 'events' },
    onShow: () => { timer = setInterval(load, 10000); },
    onHide: () => clearInterval(timer),
    onClose: () => clearInterval(timer),
  });
  fillNamespaces();
  load();   // onShow (fired by addTab) starts the auto-refresh interval
}

export function openSnippets() {
  const TAB_ID = 'snippets';
  if (findTab(TAB_ID)) { activate(TAB_ID); return; }
  const tbody = el('tbody');
  const nameInput = el('input', { placeholder: 'Name', 'aria-label': 'Snippet name' });
  const cmdInput = el('input', { placeholder: 'Command', class: 'grow mono', 'aria-label': 'Command' });

  const root = el('div', { class: 'tools-root' },
    el('div', { class: 'term-toolbar' },
      el('span', { class: 'toolbar-title', text: 'Snippets' }),
      nameInput, cmdInput,
      el('button', { class: 'primary', onclick: async () => {
        if (!nameInput.value || !cmdInput.value) { toast('name and command required', 'warn'); return; }
        try {
          await api('/api/snippets', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ name: nameInput.value, command: cmdInput.value }),
          });
          nameInput.value = ''; cmdInput.value = '';
          invalidateSnippets();
          load();
        } catch (e) { toast(`add failed: ${e.message}`, 'error'); }
      } }, icon('plus', 14), 'Add')),
    el('div', { class: 'fs-scroll' },
      el('table', { class: 'fs-table' },
        el('thead', {}, el('tr', {},
          el('th', { text: 'Name' }), el('th', { text: 'Command' }), el('th', { text: '' }))),
        tbody)));

  async function load() {
    try {
      const r = await api('/api/snippets');
      tbody.replaceChildren(...r.snippets.map((s) => el('tr', {},
        el('td', { text: s.name }),
        el('td', { class: 'mono', text: s.command }),
        el('td', { class: 'fs-actions' },
          el('button', { class: 'labelled', title: 'Insert into the active terminal',
                         onclick: () => pasteToActive(s.command) }, icon('copy', 14), 'Insert'),
          el('button', { title: 'Delete', 'aria-label': `Delete ${s.name}`, class: 'danger', onclick: async () => {
            await api(`/api/snippets/${s.id}`, { method: 'DELETE' });
            invalidateSnippets();
            load();
          } }, icon('trash', 15))))));
    } catch (e) {
      toast(`snippets failed: ${e.message}`, 'error');
    }
  }
  addTab({ intro: 'snippets', id: TAB_ID, title: 'Snippets', icon: 'scissors', kind: 'tools', el: root, restore: { kind: 'snippets' } });
  load();
}
