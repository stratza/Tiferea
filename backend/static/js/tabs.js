// Tab manager with split-pane tiling (feature 4).
//
// Tabs are opened as before, but the panel area can show 1, 2 or 4 of them at
// once in a grid. `slots` holds which tab occupies each visible pane; the
// `focused` slot is where new tabs land and where keyboard focus goes.

import { $, el } from './util.js';
import { icon } from './icons.js';
import { confirmDialog } from './dialog.js';
import { introBar } from './help.js';

const tabs = [];      // {id, title, icon, kind, el, onClose, onShow, onHide, restore}
const changeListeners = [];
const viewListeners = [];
let layout = 1;       // 1 | 2 | 4 visible panes
// Home (the dashboard) covers the panes while it is shown; any tab activation
// dismisses it, and closing the last tab brings it back.
let home = true;

// Workspace persistence hooks (feature 6): fire when the set of open tabs
// changes; restoreList() gives serializable descriptors for open tabs.
export function onTabsChange(fn) { changeListeners.push(fn); }
function fireChange() { for (const fn of changeListeners) { try { fn(); } catch { /* */ } } }
export function restoreList() { return tabs.filter((t) => t.restore).map((t) => t.restore); }
// Fires whenever what the user is looking at changes (home, focus, open/close).
export function onViewChange(fn) { viewListeners.push(fn); }
function fireView() { for (const fn of viewListeners) { try { fn(); } catch { /* */ } } }
let slots = [null];   // length === layout; each holds a tabId or null
let focused = 0;      // index into slots
let blinkId = null;
let shown = new Set(); // tabIds currently visible (for onShow/onHide diffing)

export function findTab(id) {
  return tabs.find((t) => t.id === id) || null;
}

export function getActive() {
  return findTab(slots[focused]);
}

// 'home' while the dashboard is shown, otherwise the focused tab's id (or null).
export function currentView() {
  if (home || !tabs.length) return 'home';
  return slots[focused] || null;
}

export function isHomeVisible() { return home || !tabs.length; }

export function showHome() {
  if (home) return;
  home = true;
  // Keystrokes must not keep flowing into a terminal hidden behind Home.
  if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur();
  updateWelcome();
  renderBar();
  fireView();
}

export function focusOrBlink(id) {
  const tab = findTab(id);
  if (!tab) return false;
  activate(id);
  blinkId = id;
  renderBar();
  tab.el.classList.add('flash');
  setTimeout(() => {
    blinkId = null;
    renderBar();
    tab.el.classList.remove('flash');
  }, 900);
  return true;
}

export function addTab(tab) {
  // A page that explains itself: its intro bar sits above the view until the
  // user dismisses it (tab.intro names an entry in help.js SCREENS).
  const intro = tab.intro ? introBar(tab.intro) : null;
  if (intro) {
    tab.el.classList.add('view-body');
    tab.el = el('div', { class: 'panel-wrap' }, intro, tab.el);
  }
  tabs.push(tab);
  tab.el.classList.add('panel');
  tab.el.addEventListener('mousedown', () => {
    const s = slots.indexOf(tab.id);
    if (s >= 0 && s !== focused) { focused = s; apply(); }
  });
  $('#panels').append(tab.el);
  slots[focused] = tab.id;   // land in the focused pane
  home = false;
  apply();
  fireChange();
  return tab;
}

// Bring a tab into the focused pane (or just refocus it if already visible).
export function activate(id) {
  if (!findTab(id)) return;
  home = false;
  const existing = slots.indexOf(id);
  if (existing >= 0) focused = existing;
  else slots[focused] = id;
  apply();
}

export function closeTab(id) {
  const i = tabs.findIndex((t) => t.id === id);
  if (i < 0) return;
  const [tab] = tabs.splice(i, 1);
  tab.onClose?.();
  tab.el.remove();
  shown.delete(id);
  // Free any pane it held, then backfill from an off-screen tab if possible.
  for (let s = 0; s < slots.length; s++) {
    if (slots[s] === id) {
      const spare = tabs.find((t) => !slots.includes(t.id));
      slots[s] = spare ? spare.id : null;
    }
  }
  if (!tabs.length) home = true;
  // Collapse back to plain tabs once there's nothing left to tile.
  if (tabs.length <= 1 && layout > 1) { setLayout(1); fireChange(); return; }
  apply();
  fireChange();
}

const LIVE_KINDS = new Set(['terminal', 'kubectl']);

// Close several tabs at once; asks first when that would end live shells.
async function closeMany(ids) {
  const live = ids.map(findTab).filter((t) => t && LIVE_KINDS.has(t.kind));
  if (live.length && !await confirmDialog({
    title: `Close ${ids.length} tab${ids.length === 1 ? '' : 's'}?`,
    message: `${live.length} of them ${live.length === 1 ? 'is a terminal' : 'are terminals'}: closing ends `
      + `${live.length === 1 ? 'that shell' : 'those shells'} and anything still running in ${live.length === 1 ? 'it' : 'them'}.`,
    confirmText: 'Close tabs', danger: true })) return;
  ids.forEach(closeTab);
}

function tabMenu(e, id) {
  e.preventDefault();
  document.querySelector('.tab-menu')?.remove();
  const i = tabs.findIndex((t) => t.id === id);
  const item = (label, ico, ids) => el('button', {
    class: 'menu-item', role: 'menuitem', disabled: ids.length ? null : '',
    onclick: () => { menu.remove(); closeMany(ids); },
  }, icon(ico, 14), label);
  const menu = el('div', { class: 'tab-menu', role: 'menu', style: `left:${e.clientX}px;top:${e.clientY}px` },
    item('Close', 'close', [id]),
    item('Close other tabs', 'minus', tabs.filter((t) => t.id !== id).map((t) => t.id)),
    item('Close tabs to the right', 'chevronRight', tabs.slice(i + 1).map((t) => t.id)),
    el('div', { class: 'menu-sep' }),
    item('Close all tabs', 'trash', tabs.map((t) => t.id)));
  document.body.append(menu);
  const r = menu.getBoundingClientRect();
  if (r.right > innerWidth - 8) menu.style.left = `${innerWidth - r.width - 8}px`;
  const away = (ev) => { if (!menu.contains(ev.target)) { menu.remove(); document.removeEventListener('mousedown', away); } };
  setTimeout(() => document.addEventListener('mousedown', away));
  document.addEventListener('keydown', function esc(ev) {
    if (ev.key === 'Escape') { menu.remove(); document.removeEventListener('keydown', esc); }
  });
}

export function setTitle(id, title) {
  const tab = findTab(id);
  if (tab) { tab.title = title; renderBar(); }
}

export function setLayout(n) {
  if (n === layout) return;
  const old = slots.filter(Boolean);
  layout = n;
  slots = new Array(n).fill(null);
  // Keep previously visible tabs, then backfill remaining panes.
  old.slice(0, n).forEach((id, i) => { slots[i] = id; });
  const offscreen = tabs.filter((t) => !slots.includes(t.id));
  for (let s = 0; s < n && offscreen.length; s++) {
    if (!slots[s]) slots[s] = offscreen.shift().id;
  }
  if (focused >= n) focused = n - 1;
  apply();
}

function updateWelcome() {
  $('#welcome')?.classList.toggle('hidden', !isHomeVisible());
}

// Reconcile DOM with the slots model: visibility, ordering, focus ring,
// empty-pane placeholders, and onShow/onHide callbacks.
function apply() {
  const panels = $('#panels');
  panels.className = `layout-${layout}`;

  const nowShown = new Set(slots.filter(Boolean));
  for (const id of shown) {
    if (!nowShown.has(id)) findTab(id)?.onHide?.();
  }

  for (const tab of tabs) {
    const s = slots.indexOf(tab.id);
    const vis = s >= 0;
    tab.el.classList.toggle('shown', vis);
    tab.el.classList.toggle('focused', vis && s === focused && layout > 1);
    if (vis) tab.el.style.order = String(s);
  }

  // Placeholders for empty panes so the grid keeps its shape and the focused
  // empty pane is still visible.
  panels.querySelectorAll('.slot-empty').forEach((n) => n.remove());
  if (layout > 1) {
    slots.forEach((id, s) => {
      if (id) return;
      const ph = el('div', { class: 'slot-empty', style: `order:${s}` },
        el('span', { text: 'empty pane · click a tab or a container' }));
      if (s === focused) ph.classList.add('focused');
      ph.addEventListener('mousedown', () => { focused = s; apply(); });
      panels.append(ph);
    });
  }

  for (const id of nowShown) {
    if (!shown.has(id)) findTab(id)?.onShow?.();
  }
  shown = nowShown;

  updateWelcome();
  renderBar();
  fireView();
}

function layoutBtn(n, glyph, title) {
  return el('button', {
    class: `layout-opt ${layout === n ? 'active' : ''}`,
    title, 'aria-label': title, onclick: () => setLayout(n),
  }, icon(glyph, 14));
}

function renderBar() {
  const bar = $('#tabbar');
  // Home is not a tab, but it lives "behind" them: a fixed chip in front
  // says where it is and brings it back.
  const homeChip = el('button', {
    class: `tab-home ${isHomeVisible() ? 'active' : ''}`, title: 'Home: the cluster overview',
    onclick: showHome }, icon('home', 14), 'Home');
  const tabEls = tabs.map((t) => {
    const s = slots.indexOf(t.id);
    return el('div', {
      class: `tab ${t.kind || ''} ${s >= 0 ? 'visible' : ''}`
             + (s === focused && s >= 0 && !home ? ' active' : '')
             + (t.id === blinkId ? ' blink' : ''),
      title: t.title,
      onclick: () => activate(t.id),
      // Middle-click (scroll-wheel button) closes the tab, like a browser.
      onmousedown: (e) => { if (e.button === 1) e.preventDefault(); },
      onauxclick: (e) => { if (e.button === 1) { e.preventDefault(); closeTab(t.id); } },
      oncontextmenu: (e) => tabMenu(e, t.id),
    },
    t.icon ? icon(t.icon, 14) : null,
    el('span', { class: 'tab-title', text: t.title }),
    el('button', {
      class: 'tab-close', title: 'Close', 'aria-label': `Close ${t.title}`,
      onclick: (e) => { e.stopPropagation(); closeTab(t.id); },
    }, icon('close', 12)));
  });
  // Split controls only appear when there is something to tile (2+ tabs) or
  // while a split is active, so a single tab is never accidentally split.
  const showCtl = tabs.length >= 2 || layout > 1;
  const ctl = showCtl ? el('div', { class: 'layout-ctl', role: 'group', 'aria-label': 'Layout' },
    layoutBtn(1, 'split1', 'Single pane (tabs)'),
    layoutBtn(2, 'split2', 'Split in two side by side'),
    layoutBtn(4, 'split4', 'Four panes')) : null;
  const closeAll = tabs.length >= 2 ? el('button', {
    class: 'sm ghost', title: 'Close every tab (right-click a tab for more)',
    onclick: () => closeMany(tabs.map((t) => t.id)) }, icon('close', 12), 'Close all') : null;
  const hint = tabs.length ? null
    : el('span', { class: 'tab-hint', text: 'Pages, shells and logs you open appear here as tabs.' });
  // Home and the tools stay put; only the tabs scroll, with faded edges
  // where more tabs are out of sight.
  const strip = el('div', { class: 'tab-strip', onscroll: () => markOverflow(strip) }, ...tabEls, hint);
  bar.replaceChildren(homeChip, el('span', { class: 'tab-divider' }), strip,
    ...((ctl || closeAll) ? [el('div', { class: 'tab-tools' }, closeAll, ctl)] : []));
  const active = strip.querySelector('.tab.active');
  if (active) {
    const a = active.offsetLeft - strip.offsetLeft;
    if (a < strip.scrollLeft) strip.scrollLeft = a - 16;
    else if (a + active.offsetWidth > strip.scrollLeft + strip.clientWidth) {
      strip.scrollLeft = a + active.offsetWidth - strip.clientWidth + 16;
    }
  }
  markOverflow(strip);
}

function markOverflow(strip) {
  strip.classList.toggle('more-left', strip.scrollLeft > 2);
  strip.classList.toggle('more-right', strip.scrollLeft + strip.clientWidth < strip.scrollWidth - 2);
}

// A vertical wheel scrolls the tab strip sideways.
document.getElementById('tabbar')?.addEventListener('wheel', (e) => {
  const strip = e.currentTarget.querySelector('.tab-strip');
  if (strip && Math.abs(e.deltaY) > Math.abs(e.deltaX) && strip.scrollWidth > strip.clientWidth) {
    strip.scrollLeft += e.deltaY;
    e.preventDefault();
  }
}, { passive: false });
window.addEventListener('resize', () => {
  const strip = document.querySelector('#tabbar .tab-strip');
  if (strip) markOverflow(strip);
});

// Draw the bar at start-up: the Home chip and the hint show before any tab exists.
renderBar();
