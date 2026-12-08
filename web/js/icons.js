// ArmLab inline SVG icon set + tiny DOM helpers shared by the mode modules.
//
// Icons are 24x24, stroke-based, and use `currentColor` so CSS decides the colour.
// Use: icon('wave') -> SVG markup string; iconEl('wave') -> <span> element.
// Unknown names fall back to 'star' so a trick with an unexpected icon still renders.

const P = {
  // --- tricks -------------------------------------------------------------
  home: '<path d="M3 11l9-7 9 7"/><path d="M5 10v10h14V10"/><path d="M10 20v-6h4v6"/>',
  ready: '<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3"/>',
  rest: '<path d="M4 18h16"/><path d="M6 18v-4l5-3 5 3"/><path d="M16 6h4l-4 4h4"/>',
  wave: '<path d="M7 20V10a2 2 0 0 1 4 0v5"/><path d="M11 13V6a2 2 0 0 1 4 0v8"/><path d="M15 12V8a2 2 0 0 1 4 0v6a6 6 0 0 1-6 6h-2a6 6 0 0 1-4-1.5"/><path d="M3 6c1-2 3-3 5-3"/>',
  nod: '<circle cx="12" cy="8" r="4"/><path d="M12 14v7"/><path d="M8 17l4 4 4-4"/>',
  shake: '<circle cx="12" cy="9" r="4"/><path d="M3 18h18"/><path d="M6 15l-3 3 3 3"/><path d="M18 15l3 3-3 3"/>',
  no: '<circle cx="12" cy="9" r="4"/><path d="M3 18h18"/><path d="M6 15l-3 3 3 3"/><path d="M18 15l3 3-3 3"/>',
  bow: '<path d="M4 20h16"/><path d="M7 20V12"/><path d="M7 12l6-3 4 5"/><circle cx="18" cy="16" r="1.5"/>',
  look: '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
  chomp: '<path d="M3 8l9 4 9-4"/><path d="M3 16l9-4 9 4"/><path d="M6 9.5v1M10 11v1M14 11v1M18 9.5v1"/>',
  dance: '<path d="M9 18V5l10-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="16" cy="16" r="3"/>',
  stretch: '<path d="M4 20h16"/><path d="M8 20V9"/><path d="M8 9l4-5 6 2"/><path d="M18 3v6"/>',
  tada: '<path d="M4 20l5-13 8 8z"/><path d="M14 4l1 2M19 9l2-1M17 5l2-2"/><circle cx="20" cy="13" r="1"/><circle cx="11" cy="3" r="1"/>',
  pick: '<path d="M8 3v6l-3 4M16 3v6l3 4"/><path d="M8 9h8"/><rect x="8" y="15" width="8" height="6" rx="1"/>',
  star: '<path d="M12 3l2.7 5.6 6.1.9-4.4 4.3 1 6.1L12 17l-5.4 2.9 1-6.1-4.4-4.3 6.1-.9z"/>',
  spark: '<path d="M12 3v5M12 16v5M3 12h5M16 12h5M6 6l3 3M15 15l3 3M18 6l-3 3M9 15l-3 3"/>',

  // --- controls -----------------------------------------------------------
  play: '<path d="M7 4l13 8-13 8z"/>',
  stop: '<rect x="6" y="6" width="12" height="12" rx="1.5"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  minus: '<path d="M5 12h14"/>',
  trash: '<path d="M4 7h16"/><path d="M9 7V4h6v3"/><path d="M6 7l1 13h10l1-13"/>',
  up: '<path d="M6 15l6-6 6 6"/>',
  down: '<path d="M6 9l6 6 6-6"/>',
  left: '<path d="M15 6l-6 6 6 6"/>',
  right: '<path d="M9 6l6 6-6 6"/>',
  loop: '<path d="M17 2l3 3-3 3"/><path d="M4 11V9a4 4 0 0 1 4-4h12"/><path d="M7 22l-3-3 3-3"/><path d="M20 13v2a4 4 0 0 1-4 4H4"/>',
  save: '<path d="M5 3h11l3 3v15H5z"/><path d="M8 3v6h8V3"/><rect x="8" y="14" width="8" height="5"/>',
  copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3"/>',
  download: '<path d="M12 3v12"/><path d="M7 10l5 5 5-5"/><path d="M4 21h16"/>',
  lock: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
  unlock: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 7.5-2"/>',
  check: '<path d="M4 12l5 5L20 6"/>',
  x: '<path d="M6 6l12 12M18 6L6 18"/>',
  pencil: '<path d="M4 20l1-4.5L16.5 4l3.5 3.5L8.5 19z"/><path d="M14 6.5l3.5 3.5"/>',
  warn: '<path d="M12 3L2 21h20z"/><path d="M12 10v5"/><path d="M12 18v.5"/>',
  hand: '<path d="M8 13V5a1.5 1.5 0 0 1 3 0v6"/><path d="M11 11V3.5a1.5 1.5 0 0 1 3 0V11"/><path d="M14 11V5a1.5 1.5 0 0 1 3 0v8"/><path d="M8 13l-1.5-2a1.6 1.6 0 0 0-2.6 1.8L8 19a5 5 0 0 0 4 2h1a5 5 0 0 0 4-4.5V13"/>',
  camera: '<path d="M4 7h4l2-3h4l2 3h4v13H4z"/><circle cx="12" cy="13" r="4"/>',
  film: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 4v16M17 4v16M3 9h4M3 15h4M17 9h4M17 15h4"/>',
  keyboard: '<rect x="2" y="6" width="20" height="12" rx="2"/><path d="M6 10h.01M10 10h.01M14 10h.01M18 10h.01M7 14h10"/>',
  gamepad: '<path d="M6 8h12a4 4 0 0 1 4 4l-1 5a2 2 0 0 1-3.5.8L15 15H9l-2.5 2.8A2 2 0 0 1 3 17l-1-5a4 4 0 0 1 4-4z"/><path d="M7 11v3M5.5 12.5h3"/><circle cx="16" cy="11.5" r=".6"/><circle cx="18" cy="13.5" r=".6"/>',
  bolt: '<path d="M13 2L4 14h7l-1 8 9-12h-7z"/>',
  ruler: '<path d="M3 17L17 3l4 4L7 21z"/><path d="M7 13l2 2M10 10l2 2M13 7l2 2"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5v.5"/>',
  target: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1"/>',
  sweep: '<path d="M4 18a8 8 0 0 1 16 0"/><path d="M12 18l5-6"/><path d="M3 21h18"/>',
  undo: '<path d="M9 14l-5-5 5-5"/><path d="M4 9h11a5 5 0 0 1 0 10h-3"/>',
  power: '<path d="M12 3v9"/><path d="M6.4 6.4a8 8 0 1 0 11.2 0"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  // --- motor setup --------------------------------------------------------
  motor: '<rect x="3" y="7" width="13" height="12" rx="2.2"/><circle cx="9.5" cy="7" r="3"/><path d="M16 14h2.5a2.5 2.5 0 0 0 2.5-2.5V8"/><path d="M7 15.5h5"/>',
  cable: '<path d="M9 3v4M15 3v4M6 7h12v3a6 6 0 0 1-12 0zM12 16v2a3 3 0 0 0 3 3h5"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/>',
  refresh: '<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/>',
  wiggle: '<path d="M2 12c2-4 4-4 6 0s4 4 6 0 4-4 6 0"/><path d="M5 5l-2 2 2 2M19 15l2 2-2 2"/>',
  chain: '<rect x="2" y="9" width="5" height="6" rx="1"/><rect x="10" y="9" width="5" height="6" rx="1"/><rect x="18" y="9" width="4" height="6" rx="1"/><path d="M7 12h3M15 12h3"/>',
  eye: '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="2.5"/>',
};

/** SVG markup string for icon `name` (falls back to 'star'). */
export function icon(name, size = 20, extraClass = '') {
  const body = P[name] || P.star;
  return `<svg class="ico ${extraClass}" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${body}</svg>`;
}

export function hasIcon(name) { return !!P[name]; }

/**
 * Pick the best icon for a trick: its `icon` field, then its id, then a keyword in its name.
 * Keeps user-made tricks (icon unknown) looking intentional.
 */
export function trickIcon(trick) {
  if (trick.icon && P[trick.icon]) return trick.icon;
  if (trick.id && P[trick.id]) return trick.id;
  const n = `${trick.name || ''} ${trick.id || ''}`.toLowerCase();
  for (const k of ['home', 'rest', 'ready', 'wave', 'nod', 'shake', 'bow', 'look', 'chomp', 'dance', 'stretch', 'tada', 'pick']) {
    if (n.includes(k)) return k;
  }
  if (n.includes('ta-da')) return 'tada';
  if (n.includes('no')) return 'shake';
  return trick.builtin === false ? 'spark' : 'star';
}

export const ICON_NAMES = Object.keys(P);

// ---------------------------------------------------------------------------
// Tiny DOM helper: h('div.cls', {onclick, title, html}, child, 'text', ...)
// `html` sets innerHTML (used for icons); other attrs go through setAttribute,
// except on* (event listeners), `style` objects and `dataset` objects.
export function h(tag, attrs = {}, ...kids) {
  const [name, ...cls] = tag.split('.');
  const e = document.createElement(name || 'div');
  if (cls.length) e.className = cls.join(' ');
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === 'html') e.innerHTML = v;
    else if (k.startsWith('on') && typeof v === 'function') e.addEventListener(k.slice(2), v);
    else if (k === 'style' && typeof v === 'object') {
      // setProperty so CSS custom properties ('--c') work too
      for (const [p, val] of Object.entries(v)) e.style.setProperty(p.startsWith('--') ? p : p.replace(/[A-Z]/g, (m) => `-${m.toLowerCase()}`), val);
    }
    else if (k === 'dataset') Object.assign(e.dataset, v);
    else if (k === 'class') e.className += (e.className ? ' ' : '') + v;
    else e.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat()) {
    if (kid == null || kid === false) continue;
    e.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return e;
}

/**
 * Make sure --j1..--j6 resolve inside `root`: the contract says the shell defines them,
 * but if it doesn't (or config colours changed) fall back to config.joints[].color.
 */
export function applyJointVars(root, config) {
  const cs = getComputedStyle(root);
  (config?.joints || []).forEach((j, i) => {
    if (j.color && !cs.getPropertyValue(`--j${i + 1}`).trim()) root.style.setProperty(`--j${i + 1}`, j.color);
  });
}

/** Escape text for safe insertion into HTML strings (ui.confirm takes HTML). */
export function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
