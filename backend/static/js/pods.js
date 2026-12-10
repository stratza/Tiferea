// Pod health classification shared by the inventory, Home and the rail badge,
// so "issue", "running" and "finished" mean the same thing everywhere.

export function isRunning(p) {
  return p.phase === 'Running' && p.containers.every((c) => c.ready);
}

export function isFailing(p) {
  const r = (p.reason || p.phase || '').toLowerCase();
  return p.phase === 'Failed' || r.includes('crash') || r.includes('error') || r.includes('backoff');
}

// Failing, or running with a container that is not ready.
export function isIssue(p) {
  if (isFailing(p)) return true;
  return p.phase === 'Running' && !p.containers.every((c) => c.ready);
}

// Finished / inaccessible: completed jobs, helm hooks (Succeeded), evictions -
// nothing you can shell into or act on.
export function isFinished(p) {
  const r = (p.reason || '').toLowerCase();
  if (p.phase === 'Succeeded') return true;
  if (r === 'evicted' || r === 'completed') return true;
  const running = p.containers.some((c) => c.state === 'running');
  return !running && p.containers.length > 0
    && p.containers.every((c) => c.state === 'Completed');
}

// 'bad' | 'warn' | 'ok' | 'done' for dots, pills and bars.
export function healthTone(p) {
  if (isFailing(p)) return 'bad';
  const r = (p.reason || '').toLowerCase();
  if (r === 'terminating' || isFinished(p)) return 'done';
  if (isRunning(p)) return 'ok';
  return 'warn';
}

export function statusText(p) {
  return p.reason || p.phase || 'Unknown';
}

// Kubernetes LabelSelector semantics (matchLabels + matchExpressions), the
// same rule the server applies; an empty selector matches nothing.
export function selectorMatches(selector, labels = {}) {
  const ml = (selector && selector.matchLabels) || {};
  const exprs = (selector && selector.matchExpressions) || [];
  if (!Object.keys(ml).length && !exprs.length) return false;
  for (const [k, v] of Object.entries(ml)) if (labels[k] !== v) return false;
  for (const e of exprs) {
    const has = Object.prototype.hasOwnProperty.call(labels, e.key);
    const vals = e.values || [];
    if (e.operator === 'In' && !(has && vals.includes(labels[e.key]))) return false;
    if (e.operator === 'NotIn' && has && vals.includes(labels[e.key])) return false;
    if (e.operator === 'Exists' && !has) return false;
    if (e.operator === 'DoesNotExist' && has) return false;
  }
  return true;
}
