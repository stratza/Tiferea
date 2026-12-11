// Generic, read-only resource browser: every kind the cluster serves (via
// API discovery, CRDs included), the objects of a kind, and an object's YAML.
// What a user sees follows their role per namespace (server-enforced):
// viewers get built-in kinds with values redacted, operators also custom
// resources; cluster-scoped kinds need a cluster-wide role.

import { api, el, fmtAge, toast } from './util.js';
import { state } from './state.js';
import { activate, addTab, findTab, focusOrBlink } from './tabs.js';
import { icon } from './icons.js';
import { managedBanner } from './managed.js';

const q = (o) => new URLSearchParams(o).toString();

export function openBrowser() {
  const TAB_ID = 'browser';
  if (findTab(TAB_ID)) { activate(TAB_ID); return; }
  let kinds = [];
  let current = null;
  let items = [];

  const kindFilter = el('input', { class: 'log-filter', placeholder: 'Find a kind (e.g. ingress, pvc)', oninput: renderKinds });
  const kindList = el('div', { class: 'browse-kinds', role: 'listbox', 'aria-label': 'Kinds' });
  const nsSel = el('select', { 'aria-label': 'Namespace', onchange: loadItems });
  const itemFilter = el('input', { class: 'log-filter', placeholder: 'Filter by name', oninput: renderItems });
  const title = el('span', { class: 'toolbar-title', text: 'Resources' });
  const note = el('span', { class: 'toolbar-note' });
  const tbody = el('tbody');

  function fillNamespaces() {
    const names = [...new Set([...state.pods.values()].map((p) => p.namespace))].sort();
    const cur = nsSel.value;
    nsSel.replaceChildren(el('option', { value: '', text: 'All namespaces' }),
      ...names.map((n) => el('option', { value: n, text: n, selected: n === cur || null })));
  }

  function renderKinds() {
    const f = kindFilter.value.trim().toLowerCase();
    const shown = kinds.filter((k) => !f || k.kind.toLowerCase().includes(f) || k.plural.includes(f)
      || k.group.includes(f) || k.shortNames.some((s) => s === f));
    const groups = [['Built-in', shown.filter((k) => k.builtin)], ['Custom resources', shown.filter((k) => !k.builtin)]];
    kindList.replaceChildren(...groups.filter(([, list]) => list.length).flatMap(([label, list]) => [
      el('div', { class: 'browse-group', text: label }),
      ...list.map((k) => el('button', {
        class: `browse-kind ${current === k ? 'active' : ''}`, role: 'option',
        title: `${k.plural}${k.group ? `.${k.group}` : ''}/${k.version}${k.namespaced ? '' : ' · cluster-scoped'}`,
        onclick: () => { current = k; renderKinds(); loadItems(); },
      }, el('span', { class: 'bk-name', text: k.kind }),
      el('span', { class: 'bk-group', text: k.group || 'core' }),
      k.namespaced ? null : el('span', { class: 'tag-soft', text: 'cluster' })))]));
  }

  function renderItems() {
    const f = itemFilter.value.trim().toLowerCase();
    const shown = items.filter((i) => !f || i.name.toLowerCase().includes(f) || i.namespace.includes(f));
    tbody.replaceChildren(...shown.map((i) => el('tr', { class: 'click-row', tabindex: '0',
      onclick: () => openObject(current, i.namespace, i.name),
      onkeydown: (e) => { if (e.key === 'Enter') openObject(current, i.namespace, i.name); } },
    el('td', { class: 'mono strong' }, el('div', { class: 'cell-trunc wide', text: i.name, title: i.name })),
    el('td', { class: 'mono muted', text: i.namespace || '–' }),
    el('td', {}, i.status ? el('span', { class: `status-pill ${i.tone}`, text: i.status }) : null),
    el('td', { class: 'muted nowrap', text: fmtAge(i.createdAt) }))));
    if (!shown.length) {
      tbody.append(el('tr', {}, el('td', { colspan: 4, class: 'muted pad',
        text: current ? (items.length ? 'Nothing matches.' : 'None found.') : 'Pick a kind on the left.' })));
    }
  }

  async function loadItems() {
    if (!current) { renderItems(); return; }
    title.textContent = current.kind;
    nsSel.disabled = !current.namespaced;
    try {
      const r = await api(`/api/browse/list?${q({ group: current.group, version: current.version,
        plural: current.plural, namespace: current.namespaced ? nsSel.value : '' })}`);
      items = r.items;
      note.textContent = `${items.length}${r.truncated ? '+ (first page)' : ''} · ${current.plural}`
        + `${current.group ? `.${current.group}` : ''}/${current.version}`;
    } catch (e) {
      items = [];
      note.textContent = '';
      renderItems();
      // Say why the list is empty, in place, instead of an empty table.
      const sa = /ServiceAccount is not allowed/.test(e.detail || '');
      tbody.replaceChildren(el('tr', {}, el('td', { colspan: 4, class: 'pad' },
        el('div', { class: 'strong', text: sa ? `TifEra itself may not read ${current.plural}`
          : e.status === 403 ? `Your role cannot list ${current.kind} here` : `Could not list ${current.kind}` }),
        el('div', { class: 'muted', text: sa
          ? 'Its ServiceAccount has no "list" permission on this kind. An admin can add it: in Helm, '
            + `rbac.extraReadResources (apiGroups ["${current.group || ''}"], resources ["${current.plural}"], verbs get + list); `
            + 'with the plain manifest, a rule in the tifera ClusterRole.'
          : e.message }))));
      return;
    }
    renderItems();
  }

  async function loadKinds() {
    try {
      kinds = (await api('/api/browse/kinds')).kinds;
      renderKinds();
    } catch (e) { kindList.replaceChildren(el('div', { class: 'muted pad', text: `Discovery failed: ${e.message}` })); }
  }

  const root = el('div', { class: 'browse-root' },
    el('aside', { class: 'browse-side' }, el('div', { class: 'browse-side-head' }, kindFilter), kindList),
    el('div', { class: 'tools-root' },
      el('div', { class: 'term-toolbar' }, title, nsSel, note, el('span', { class: 'grow' }), itemFilter,
        el('button', { class: 'icon-only', title: 'Refresh', 'aria-label': 'Refresh', onclick: loadItems }, icon('refresh', 14))),
      el('div', { class: 'fs-scroll' },
        el('table', { class: 'fs-table' },
          el('thead', {}, el('tr', {}, el('th', { text: 'Name' }), el('th', { text: 'Namespace' }),
            el('th', { text: 'Status' }), el('th', { text: 'Age' }))),
          tbody))));

  fillNamespaces();
  renderItems();
  addTab({ intro: 'browser', id: TAB_ID, title: 'Resources', icon: 'grid', kind: 'tools', el: root, restore: { kind: 'browser' } });
  loadKinds();
}

export function openObject(k, namespace, name) {
  const tabId = `obj-${k.group}/${k.plural}/${namespace}/${name}`;
  if (focusOrBlink(tabId)) return;
  const view = el('pre', { class: 'yaml-box grow', text: 'loading…' });
  const banner = el('div', { class: 'describe-banner' });
  const toolbar = el('div', { class: 'term-toolbar' },
    el('span', { class: 'toolbar-title', text: k.kind }),
    el('span', { class: 'target-label', text: namespace ? `${namespace}/${name}` : name }),
    el('span', { class: 'toolbar-note', text: 'read-only' }),
    el('span', { class: 'grow' }),
    el('button', { class: 'icon-only', title: 'Reload', 'aria-label': 'Reload', onclick: load }, icon('refresh', 14)));
  async function load() {
    try {
      const r = await api(`/api/browse/object?${q({ group: k.group, version: k.version, plural: k.plural, namespace, name })}`);
      view.textContent = r.yaml;
      banner.replaceChildren(...[managedBanner(r.managedBy)].filter(Boolean));
    } catch (e) { view.textContent = `failed: ${e.message}`; }
  }
  addTab({ id: tabId, title: name, icon: 'file', kind: 'describe',
           el: el('div', { class: 'describe-root' }, toolbar, banner, view),
           restore: { kind: 'object', k, ns: namespace, name } });
  load();
}
