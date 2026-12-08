// layout.js - every panel can be resized by dragging its edge.
//
//   edge()    one edge of a floating panel: sidebar, inspector, dock, and the Maths slabs (maths.js)
//   split()   the borders between the instruments inside a Maths slab
//
// Pure presentation. edge() only sets a CSS variable on <html> (--rail-user) and a class on <body>
// (rail-sized). The stylesheets turn that into a size and own the limits (--rail-min, --rail-max), so
// a smaller window, the show layout or another tab need no code here: the panel gives way, and gets
// the size the user chose back when there is room again.
// Pointer capture keeps the drag tracking 1:1 when the pointer leaves the thin grip. Double-click
// restores the default, the button in the viewport toolbar restores all of them. Sizes are remembered
// per browser (localStorage).
// No keyboard handling here on purpose: keys.js owns the arrow keys (they jog the arm).

const root = document.documentElement;
const body = document.body;
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

function load(key) { try { return localStorage.getItem(key); } catch { return null; } }
function save(key, v) {
  try { if (v == null) localStorage.removeItem(key); else localStorage.setItem(key, v); } catch { /* ignore */ }
}

// ---------------- back to the default sizes ----------------
const resetBtn = document.getElementById('sizesBtn');
const resets = [];
const custom = new Set();       // what the user has resized: the button is only there when it has work
function mark(key, on) {
  if (on) custom.add(key); else custom.delete(key);
  if (resetBtn) resetBtn.hidden = !custom.size;
}
resetBtn?.addEventListener('click', () => resets.forEach((r) => r()));

// ---------------- dragging ----------------
/** move(d): d is how far the pointer is from where it grabbed. A click without movement does nothing. */
function drag(grip, axis, { start, move, end, reset }) {
  const at = (e) => (axis === 'x' ? e.clientX : e.clientY);
  let held = null;              // { id, from, moved }
  grip.addEventListener('pointerdown', (e) => {
    if (e.button !== 0 || held) return;
    e.preventDefault();
    grip.setPointerCapture(e.pointerId);
    held = { id: e.pointerId, from: at(e), moved: false };
    grip.classList.add('is-held');
    body.classList.add(`resizing-${axis}`);
    start();
  });
  grip.addEventListener('pointermove', (e) => {
    if (!held || e.pointerId !== held.id) return;
    const d = at(e) - held.from;
    if (!held.moved && Math.abs(d) < 2) return;
    held.moved = true;
    move(d);
  });
  const stop = (e) => {
    if (!held || e.pointerId !== held.id) return;
    const { moved } = held;
    held = null;
    grip.classList.remove('is-held');
    body.classList.remove(`resizing-${axis}`);
    if (moved) end();
  };
  // On window: a grip that is taken off the page during a drag no longer gets these itself.
  for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) window.addEventListener(type, stop);
  grip.addEventListener('dblclick', reset);
  resets.push(reset);
}

/** One panel edge.
 *  name: the CSS variables --name-user, --name-min, --name-max and the class name-sized on <body>
 *  grow: +1 if the panel grows as the pointer moves right or down, -1 for left or up
 *  size(): its size now, in px;  snap(px): an optional last word on the new size */
export function edge(grip, { key, name, axis, grow, size, snap = (px) => px }) {
  const limit = (which, none) => parseFloat(getComputedStyle(body).getPropertyValue(`--${name}-${which}`)) || none;
  let want = null, from = 0, lo = 0, hi = Infinity;
  const apply = (px) => {
    want = px;
    if (px == null) root.style.removeProperty(`--${name}-user`);
    else root.style.setProperty(`--${name}-user`, `${px}px`);
    body.classList.toggle(`${name}-sized`, px != null);
    mark(key, px != null);
  };
  drag(grip, axis, {
    start() { from = size(); lo = limit('min', 0); hi = limit('max', Infinity); },
    move(d) {
      const px = snap(Math.round(clamp(from + grow * d, lo, hi)));
      if (want != null || px !== from) apply(px);     // pulling at an edge that cannot move is no choice of size
    },
    // What the user asked for, not the size on screen: a tab's own minimum (Motors) must not leak
    // into the other tabs.
    end() { save(key, want); },
    reset() { apply(null); save(key, null); },
  });
  const saved = Number(load(key));
  if (saved > 0) apply(saved);
}

/** The borders between the children of a box, along one axis. Sizes are kept as shares of the box, so
 *  they follow it when it is resized. min: the smallest size of each child, in px.
 *  room: a box that scrolls. Its content never gets less than this many px (or what it had when the
 *  border was dragged, if that was less): in a small window it goes on scrolling instead of being squeezed.
 *  Returns attach(): call it whenever the children have been replaced. */
export function split(box, { key, axis, min, room = 0 }) {
  const side = axis === 'x' ? 'width' : 'height';
  const floor = axis === 'x' ? 'minWidth' : 'minHeight';
  const sizes = () => [...box.children].map((el) => el.getBoundingClientRect()[side]);
  let shares = null;
  try {
    const s = JSON.parse(load(key));
    if (Array.isArray(s) && s.length === min.length && s.every((v) => Number.isFinite(v) && v > 0)) shares = s;
  } catch { /* ignore */ }

  function apply(next) {
    shares = next;
    box.classList.toggle('is-split', !!next);
    const all = next?.reduce((a, b) => a + b, 0);
    [...box.children].forEach((el, i) => {
      el.style.flexBasis = next ? `calc(max(100%, ${Math.min(room, all)}px) * ${next[i] / all})` : '';
      el.style[floor] = next ? `${min[i]}px` : '';
    });
    mark(key, !!next);
  }
  const grips = min.slice(1).map((_, i) => {        // grip i is between child i and child i + 1
    const grip = document.createElement('div');
    grip.className = `grip grip-${axis} grip-line`;
    grip.title = 'Drag to resize (double-click: default sizes)';
    grip.setAttribute('aria-hidden', 'true');
    let was = null;
    drag(grip, axis, {
      start() { was = null; },
      move(d) {
        if (!was) {             // the first move turns the automatic sizes into shares
          const now = sizes();
          if (!now.every((v) => v > 0)) return;       // another tab was opened meanwhile: nothing to measure
          const spare = box[axis === 'x' ? 'clientWidth' : 'clientHeight'] - now.reduce((a, b) => a + b, 0);
          if (spare > 0) now[now.length - 1] += spare;       // empty space at the end goes to the last one, so no border jumps
          apply(now);
          was = sizes();
        }
        const by = clamp(d, Math.min(0, min[i] - was[i]), Math.max(0, was[i + 1] - min[i + 1]));
        apply(was.map((v, k) => (k === i ? v + by : k === i + 1 ? v - by : v)));
      },
      end() { if (shares) save(key, JSON.stringify(shares.map((v) => Math.round(v * 10) / 10))); },
      reset() { apply(null); save(key, null); },
    });
    return grip;
  });
  return function attach() {
    apply(shares);
    [...box.children].slice(1).forEach((el, i) => el.append(grips[i]));
  };
}

// ---------------- the panels every tab has ----------------
const $ = (id) => document.getElementById(id);
const COMPACT = 76, WIDE = 140;         // px: icons over labels, or labels beside icons; nothing in between
if ($('sideGrip')) {
  const bar = document.querySelector('.sidebar');
  edge($('sideGrip'), {
    key: 'armlab.sideW', name: 'side', axis: 'x', grow: 1, size: () => bar.offsetWidth,
    snap: (px) => (px < (COMPACT + WIDE) / 2 ? COMPACT : Math.max(WIDE, px)),
  });
}
if ($('railGrip')) {
  const rail = document.querySelector('.inspector');
  edge($('railGrip'), { key: 'armlab.railW', name: 'rail', axis: 'x', grow: -1, size: () => rail.offsetWidth });
}
if ($('dockGrip')) edge($('dockGrip'), { key: 'armlab.dockH', name: 'dock', axis: 'y', grow: -1, size: () => $('dock').offsetHeight });
