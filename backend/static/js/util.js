// Shared helpers: DOM, formatting, fetch, and client identity.

export const $ = (sel, root = document) => root.querySelector(sel);

export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'class') node.className = v;
    else if (k === 'text') node.textContent = v;
    else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
    else if (v !== null && v !== undefined && v !== false) node.setAttribute(k, v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined) continue;
    node.append(c.nodeType ? c : document.createTextNode(c));
  }
  return node;
}

export function fmtBytes(n) {
  if (n === null || n === undefined) return '–';
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return `${n >= 100 || i === 0 ? Math.round(n) : n.toFixed(1)} ${units[i]}`;
}

export function fmtCpu(millicores) {
  if (millicores === null || millicores === undefined) return '–';
  return millicores >= 1000 ? `${(millicores / 1000).toFixed(2)} cores` : `${Math.round(millicores)}m`;
}

export function fmtAge(iso) {
  if (!iso) return '–';
  let s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 120) return `${Math.round(s)}s`;
  if (s < 7200) return `${Math.round(s / 60)}m`;
  if (s < 172800) return `${Math.round(s / 3600)}h`;
  return `${Math.round(s / 86400)}d`;
}

export function fmtTime(tsSeconds) {
  return new Date(tsSeconds * 1000).toLocaleString();
}

// K8s quantity strings ("250m", "1", "128Mi") for requests/limits.
export function cpuToMillicores(q) {
  if (!q) return null;
  if (q.endsWith('m')) return parseFloat(q);
  const n = parseFloat(q);
  return Number.isNaN(n) ? null : n * 1000;
}

export function memToBytes(q) {
  if (!q) return null;
  const units = { Ki: 2 ** 10, Mi: 2 ** 20, Gi: 2 ** 30, Ti: 2 ** 40,
                  k: 1e3, M: 1e6, G: 1e9, T: 1e12 };
  for (const [suffix, mult] of Object.entries(units)) {
    if (q.endsWith(suffix)) return parseFloat(q) * mult;
  }
  const n = parseFloat(q);
  return Number.isNaN(n) ? null : n;
}

// What an HTTP failure means for the user, when the server gives no detail
// (or a detail that only makes sense with this context in front of it).
const STATUS_TEXT = {
  401: 'Your session has ended. Sign in again.',
  403: 'You do not have permission to do that.',
  404: 'Not found. It may have been deleted or renamed.',
  409: 'Someone else changed this in the meantime. Reload and try again.',
  413: 'That is too large.',
  422: 'The request was not valid.',
  429: 'Too many attempts. Wait a minute, then try again.',
  502: 'Kubernetes returned an error.',
  503: 'TifEra is not ready yet. Try again in a moment.',
  504: 'Kubernetes took too long to answer. Try again.',
};

export function friendlyError(status, detail) {
  if (status === 401) return STATUS_TEXT[401];
  if (status === 403) return detail && detail !== 'Forbidden' ? `Not allowed: ${detail}` : STATUS_TEXT[403];
  if (status === 502 && detail) return detail.replace(/^K8s API( error)?: /, 'Kubernetes: ');
  return detail || STATUS_TEXT[status] || `Request failed (HTTP ${status}).`;
}

export async function api(path, opts = {}) {
  let resp;
  try {
    resp = await fetch(path, opts);
  } catch {
    const err = new Error('TifEra cannot be reached. Check your network (or that the port-forward is still running).');
    err.status = 0;
    throw err;
  }
  if (!resp.ok) {
    let detail = '';
    try { detail = (await resp.json()).detail || ''; } catch { /* not json */ }
    // FastAPI reports invalid parameters as a list of objects.
    if (typeof detail !== 'string') detail = '';
    const err = new Error(friendlyError(resp.status, detail));
    err.status = resp.status;
    err.detail = detail;
    throw err;
  }
  const ct = resp.headers.get('content-type') || '';
  return ct.includes('json') ? resp.json() : resp.text();
}

// Info and warnings fade; errors stay until closed, so none is missed. The
// same message is never stacked twice.
export function toast(msg, kind = 'info', ms = 6000) {
  const box = $('#toasts');
  for (const t of box.children) {
    if (t.dataset.msg === msg) { t.remove(); break; }
  }
  const t = el('div', { class: `toast ${kind}`, role: kind === 'error' ? 'alert' : 'status', 'data-msg': msg },
    el('span', { class: 'toast-text', text: msg }),
    el('button', { class: 'toast-close', title: 'Dismiss', 'aria-label': 'Dismiss', onclick: () => t.remove() }, '×'));
  box.append(t);
  while (box.children.length > 5) box.firstElementChild.remove();
  if (kind !== 'error') setTimeout(() => t.remove(), Math.max(ms, kind === 'warn' ? 8000 : ms));
}

export function wsUrl(path) {
  return (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + path;
}

// -- client identity: random ID + optional self-chosen display name ----------

function randomId() {
  // crypto.randomUUID() exists only in secure contexts (HTTPS/localhost);
  // TifEra is often served over plain HTTP, so fall back to getRandomValues.
  if (crypto.randomUUID) return crypto.randomUUID().replaceAll('-', '').slice(0, 16);
  const bytes = crypto.getRandomValues(new Uint8Array(8));
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

function initClient() {
  let id = localStorage.getItem('tifera.clientId');
  if (!id) {
    id = randomId();
    localStorage.setItem('tifera.clientId', id);
  }
  return { id, name: localStorage.getItem('tifera.clientName') || '' };
}

export const client = initClient();

// A fresh browser identity per sign-in, so a different user on the same
// browser never inherits the previous user's client ID.
export function rotateClientId() {
  client.id = randomId();
  localStorage.setItem('tifera.clientId', client.id);
}

export function clientLabel() {
  return client.name || client.id.slice(0, 6);
}

export function setClientName(name) {
  client.name = (name || '').trim();
  localStorage.setItem('tifera.clientName', client.name);
}

export const qsClient = () =>
  `clientId=${client.id}&clientName=${encodeURIComponent(client.name)}`;

export function sessionLabel(s) {
  return s.owner || s.clientName || (s.clientId || '').slice(0, 6) || 'someone';
}
