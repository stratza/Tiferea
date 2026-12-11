// Modal dialogs: confirmations that say what will happen in plain words, with
// an optional "type the name" guard for what cannot be undone, and one-field
// prompts with inline validation. They replace window.confirm/prompt, which
// cannot explain consequences and get clicked through by reflex.
//
// One dialog at a time; Esc or the scrim cancels; focus is trapped inside and
// handed back to whatever had it before.

import { el } from './util.js';
import { icon } from './icons.js';

let current = null;

// Low-level: render `content` with a header and buttons. Each button is
// {label, value, kind ('primary'|'danger'|''), disabled?: () => bool}. Resolves
// with the value of the button pressed, or `cancelValue` on Esc/scrim.
export function showModal({ title, tone = 'info', content = [], buttons, cancelValue = null,
                            initialFocus = null, wide = false }) {
  if (current) current.dismiss();
  return new Promise((resolve) => {
    const before = document.activeElement;
    const btnEls = buttons.map((b) => el('button', {
      class: b.kind || '', type: 'button',
      onclick: () => { if (!b.disabled?.()) done(b.value); },
    }, b.icon ? icon(b.icon, 14) : null, b.label));
    const refresh = () => buttons.forEach((b, i) => { btnEls[i].disabled = !!b.disabled?.(); });

    const titleId = `dlg-${Math.random().toString(36).slice(2, 8)}`;
    const box = el('div', { class: `modal ${wide ? 'wide' : ''}`, role: 'dialog', 'aria-modal': 'true',
                            'aria-labelledby': titleId },
      el('div', { class: 'modal-head' },
        el('span', { class: `modal-ico ${tone}` },
          icon(tone === 'danger' ? 'warning' : tone === 'warn' ? 'alert' : 'info', 18)),
        el('h2', { id: titleId, class: 'modal-title', text: title })),
      el('div', { class: 'modal-body' }, ...[].concat(content)),
      el('div', { class: 'modal-actions' }, ...btnEls));
    const scrim = el('div', { class: 'modal-scrim', onmousedown: (e) => { if (e.target === scrim) done(cancelValue); } }, box);

    function onKey(e) {
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); done(cancelValue); return; }
      if (e.key !== 'Tab') return;
      const f = [...box.querySelectorAll('button, input, select, textarea, [tabindex="0"]')]
        .filter((n) => !n.disabled && n.offsetParent !== null);
      if (!f.length) return;
      const first = f[0]; const last = f[f.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    }

    function done(value) {
      if (!current || current.box !== box) return;
      current = null;
      document.removeEventListener('keydown', onKey, true);
      scrim.remove();
      if (before && document.contains(before)) before.focus?.();
      resolve(value);
    }

    current = { box, dismiss: () => done(cancelValue), refresh };
    document.addEventListener('keydown', onKey, true);
    document.body.append(scrim);
    refresh();
    box.addEventListener('input', refresh);
    box.addEventListener('change', refresh);
    (initialFocus?.() || btnEls[0]).focus();
  });
}

function paragraphs(message) {
  return [].concat(message || []).map((m) => (m?.nodeType ? m : el('p', { class: 'modal-text', text: m })));
}

// A small labelled list of what the action touches ("Pods that will be evicted").
export function itemList(label, items, max = 8) {
  if (!items?.length) return null;
  return el('div', { class: 'modal-list' },
    label ? el('div', { class: 'modal-list-label', text: label }) : null,
    el('ul', {}, ...items.slice(0, max).map((t) => el('li', {}, ...[].concat(t))),
      items.length > max ? el('li', { class: 'muted', text: `and ${items.length - max} more` }) : null));
}

// Resolves true when confirmed. `typeToConfirm` keeps the button disabled
// until that exact text is typed (for what cannot be undone).
export function confirmDialog({ title, message, details = null, confirmText = 'Confirm',
                                cancelText = 'Cancel', danger = false, typeToConfirm = '',
                                extra = null }) {
  let input = null;
  const guard = typeToConfirm ? el('label', { class: 'modal-field' },
    el('span', {}, 'Type ', el('b', { class: 'mono', text: typeToConfirm }), ' to confirm'),
    input = el('input', { class: 'mono', autocomplete: 'off', spellcheck: 'false',
                          'aria-label': `Type ${typeToConfirm} to confirm`,
                          onkeydown: (e) => {
                            if (e.key === 'Enter' && input.value.trim() === typeToConfirm) {
                              e.preventDefault(); input.closest('.modal').querySelector('.modal-actions button:last-child').click();
                            }
                          } })) : null;
  return showModal({
    title, tone: danger ? 'danger' : 'info', cancelValue: false,
    content: [...paragraphs(message), details, extra, guard].filter(Boolean),
    buttons: [
      { label: cancelText, value: false },
      { label: confirmText, value: true, kind: danger ? 'danger solid' : 'primary',
        disabled: () => !!input && input.value.trim() !== typeToConfirm },
    ],
    // A dangerous action never sits behind a reflexive Enter.
    initialFocus: () => input || (danger ? null : document.querySelector('.modal-actions button:last-child')),
  });
}

// Resolves with the trimmed text, or null when cancelled. `validate(text)`
// returns an error sentence (shown under the field) or null when valid.
export function promptDialog({ title, message = null, label, value = '', placeholder = '',
                               confirmText = 'Save', validate = null, mono = false, type = 'text' }) {
  const err = el('div', { class: 'modal-error', role: 'alert' });
  const input = el('input', { value, placeholder, type, autocomplete: 'off', spellcheck: 'false',
                              class: mono ? 'mono' : '', 'aria-label': label });
  // Quiet until the field is touched; after that an empty or invalid value
  // always says why the button is disabled (a number field reads letters as "").
  let touched = false;
  const check = () => {
    const v = input.value.trim();
    const msg = !v ? (validate?.('') || 'Enter a value.') : validate ? validate(v) : null;
    err.textContent = touched && msg ? msg : '';
    return !msg;
  };
  input.addEventListener('input', () => { touched = true; });
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && check()) {
      e.preventDefault(); input.closest('.modal').querySelector('.modal-actions button:last-child').click();
    }
  });
  return showModal({
    title, cancelValue: null,
    content: [...paragraphs(message),
      el('label', { class: 'modal-field' }, el('span', { text: label }), input), err],
    buttons: [
      { label: 'Cancel', value: null },
      { label: confirmText, value: '__ok__', kind: 'primary', disabled: () => !check() },
    ],
    initialFocus: () => { input.select(); return input; },
  }).then((v) => (v === '__ok__' ? input.value.trim() : null));
}
