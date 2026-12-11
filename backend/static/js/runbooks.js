// Runbooks: shared, step-by-step troubleshooting procedures. The library
// view edits them; the terminal drawer walks through one, pasting each step
// (with {{placeholders}} filled from the terminal's pod and the user's
// inputs) into the shell. Tags tie runbooks to pod-diagnosis codes.

import { api, el, toast } from './util.js';
import { activate, addTab, findTab } from './tabs.js';
import { icon } from './icons.js';
import { confirmDialog } from './dialog.js';

const PARAM_RE = /\{\{\s*([A-Za-z_][A-Za-z0-9_]{0,39})\s*\}\}/g;
const CONTEXT = ['namespace', 'pod', 'container'];
let cache = null;

export async function loadRunbooks(force = false) {
  if (!cache || force) {
    try { cache = (await api('/api/runbooks')).runbooks; } catch { cache = []; }
  }
  return cache;
}
export function invalidateRunbooks() { cache = null; }

export async function runbooksFor(code) {
  const all = await loadRunbooks();
  return all.filter((rb) => rb.tags.some((t) => t.toLowerCase() === code.toLowerCase()));
}

export function fillCommand(command, values) {
  return command.replace(PARAM_RE, (m, name) => (values[name] !== undefined && values[name] !== '' ? values[name] : m));
}

// -- terminal drawer --------------------------------------------------------------

// ctx: {namespace, pod, container}; paste(text, run) types into the terminal.
export function runbookDrawer(ctx, paste, initialId = null) {
  const sel = el('select', { 'aria-label': 'Runbook' });
  const body = el('div', { class: 'rb-body' });
  const drawer = el('aside', { class: 'rb-drawer', 'aria-label': 'Runbook' },
    el('div', { class: 'rb-head' }, icon('book', 15), sel), body);
  const values = { ...ctx };

  function show(rb) {
    if (!rb) {
      body.replaceChildren(el('div', { class: 'muted', text: 'Pick a runbook. Steps are pasted into the shell; '
        + 'nothing runs until you press Enter (or Run).' }));
      return;
    }
    const inputs = rb.params.map((p) => {
      const input = el('input', { type: 'text', value: values[p] || '', placeholder: p, spellcheck: 'false',
        oninput: () => { values[p] = input.value; renderSteps(); } });
      return el('label', { class: 'rb-param' }, el('span', { class: 'mono', text: p }), input);
    });
    const steps = el('ol', { class: 'rb-steps' });
    function renderSteps() {
      steps.replaceChildren(...rb.steps.map((s) => {
        const cmd = fillCommand(s.command, values);
        const missing = [...cmd.matchAll(PARAM_RE)].map((m) => m[1]);
        return el('li', { class: 'rb-step' },
          s.title ? el('div', { class: 'rb-step-title', text: s.title }) : null,
          el('pre', { class: 'rb-cmd', text: cmd }),
          s.note ? el('div', { class: 'rb-note', text: fillCommand(s.note, values) }) : null,
          el('div', { class: 'rb-step-actions' },
            el('button', { class: 'sm', disabled: missing.length ? '' : null,
                           title: missing.length ? `fill in ${missing.join(', ')}` : 'Paste into the shell',
                           onclick: () => paste(cmd, false) }, icon('copy', 12), 'Paste'),
            el('button', { class: 'sm primary', disabled: missing.length ? '' : null,
                           title: missing.length ? `fill in ${missing.join(', ')}` : 'Paste and press Enter',
                           onclick: () => paste(cmd, true) }, icon('play', 12), 'Run')));
      }));
    }
    renderSteps();
    body.replaceChildren(
      rb.description ? el('p', { class: 'rb-desc', text: rb.description }) : null,
      inputs.length ? el('div', { class: 'rb-params' }, ...inputs) : null,
      steps);
  }

  (async () => {
    const all = await loadRunbooks();
    sel.replaceChildren(el('option', { value: '', text: all.length ? 'Choose a runbook…' : 'No runbooks yet' }),
      ...all.map((rb) => el('option', { value: rb.id, text: rb.title, selected: rb.id === initialId || null })));
    show(all.find((rb) => rb.id === initialId));
  })();
  sel.addEventListener('change', async () => {
    const all = await loadRunbooks();
    show(all.find((rb) => String(rb.id) === sel.value));
  });
  return drawer;
}

// -- library -----------------------------------------------------------------------

export function openRunbooks() {
  const TAB_ID = 'runbooks';
  if (findTab(TAB_ID)) { activate(TAB_ID); return; }
  let list = [];
  let editing = null;      // runbook being edited (null = none, {} = new)
  const listBox = el('div', { class: 'rb-list' });
  const editor = el('div', { class: 'rb-editor' });

  function renderList() {
    listBox.replaceChildren(
      el('button', { class: 'primary rb-new', onclick: () => edit({ title: '', description: '', tags: [], steps: [{ title: '', command: '', note: '' }] }) },
        icon('plus', 14), 'New runbook'),
      ...list.map((rb) => el('button', { class: `rb-item ${editing && editing.id === rb.id ? 'active' : ''}`,
        onclick: () => edit(rb) },
      el('div', { class: 'rb-item-title', text: rb.title }),
      el('div', { class: 'rb-item-sub' }, `${rb.steps.length} step${rb.steps.length === 1 ? '' : 's'}`,
        ...rb.tags.slice(0, 4).map((t) => el('span', { class: 'tag-soft', text: t }))))));
  }

  function edit(rb) {
    editing = rb;
    renderList();
    const title = el('input', { type: 'text', value: rb.title, placeholder: 'Title, e.g. "Payment API returns 502"' });
    const desc = el('textarea', { class: 'rb-desc-input', rows: 2, placeholder: 'When to use it' });
    desc.value = rb.description || '';
    const tags = el('input', { type: 'text', value: rb.tags.join(', '),
      placeholder: 'Tags, comma separated. Diagnosis codes link it to pods: CrashLoop, OOMKilled, ProbeFailing…' });
    const steps = el('div', { class: 'rb-edit-steps' });
    const addStep = (s = { title: '', command: '', note: '' }) => {
      const t = el('input', { type: 'text', value: s.title, placeholder: 'Step title' });
      const c = el('textarea', { class: 'mono', rows: 2, placeholder: 'Command - {{namespace}}, {{pod}}, {{container}} are filled in; other {{names}} are asked for' });
      c.value = s.command;
      const n = el('input', { type: 'text', value: s.note || '', placeholder: 'Note (optional)' });
      const row = el('div', { class: 'rb-edit-step' },
        el('div', { class: 'rb-edit-step-main' }, t, c, n),
        el('div', { class: 'rb-edit-step-side' },
          el('button', { class: 'ghost icon-only', title: 'Move up', 'aria-label': 'Move up',
                         onclick: () => { if (row.previousElementSibling) steps.insertBefore(row, row.previousElementSibling); } }, icon('arrowUp', 13)),
          el('button', { class: 'ghost icon-only', title: 'Remove step', 'aria-label': 'Remove step',
                         onclick: () => row.remove() }, icon('trash', 13))));
      row.read = () => ({ title: t.value, command: c.value, note: n.value });
      steps.append(row);
    };
    rb.steps.forEach(addStep);

    async function save() {
      const body = { title: title.value, description: desc.value,
        tags: tags.value.split(',').map((x) => x.trim()).filter(Boolean),
        steps: [...steps.children].map((r) => r.read()).filter((s) => s.command.trim()) };
      try {
        const saved = await api(rb.id ? `/api/runbooks/${rb.id}` : '/api/runbooks', {
          method: rb.id ? 'PUT' : 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
        toast(`saved "${saved.title}"`, 'info');
        invalidateRunbooks();
        await load();
        edit(list.find((x) => x.id === saved.id) || saved);
      } catch (e) { toast(`save failed: ${e.message}`, 'error'); }
    }
    async function del() {
      if (!await confirmDialog({ title: `Delete the runbook "${rb.title}"?`, danger: true, confirmText: 'Delete',
        message: 'It is removed for everyone. Diagnosis findings stop offering it.' })) return;
      try {
        await api(`/api/runbooks/${rb.id}`, { method: 'DELETE' });
        invalidateRunbooks();
        editing = null;
        editor.replaceChildren(empty());
        load();
      } catch (e) { toast(`delete failed: ${e.message}`, 'error'); }
    }
    editor.replaceChildren(
      el('div', { class: 'rb-editor-head' },
        el('h2', { class: 'card-title', text: rb.id ? 'Edit runbook' : 'New runbook' }),
        rb.author ? el('span', { class: 'muted', text: `last saved by ${rb.author}` }) : null,
        el('span', { class: 'grow' }),
        rb.id ? el('button', { class: 'danger', onclick: del }, icon('trash', 14), 'Delete') : null,
        el('button', { class: 'primary', onclick: save }, icon('save', 14), 'Save')),
      el('label', { class: 'auth-field' }, el('span', { text: 'Title' }), title),
      el('label', { class: 'auth-field' }, el('span', { text: 'Description' }), desc),
      el('label', { class: 'auth-field' }, el('span', { text: 'Tags' }), tags),
      el('div', { class: 'rb-steps-head' }, el('span', { text: 'Steps' }),
        el('button', { class: 'ghost sm', onclick: () => addStep() }, icon('plus', 13), 'Add step')),
      steps);
    title.focus();
  }

  const empty = () => el('div', { class: 'muted pad', text: 'Pick a runbook to edit, or create one. '
    + 'Use them from a terminal (Runbooks button) or from a pod\'s diagnosis.' });

  async function load() {
    list = await loadRunbooks(true);
    renderList();
  }

  editor.replaceChildren(empty());
  const root = el('div', { class: 'rb-root' }, listBox, editor);
  addTab({ intro: 'runbooks', id: TAB_ID, title: 'Runbooks', icon: 'book', kind: 'tools', el: root, restore: { kind: 'runbooks' } });
  load();
}
