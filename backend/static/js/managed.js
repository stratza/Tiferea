// "Managed by Argo CD / Flux / Helm" - the banner and extra confirmation
// shown before edits that the next sync or upgrade would silently revert.
// The server detects the owner (gitops.py); this only presents it.

import { el } from './util.js';
import { icon } from './icons.js';

export function managedBanner(m) {
  if (!m) return null;
  return el('div', { class: 'managed-banner' }, icon('gitBranch', 15),
    el('div', {},
      el('div', { class: 'managed-title', text: `Managed by ${m.tool}${m.source ? ` · ${m.source}` : ''}` }),
      el('div', { class: 'managed-hint', text: m.hint })));
}

export function confirmManaged(m, what) {
  if (!m) return true;
  return window.confirm(`${m.tool} manages this object (${m.source}).\n\n${m.hint}\n\n${what} anyway?`);
}
