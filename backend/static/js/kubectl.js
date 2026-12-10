// In-cluster kubectl console (Rancher-style): an xterm terminal wired to
// /ws/kubectl, a shell in TifEra's own container where kubectl runs as
// TifEra's ServiceAccount.

import { el, qsClient, toast, wsUrl } from './util.js';
import { state } from './state.js';
import { addTab, focusOrBlink } from './tabs.js';
import { TERM_FONT, termTheme, whenTermFontReady } from './terminal.js';
import { icon } from './icons.js';

export function openKubectl() {
  const tabId = 'kubectl';
  if (focusOrBlink(tabId)) return;

  const fontKey = 'tifera.termFontSize';
  let fontSize = parseInt(localStorage.getItem(fontKey) || '14', 10);

  const banner = el('div', { class: 'term-banner' },
    icon('shield', 15),
    el('span', { text: 'This console runs as TifEra\'s ServiceAccount and is bounded by its RBAC. '
      + 'It is not cluster-admin, but it can read every Secret that account can. Try ' }),
    el('code', { text: 'kubectl get pods -A' }));

  const searchInput = el('input', {
    class: 'term-search', placeholder: 'Find in output', title: 'Enter finds the next match, Shift+Enter the previous',
    onkeydown: (e) => {
      if (e.key !== 'Enter') return;
      if (e.shiftKey) search.findPrevious(searchInput.value);
      else search.findNext(searchInput.value);
    },
  });
  const toolbar = el('div', { class: 'term-toolbar' },
    el('span', { class: 'toolbar-title', text: 'kubectl' }),
    el('span', { class: 'term-shell', text: 'in-cluster console' }),
    el('span', { class: 'grow' }),
    searchInput,
    el('button', { class: 'icon-only', title: 'Smaller font', 'aria-label': 'Smaller font',
                   onclick: () => setFont(fontSize - 1) }, icon('textSmaller', 15)),
    el('button', { class: 'icon-only', title: 'Larger font', 'aria-label': 'Larger font',
                   onclick: () => setFont(fontSize + 1) }, icon('textLarger', 15)),
    el('span', { class: 'toolbar-sep' }),
    el('button', { title: 'Restart the console shell',
                   onclick: () => { deliberate = true; try { ws?.close(); } catch { /* */ } reconnect(); } },
      icon('restart', 14), 'Restart'));

  const termHost = el('div', { class: 'term-host' });
  const root = el('div', { class: 'term-root' }, toolbar, banner, termHost);

  const term = new Terminal({
    scrollback: 10000, fontSize,
    fontFamily: TERM_FONT,
    theme: termTheme(), cursorBlink: true, allowProposedApi: true,
  });
  const fit = new FitAddon.FitAddon();
  const search = new SearchAddon.SearchAddon();
  term.loadAddon(fit);
  term.loadAddon(search);

  let ws = null;
  let exited = false;
  let deliberate = false;
  const encoder = new TextEncoder();

  function setFont(size) {
    fontSize = Math.min(28, Math.max(8, size));
    localStorage.setItem(fontKey, String(fontSize));
    term.options.fontSize = fontSize;
    fit.fit();
  }
  function statusLine(msg) { term.write(`\r\n\x1b[33m── ${msg} ──\x1b[0m\r\n`); }
  function send(text) { if (ws && ws.readyState === WebSocket.OPEN) ws.send(encoder.encode(text)); }
  function sendCtrl(o) { if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(o)); }

  function connect() {
    exited = false;
    const url = `/ws/kubectl?${qsClient()}&cols=${term.cols}&rows=${term.rows}`;
    ws = new WebSocket(wsUrl(url));
    ws.binaryType = 'arraybuffer';
    ws.onmessage = (e) => {
      if (typeof e.data === 'string') {
        const m = JSON.parse(e.data);
        if (m.type === 'exit') { exited = true; statusLine(`console ended: ${m.message}`); }
        else if (m.type === 'error') { exited = true; statusLine(m.error); toast(m.error, 'error'); }
      } else {
        term.write(new Uint8Array(e.data));
      }
    };
    ws.onclose = (ev) => {
      if (exited || deliberate) return;
      if (ev.code === 4401) {
        exited = true;
        statusLine(`not permitted - the kubectl console requires the ${state.kubectlRole} role `
                   + '(or your session was revoked)');
      } else statusLine('connection closed');
    };
  }
  function reconnect() { deliberate = false; term.clear(); connect(); }

  term.onData((d) => { if (!exited) send(d); });
  term.onResize(({ cols, rows }) => sendCtrl({ type: 'resize', cols, rows }));

  const resizeObserver = new ResizeObserver(() => {
    if (root.classList.contains('shown')) fit.fit();
  });

  addTab({
    id: tabId, title: 'kubectl', icon: 'code', kind: 'terminal', el: root,
    restore: { kind: 'kubectl' },
    onShow: () => { fit.fit(); term.focus(); },
    onClose: () => {
      deliberate = true;
      sendCtrl({ type: 'close' });
      try { ws?.close(); } catch { /* already closed */ }
      resizeObserver.disconnect();
      term.dispose();
    },
  });

  term.open(termHost);
  fit.fit();
  whenTermFontReady(term, fit);
  resizeObserver.observe(termHost);
  connect();
  term.focus();
}
