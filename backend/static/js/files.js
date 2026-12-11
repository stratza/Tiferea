// Per-container filesystem browser, chunked uploads with
// progress, tar.gz directory downloads, small-file editor with mutual
// edit warnings, bookmarks, and inline actions.

import { api, client, el, fmtBytes, qsClient, sessionLabel, toast } from './util.js';
import { off, on } from './state.js';
import { addTab, focusOrBlink } from './tabs.js';
import { icon } from './icons.js';
import { confirmDialog, promptDialog } from './dialog.js';

const validName = (v) => (!v ? 'Enter a name.' : v.includes('/') ? 'A name cannot contain "/".'
  : v === '.' || v === '..' ? 'Pick another name.' : null);
// chmod accepts octal (644, 0755) or symbolic (u+x, go-w, a=r) modes.
const validMode = (v) => (/^[0-7]{3,4}$/.test(v) || /^([ugoa]*[+=-][rwxXst]*)(,[ugoa]*[+=-][rwxXst]*)*$/.test(v)
  ? null : 'Use octal like 644 or 755, or symbolic like u+x or go-w.');

const CHUNK = 8 * 1024 * 1024;   // upload slice size


function joinPath(dir, name) {
  return dir.endsWith('/') ? dir + name : `${dir}/${name}`;
}

function parentOf(path) {
  const clean = path.replace(/\/+$/, '');
  const parent = clean.slice(0, clean.lastIndexOf('/'));
  return parent || '/';
}

// Poor-man's syntax highlighting for the read-only viewer.
function highlight(text) {
  const out = document.createElement('pre');
  out.className = 'code-view';
  for (const line of text.split('\n')) {
    const div = document.createElement('div');
    if (/^\s*(#|\/\/|--|;)/.test(line)) div.className = 'hl-comment';
    else if (/^\s*[[{]?"?[\w.-]+"?\s*[:=]/.test(line)) div.className = 'hl-key';
    div.textContent = line || ' ';
    out.append(div);
  }
  return out;
}

export function openFiles(namespace, pod, container, startPath = '/') {
  const target = `${namespace}/${pod}/${container}`;
  const tabId = `files-${target}`;
  if (focusOrBlink(tabId)) return;
  const base = `/api/fs/${namespace}/${pod}/${container}`;
  const bookmarkKey = `tifera.bookmarks.${target}`;
  let path = startPath;
  let editing = null;   // path currently open in the editor
  let editorListener = null;   // the on('editor', ...) handler for `editing`, if any

  const pathInput = el('input', { class: 'path-input', value: path,
    onkeydown: (e) => { if (e.key === 'Enter') load(pathInput.value.trim() || '/'); } });
  const crumbs = el('div', { class: 'crumbs' });
  const tbody = el('tbody');
  const progress = el('div', { class: 'progress hidden' });
  const editorHost = el('div', { class: 'editor-overlay hidden' });

  const bookmarkSel = el('select', { class: 'bookmark-select', title: 'Bookmarked paths' });
  function bookmarks() {
    try { return JSON.parse(localStorage.getItem(bookmarkKey) || '[]'); }
    catch { return []; }
  }
  function renderBookmarks() {
    bookmarkSel.replaceChildren(
      el('option', { value: '', text: 'Bookmarks…' }),
      ...bookmarks().map((b) => el('option', { value: b, text: b })));
  }
  bookmarkSel.addEventListener('change', () => {
    if (bookmarkSel.value) load(bookmarkSel.value);
    bookmarkSel.value = '';
  });

  const fileInput = el('input', { type: 'file', multiple: true, class: 'hidden' });
  // Its href follows the current folder (set in load()).
  const dirLink = el('a', { class: 'button', title: 'Download this folder as tar.gz' },
    icon('download', 14), 'Folder');
  fileInput.addEventListener('change', () => uploadFiles(fileInput.files));

  const iconBtn = (ico, title, onclick) =>
    el('button', { class: 'icon-only', title, 'aria-label': title, onclick }, icon(ico, 15));
  const toolbar = el('div', { class: 'fs-toolbar' },
    el('span', { class: 'target-label', text: target, title: target }),
    iconBtn('arrowUp', 'Up one folder', () => load(parentOf(path))),
    iconBtn('refresh', 'Refresh', () => load(path)),
    pathInput,
    el('button', { class: 'icon-only', title: 'Bookmark this path', 'aria-label': 'Bookmark this path', onclick: () => {
      const b = bookmarks();
      if (!b.includes(path)) { b.push(path); localStorage.setItem(bookmarkKey, JSON.stringify(b)); }
      renderBookmarks();
      toast(`bookmarked ${path}`, 'info', 2000);
    } }, icon('star', 15)),
    bookmarkSel,
    el('span', { class: 'toolbar-sep' }),
    el('button', { title: 'Create a folder here', onclick: async () => {
      const name = await promptDialog({ title: 'New folder', message: `It is created in ${path}.`,
        label: 'Folder name', confirmText: 'Create folder', validate: validName });
      if (!name) return;
      await op({ op: 'mkdir', path: joinPath(path, name) });
    } }, icon('folderPlus', 14), 'New folder'),
    el('button', { onclick: () => fileInput.click() }, icon('upload', 14), 'Upload'),
    dirLink,
    fileInput);

  const table = el('table', { class: 'fs-table' },
    el('thead', {}, el('tr', {},
      el('th', { text: 'Name', style: 'width:40%' }), el('th', { text: 'Size' }),
      el('th', { text: 'Perms' }), el('th', { text: 'Owner' }),
      el('th', { text: 'Modified' }), el('th', { text: '' }))),
    tbody);

  const root = el('div', { class: 'fs-root' }, toolbar, crumbs, progress,
                  el('div', { class: 'fs-scroll' }, table), editorHost);

  root.addEventListener('dragover', (e) => { e.preventDefault(); root.classList.add('droptarget'); });
  root.addEventListener('dragleave', () => root.classList.remove('droptarget'));
  root.addEventListener('drop', (e) => {
    e.preventDefault();
    root.classList.remove('droptarget');
    if (e.dataTransfer.files.length) uploadFiles(e.dataTransfer.files);
  });

  async function op(body) {
    try {
      await api(`${base}/op?${qsClient()}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      await load(path);
    } catch (e) {
      toast(`${body.op} failed: ${e.message}`, 'error');
    }
  }

  async function uploadFiles(files) {
    for (const file of files) {
      const dest = joinPath(path, file.name);
      progress.classList.remove('hidden');
      try {
        for (let sent = 0; sent < file.size || sent === 0; sent += CHUNK) {
          const slice = file.slice(sent, sent + CHUNK);
          const last = sent + slice.size >= file.size;
          await api(`${base}/upload?path=${encodeURIComponent(dest)}&append=${sent ? 1 : 0}` +
                    `&final=${last ? 1 : 0}&total=${file.size}&${qsClient()}`,
                    { method: 'POST', body: slice });
          progress.textContent =
            `uploading ${file.name}: ${Math.min(100, Math.round(100 * (sent + slice.size) / (file.size || 1)))}%`;
          if (last) break;
        }
        toast(`uploaded ${file.name} (${fmtBytes(file.size)})`, 'info', 3000);
      } catch (e) {
        toast(`upload of ${file.name} failed: ${e.message}`, 'error');
        break;
      }
    }
    progress.classList.add('hidden');
    await load(path);
  }

  function renderCrumbs() {
    const parts = path.split('/').filter(Boolean);
    const items = [el('button', { text: '/', onclick: () => load('/') })];
    let acc = '';
    for (const part of parts) {
      acc += `/${part}`;
      const p = acc;
      items.push(el('span', { text: '›' }),
                 el('button', { text: part, onclick: () => load(p) }));
    }
    crumbs.replaceChildren(...items);
  }

  function row(entry) {
    const full = joinPath(path, entry.name);
    const nameCell = el('td', { class: `fs-name ${entry.type}` },
      icon(entry.type === 'dir' ? 'folder' : entry.type === 'link' ? 'link' : 'file', 15),
      entry.name,
      entry.linkTarget ? el('span', { class: 'muted', text: ` → ${entry.linkTarget}` }) : null);
    const act = (ico, title, onclick, cls = '') =>
      el('button', { class: cls, title, 'aria-label': `${title} ${entry.name}`, onclick }, icon(ico, 15));
    const actions = el('td', { class: 'fs-actions' },
      entry.type !== 'dir'
        ? el('a', { title: 'Download', class: 'button', 'aria-label': `Download ${entry.name}`,
                    href: `${base}/download?path=${encodeURIComponent(full)}&${qsClient()}` }, icon('download', 15))
        : el('a', { title: 'Download as tar.gz', class: 'button', 'aria-label': `Download ${entry.name} as tar.gz`,
                    href: `${base}/download?path=${encodeURIComponent(full)}&dir=1&${qsClient()}` }, icon('download', 15)),
      entry.type === 'file' ? act('eye', 'View', () => openViewer(full)) : null,
      entry.type === 'file' ? act('edit', 'Edit', () => openEditor(full)) : null,
      act('tag', 'Rename', async () => {
        const to = await promptDialog({ title: `Rename ${entry.name}`, mono: true,
          message: 'Give the new full path: change the folder part to move it too.',
          label: 'New path', value: full, confirmText: 'Rename',
          validate: (v) => (!v.startsWith('/') ? 'Start the path with /.' : v === full ? 'That is the current name.' : null) });
        if (to) op({ op: 'rename', path: full, to });
      }),
      act('lock', 'Change permissions of', async () => {
        const mode = await promptDialog({ title: `Permissions of ${entry.name}`, mono: true,
          message: `Now ${entry.perms}. Octal (644 = owner writes, everyone reads; 755 = also executable) `
            + 'or symbolic (u+x adds execute for the owner).',
          label: 'New mode', placeholder: '644', confirmText: 'Apply', validate: validMode });
        if (mode) op({ op: 'chmod', path: full, mode });
      }),
      act('trash', 'Delete', async () => {
        const dir = entry.type === 'dir';
        if (await confirmDialog({
          title: dir ? `Delete folder ${entry.name}?` : `Delete ${entry.name}?`,
          message: [dir ? `${full} and everything inside it are deleted from the container.`
            : `${full} is deleted from the container.`, 'There is no undo and no trash can.'],
          confirmText: 'Delete', danger: true, typeToConfirm: dir ? entry.name : '' })) {
          op({ op: 'delete', path: full });
        }
      }, 'danger'));
    const tr = el('tr', {},
      nameCell,
      el('td', { text: entry.type === 'dir' ? '–' : fmtBytes(entry.size) }),
      el('td', { class: 'mono', text: entry.perms }),
      el('td', { class: 'mono', text: `${entry.uid}:${entry.gid}` }),
      el('td', { text: entry.mtimeText }),
      actions);
    tr.addEventListener('dblclick', () => {
      if (entry.type === 'dir') load(full);
      else if (entry.type === 'link' && entry.linkTarget) {
        load(entry.linkTarget.startsWith('/') ? entry.linkTarget : joinPath(path, entry.linkTarget));
      } else openViewer(full);
    });
    return tr;
  }

  async function load(p) {
    try {
      const r = await api(`${base}/list?path=${encodeURIComponent(p)}`);
      path = p;
      pathInput.value = p;
      dirLink.href = `${base}/download?path=${encodeURIComponent(p)}&dir=1&${qsClient()}`;
      renderCrumbs();
      const entries = r.entries.sort((a, b) =>
        (a.type === 'dir' ? 0 : 1) - (b.type === 'dir' ? 0 : 1) || a.name.localeCompare(b.name));
      tbody.replaceChildren(...entries.map(row));
    } catch (e) {
      // Distroless/scratch targets have no shell; show a persistent notice
      // rather than a table that just looks empty.
      const shellless = /distroless|no shell/i.test(e.message);
      tbody.replaceChildren(el('tr', {}, el('td', { colspan: '6' },
        el('div', { class: `fs-notice ${shellless ? 'warn' : 'error'}` },
          shellless
            ? 'This container has no shell or core utilities (distroless / '
              + 'scratch). File browsing and transfer aren\'t available here - '
              + 'open a terminal and attach an ephemeral debug container to '
              + 'inspect its filesystem.'
            : `cannot list ${p}: ${e.message}`))));
      if (!shellless) toast(`cannot list ${p}: ${e.message}`, 'error');
    }
  }

  async function editorSession(action, p) {
    try {
      const r = await api('/api/editor', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action, namespace, pod, container, path: p,
                               clientId: client.id, clientName: client.name }),
      });
      return r.others || [];
    } catch { return []; }
  }

  function closeOverlay() {
    if (editorListener) { off('editor', editorListener); editorListener = null; }
    if (editing) { editorSession('close', editing); editing = null; }
    editorHost.classList.add('hidden');
    editorHost.replaceChildren();
  }

  async function openViewer(p) {
    try {
      const r = await api(`${base}/file?path=${encodeURIComponent(p)}`);
      editorHost.replaceChildren(
        el('div', { class: 'editor-bar' },
          el('span', { class: 'target-label', text: p }),
          el('span', { class: 'toolbar-note', text: 'read-only' }),
          el('span', { class: 'grow' }),
          el('button', { onclick: () => openEditor(p) }, icon('edit', 14), 'Edit'),
          el('button', { class: 'ghost', onclick: closeOverlay }, 'Close')),
        highlight(r.text));
      editorHost.classList.remove('hidden');
    } catch (e) {
      toast(`cannot view ${p}: ${e.message}`, 'error');
    }
  }

  async function openEditor(p) {
    let r;
    try {
      r = await api(`${base}/file?path=${encodeURIComponent(p)}`);
    } catch (e) {
      toast(`cannot edit ${p}: ${e.message}`, 'error');
      return;
    }
    let mtime = r.mtime ?? -1;
    if (editorListener) { off('editor', editorListener); editorListener = null; }
    editing = p;
    const others = await editorSession('open', p);
    const warn = el('div', { class: `term-banner ${others.length ? '' : 'hidden'}` });
    const setWarn = (editors) => {
      if (!editors.length) { warn.classList.add('hidden'); return; }
      warn.textContent =
        `${[...new Set(editors.map(sessionLabel))].join(', ')} is editing this file too`;
      warn.classList.remove('hidden');
    };
    setWarn(others);
    if (others.length) {
      toast(`${[...new Set(others.map(sessionLabel))].join(', ')} already has this file open in the editor`, 'warn');
    }

    const area = el('textarea', { class: 'editor-area', spellcheck: 'false' });
    area.value = r.text;
    const save = async (force) => {
      try {
        const resp = await api(
          `${base}/file?path=${encodeURIComponent(p)}&mtime=${mtime}&force=${force ? 1 : 0}&${qsClient()}`,
          { method: 'PUT', body: area.value });
        mtime = resp.mtime ?? -1;
        toast(`saved ${p}`, 'info', 2500);
        load(path);
      } catch (e) {
        if (e.status === 409 && await confirmDialog({
          title: 'This file changed since you opened it',
          message: [`Something else wrote ${p} after you opened it: another person, or a process in the container.`,
            'Saving now replaces those changes with yours. To keep both, cancel, copy your text, close and '
            + 're-open the file, then merge.'],
          confirmText: 'Overwrite with my version', danger: true })) {
          save(true);
        } else if (e.status !== 409) {
          toast(`save failed: ${e.message}`, 'error');
        }
      }
    };
    editorHost.replaceChildren(
      el('div', { class: 'editor-bar' },
        el('span', { class: 'target-label', text: p }),
        el('span', { class: 'grow' }),
        el('button', { class: 'ghost', onclick: closeOverlay }, 'Close'),
        el('button', { class: 'primary', onclick: () => save(false) }, icon('save', 14), 'Save')),
      warn, area);
    editorHost.classList.remove('hidden');
    area.focus();

    editorListener = (m) => {
      if (m.target !== target || m.path !== p || editing !== p) return;
      const rest = (m.editors || []).filter((x) => x.clientId !== client.id);
      setWarn(rest);
    };
    on('editor', editorListener);
  }

  addTab({
    id: tabId,
    title: `${container} files`,
    icon: 'folder',
    kind: 'files',
    el: root,
    restore: { kind: 'files', ns: namespace, pod, ctr: container },
    onClose: closeOverlay,
  });
  renderBookmarks();
  load(path);
}
