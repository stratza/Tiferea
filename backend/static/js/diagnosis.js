// "Why is this pod unhealthy?" - renders /api/diagnose findings (rule-based,
// server-side) with fix hints. Used by the pod page.

import { api, el } from './util.js';
import { icon } from './icons.js';

const SEVERITY_ICON = { critical: 'alert', warning: 'warning', info: 'eye' };

export function findingRow(f, extra = null) {
  return el('div', { class: `finding sev-${f.severity}` },
    el('span', { class: 'finding-ico' }, icon(SEVERITY_ICON[f.severity] || 'eye', 15)),
    el('div', { class: 'finding-body' },
      el('div', { class: 'finding-title' },
        f.container ? el('span', { class: 'finding-ctr mono', text: f.container }) : null,
        f.title),
      f.detail ? el('div', { class: 'finding-detail mono', text: f.detail }) : null,
      f.hint ? el('div', { class: 'finding-hint' }, icon('target', 12), f.hint) : null,
      extra));
}

// Fills `box` and returns the findings (empty list = healthy, null = failed).
export async function loadDiagnosis(box, namespace, name, decorate = null) {
  try {
    const r = await api(`/api/diagnose/${encodeURIComponent(namespace)}/${encodeURIComponent(name)}`);
    if (!r.findings.length) {
      box.replaceChildren(el('div', { class: 'finding-ok' }, icon('check', 15),
        'No problems detected: containers are running, ready and not restarting.'));
    } else {
      box.replaceChildren(...r.findings.map((f) => findingRow(f, decorate ? decorate(f) : null)));
    }
    return r.findings;
  } catch (e) {
    box.replaceChildren(el('div', { class: 'muted', text: `Diagnosis failed: ${e.message}` }));
    return null;
  }
}
