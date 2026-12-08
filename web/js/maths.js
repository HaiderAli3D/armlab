// maths.js - the Maths tab: a console around the 3D arm. Everything is on screen at once.
//   right    the joint cards, with a motor channel added to each (torque, strain, power)
//   left     Jacobian, freedom, tip position and matrix
//   bottom   master switches, power, pretend load, IK solver (this is the tab's panel in the dock)
//   middle   the arm itself, with the dials over it
//
// This file turns state frames into one object of numbers (derive), keeps the power history, places the
// instruments (maths-modules.js) and feeds the layers drawn on the arm (twin-maths.js). The maths itself
// is in kinematics.js and servo-model.js.
//
// The arm only moves from the pose buttons, the joint bars and the handle, the same ways as in Drive.
// The IK settings change how the blue handle solves (until the page is reloaded); a test target only
// moves the see-through arm.

import { h } from './icons.js';
import { edge, split } from './layout.js';
import { fk, gravityTorque, jacobian, manipulability, parseUrdf, pointing, poseToRad, IK_DEFAULTS } from './kinematics.js';
import { isLive, readArm, readJoint, stallNm } from './servo-model.js';
import { DECK, LEFT, gauges, strips } from './maths-modules.js';
import { followerGone } from './program.js';

const URDF_URL = './vendor/so101/so101_new_calib.urdf';
const LAYERS_KEY = 'armlab.mathsLayers';
const LAYERS_ON = ['axes', 'ellipsoid', 'strain'];
const PAINT_MS = 95;          // numbers change about 10 times a second: faster cannot be read
const SMOOTH_S = 0.25;        // measured values are averaged over about this long
const HISTORY_MS = 61000;
const GONE_MS = 1000;         // no frame for this long: the server is not answering
const PAUSED_MS = 500;        // frames come, but the arm's clock stands still (motor check, saving)
const DEG = Math.PI / 180;

const STATUS = {
  live: ['Live', 'Measured values come from the arm, many times a second.'],
  sim: ['Simulated', 'This arm is virtual, so its readings are made up. They act like a real arm but are not measured.'],
  paused: ['Paused', 'The arm is busy with its motors. Readings carry on in a moment.'],
  model: ['Model only', 'No follower arm plugged in. The sums use the folded rest pose; measured values show as --.'],
  none: ['No readings', 'The arm is not answering, so measured values are hidden. The sums use its last known pose.'],
  offline: ['Offline', 'Not connected to the ArmLab server.'],
};

export default async function init(ctx) {
  const mount = ctx.ui.mount.maths;
  const res = await fetch(URDF_URL);
  if (!res.ok) throw new Error(`arm model: HTTP ${res.status}`);
  const urdf = await res.text();

  // ---------------- shared with the instruments ----------------
  const m = {
    ctx,
    model: null,
    load: 0,                  // kg in the gripper, pretend
    ik: null,                 // last solve: { target, seed, result, base (with default settings) | null }
    history: [],              // { at: performance.now(), w: watts | null }
    energyJ: 0,
    best: 0,                  // best freedom to move since the page opened, %
    powerTop: 5,              // W, full scale of the power dial and chart
    layers: new Set(LAYERS_ON),   // what is drawn on the arm
    has3d: false,
    STATUS,
    name: (i) => ctx.config.joints?.[i]?.nick || `Joint ${i + 1}`,
    color: (i) => ctx.config.joints?.[i]?.color || '#888888',
    paint, syncOverlay,
  };

  // ---------------- readings ----------------
  let smooth = Array(6).fill(null);
  let vel = Array(6).fill(null);
  let lastFrame = -1e9, lastTick = -1e9, lastT = null, prevW = null;

  function sample(st, dt) {
    const live = isLive(st);
    const k = dt > 0 && dt < 1 ? 1 - Math.exp(-dt / SMOOTH_S) : 1;
    const raw = Array.from({ length: 6 }, (_, i) => (live ? readJoint(st.joints?.[i]) : null));
    smooth = raw.map((r, i) => {
      const s = smooth[i];
      if (!r || !s) return r;
      const mix = (a) => s[a] + (r[a] - s[a]) * k;
      return { ...r, torque: mix('torque'), amps: mix('amps'), watts: mix('watts') };
    });
    vel = raw.map((r, i) => (r ? st.joints[i].vel ?? null : null));
    const w = readArm(raw)?.watts ?? null;
    if (w != null && prevW != null && dt > 0 && dt <= PAUSED_MS / 1000) m.energyJ += (w + prevW) / 2 * dt;
    prevW = w;
    const now = performance.now(), last = m.history[m.history.length - 1];
    if (last && last.w != null && dt > PAUSED_MS / 1000) m.history.push({ at: last.at + 1, w: null });   // it was paused: a gap
    if (!last || now - last.at >= PAINT_MS || (last.w == null) !== (w == null)) {
      m.history.push({ at: now, w: readArm(smooth)?.watts ?? null });
      while (m.history.length && now - m.history[0].at > HISTORY_MS) m.history.shift();
    }
  }
  function gap() {
    smooth = Array(6).fill(null); vel = Array(6).fill(null);
    prevW = null; lastT = null;
    if (m.history.length) m.history.push({ at: performance.now(), w: null });
  }
  function reset() {          // another arm: its history starts from nothing
    gap();
    m.history.length = 0;
    m.energyJ = 0;
    m.best = 0;
    m.ik = null;
    stopPreview();
  }

  function status(st) {
    if (!ctx.ws.connected) return 'offline';
    const now = performance.now();
    if (!st || now - lastFrame > GONE_MS) return 'none';
    if (followerGone(st)) return 'model';
    if (!isLive(st)) return 'none';
    if (now - lastTick > PAUSED_MS) return 'paused';
    return st.sim || st.virtual ? 'sim' : 'live';
  }

  /** Everything the cards show, from the pose the 3D arm is in and the latest readings. */
  function derive() {
    const st = ctx.store.state;
    const kind = status(st);
    const on = kind === 'live' || kind === 'sim' || kind === 'paused';
    const q = poseToRad(m.model, ctx.twin.pose);
    const f = fk(m.model, q);
    const J = jacobian(f);
    const man = manipulability(J);
    if (on) m.best = Math.max(m.best, man.pct);
    const readings = on ? smooth : Array(6).fill(null);
    const own = gravityTorque(f);
    const tau = gravityTorque(f, m.load);
    const stall = tau.map((_, i) => stallNm(i, readings[i]?.volt));
    const share = tau.map((t, i) => Math.max(Math.abs(t), readings[i]?.torque || 0) / stall[i]);
    const speeds = on ? vel : Array(6).fill(null);
    const qd = speeds.slice(0, 5).map((v) => (v == null ? null : v * DEG));
    const tipSpeed = qd.includes(null) ? null
      : Math.hypot(...[0, 1, 2].map((r) => qd.reduce((s, v, i) => s + J[r][i] * v, 0)));
    return {
      st, kind, on, q, f, J, man, point: pointing(f.tip.R), own, tau, stall, share, readings, speeds, tipSpeed,
      arm: readArm(readings), limp: on && !st.torque,
    };
  }

  // ---------------- page ----------------
  try { const l = JSON.parse(localStorage.getItem(LAYERS_KEY)); if (Array.isArray(l)) m.layers = new Set(l); } catch { /* ignore */ }
  const open = () => ctx.ui.tab === 'maths';
  const app = document.getElementById('app'), rail = document.getElementById('rail');
  const left = h('section.lab.m-mth.m-mth-left', { 'aria-label': 'Motion maths' });
  const deck = h('div.m-mth.m-mth-deck');
  const hud = h('div.m-mth');
  mount.append(deck);
  app.append(left);
  document.getElementById('stage').append(hud);
  let units = [], channels = null;

  // Every edge can be dragged: the two slabs, and the borders between their instruments.
  const dock = document.getElementById('dock');
  const grip = (cls) => h(`div.grip.${cls}`, { title: 'Drag to resize (double-click: default size)', 'aria-hidden': 'true' });
  const labGrip = grip('grip-x.grip-lab'), deckGrip = grip('grip-y.grip-deck');
  app.append(labGrip);
  dock.append(deckGrip);
  edge(labGrip, { key: 'armlab.mathsLeftW', name: 'lab', axis: 'x', grow: 1, size: () => left.offsetWidth });
  edge(deckGrip, { key: 'armlab.mathsDeckH', name: 'deck', axis: 'y', grow: -1, size: () => dock.offsetHeight });
  const splitLeft = split(left, { key: 'armlab.mathsRows', axis: 'y', min: [90, 60, 60, 60], room: 520 });
  const splitDeck = split(deck, { key: 'armlab.mathsCols', axis: 'x', min: [160, 156, 192, 290] });

  function build() {          // on every hello: names, colours and settings can have changed
    m.model = parseUrdf(urdf, (ctx.config.joints || []).map((j) => j.dir));
    closeSheet();
    const L = LEFT.map((f) => f(m)), D = DECK.map((f) => f(m)), dials = gauges(m);
    left.replaceChildren(...L.map((u) => u.el));
    deck.replaceChildren(...D.map((u) => u.el));
    splitLeft();
    splitDeck();
    hud.replaceChildren(dials.el);
    if (channels) channels.attach(); else channels = strips(m, rail, document.querySelector('.insp-head-joints'));
    units = [...L, ...D, dials, channels];
    syncOverlay();
    paint();
  }

  // One explanation at a time, on a sheet over the 3D view ("?" on the instruments, and Specs).
  const sheetTitle = h('h2'), sheetBody = h('div.m-mth-sheetbody');
  const sheet = h('section.m-mth.m-mth-sheet', { hidden: true, role: 'dialog', tabindex: '-1' }, h('div.m-mth-sheethead', {}, sheetTitle, h('button.arms-x', { type: 'button', 'aria-label': 'Close', onclick: () => closeSheet() }, '\u00d7')), sheetBody);
  app.append(sheet);
  let opener = null;
  function closeSheet() {
    if (sheet.contains(document.activeElement)) opener?.focus();
    sheet.hidden = true;
    opener?.setAttribute('aria-expanded', 'false');
    opener = null;
  }
  m.explain = (title, nodes, button, wide = false) => {
    const again = button === opener;
    closeSheet();
    if (again) return;        // the same button puts it away
    opener = button;
    button.setAttribute('aria-expanded', 'true');
    sheetTitle.textContent = title;
    sheet.setAttribute('aria-label', title);
    sheetBody.replaceChildren(...nodes);
    sheetBody.scrollTop = 0;
    sheet.classList.toggle('is-wide', wide);
    sheet.hidden = false;
    sheet.focus();
  };
  ctx.keys.onKey('escape', () => closeSheet());      // Esc has already frozen the arm, as everywhere

  let lastPaint = 0, raf = 0;
  function paint() {
    lastPaint = performance.now();
    if (!open() || !m.model) return;
    const d = derive();
    for (const u of units) u.render(d);
    paintStrain(d);
  }
  function schedule() {
    if (!open() || raf || performance.now() - lastPaint < PAINT_MS) return;
    raf = requestAnimationFrame(() => { raf = 0; paint(); });
  }

  // ---------------- on the 3D arm ----------------
  // Loaded on its own: if it fails, the numbers still work.
  let overlay = null, heat = null;
  try {
    const mod = await import('./twin-maths.js');
    const ov = mod.createMathsOverlay();
    if (ctx.twin.addOverlay(ov)) { overlay = ov; heat = mod.heat; } else ov.dispose();
  } catch (err) { console.error('[maths] 3D layers failed', err); }
  m.has3d = !!overlay;
  m.toggleLayer = (id) => {
    if (!m.layers.delete(id)) m.layers.add(id);
    try { localStorage.setItem(LAYERS_KEY, JSON.stringify([...m.layers])); } catch { /* ignore */ }
    syncOverlay();
    paint();
  };

  function syncOverlay() {
    if (!overlay) return;
    overlay.group.visible = open() && !!m.model;
    if (!overlay.group.visible) { ctx.twin.setServoGlow(null); return; }
    const d = derive();
    overlay.set({
      model: m.model, colors: [0, 1, 2, 3, 4, 5].map(m.color), layers: m.layers, selected: ctx.keys.selected,
      tip: m.layers.has('axes'), load: m.load, strain: d.share,
      ik: m.ik ? { trace: m.ik.result.trace, target: m.ik.target } : null,
    });
    paintStrain(d);
  }
  function paintStrain(d) {
    if (!overlay) return;
    const on = m.layers.has('strain');
    if (on) overlay.set({ strain: d.share });
    ctx.twin.setServoGlow(on ? d.share.map(heat) : null);
  }

  // ---------------- IK: the handle and test targets ----------------
  let stopGhost = null, offIk = null;
  function stopPreview() { const s = stopGhost; stopGhost = null; s?.(); }
  ctx.twin.onDrag(() => stopPreview());      // dragging the arm or the handle takes the see-through arm over
  /** Show a solve on the see-through arm: its steps one by one (replay) or just where it ends. */
  m.previewSolve = (result, seed, replay) => {
    stopPreview();
    const kf = (q, t) => ({ pose: [...q, seed[4]], grip: seed[5], t });
    const end = result.q;
    const full = [...end, seed[4], seed[5]];
    if (replay && !matchMedia('(prefers-reduced-motion: reduce)').matches) {
      const steps = result.trace.slice(1), every = Math.ceil(steps.length / 12);
      const frames = steps.filter((_, i) => i % every === 0).map((s) => kf(s.q, 0.1));
      stopGhost = ctx.twin.previewKeyframes([...frames, kf(end, 0.1), kf(end, 3)], seed);
    } else stopGhost = ctx.twin.previewKeyframes([kf(end, 1)], full);
  };
  m.ikTuned = () => Object.entries(ctx.twin.ikParams).some(([k, v]) => v !== IK_DEFAULTS[k]);
  /** Solve for a target and show the result. mode: 'replay' | 'hold' | 'drag' (the drag has the ghost). */
  m.solve = (target, seed, mode, done = null) => {
    const result = done || ctx.twin.ikSolve(target, seed);
    if (!result) return;
    m.ik = { target, seed, result, base: m.ikTuned() ? ctx.twin.ikSolve(target, seed, IK_DEFAULTS) : null };
    // During a calibration the see-through arm belongs to Calibrate.
    if (mode !== 'drag' && !ctx.store.state?.cal) m.previewSolve(result, seed, mode === 'replay');
    syncOverlay();
    paint();
  };
  m.clearIk = () => { stopPreview(); m.ik = null; syncOverlay(); paint(); };
  function listenIk() {       // the solver only records its steps while somebody listens
    const want = open();
    if (want && !offIk) {
      offIk = ctx.twin.onIk((r) => {
        const pose = ctx.twin.pose;
        m.solve(r.target, [...r.trace[0].q, pose[4], pose[5]], 'drag', r);
      });
    } else if (!want && offIk) { offIk(); offIk = null; }
  }

  // ---------------- events ----------------
  let wasBad = false;
  ctx.store.on('state', (st) => {
    lastFrame = performance.now();
    const bad = st.state === 'FAULT' || st.state === 'DISCONNECTED' || !!st.alerts?.length;
    if (bad && !wasBad) closeSheet();         // a fault has just begun: its banner must be seen
    wasBad = bad;
    if (st.t !== lastT) {
      const dt = lastT == null ? 0 : st.t - lastT;
      lastT = st.t;
      lastTick = lastFrame;
      sample(st, dt);
    }
    if (st.cal && stopGhost) m.clearIk();     // Calibrate shows its own pose on the see-through arm
    schedule();
  });
  ctx.store.on('pair', () => { reset(); channels.attach(); syncOverlay(); paint(); });   // joints.js has just made new cards
  ctx.store.on('connection', (up) => { if (!up) { gap(); stopPreview(); paint(); } });
  let serial = ctx.store.hello?.follower?.usb_serial;
  let virtual = !!ctx.store.hello?.virtual;
  ctx.store.on('hello', (msg) => {
    const s = msg.follower?.usb_serial;
    if (!!msg.virtual !== virtual) { virtual = !!msg.virtual; reset(); }
    if (s && s !== serial) { serial = s; reset(); }     // no serial = unplugged: it may be the same arm again
    build();
  });
  ctx.keys.onSelect(() => { syncOverlay(); paint(); });

  let timer = 0, wasOpen = false;
  function onTab() {
    const now = open();
    listenIk();
    if (!now) { stopPreview(); closeSheet(); m.ik = null; }
    syncOverlay();
    clearInterval(timer);
    if (now) timer = setInterval(() => { if (performance.now() - lastPaint > 400) paint(); }, 500);   // notices missing frames
    if (wasOpen && !now && m.ikTuned()) ctx.ui.toast('The blue handle still uses your IK settings', 'info');
    wasOpen = now;
    paint();
  }
  ctx.ui.onTab(onTab);
  build();
  onTab();
}
