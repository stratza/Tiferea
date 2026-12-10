// Settings dialog: appearance, terminal, workspace persistence (feature 6),
// and identity. All client-side, stored in localStorage.

import { $, client, el } from './util.js';
import { state } from './state.js';
import { icon } from './icons.js';
import { refreshThemes, setTermFontSize } from './terminal.js';
import { persistEnabled, setPersist } from './workspace.js';

function applyTheme(t) {
  document.body.dataset.theme = t;
  localStorage.setItem('tifera.theme', t);
  $('#theme-btn')?.replaceChildren(icon(t === 'dark' ? 'sun' : 'moon', 17));
  refreshThemes();
  render();
}

function row(label, ...controls) {
  return el('div', { class: 'set-row' },
    el('div', { class: 'set-label', text: label }),
    el('div', { class: 'set-control' }, ...controls));
}

function themeBtn(v, label) {
  const active = (document.body.dataset.theme || 'dark') === v;
  return el('button', { class: `seg-btn ${active ? 'active' : ''}`, onclick: () => applyTheme(v) }, label);
}

function render() {
  const box = $('#settings-box');
  if (!box) return;
  const fontSize = parseInt(localStorage.getItem('tifera.termFontSize') || '14', 10);
  box.replaceChildren(
    el('div', { class: 'set-head' },
      el('span', { text: 'Settings' }),
      el('button', { class: 'set-close', title: 'Close', 'aria-label': 'Close', onclick: close }, icon('close', 16))),

    el('div', { class: 'set-section' },
      el('h4', { text: 'Appearance' }),
      row('Theme', el('div', { class: 'seg' }, themeBtn('dark', 'Dark'), themeBtn('light', 'Light')))),

    el('div', { class: 'set-section' },
      el('h4', { text: 'Terminal' }),
      row('Font size',
        el('input', { type: 'number', min: '8', max: '28', value: String(fontSize), class: 'set-num',
                      onchange: (e) => setTermFontSize(parseInt(e.target.value, 10) || 14) }),
        el('span', { class: 'muted', text: 'px, applies to open terminals' }))),

    el('div', { class: 'set-section' },
      el('h4', { text: 'Workspace' }),
      row('Restore open tabs on reload',
        toggle(persistEnabled(), (on) => { setPersist(on); }),
        el('span', { class: 'muted', text: 'reopens the same views next visit' }))),

    el('div', { class: 'set-foot', text: [
      state.identity.version ? `TifEra v${state.identity.version}` : 'TifEra',
      state.identity.pod ? `console pod ${state.identity.namespace}/${state.identity.pod}` : null,
      `browser id ${client.id}`,
    ].filter(Boolean).join(' · ') }),
  );
}

function toggle(on, onChange) {
  const btn = el('button', { class: 'inv-toggle', 'aria-pressed': String(!!on),
    onclick: () => {
      const next = btn.getAttribute('aria-pressed') !== 'true';
      btn.setAttribute('aria-pressed', String(next));
      btn.lastChild.textContent = next ? 'On' : 'Off';
      onChange(next);
    } }, el('span', { class: 'switch' }), el('span', { text: on ? 'On' : 'Off' }));
  return btn;
}

export function openSettings() {
  render();
  $('#settings').classList.remove('hidden');
}

export function close() {
  $('#settings').classList.add('hidden');
}

export function initSettings() {
  const overlay = $('#settings');
  overlay.addEventListener('mousedown', (e) => { if (e.target === overlay) close(); });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !overlay.classList.contains('hidden')) close();
  });
}
