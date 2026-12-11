// "Managed by Argo CD / Flux / Helm" - the banner and extra confirmation
// shown before edits that the next sync or upgrade would silently revert.
// The server detects the owner (gitops.py); this only presents it.

import { el } from './util.js';
import { icon } from './icons.js';
import { confirmDialog } from './dialog.js';

export function managedBanner(m) {
  if (!m) return null;
  return el('div', { class: 'managed-banner' }, icon('gitBranch', 15),
    el('div', {},
      el('div', { class: 'managed-title', text: `Managed by ${m.tool}${m.source ? ` · ${m.source}` : ''}` }),
      el('div', { class: 'managed-hint', text: m.hint })));
}

// The warning a change dialog carries when a GitOps tool owns the object.
export function managedNote(m) {
  if (!m) return null;
  return el('div', { class: 'modal-list bad' },
    el('div', { class: 'modal-list-label', text: `Managed by ${m.tool}${m.source ? ` (${m.source})` : ''}` }),
    el('div', { class: 'modal-text', text: `${m.hint} A change made here is likely to be undone by the next sync.` }));
}

export async function confirmManaged(m, what) {
  if (!m) return true;
  return confirmDialog({ title: `${what} anyway?`, message: `${m.tool} manages this object.`,
    extra: managedNote(m), confirmText: `${what} anyway`, danger: true });
}
