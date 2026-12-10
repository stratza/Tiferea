// Global state fed by /ws/events (inventory, presence, metrics, rbac deltas)
// with auto-reconnect. Views subscribe with on(type, fn).

import { client, wsUrl } from './util.js';

export const state = {
  pods: new Map(),        // uid -> pod summary
  presence: new Map(),    // "ns/pod/container" -> [session, ...]
  metrics: { pods: {}, nodes: [], available: null },
  identity: {},
  rbac: null,             // null = check running, [] = ok, [...] = missing
  connected: false,
  user: null,             // { username, role, grants?, restrict? } once authenticated
  kubectlRole: 'admin',   // minimum role for the kubectl console (server-set)
};

const ROLE_LEVEL = { viewer: 1, operator: 2, admin: 3 };
const best = (roles) => roles.reduce((a, b) => (ROLE_LEVEL[b] > ROLE_LEVEL[a] ? b : a));
const globCache = new Map();
function nsMatches(pattern, ns) {
  let re = globCache.get(pattern);
  if (!re) {
    const body = pattern.replace(/[.+^${}()|[\]\\]/g, '\\$&').replace(/\*/g, '.*').replace(/\?/g, '.');
    re = new RegExp(`^${body}$`);
    globCache.set(pattern, re);
  }
  return re.test(ns);
}

// Role helpers mirror auth.effective_role / max_role on the server, which is
// what enforces them; here they only decide what to show.
export function role() { return state.user ? state.user.role : 'viewer'; }
export function roleIn(ns) {
  const u = state.user;
  if (!u) return null;
  const matched = Object.entries(u.grants || {}).filter(([p]) => nsMatches(p, ns)).map(([, r]) => r);
  if (u.restrict) return matched.length ? best(matched) : null;
  return best([u.role, ...matched]);
}
export function maxRole() {
  const u = state.user;
  if (!u) return 'viewer';
  const roles = Object.values(u.grants || {});
  if (!u.restrict) roles.push(u.role);
  return roles.length ? best(roles) : 'viewer';
}
export function canOperate() { return ROLE_LEVEL[maxRole()] >= ROLE_LEVEL.operator; }   // anywhere
export function canOperateIn(ns) { return (ROLE_LEVEL[roleIn(ns)] || 0) >= ROLE_LEVEL.operator; }
export function isAdmin() { return role() === 'admin'; }
export function isViewer() { return maxRole() === 'viewer'; }
export function isScoped() {
  const u = state.user;
  return !!u && (!!u.restrict || Object.keys(u.grants || {}).length > 0);
}
export function canKubectl() {   // cluster-wide role only: it runs as TifEra's ServiceAccount
  const u = state.user;
  return !!u && !u.restrict
    && ROLE_LEVEL[role()] >= (ROLE_LEVEL[state.kubectlRole] || ROLE_LEVEL.admin);
}
// Sessions are owned by the signed-in user (presence carries the owner's
// username; the browser's client ID is no longer broadcast).
export function isMine(session) {
  return !!state.user && session.owner === state.user.username;
}

const handlers = {};

export function on(type, fn) {
  (handlers[type] ||= []).push(fn);
}

// Views that are opened/closed repeatedly (terminal/pod/files/metrics tabs)
// must unsubscribe on close, or the handler - and everything its closure
// holds onto (DOM nodes, xterm instances, charts) - leaks for the life of
// the page.
export function off(type, fn) {
  const list = handlers[type];
  if (!list) return;
  const i = list.indexOf(fn);
  if (i >= 0) list.splice(i, 1);
}

function emit(type, msg = {}) {
  for (const fn of handlers[type] || []) {
    try { fn(msg); } catch (e) { console.error(`handler for '${type}' failed`, e); }
  }
}

export function isSelfPod(namespace, pod) {
  return state.identity.namespace === namespace && state.identity.pod === pod;
}

export function podByName(namespace, name) {
  for (const p of state.pods.values()) {
    if (p.namespace === namespace && p.name === name) return p;
  }
  return null;
}

function route(m) {
  switch (m.type) {
    case 'hello':
      state.identity = m.identity || {};
      state.rbac = m.rbacMissing;
      state.pods = new Map((m.pods || []).map((p) => [p.uid, p]));
      state.presence = new Map(Object.entries(m.presence || {}));
      if (m.metrics) state.metrics = m.metrics;
      emit('hello', m);
      emit('pods');
      emit('presence', {});
      emit('rbac');
      emit('metrics', {});
      break;
    case 'snapshot':
      state.pods = new Map((m.pods || []).map((p) => [p.uid, p]));
      emit('pods');
      break;
    case 'pod':
      if (m.op === 'delete') state.pods.delete(m.pod.uid);
      else state.pods.set(m.pod.uid, m.pod);
      emit('pods', m);
      break;
    case 'presence':
      if (m.sessions.length) state.presence.set(m.target, m.sessions);
      else state.presence.delete(m.target);
      emit('presence', m);
      break;
    case 'metrics':
      if (m.available === false) {
        state.metrics.available = false;
      } else {
        state.metrics = { pods: m.pods, nodes: m.nodes, available: true, ts: m.ts };
      }
      emit('metrics', m);
      break;
    case 'rbac':
      state.rbac = m.missing;
      emit('rbac');
      break;
    case 'editor':
      emit('editor', m);
      break;
    default:
      break;
  }
}

export function connect() {
  const ws = new WebSocket(wsUrl(
    `/ws/events?clientId=${client.id}&clientName=${encodeURIComponent(client.name)}`));
  ws.onopen = () => { state.connected = true; emit('conn'); };
  ws.onmessage = (e) => route(JSON.parse(e.data));
  ws.onclose = () => {
    state.connected = false;
    emit('conn');
    setTimeout(connect, 2000);
  };
}
