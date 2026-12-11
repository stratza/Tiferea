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
import { confirmDialog } from './dialog.js';
import { openHelp } from './help.js';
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

function loginScreen(allowViewer, sso) {
  const u = {}; const p = {};
  const err = el('div', { class: 'auth-err hidden' });
  // A failed SSO round trip comes back as /?sso_error=...; show it once.
  const params = new URLSearchParams(location.search);
  if (params.get('sso_error')) {
    showErr(err, params.get('sso_error'));
    history.replaceState(null, '', location.pathname);
  }
  const ssoCtrls = sso && sso.enabled ? [
    el('button', { class: 'auth-primary auth-sso', onclick: () => { location.href = '/api/auth/oidc/login'; } },
      icon('shield', 15), `Sign in with ${sso.label || 'single sign-on'}`),
    el('div', { class: 'auth-divider' }, el('span', { text: 'or use a local account' })),
  ] : [];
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
    ...ssoCtrls,
    field('Username', 'text', u),
    field('Password', 'password', p),
    err,
    el('button', { class: sso && sso.enabled ? 'auth-viewer' : 'auth-primary', onclick: login }, 'Sign in'),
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
  if (s.status === 'absent') setupScreen(); else loginScreen(!!s.anonymousViewer, s.sso);
}

export async function logout() {
  try { await api('/api/auth/logout', { method: 'POST' }); } catch { /* */ }
  location.reload();
}

async function signOutEverywhere() {
  if (!await confirmDialog({
    title: 'Sign out everywhere?',
    message: 'Every browser where you are signed in is signed out, this one included, and any shells you '
      + 'have open there are closed. Use this if you signed in on a computer you no longer trust.',
    confirmText: 'Sign out everywhere', danger: true })) return;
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
const cap = (s) => s[0].toUpperCase() + s.slice(1);

// "Viewer · operator in payments, team-*" / "Only team-* · read-only"
export function scopeSummary(user) {
  const grants = Object.entries(user.grants || {});
  if (!grants.length) return ROLE_HINT[user.role] || user.role;
  const ops = grants.filter(([, r]) => r === 'operator').map(([p]) => p);
  if (user.restrict) {
    return `Only ${grants.map(([p]) => p).join(', ')}`
      + (ops.length ? ` · operator in ${ops.join(', ')}` : ' · read-only');
  }
  return ops.length ? `${cap(user.role)} · operator in ${ops.join(', ')}` : ROLE_HINT[user.role];
}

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
        el('div', { class: 'menu-head-sub', text: scopeSummary(user) }))),
    item('shield', 'What can I do here?', () => openHelp('access')),
    item('help', 'Help and shortcuts', () => openHelp()),
    admin ? item('users', 'Manage users', openUsers) : null,
    el('div', { class: 'menu-sep' }),
    user.anonymous ? null : item('power', 'Sign out everywhere', signOutEverywhere),
    item('logout', 'Sign out', logout, 'danger'));

  const btn = el('button', {
    class: 'account-btn', 'aria-haspopup': 'menu', 'aria-expanded': 'false',
    title: 'Your account: what your role allows, help, sign out', onclick: (e) => { e.stopPropagation(); toggle(); },
  },
  el('span', { class: `avatar ${avatarTone(user.username)}`, text: initials(user.username) }),
  el('span', { class: 'account-name', text: user.username }),
  el('span', { class: 'account-role', text: user.restrict ? 'SCOPED' : user.role.toUpperCase() }),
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
      list.replaceChildren(...r.users.map((u) => {
        const editor = el('div', { class: 'scope-editor hidden' });
        const row = el('div', { class: 'user-row' },
          el('span', { class: `avatar ${avatarTone(u.username)}`, text: initials(u.username) }),
          el('span', { class: 'user-name' }, u.username,
            u.source ? el('span', { class: 'user-badge', text: u.source.toUpperCase(),
                                    title: 'Signs in through single sign-on' }) : null),
          el('button', { class: 'ghost sm scope-btn', title: 'Namespace access',
                         onclick: () => toggleScopes(u, editor) },
            icon('layers', 13), scopeLabel(u)),
          roleSelect(u),
          el('button', { class: 'danger icon-only', title: `Delete ${u.username}`,
                         'aria-label': `Delete ${u.username}`, onclick: () => del(u.username) },
            icon('trash', 15)));
        return el('div', { class: 'user-block' }, row, editor);
      }));
    } catch (e) { toast(`load users failed: ${e.message}`, 'error'); }
  }
  function scopeLabel(u) {
    const n = Object.keys(u.grants || {}).length;
    if (!n) return 'All namespaces';
    return u.restrict ? `Only ${n} pattern${n === 1 ? '' : 's'}` : `${n} grant${n === 1 ? '' : 's'}`;
  }
  function toggleScopes(u, editor) {
    if (!editor.classList.contains('hidden')) { editor.classList.add('hidden'); return; }
    const rows = el('div', { class: 'scope-rows' });
    const addRow = (pattern = '', grole = 'operator') => {
      const input = el('input', { type: 'text', value: pattern, placeholder: 'namespace or pattern, e.g. team-*',
                                  spellcheck: 'false', 'aria-label': 'Namespace pattern' });
      const sel = el('select', { 'aria-label': 'Role in matching namespaces' },
        ...['viewer', 'operator'].map((r) => el('option', { value: r, text: cap(r), selected: r === grole || null })));
      const line = el('div', { class: 'scope-row' }, input, sel,
        el('button', { class: 'ghost icon-only', title: 'Remove', 'aria-label': 'Remove',
                       onclick: () => line.remove() }, icon('close', 14)));
      rows.append(line);
    };
    for (const [p, r] of Object.entries(u.grants || {})) addRow(p, r);
    if (!rows.children.length) addRow();
    const only = el('input', { type: 'checkbox', checked: u.restrict || null });
    async function save() {
      const grants = {};
      for (const line of rows.querySelectorAll('.scope-row')) {
        const p = line.querySelector('input').value.trim();
        if (p) grants[p] = line.querySelector('select').value;
      }
      try {
        await api(`/api/auth/users/${encodeURIComponent(u.username)}`, {
          method: 'PATCH', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ grants, restrict: only.checked }) });
        toast(`namespace access for ${u.username} saved`, 'info');
        load();
      } catch (e) { toast(e.message, 'error'); }
    }
    editor.replaceChildren(
      el('div', { class: 'scope-help', text: 'A grant raises the role in matching namespaces '
        + '(viewer or operator; * and ? work as wildcards). Admins are always cluster-wide.' }),
      rows,
      el('div', { class: 'scope-actions' },
        el('button', { class: 'ghost sm', onclick: () => addRow() }, icon('plus', 13), 'Add namespace'),
        el('label', { class: 'scope-only' }, only, 'Only these namespaces'),
        el('span', { class: 'grow' }),
        el('button', { class: 'sm', onclick: () => editor.classList.add('hidden') }, 'Cancel'),
        el('button', { class: 'primary sm', onclick: save }, 'Save')));
    editor.classList.remove('hidden');
    rows.querySelector('input')?.focus();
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
    if (!await confirmDialog({
      title: `Delete user ${name}?`,
      message: [`${name} is signed out at once and can no longer sign in. Their open shells are closed.`,
        'What they did stays in the action log. To give them access again you would have to add them anew.'],
      confirmText: 'Delete user', danger: true, typeToConfirm: name })) return;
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
      + 'Anonymous viewing, single sign-on, the kubectl role and session length are set in Helm values.' }));
  overlay.classList.remove('hidden');
  load();
}
