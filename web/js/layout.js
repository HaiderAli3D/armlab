// layout.js - pro layout: the bottom mode panel (dock) is resizable by dragging its top edge.
//
// Pure presentation: it only sets the CSS variable --dock-user-h on <html> and the class
// body.dock-sized; styles.css turns that into the height of the floating dock panel. Pointer capture keeps
// the drag tracking 1:1 even when the pointer leaves the thin grip. Double-click restores the
// default size. The height is remembered per browser (localStorage 'armlab.dockH').
// No keyboard handling here on purpose: keys.js owns the arrow keys (they jog the arm).

const KEY = 'armlab.dockH';
const MIN = 150;          // px: the dock head plus one row of controls
const STAGE_MIN = 220;    // px: the 3D viewport never gets smaller than this

const root = document.documentElement;
const grip = document.getElementById('dockGrip');
const dock = document.getElementById('dock');
const stage = document.getElementById('stage');
// The stage fills the window and the panels float over it; the visible viewport is the open
// area between them (.twin-focus). Without that element the whole stage is the viewport.
const focus = stage ? stage.querySelector(':scope > .twin-focus') : null;

function maxH() {
  // what the dock may take: its own height plus what the viewport can give up. The open area's
  // bottom sits one gutter (the dock's CSS bottom, = --pad) above the dock, so measure its
  // height from the dock with a sign: it goes negative when the dock already overlaps (the
  // .twin-focus box itself would just collapse to 0), and the resize handler then clamps it.
  const free = focus
    ? dock.offsetTop - (parseFloat(getComputedStyle(dock).bottom) || 0) - focus.offsetTop
    : stage.offsetHeight;
  return Math.max(MIN, dock.offsetHeight + free - STAGE_MIN);
}
function apply(px, save = false) {
  if (px == null) {
    root.style.removeProperty('--dock-user-h');
    document.body.classList.remove('dock-sized');
    if (save) { try { localStorage.removeItem(KEY); } catch { /* ignore */ } }
    return;
  }
  const h = Math.round(Math.max(MIN, Math.min(maxH(), px)));
  root.style.setProperty('--dock-user-h', `${h}px`);
  document.body.classList.add('dock-sized');
  if (save) { try { localStorage.setItem(KEY, String(h)); } catch { /* ignore */ } }
  return h;
}

if (grip && dock && stage) {
  try {
    const saved = Number(localStorage.getItem(KEY));
    if (saved > 0) requestAnimationFrame(() => apply(saved));
  } catch { /* ignore */ }

  // { id, startY, startH, want }. want is the height the user asked for (clamped to MIN and
  // maxH() only). A tab's minimum (--dock-floor, e.g. Motors) can keep the panel taller than
  // that, so the panel's own offsetHeight must not be saved or it would leak into other tabs.
  let drag = null;
  grip.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    grip.setPointerCapture(e.pointerId);
    drag = { id: e.pointerId, startY: e.clientY, startH: dock.offsetHeight, want: null };
    document.body.classList.add('dock-resizing');
  });
  grip.addEventListener('pointermove', (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    drag.want = apply(drag.startH + (drag.startY - e.clientY));   // grabbed offset is kept: 1:1 tracking
  });
  const end = (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    const want = drag.want;
    drag = null;
    document.body.classList.remove('dock-resizing');
    if (want != null) apply(want, true);   // a click without movement changes nothing
  };
  grip.addEventListener('pointerup', end);
  grip.addEventListener('pointercancel', end);
  grip.addEventListener('lostpointercapture', end);
  grip.addEventListener('dblclick', () => apply(null, true));

  // A smaller window must not squeeze the viewport below its minimum.
  window.addEventListener('resize', () => {
    if (!document.body.classList.contains('dock-sized') || !grip.offsetParent) return;   // no grip: a tab with a fixed layout (Maths)
    const cur = parseFloat(root.style.getPropertyValue('--dock-user-h')) || 0;
    if (cur > maxH()) apply(cur);
  });
}
