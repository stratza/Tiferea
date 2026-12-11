// Line icons (24px grid, stroke = currentColor) built with createElementNS,
// so no markup strings reach the DOM. One set replaces the old emoji glyphs.

const SVGNS = 'http://www.w3.org/2000/svg';

// name -> list of [tag, attrs]. Keep shapes simple: they render at 13-18px.
const SHAPES = {
  home: [['path', { d: 'M4 10.5 12 4l8 6.5V20h-5v-6H9v6H4Z' }]],
  help: [['circle', { cx: 12, cy: 12, r: 8.5 }], ['path', { d: 'M9.6 9.4a2.5 2.5 0 0 1 4.8.9c0 1.7-2.4 2.1-2.4 3.7M12 16.8h.01' }]],
  info: [['circle', { cx: 12, cy: 12, r: 8.5 }], ['path', { d: 'M12 11v5.5M12 7.8h.01' }]],
  keyboard: [['rect', { x: 2.5, y: 6, width: 19, height: 12, rx: 2.5 }],
    ['path', { d: 'M6.5 10h.01M10 10h.01M13.5 10h.01M17 10h.01M7.5 14h9' }]],
  server: [['rect', { x: 3.5, y: 4, width: 17, height: 7, rx: 2 }], ['rect', { x: 3.5, y: 13, width: 17, height: 7, rx: 2 }],
    ['path', { d: 'M7 7.5h.01M7 16.5h.01M11 7.5h6M11 16.5h6' }]],
  grid: [['rect', { x: 3.5, y: 3.5, width: 7, height: 7, rx: 1.5 }], ['rect', { x: 13.5, y: 3.5, width: 7, height: 7, rx: 1.5 }],
    ['rect', { x: 3.5, y: 13.5, width: 7, height: 7, rx: 1.5 }], ['rect', { x: 13.5, y: 13.5, width: 7, height: 7, rx: 1.5 }]],
  table: [['rect', { x: 3, y: 4.5, width: 18, height: 15, rx: 2.5 }], ['path', { d: 'M3 9.5h18M3 14.5h18M9.5 9.5v10' }]],
  book: [['path', { d: 'M5 4.5h10.5a3 3 0 0 1 3 3V20H8a3 3 0 0 1-3-3Z' }], ['path', { d: 'M5 17a3 3 0 0 1 3-3h10.5M9 8.5h6' }]],
  rocket: [['path', { d: 'M12 15c4-3 7-6.5 7.5-11.5C14.5 4 11 7 8 11Z' }], ['path', { d: 'm8 11-3.5.5L3 14.5l4 .5M12 15l-.5 3.5-3 1.5-.5-4' }],
    ['circle', { cx: 14.5, cy: 9, r: 1.3 }]],
  scale: [['path', { d: 'M4 12h16M8 8l-4 4 4 4M16 8l4 4-4 4' }]],
  gitBranch: [['circle', { cx: 6, cy: 5.5, r: 2 }], ['circle', { cx: 6, cy: 18.5, r: 2 }], ['circle', { cx: 18, cy: 7.5, r: 2 }],
    ['path', { d: 'M6 7.5v9M18 9.5c0 4-6 3-11 7.5' }]],
  undo: [['path', { d: 'M9 14 4 9l5-5' }], ['path', { d: 'M4 9h10.5a5.5 5.5 0 0 1 0 11H11' }]],
  ban: [['circle', { cx: 12, cy: 12, r: 8.5 }], ['path', { d: 'm6 6 12 12' }]],
  layers: [['path', { d: 'M12 3 3 8l9 5 9-5-9-5Z' }], ['path', { d: 'm3 13 9 5 9-5' }]],
  terminal: [['rect', { x: 2.5, y: 4, width: 19, height: 16, rx: 3 }], ['path', { d: 'm7 9 3 3-3 3M13 15h4' }]],
  code: [['path', { d: 'm8 7-5 5 5 5M16 7l5 5-5 5' }]],
  pulse: [['path', { d: 'M3 12h4l3-7 4 14 3-7h4' }]],
  topology: [['circle', { cx: 6, cy: 6, r: 2.5 }], ['circle', { cx: 18, cy: 6, r: 2.5 }],
    ['circle', { cx: 12, cy: 18, r: 2.5 }], ['path', { d: 'M7.4 8.2 10.8 15.8M16.6 8.2 13.2 15.8' }]],
  bell: [['path', { d: 'M6 16v-5a6 6 0 0 1 12 0v5l2 2H4l2-2Z' }], ['path', { d: 'M10 21h4' }]],
  list: [['path', { d: 'M10 6h10M10 12h10M10 18h10M4 6h2M4 12h2M4 18h2' }]],
  scissors: [['circle', { cx: 6, cy: 6, r: 2.5 }], ['circle', { cx: 6, cy: 18, r: 2.5 }],
    ['path', { d: 'M8 7.5 20 18M8 16.5 20 6' }]],
  record: [['circle', { cx: 12, cy: 12, r: 8.5 }], ['circle', { cx: 12, cy: 12, r: 3.5 }]],
  broadcast: [['circle', { cx: 12, cy: 12, r: 2 }], ['path', { d: 'M8.5 15.5a5 5 0 0 1 0-7M15.5 8.5a5 5 0 0 1 0 7M5.6 18.4a9 9 0 0 1 0-12.8M18.4 5.6a9 9 0 0 1 0 12.8' }]],
  settings: [['circle', { cx: 12, cy: 12, r: 3 }], ['path', { d: 'M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3M5.3 5.3l2.1 2.1M16.6 16.6l2.1 2.1M5.3 18.7l2.1-2.1M16.6 7.4l2.1-2.1' }]],
  search: [['circle', { cx: 11, cy: 11, r: 7 }], ['path', { d: 'm20 20-3.5-3.5' }]],
  sun: [['circle', { cx: 12, cy: 12, r: 4 }], ['path', { d: 'M12 2v2M12 20v2M2 12h2M20 12h2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4' }]],
  moon: [['path', { d: 'M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5Z' }]],
  chevronDown: [['path', { d: 'm6 9 6 6 6-6' }]],
  chevronRight: [['path', { d: 'm9 6 6 6-6 6' }]],
  close: [['path', { d: 'M6 6l12 12M18 6 6 18' }]],
  plus: [['path', { d: 'M12 5v14M5 12h14' }]],
  refresh: [['path', { d: 'M20 12a8 8 0 1 1-2.3-5.7M20 4v4h-4' }]],
  restart: [['path', { d: 'M4 12a8 8 0 1 0 2.3-5.7M4 4v4h4' }]],
  logs: [['path', { d: 'M6 3h9l4 4v14H6Z' }], ['path', { d: 'M14 3v5h5M9 12h7M9 16h5' }]],
  history: [['path', { d: 'M3 12a9 9 0 1 0 2.6-6.4L3 8' }], ['path', { d: 'M3 3v5h5M12 7v5l3 2' }]],
  folder: [['path', { d: 'M3 6.5A1.5 1.5 0 0 1 4.5 5H9l2 2.5h8.5A1.5 1.5 0 0 1 21 9v9.5a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 18.5Z' }]],
  folderPlus: [['path', { d: 'M3 6.5A1.5 1.5 0 0 1 4.5 5H9l2 2.5h8.5A1.5 1.5 0 0 1 21 9v9.5a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 18.5Z' }], ['path', { d: 'M12 11v6M9 14h6' }]],
  file: [['path', { d: 'M6 3h9l4 4v14H6Z' }], ['path', { d: 'M14 3v5h5' }]],
  disk: [['ellipse', { cx: 12, cy: 6, rx: 8, ry: 3 }], ['path', { d: 'M4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3' }]],
  box: [['path', { d: 'M12 3 20 7.5v9L12 21l-8-4.5v-9Z' }], ['path', { d: 'm4 7.5 8 4.5 8-4.5M12 12v9' }]],
  service: [['circle', { cx: 5, cy: 12, r: 2.5 }], ['circle', { cx: 19, cy: 6, r: 2.5 }],
    ['circle', { cx: 19, cy: 18, r: 2.5 }], ['path', { d: 'M7.5 12h4l5-6M11.5 12l5 6' }]],
  braces: [['path', { d: 'M8 3H7a2 2 0 0 0-2 2v4a2 2 0 0 1-2 2 2 2 0 0 1 2 2v4a2 2 0 0 0 2 2h1M16 3h1a2 2 0 0 1 2 2v4a2 2 0 0 0 2 2 2 2 0 0 0-2 2v4a2 2 0 0 1-2 2h-1' }]],
  key: [['circle', { cx: 8, cy: 15, r: 4 }], ['path', { d: 'm11 12 9-9M16 7l3 3M14 9l2 2' }]],
  stack: [['rect', { x: 3, y: 4, width: 18, height: 5, rx: 1.5 }], ['rect', { x: 3, y: 10, width: 18, height: 5, rx: 1.5 }],
    ['rect', { x: 3, y: 16, width: 18, height: 4, rx: 1.5 }]],
  satellite: [['circle', { cx: 12, cy: 12, r: 3 }], ['circle', { cx: 12, cy: 12, r: 8.5 }]],
  download: [['path', { d: 'M12 4v11M7 10l5 5 5-5M5 20h14' }]],
  upload: [['path', { d: 'M12 20V9M7 14l5-5 5 5M5 4h14' }]],
  arrowUp: [['path', { d: 'M12 19V5M6 11l6-6 6 6' }]],
  eye: [['path', { d: 'M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12Z' }], ['circle', { cx: 12, cy: 12, r: 3 }]],
  edit: [['path', { d: 'M4 20h4L19 9l-4-4L4 16Z' }], ['path', { d: 'm13.5 6.5 4 4' }]],
  tag: [['path', { d: 'M3 12V4h8l10 10-8 8Z' }], ['circle', { cx: 7.5, cy: 8.5, r: 1.5 }]],
  lock: [['rect', { x: 4.5, y: 10.5, width: 15, height: 10, rx: 2 }], ['path', { d: 'M8 10.5V7a4 4 0 0 1 8 0v3.5' }]],
  trash: [['path', { d: 'M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13' }]],
  star: [['path', { d: 'm12 3.5 2.6 5.3 5.9.9-4.3 4.1 1 5.8-5.2-2.7-5.2 2.7 1-5.8-4.3-4.1 5.9-.9Z' }]],
  save: [['path', { d: 'M5 4h11l3 3v13H5Z' }], ['path', { d: 'M8 4v5h7V4M8 20v-6h8v6' }]],
  check: [['path', { d: 'm5 12.5 4.5 4.5L19 7.5' }]],
  copy: [['rect', { x: 8.5, y: 8.5, width: 12, height: 12, rx: 2 }], ['path', { d: 'M15.5 8.5V5a1.5 1.5 0 0 0-1.5-1.5H5A1.5 1.5 0 0 0 3.5 5v9A1.5 1.5 0 0 0 5 15.5h3.5' }]],
  play: [['path', { d: 'M7 4.5v15l12-7.5Z' }]],
  pause: [['path', { d: 'M8 5v14M16 5v14' }]],
  skipBack: [['path', { d: 'M6 5v14M19 5 9 12l10 7Z' }]],
  share: [['circle', { cx: 18, cy: 5, r: 2.5 }], ['circle', { cx: 6, cy: 12, r: 2.5 }],
    ['circle', { cx: 18, cy: 19, r: 2.5 }], ['path', { d: 'm8.2 10.8 7.6-4.6M8.2 13.2l7.6 4.6' }]],
  link: [['path', { d: 'M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1' }], ['path', { d: 'M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1' }]],
  power: [['path', { d: 'M12 3v8' }], ['path', { d: 'M6.3 7a8 8 0 1 0 11.4 0' }]],
  logout: [['path', { d: 'M15 4h3a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-3' }], ['path', { d: 'M10 8l-4 4 4 4M6 12h10' }]],
  users: [['circle', { cx: 9, cy: 8, r: 3.5 }], ['path', { d: 'M2.5 20a6.5 6.5 0 0 1 13 0' }], ['path', { d: 'M16 4.6a3.5 3.5 0 0 1 0 6.8M18 14a6.5 6.5 0 0 1 3.5 6' }]],
  user: [['circle', { cx: 12, cy: 8, r: 4 }], ['path', { d: 'M4 21a8 8 0 0 1 16 0' }]],
  alert: [['circle', { cx: 12, cy: 12, r: 8.5 }], ['path', { d: 'M12 8v5M12 16h.01' }]],
  warning: [['path', { d: 'M12 3.5 21.5 20h-19Z' }], ['path', { d: 'M12 10v4M12 17h.01' }]],
  shield: [['path', { d: 'M12 3 19.5 6v6c0 4.5-3.2 7.8-7.5 9-4.3-1.2-7.5-4.5-7.5-9V6Z' }]],
  fit: [['path', { d: 'M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5' }]],
  target: [['circle', { cx: 12, cy: 12, r: 8 }], ['circle', { cx: 12, cy: 12, r: 3 }], ['path', { d: 'M12 2v3M12 19v3M2 12h3M19 12h3' }]],
  split1: [['rect', { x: 3, y: 4, width: 18, height: 16, rx: 2 }]],
  split2: [['rect', { x: 3, y: 4, width: 18, height: 16, rx: 2 }], ['path', { d: 'M12 4v16' }]],
  split4: [['rect', { x: 3, y: 4, width: 18, height: 16, rx: 2 }], ['path', { d: 'M12 4v16M3 12h18' }]],
  sidebar: [['rect', { x: 3, y: 4, width: 18, height: 16, rx: 2 }], ['path', { d: 'M9 4v16' }]],
  minus: [['path', { d: 'M5 12h14' }]],
  textSmaller: [['path', { d: 'M4 18 9 6l5 12M5.8 14h6.4M16 12h5' }]],
  textLarger: [['path', { d: 'M4 18 9 6l5 12M5.8 14h6.4M16 12h5M18.5 9.5v5' }]],
  door: [['path', { d: 'M14 4H6v16h8' }], ['path', { d: 'M18 12h-8M15 9l3 3-3 3' }]],
  stop: [['rect', { x: 6, y: 6, width: 12, height: 12, rx: 2 }]],
  external: [['path', { d: 'M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5' }]],
  filter: [['path', { d: 'M4 5h16l-6 7.5V19l-4-2v-4.5Z' }]],
};

export function icon(name, size = 16, extraClass = '') {
  const svg = document.createElementNS(SVGNS, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('width', String(size));
  svg.setAttribute('height', String(size));
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', size <= 14 ? '2' : '1.8');
  svg.setAttribute('stroke-linecap', 'round');
  svg.setAttribute('stroke-linejoin', 'round');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('class', `ico ${extraClass}`.trim());
  for (const [tag, attrs] of SHAPES[name] || []) {
    const node = document.createElementNS(SVGNS, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
    svg.append(node);
  }
  return svg;
}

// The TifEra mark: a filled hexagon with a hollow core, in the accent colour.
export function logoMark(size = 22) {
  const svg = document.createElementNS(SVGNS, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('width', String(size));
  svg.setAttribute('height', String(size));
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('class', 'logo-mark');
  const outer = document.createElementNS(SVGNS, 'path');
  outer.setAttribute('d', 'M12 2.5 20.5 7.25v9.5L12 21.5 3.5 16.75v-9.5Z');
  outer.setAttribute('class', 'logo-outer');
  const inner = document.createElementNS(SVGNS, 'path');
  inner.setAttribute('d', 'M12 8 15.5 10v4L12 16 8.5 14v-4Z');
  inner.setAttribute('class', 'logo-inner');
  svg.append(outer, inner);
  return svg;
}

// Two-letter initials and a stable avatar tone for a username.
export function initials(name) {
  const clean = String(name || '?').replace(/[^A-Za-z0-9]/g, '');
  return (clean.slice(0, 2) || '?').toUpperCase();
}

export function avatarTone(name) {
  let h = 0;
  for (const ch of String(name || '')) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return `tone-${h % 5}`;
}
