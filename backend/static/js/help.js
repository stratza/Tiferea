// Help center and page introductions. One place explains every screen (the
// sidebar tooltips, the intro bar on each page and the help dialog all read
// SCREENS), how to do the everyday tasks, what the signed-in user's role
// allows, the keyboard shortcuts and the Kubernetes words used throughout.
//
// Opened with ? or F1, the Help button in the sidebar, the account menu, or
// "Learn more" on a page intro. Views are opened through actions registered
// by app.js (setHelpActions), so this module imports no view modules.

import { el } from './util.js';
import { icon } from './icons.js';
import { showModal } from './dialog.js';
import { canKubectl, isAdmin, isViewer, state } from './state.js';

export const SCREENS = {
  home: { label: 'Home', icon: 'home',
    text: 'An overview of the cluster: what needs attention right now, open shells, namespaces and recent activity.' },
  inventory: { label: 'Pod inventory', icon: 'layers',
    text: 'Every pod, grouped by namespace. Click a container (the chip under a pod) to open a shell in it; '
      + 'click the pod name for its details. Hide or show this panel from the sidebar.' },
  pods: { label: 'Pods', icon: 'table',
    text: 'Every pod in one sortable table: status, restarts, CPU and memory, node and age. Click a row for the pod\'s page.' },
  workloads: { label: 'Workloads', icon: 'stack',
    text: 'The Deployments, StatefulSets, DaemonSets and CronJobs that create your pods. '
      + 'Open one to scale it, restart it, pause it, roll it back or run a job now.' },
  nodes: { label: 'Nodes', icon: 'server',
    text: 'The machines that run your pods: health, usage and what runs where. Admins can cordon a node '
      + '(no new pods) and drain it (move its pods away) before maintenance.' },
  browser: { label: 'Resources', icon: 'grid',
    text: 'Every kind of object in the cluster, custom resources included. Read-only: open one to see its details '
      + 'and YAML. Secret values are never shown.' },
  kubectl: { label: 'kubectl console', icon: 'code',
    text: 'A kubectl command line that runs inside the cluster with TifEra\'s own permissions, for anything the screens do not cover.' },
  metrics: { label: 'Metrics', icon: 'pulse',
    text: 'CPU and memory for every node and container, the last hour of history, and how usage compares with '
      + 'requests and limits.' },
  topology: { label: 'Topology', icon: 'topology',
    text: 'How traffic reaches your pods: Ingresses to Services to workloads to pods, one namespace at a time.' },
  events: { label: 'Events', icon: 'bell',
    text: 'Kubernetes\' own messages as they happen: scheduling, image pulls, crashes, evictions. Warnings come first.' },
  actions: { label: 'Action log', icon: 'list',
    text: 'Who did what and when: every shell, file change, restart and edit made through TifEra. Exportable.' },
  runbooks: { label: 'Runbooks', icon: 'book',
    text: 'Step-by-step checklists for common fixes. Open one beside a terminal and send its commands one click at a time.' },
  snippets: { label: 'Snippets', icon: 'scissors',
    text: 'Commands you use often, saved once and pasted into any terminal from its Snippets menu.' },
  recordings: { label: 'Recordings', icon: 'record',
    text: 'Replays of terminal sessions, when an admin has turned session recording on.' },
  broadcast: { label: 'Broadcast', icon: 'broadcast',
    text: 'Type a command once and send it to every open terminal that has Broadcast ticked.' },
};

const GLOSSARY = [
  ['Namespace', 'A named folder for objects. Teams and apps usually get their own; permissions can be granted per namespace.'],
  ['Pod', 'The unit Kubernetes runs: one or more containers that share a network address and are scheduled together.'],
  ['Container', 'One running program inside a pod, from one image. Shells, logs and files belong to a container.'],
  ['Workload', 'What creates and looks after pods: a Deployment (interchangeable copies), StatefulSet (copies with '
    + 'a stable identity and disk), DaemonSet (one per node) or CronJob (runs on a schedule).'],
  ['Controller', 'The workload that owns a pod. Delete a pod with a controller and a new one replaces it; '
    + 'a pod without one is gone for good.'],
  ['Restart (a pod)', 'TifEra deletes the pod so its controller starts a fresh copy. Brief downtime for that copy.'],
  ['Rollout restart', 'Replaces a workload\'s pods one by one, keeping it available. Used to pick up a changed ConfigMap or Secret.'],
  ['Roll back', 'Puts a workload back to an earlier revision (its previous image and settings).'],
  ['Node', 'A machine (VM or server) that runs pods.'],
  ['Cordon', 'Mark a node so no new pods are scheduled on it. Pods already there keep running.'],
  ['Drain', 'Cordon a node, then move its pods elsewhere (they are evicted and their controllers recreate them '
    + 'on other nodes). Done before maintenance.'],
  ['Eviction / PodDisruptionBudget', 'An eviction is a polite pod removal that respects the app\'s '
    + 'PodDisruptionBudget, the minimum number of copies it needs to stay up.'],
  ['CrashLoopBackOff', 'The container keeps exiting and Kubernetes waits longer before each restart. Its logs '
    + 'from the previous run usually say why.'],
  ['ImagePullBackOff', 'The node cannot download the container image: wrong name or tag, or missing registry credentials.'],
  ['Pending', 'The pod is waiting for a node: not enough CPU or memory free, or no node matches its constraints.'],
  ['Requests and limits', 'A request is what a container is guaranteed (used for scheduling); a limit is the most '
    + 'it may use. Going over the memory limit gets it killed (OOMKilled).'],
  ['Debug container', 'A temporary helper container TifEra adds to a pod whose image has no shell, so you can still look inside.'],
];

const actions = {};
// app.js registers the view openers: { palette, home, inventory, pods, ... }.
export function setHelpActions(map) { Object.assign(actions, map); }

function act(name, label, ico = 'chevronRight') {
  if (!actions[name]) return null;
  return el('button', { class: 'sm soft', onclick: () => { closeHelp(); actions[name](); } }, icon(ico, 13), label);
}

// -- page intros ----------------------------------------------------------------------

const HIDDEN_KEY = 'tifera.introsHidden';
function hiddenIntros() {
  try { return new Set(JSON.parse(localStorage.getItem(HIDDEN_KEY) || '[]')); } catch { return new Set(); }
}

// The "what is this page?" bar shown at the top of a page until dismissed.
export function introBar(key) {
  const s = SCREENS[key];
  if (!s || hiddenIntros().has(key)) return null;
  const bar = el('div', { class: 'view-intro', role: 'note' },
    el('span', { class: 'view-intro-ico' }, icon(s.icon, 15)),
    el('div', { class: 'view-intro-text' }, el('b', { text: `${s.label}: ` }), s.text),
    el('button', { class: 'sm ghost', onclick: () => openHelp('screens') }, 'Learn more'),
    el('button', { class: 'ib sm', title: 'Hide this introduction', 'aria-label': 'Hide this introduction',
                   onclick: () => {
                     const h = hiddenIntros(); h.add(key);
                     localStorage.setItem(HIDDEN_KEY, JSON.stringify([...h]));
                     bar.remove();
                   } }, icon('close', 13)));
  return bar;
}

// -- help dialog ------------------------------------------------------------------------

let closer = null;
function closeHelp() { closer?.(); }

function startTopic() {
  const op = !isViewer();
  const task = (ico, title, steps, ...buttons) => el('div', { class: 'help-task' },
    el('span', { class: 'help-task-ico' }, icon(ico, 16)),
    el('div', { class: 'help-task-main' },
      el('div', { class: 'help-task-title', text: title }),
      el('div', { class: 'help-task-steps' }, ...[].concat(steps)),
      buttons.some(Boolean) ? el('div', { class: 'help-task-actions' }, ...buttons) : null));
  const kbd = (t) => el('kbd', { text: t });
  return [
    el('p', { class: 'help-lead' },
      'TifEra is a console for this Kubernetes cluster. Everything happens here in the browser: '
      + 'nothing is installed in your pods and you need no kubectl or kubeconfig of your own.'),
    task('search', 'Find anything', ['Press ', kbd('Ctrl K'), ' (or click the search bar at the top) and type part of a '
      + 'pod, workload or page name. Enter opens it.'], act('palette', 'Search now', 'search')),
    task('alert', 'See what is broken', 'Home lists every pod that needs attention. "Why?" opens the pod with a '
      + 'diagnosis in plain words and a suggested fix.', act('home', 'Go to Home', 'home')),
    op ? task('terminal', 'Open a shell in a container', 'In the pod inventory, click a container: the small chip '
      + 'under a pod\'s name. A terminal opens in a new tab. No shell in the image? TifEra offers a debug container.',
    act('inventory', 'Show the inventory', 'layers')) : null,
    op ? task('logs', 'Read logs', 'Hover a container chip and click the logs icon, or open a pod and press '
      + '"Merged logs". For a crashing container, "previous instance" shows the run that crashed.') : null,
    op ? task('folder', 'Browse, edit and upload files', 'Hover a container chip and click the folder icon. '
      + 'Double-click a file to view it or use its pencil button to edit; drop files onto the window to upload.') : null,
    op ? task('restart', 'Restart a pod or a workload', 'Open the pod and press "Restart pod", or open its workload '
      + '(Workloads page) and press "Restart" to replace every pod one by one without downtime.',
    act('workloads', 'Open Workloads', 'stack')) : null,
    op ? task('undo', 'Undo a bad deploy', 'Workloads, then the deployment, then "Revision history": '
      + '"Roll back" next to the last good revision.') : null,
    op ? task('share', 'Work on a problem together', 'In a terminal tab press "Share": teammates see the session '
      + 'on Home and can join it, typing in the same shell.') : null,
    canKubectl() ? task('code', 'Run kubectl', 'The kubectl console runs kubectl inside the cluster, for anything '
      + 'the pages do not cover.', act('kubectl', 'Open kubectl', 'code')) : null,
  ].filter(Boolean);
}

function accessTopic() {
  const u = state.user || {};
  const grants = Object.entries(u.grants || {});
  const roleText = {
    admin: 'Admin: everything, including user management, nodes and TifEra\'s own pods.',
    operator: 'Operator: shells, logs, files, restarts and workload changes. No user management.',
    viewer: 'Viewer: read-only. You can look at pods, workloads, metrics and events, but not open shells, '
      + 'read logs or files, see Secrets, or change anything.',
  }[u.role] || u.role;
  const rows = [
    ['See pods, workloads, nodes, metrics, events', true],
    ['Open shells, read logs, browse and edit files', !isViewer()],
    ['Restart pods, scale, roll back, run CronJobs', !isViewer()],
    ['Run the kubectl console', canKubectl()],
    ['Cordon and drain nodes, open node shells', isAdmin()],
    ['Manage users and roles', isAdmin()],
  ];
  return [
    el('p', { class: 'help-lead' }, 'You are signed in as ', el('b', { text: u.username || '?' }), '.'),
    el('p', {}, el('b', { text: `Cluster-wide role - ` }), roleText),
    grants.length ? el('div', {},
      el('p', {}, el('b', { text: u.restrict ? 'You only see these namespaces:' : 'Extra access in some namespaces:' })),
      el('ul', { class: 'help-list' }, ...grants.map(([pat, role]) =>
        el('li', {}, el('span', { class: 'mono', text: pat }), ` - ${role}`)))) : null,
    el('table', { class: 'help-access' }, el('tbody', {}, ...rows.map(([what, ok]) => el('tr', {},
      el('td', {}, el('span', { class: `help-yes ${ok ? 'ok' : 'no'}` }, icon(ok ? 'check' : 'minus', 13))),
      el('td', { text: what }))))),
    el('p', { class: 'muted' }, grants.length
      ? 'Where a namespace grant applies, it wins over the cluster-wide role. Need more access? Ask an admin.'
      : 'Need more access? An admin can raise your role, cluster-wide or for single namespaces.'),
  ].filter(Boolean);
}

function screensTopic() {
  const order = ['home', 'inventory', 'pods', 'workloads', 'nodes', 'browser', 'metrics', 'topology', 'events',
    'kubectl', 'runbooks', 'snippets', 'broadcast', 'actions', 'recordings'];
  return [
    el('p', { class: 'help-lead', text: 'What each item in the sidebar is for.' }),
    el('div', { class: 'help-screens' }, ...order.map((k) => {
      const s = SCREENS[k];
      return el('div', { class: 'help-screen' },
        el('span', { class: 'help-task-ico' }, icon(s.icon, 15)),
        el('div', {}, el('div', { class: 'help-task-title' }, s.label, actions[k]
          ? el('button', { class: 'linklike', onclick: () => { closeHelp(); actions[k](); } }, 'Open') : null),
        el('div', { class: 'help-task-steps', text: s.text })));
    })),
    el('button', { class: 'sm', onclick: (e) => {
      localStorage.removeItem(HIDDEN_KEY);
      e.target.closest('button').replaceWith(el('span', { class: 'muted', text: 'Page introductions will show again.' }));
    } }, icon('refresh', 13), 'Show the page introductions again'),
  ];
}

function keysTopic() {
  const row = (keys, what) => el('tr', {}, el('td', {}, ...keys.map((k) => el('kbd', { text: k }))), el('td', { text: what }));
  return [
    el('table', { class: 'help-keys' }, el('tbody', {},
      row(['Ctrl', 'K'], 'Search pods, workloads and pages (⌘ K on a Mac)'),
      row(['?'], 'Open this help (F1 works too)'),
      row(['Esc'], 'Close a dialog, the search or a menu'),
      row(['↑', '↓', '↵'], 'Move through search results and open one'),
      row(['Middle-click'], 'Close a tab'),
      row(['Right-click'], 'Tab menu: close others, close all'),
      row(['Enter', 'Shift Enter'], 'Next / previous match in a terminal\'s search box'))),
    el('p', { class: 'muted', text: 'Shortcuts are ignored while you type in a terminal or a text field.' }),
  ];
}

function glossaryTopic() {
  return [el('dl', { class: 'help-glossary' }, ...GLOSSARY.flatMap(([t, d]) => [el('dt', { text: t }), el('dd', { text: d })]))];
}

const TOPICS = [
  ['start', 'Start here', 'rocket', startTopic],
  ['access', 'Your access', 'shield', accessTopic],
  ['screens', 'Pages', 'grid', screensTopic],
  ['keys', 'Keyboard', 'keyboard', keysTopic],
  ['glossary', 'Glossary', 'book', glossaryTopic],
];

export function openHelp(topic = 'start') {
  const nav = el('nav', { class: 'help-nav', 'aria-label': 'Help topics' });
  const body = el('div', { class: 'help-body' });
  function show(key) {
    const t = TOPICS.find(([k]) => k === key) || TOPICS[0];
    nav.replaceChildren(...TOPICS.map(([k, label, ico]) => el('button', {
      class: `help-topic ${k === t[0] ? 'active' : ''}`, 'aria-current': k === t[0] ? 'page' : null,
      onclick: () => show(k) }, icon(ico, 14), label)));
    body.replaceChildren(el('h3', { class: 'help-h', text: t[1] }), ...t[3]());
    body.scrollTop = 0;
  }
  show(topic);
  const done = showModal({ title: 'Help', wide: true, cancelValue: null,
    content: [el('div', { class: 'help-wrap' }, nav, body)],
    buttons: [{ label: 'Close', value: null, kind: 'primary' }] });
  closer = () => document.querySelector('.modal-scrim .modal-actions button')?.click();
  done.then(() => { closer = null; });
}

// ? and F1, unless the user is typing somewhere.
export function initHelp() {
  document.addEventListener('keydown', (e) => {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key !== '?' && e.key !== 'F1') return;
    const t = e.target;
    if (t.closest?.('input, textarea, select, [contenteditable], .xterm, .modal')) return;
    e.preventDefault();
    openHelp();
  });
}
