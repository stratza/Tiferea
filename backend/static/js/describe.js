// YAML view for any resource the palette surfaces, with opt-in edit & apply
// (feature 5). Secret values arrive masked and Secrets are not editable.

import { api, el, toast } from './util.js';
import { canOperateIn } from './state.js';
import { confirmManaged, managedBanner } from './managed.js';
import { addTab, focusOrBlink } from './tabs.js';
import { icon } from './icons.js';

// Kinds the backend accepts a YAML apply for (mirrors resources._WRITERS).
const EDITABLE = new Set(['Service', 'ConfigMap', 'Deployment', 'StatefulSet', 'DaemonSet']);
export const KIND_ICON = { Service: 'service', ConfigMap: 'braces', Secret: 'key',
                           Deployment: 'box', StatefulSet: 'stack', DaemonSet: 'satellite' };

export function openDescribe(kind, namespace, name) {
  const tabId = `describe-${kind}/${namespace}/${name}`;
  if (focusOrBlink(tabId)) return;
  const url = `/api/describe/${kind}/${encodeURIComponent(namespace)}/${encodeURIComponent(name)}`;
  const editable = EDITABLE.has(kind) && canOperateIn(namespace);

  const view = el('pre', { class: 'yaml-box grow', text: 'loading…' });
  const banner = el('div', { class: 'describe-banner' });
  let managedBy = null;
  const editor = el('textarea', { class: 'editor-area hidden', spellcheck: 'false' });
  const toolbar = el('div', { class: 'term-toolbar' },
    el('span', { class: 'target-label', text: `${kind} · ${namespace}/${name}` }));
  const root = el('div', { class: 'describe-root' }, toolbar, banner, view, editor);

  let editing = false;

  function setToolbar() {
    const btns = [el('button', { class: 'icon-only', title: 'Reload', 'aria-label': 'Reload', onclick: load },
      icon('refresh', 14))];
    if (editable && !editing) {
      btns.push(el('button', { title: 'Edit and apply the YAML', onclick: startEdit }, icon('edit', 14), 'Edit'));
    } else if (editing) {
      btns.push(
        el('button', { class: 'ghost', onclick: cancel }, 'Cancel'),
        el('button', { class: 'primary', title: 'Apply the edited YAML', onclick: apply }, icon('check', 14), 'Apply'));
    }
    toolbar.replaceChildren(
      el('span', { class: 'toolbar-title', text: kind }),
      el('span', { class: 'target-label', text: `${namespace}/${name}` }),
      el('span', { class: 'grow' }),
      ...btns);
  }

  async function load() {
    try {
      const r = await api(`${url}?meta=1`);
      view.textContent = r.yaml;
      managedBy = r.managedBy;
      banner.replaceChildren(...[managedBanner(managedBy)].filter(Boolean));
    } catch (e) {
      view.textContent = `failed to describe ${kind}/${name}: ${e.message}`;
      toast(`describe failed: ${e.message}`, 'error');
    }
  }

  function startEdit() {
    editing = true;
    editor.value = view.textContent;
    view.classList.add('hidden');
    editor.classList.remove('hidden');
    setToolbar();
    editor.focus();
  }

  function cancel() {
    editing = false;
    editor.classList.add('hidden');
    view.classList.remove('hidden');
    setToolbar();
  }

  async function apply() {
    if (!await confirmManaged(managedBy, 'Apply this edit')) return;
    try {
      await api(url, { method: 'PUT', headers: { 'Content-Type': 'text/yaml' }, body: editor.value });
      toast(`applied ${kind}/${name}`, 'info');
      cancel();
      load();
    } catch (e) {
      if (e.status === 409) {
        toast('resource changed since you loaded it - refresh, re-edit, and re-apply', 'warn', 7000);
      } else {
        toast(`apply failed: ${e.message}`, 'error', 7000);
      }
    }
  }

  addTab({ id: tabId, title: name, icon: KIND_ICON[kind] || 'file', kind: 'describe', el: root,
           restore: { kind: 'describe', k: kind, ns: namespace, name } });
  setToolbar();
  load();
}
