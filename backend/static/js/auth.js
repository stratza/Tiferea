// Authentication gate: first-run admin setup, login / continue-as-viewer, the
// status-bar user menu, and (admin) user management. Server enforces roles;
// this drives the UI and the login flow.

import { $, api, el, rotateClientId, toast } from './util.js';
import { avatarTone, icon, initials, logoMark } from './icons.js';

let onReady = null;

function gate() { return $('#auth-gate'); }

function shell(title, sub, ...children) {
  gate().replaceChildren(
    el('div', { class: 'auth-card' },
      el('div', { class: 'auth-brand' }, logoMark(24), 'TifEra'),
      el('h2', { text: title }),
      sub ? el('p', { class: 'auth-sub muted', text: sub }) : null,
      ...children));
  gate().classList.remove('hidden');
}

function field(label, type, ref) {
  const input = el('input', { type, autocomplete: 'off' });
  ref.el = input;
  return el('label', { class: 'auth-field' }, el('span', { text: label }), input);
}

function proceed(user, fresh = false) {
  if (fresh) rotateClientId();   // new sign-in: new browser identity
  state_set(user);
  gate().classList.add('hidden');
  $('#app').classList.remove('hidden');
  onReady?.(user);
}

// state.user is set here to avoid importing state before boot.
import { state } from './state.js';
function state_set(user) { state.user = user; }

// -- screens ----------------------------------------------------------------

function setupScreen() {
  const u = {}; const p = {}; const c = {};
  const err = el('div', { class: 'auth-err hidden' });
  async function submit() {
    err.classList.add('hidden');
    if (p.el.value !== c.el.value) { return showErr(err, 'passwords do not match'); }
    try {
      const r = await api('/api/auth/setup', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username: u.el.value.trim(), password: p.el.value }),
      });
      proceed(r.user, true);
    } catch (e) { showErr(err, e.message); }
  }
  shell('Create the admin account',
    'First run - this admin is stored in a Kubernetes Secret. Choose a strong password (min 8 chars).',
    field('Admin username', 'text', u),
    field('Password', 'password', p),
    field('Confirm password', 'password', c),
    err,
    el('button', { class: 'auth-primary', onclick: submit }, 'Create admin'));
  u.el.focus();
  bindEnter([u, p, c], submit);
}

function loginScreen(allowViewer) {
  const u = {}; const p = {};
  const err = el('div', { class: 'auth-err hidden' });
  async function login() {
    err.classList.add('hidden');
    try {
      const r = await api('/api/auth/login', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username: u.el.value.trim(), password: p.el.value }),
      });
      proceed(r.user, true);
    } catch (e) { showErr(err, e.message); }   // incl. 429 "try again in Ns"
  }
  async function viewer() {
    try { const r = await api('/api/auth/viewer', { method: 'POST' }); proceed(r.user, true); }
    catch (e) { showErr(err, e.message); }
  }
  // "Continue as Viewer" exists only when the server enables anonymous
  // viewing (TIFERA_ANONYMOUS_VIEWER); the server refuses it otherwise.
  const viewerCtrls = allowViewer ? [
    el('div', { class: 'auth-divider' }, el('span', { text: 'or' })),
    el('button', { class: 'auth-viewer', onclick: viewer }, 'Continue as Viewer'),
    el('p', { class: 'auth-note muted', text: 'Viewers get read-only access to non-sensitive data.' }),
  ] : [];
  shell('Sign in', null,
    field('Username', 'text', u),
    field('Password', 'password', p),
    err,
    el('button', { class: 'auth-primary', onclick: login }, 'Sign in'),
    ...viewerCtrls);
  u.el.focus();
  bindEnter([u, p], login);
}

function showErr(node, msg) { node.textContent = msg; node.classList.remove('hidden'); }
function bindEnter(refs, fn) {
  for (const r of refs) r.el.addEventListener('keydown', (e) => { if (e.key === 'Enter') fn(); });
}

// -- entry ------------------------------------------------------------------

export async function initAuth(ready) {
  onReady = ready;
  let s;
  try { s = await api('/api/auth/state'); }
  catch (e) {
    shell('TifEra is unavailable', `auth backend error: ${e.message} - retrying…`);
    setTimeout(() => initAuth(ready), 5000);
    return;
  }
  state.kubectlRole = s.kubectlRole || 'admin';
  if (s.user) { proceed(s.user); return; }
  if (s.status === 'unknown') {
    // The auth Secret could not be read yet (API hiccup, RBAC, malformed
    // Secret). Never offer first-run setup in this state.
    shell('Sign-in is temporarily unavailable',
      'TifEra cannot read its auth Secret yet and is retrying. If this persists, '
      + 'check the pod logs (kubectl -n tifera logs -l app=tifera).');
    setTimeout(() => initAuth(ready), 5000);
    return;
  }
  if (s.status === 'absent') setupScreen(); else loginScreen(!!s.anonymousViewer);
}

export async function logout() {
  try { await api('/api/auth/logout', { method: 'POST' }); } catch { /* */ }
  location.reload();
}

async function signOutEverywhere() {
  if (!window.confirm('Sign out of TifEra in every browser where you are signed in?')) return;
  try {
    await api('/api/auth/signout-all', { method: 'POST' });
    location.reload();
  } catch (e) { toast(`sign out everywhere failed: ${e.message}`, 'error'); }
}

// -- account menu (top bar) ---------------------------------------------------

const ROLE_HINT = {
  admin: 'Admin · full access, manages users',
  operator: 'Operator · shells, files, logs and restarts',
  viewer: 'Viewer · read-only, no shells or Secrets',
};

export function userMenu(user) {
  const admin = user.role === 'admin';
  const item = (ico, label, onclick, cls = '') => el('button', {
    class: `menu-item ${cls}`, role: 'menuitem',
    onclick: () => { close(); onclick(); },
  }, icon(ico, 15), label);

  const menu = el('div', { class: 'menu hidden', role: 'menu' },
    el('div', { class: 'menu-head' },
      el('span', { class: `avatar ${avatarTone(user.username)}`, text: initials(user.username) }),
      el('div', {},
        el('div', { class: 'menu-head-name', text: user.username }),
        el('div', { class: 'menu-head-sub', text: ROLE_HINT[user.role] || user.role }))),
    admin ? item('users', 'Manage users', openUsers) : null,
    admin ? el('div', { class: 'menu-sep' }) : null,
    user.anonymous ? null : item('power', 'Sign out everywhere', signOutEverywhere),
    item('logout', 'Sign out', logout, 'danger'));

  const btn = el('button', {
    class: 'account-btn', 'aria-haspopup': 'menu', 'aria-expanded': 'false',
    title: 'Account', onclick: (e) => { e.stopPropagation(); toggle(); },
  },
  el('span', { class: `avatar ${avatarTone(user.username)}`, text: initials(user.username) }),
  el('span', { class: 'account-name', text: user.username }),
  el('span', { class: 'account-role', text: user.role.toUpperCase() }),
  icon('chevronDown', 12));

  function open() {
    menu.classList.remove('hidden');
    btn.setAttribute('aria-expanded', 'true');
  }
  function close() {
    menu.classList.add('hidden');
    btn.setAttribute('aria-expanded', 'false');
  }
  function toggle() { if (menu.classList.contains('hidden')) open(); else close(); }
  document.addEventListener('mousedown', (e) => {
    if (!menu.classList.contains('hidden') && !wrap.contains(e.target)) close();
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !menu.classList.contains('hidden')) { close(); btn.focus(); }
  });

  const wrap = el('div', { class: 'account' }, btn, menu);
  return wrap;
}

// -- admin: user management -------------------------------------------------

export async function openUsers() {
  const overlay = $('#settings');   // reuse the modal overlay + styling
  const box = $('#settings-box');
  const list = el('div', { class: 'users-list' });

  async function load() {
    try {
      const r = await api('/api/auth/users');
      list.replaceChildren(...r.users.map((u) => el('div', { class: 'user-row' },
        el('span', { class: `avatar ${avatarTone(u.username)}`, text: initials(u.username) }),
        el('span', { class: 'user-name', text: u.username }),
        roleSelect(u),
        el('button', { class: 'danger icon-only', title: `Delete ${u.username}`,
                       'aria-label': `Delete ${u.username}`, onclick: () => del(u.username) },
          icon('trash', 15)))));
    } catch (e) { toast(`load users failed: ${e.message}`, 'error'); }
  }
  function roleSelect(u) {
    const sel = el('select', {},
      ...['viewer', 'operator', 'admin'].map((r) =>
        el('option', { value: r, text: r[0].toUpperCase() + r.slice(1), selected: u.role === r || null })));
    sel.addEventListener('change', async () => {
      try { await api(`/api/auth/users/${encodeURIComponent(u.username)}`, {
        method: 'PATCH', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ role: sel.value }) }); toast(`${u.username} → ${sel.value}`, 'info'); }
      catch (e) { toast(e.message, 'error'); load(); }
    });
    return sel;
  }
  async function del(name) {
    if (!window.confirm(`delete user ${name}?`)) return;
    try { await api(`/api/auth/users/${encodeURIComponent(name)}`, { method: 'DELETE' }); load(); }
    catch (e) { toast(e.message, 'error'); }
  }

  const nu = {}; const np = {}; const nr = {};
  async function add() {
    try {
      await api('/api/auth/users', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username: nu.el.value.trim(), password: np.el.value, role: nr.el.value }) });
      nu.el.value = ''; np.el.value = '';
      load();
    } catch (e) { toast(`add failed: ${e.message}`, 'error'); }
  }
  nr.el = el('select', {}, ...['viewer', 'operator', 'admin'].map((r) =>
    el('option', { value: r, text: r[0].toUpperCase() + r.slice(1) })));

  box.replaceChildren(
    el('div', { class: 'set-head' },
      el('span', { text: 'Users and access' }),
      el('button', { class: 'set-close', title: 'Close', 'aria-label': 'Close',
                     onclick: () => overlay.classList.add('hidden') }, icon('close', 16))),
    el('div', { class: 'set-section' },
      el('h4', { text: 'People' }), list),
    el('div', { class: 'set-section' },
      el('h4', { text: 'Add a user' }),
      el('div', { class: 'user-add' },
        field('Username', 'text', nu), field('Password', 'password', np),
        el('label', { class: 'auth-field' }, el('span', { text: 'Role' }), nr.el),
        el('button', { class: 'primary', onclick: add }, icon('plus', 14), 'Add user'))),
    el('div', { class: 'set-foot', text: 'Users live in the tifera-auth Secret. '
      + 'Anonymous viewing, the kubectl role and session length are set in Helm values.' }));
  overlay.classList.remove('hidden');
  load();
}
