// main.js - boots ArmLab: builds the shared ctx and initialises every module.
//
// ctx = { config, ws, store, twin, sound, keys, ui, pair, selectPair }  (see PROTOCOL.md)
// store events: 'state' (every state frame), 'event' (server events), 'hello' (config/tricks/
// calibration (re)loaded, e.g. after a reconnect or an arm switch), 'connection' (bool),
// 'pair' (pair id: the page now controls another arm; store.state is null until its first frame).
// Mode modules are imported dynamically so one broken module cannot take down the app.

import { createWS, currentPair, setCurrentPair } from './ws.js';
import { createSound } from './sound.js';
import { createKeys } from './keys.js';
import { createUI } from './ui.js';
import { createTwin, createNullTwin } from './twin.js';
import initJoints, { rawToUser } from './joints.js';
import { createArmsPopover, isVirtual } from './arms.js';
import { initWebcam } from './webcam.js';
import { PROGRAM_TEXT, followerGone, programDrives } from './program.js';

// Fallback used until (or if never) the server's hello frame arrives. Mirrors config.json.
const DEFAULT_CONFIG = {
  speed_default_pct: 100, speed_max_pct: 100,
  load_warn_pct: 50, load_crit_pct: 75, soft_margin_frac: 0.03,
  rest_pose: { pose: [4, -70, 88, 36, 0], grip: 5 },
  ready_pose: { pose: [0, -15, 15, 0, 0], grip: 30 },
  joints: [
    { id: 1, name: 'shoulder_pan', nick: 'Base rotation', color: '#D7826A', keys: ['q', 'a'], dir: 1, urdf_joint: 'shoulder_pan', full_turn: false },
    { id: 2, name: 'shoulder_lift', nick: 'Shoulder lift', color: '#D4A54E', keys: ['w', 's'], dir: 1, urdf_joint: 'shoulder_lift', full_turn: false },
    { id: 3, name: 'elbow_flex', nick: 'Elbow', color: '#BDB66A', keys: ['e', 'd'], dir: 1, urdf_joint: 'elbow_flex', full_turn: false },
    { id: 4, name: 'wrist_flex', nick: 'Wrist flex', color: '#4FA88A', keys: ['r', 'f'], dir: 1, urdf_joint: 'wrist_flex', full_turn: false },
    { id: 5, name: 'wrist_roll', nick: 'Wrist roll', color: '#6AA6D6', keys: ['t', 'g'], dir: 1, urdf_joint: 'wrist_roll', full_turn: true },
    { id: 6, name: 'gripper', nick: 'Gripper', color: '#B48BB8', keys: ['y', 'h'], dir: 1, urdf_joint: 'gripper', full_turn: false },
  ],
};

const HELLO_WAIT_MS = 1500;
const MODES = ['drive', 'tricks', 'teach', 'record', 'calibrate', 'motors', 'maths', 'gamepad'];

function createEmitter() {
  const map = new Map();
  return {
    on(type, fn) {
      if (!map.has(type)) map.set(type, new Set());
      map.get(type).add(fn);
      return () => map.get(type)?.delete(fn);
    },
    emit(type, payload) {
      for (const fn of [...(map.get(type) || [])]) {
        try { fn(payload); } catch (err) { console.error(`[store] "${type}" listener failed`, err); }
      }
    },
  };
}

/** Replace an object's/array's contents in place so references held by modules stay valid. */
function replaceContents(target, src) {
  if (Array.isArray(target)) { target.length = 0; target.push(...(src || [])); return; }
  for (const k of Object.keys(target)) delete target[k];
  Object.assign(target, src || {});
}

async function boot() {
  const config = structuredClone(DEFAULT_CONFIG);
  const ctx = { config };

  ctx.sound = createSound();
  ctx.ui = createUI(ctx);
  ctx.ui.mount.rail = document.getElementById('rail');
  ctx.ws = createWS();

  // ---------------- store ----------------
  const em = createEmitter();
  let state = null;
  let hello = null;
  const store = {
    get state() { return state; },
    get hello() { return hello; },
    get connected() { return ctx.ws.connected; },
    on: em.on,
    tricks: [],
    calibration: [],
    leaderCalibration: [],   // hello.leader_calibration ([] without a leader)
  };
  ctx.store = store;
  ctx.pair = currentPair();

  // ---------------- which arm this page controls ----------------
  // All arms are drawn in the 3D view; clicking one (or its pill) selects it. The switch is
  // live: the server sends the new pair's hello and from then on its state frames.
  let pickedPair = null;   // the pair the user chose by hand in this page: never auto-switch away
  let switching = null;    // the select_pair request in flight
  function adoptPair(pair) {
    if (pair === ctx.pair) return;
    ctx.pair = pair;
    setCurrentPair(pair);
    ctx.dragTarget = null;
    state = null;
    ctx.ui.onPair?.(pair);
    em.emit('pair', pair);
  }
  ctx.selectPair = async (pair, { auto = false } = {}) => {
    if (pair !== 'A' && pair !== 'B') return false;
    while (switching) { try { await switching; } catch { /* that switch reported itself */ } }
    if (!auto) pickedPair = pair;
    if (pair === ctx.pair) return true;
    ctx.keys?.stopAllJog?.();   // a key held during the switch must not jog the other arm
    const req = ctx.ws.request({ cmd: 'select_pair', pair });
    switching = req;
    try {
      await req;
      adoptPair(pair);          // usually done already: the new pair's hello comes before the reply
      return true;
    } catch (err) {
      if (!auto) ctx.ui.toast(`Could not switch to arm ${pair}: ${err?.message || err}`, 'warn');
      return false;
    } finally {
      if (switching === req) switching = null;
    }
  };
  ctx.pairPicked = () => pickedPair;
  ctx.arms = createArmsPopover(ctx, [document.getElementById('conn'), document.getElementById('leaderChip')]);

  let gotHello;
  const helloPromise = new Promise((res) => { gotHello = res; });
  ctx.ws.on('hello', (msg) => {
    // A hello of another pair is where the frames change over (the answer to select_pair).
    if (msg.pair === 'A' || msg.pair === 'B') adoptPair(msg.pair);
    hello = msg;
    if (msg.config) {
      replaceContents(config, { ...DEFAULT_CONFIG, ...msg.config });
      if (!Array.isArray(config.joints) || config.joints.length !== 6) config.joints = structuredClone(DEFAULT_CONFIG.joints);
    }
    replaceContents(store.tricks, msg.tricks);
    replaceContents(store.calibration, msg.calibration);
    replaceContents(store.leaderCalibration, msg.leader_calibration);
    ctx.ui.setConnection(true, msg);
    applyJointColors(config);
    ctx.twin?.retint();
    em.emit('hello', msg);
    gotHello(msg);
  });
  ctx.ws.on('open', () => em.emit('connection', true));
  ctx.ws.on('close', () => {
    state = null;
    ctx.ui.setConnection(false);
    em.emit('connection', false);
  });
  ctx.ws.on('state', (msg) => {
    if ((msg.pair === 'A' || msg.pair === 'B') && msg.pair !== ctx.pair) adoptPair(msg.pair);
    // A server started before state.arms existed (it only needs a restart): build the arm list
    // from state.pairs, so both arms still show and can be picked (the other one is not posed).
    if (!Array.isArray(msg.arms) && Array.isArray(msg.pairs)) {
      msg.arms = msg.pairs.map((p) => ({
        pair: p.id, present: !!p.follower && p.follower !== 'ABSENT', state: p.follower,
        torque: false, joints: null, leader: null,
        teleop: !!p.teleop, playing: p.playing || null, idle: !!p.idle,
      }));
    }
    state = msg;
    em.emit('state', msg);
  });
  ctx.ws.on('event', (msg) => em.emit('event', msg));
  ctx.ws.on('ik', (msg) => { if (msg.script) ctx.twin?.showIkTarget?.(msg.xyz, msg.ok); });

  ctx.ui.setConnection(false);
  applyJointColors(config);

  // ---------------- twin (renders immediately at the default pose) ----------------
  try {
    ctx.twin = createTwin(document.getElementById('twin'), config);
    ctx.twin.ready
      .then(() => ctx.ui.setLoading(false))
      .catch((err) => {
        console.error(err);
        ctx.ui.setLoading(false);
        ctx.ui.toast('3D model failed to load (controls still work)', 'error');
      });
  } catch (err) {
    console.error('[twin] WebGL unavailable', err);
    ctx.twinError = String(err?.message || err);      // the desktop app writes it to its log
    ctx.twin = createNullTwin();
    ctx.ui.setLoading(false);
    ctx.ui.toast('3D view unavailable on this computer', 'warn');
  }

  ctx.keys = createKeys(ctx);

  // Give the server a moment to say hello so modules start with the real config.
  await Promise.race([helloPromise, new Promise((r) => setTimeout(r, HELLO_WAIT_MS))]);
  if (!hello) await tryFetchConfig(ctx, config, store);

  // ---------------- app-level wiring ----------------
  wireStateToTwin(ctx);
  wireTwinDrag(ctx);
  wireAutoPair(ctx);
  wireEvents(ctx);
  store.on('state', (st) => ctx.ui.render(st));

  // ---------------- modules ----------------
  try { ctx.webcam = initWebcam(ctx); } catch (err) { console.error(err); }
  try { initJoints(ctx); } catch (err) { console.error(err); ctx.ui.toast('Joint panel failed to start', 'error'); }
  for (const name of MODES) {
    try {
      const mod = await import(`./${name}.js`);
      // init may be sync or async; an async failure is reported without blocking the others.
      Promise.resolve(mod.default(ctx)).catch((err) => {
        console.error(`[main] ${name}.js init failed`, err);
        ctx.ui.toast(`${name} panel hit an error`, 'error');
      });
    } catch (err) {
      console.error(`[main] module ${name}.js failed`, err);
      if (name !== 'gamepad') {
        ctx.ui.toast(`${name[0].toUpperCase()}${name.slice(1)} panel failed to load`, 'error');
        const m = ctx.ui.mount[name];
        if (m && !m.childElementCount) m.innerHTML = `<div class="panel-empty">The ${name} panel could not be loaded. See the browser console.</div>`;
      }
    }
  }

  // If hello arrived during the init above, modules already saw store contents; nothing to do.
  if (state) ctx.ui.render(state);
  window.armlab = ctx; // handy for facilitators/debugging in the console
}

/** Expose joint colours as CSS tokens --j1..--j6 (used by the rail and the mode panels). */
function applyJointColors(config) {
  (config.joints || []).forEach((j, i) => {
    if (j.color) document.documentElement.style.setProperty(`--j${i + 1}`, j.color);
  });
}

// When served by the real backend, /api/config gives config + tricks even before the socket is up.
async function tryFetchConfig(ctx, config, store) {
  try {
    const r = await fetch('/api/config', { cache: 'no-store' });
    if (!r.ok) return;
    const data = await r.json();
    const cfg = data.config || data;
    if (cfg && Array.isArray(cfg.joints)) replaceContents(config, { ...DEFAULT_CONFIG, ...cfg });
    if (Array.isArray(data.tricks)) replaceContents(store.tricks, data.tricks);
    applyJointColors(config);
  } catch { /* static hosting / server down: keep defaults */ }
}

// Nothing plugged into the selected pair's follower but another pair has one: control that one.
// Only when that has been true for a while (boards are briefly unattached during a role
// change), and never away from an arm the user picked by hand in this page.
function wireAutoPair(ctx) {
  let emptySince = 0;
  ctx.store.on('state', (st) => {
    const arms = Array.isArray(st.arms) ? st.arms : [];
    const other = arms.find((a) => a.pair !== ctx.pair && a.present);
    const now = performance.now();
    // Only when NOTHING of this pair is plugged in (no follower and no leader): a follower
    // whose cable is being reseated keeps the selection.
    const mine = (Array.isArray(st.pairs) ? st.pairs : []).find((p) => p.id === ctx.pair);
    const empty = !!mine && (mine.boards || 0) === 0 && !!other;
    if (!empty || ctx.pairPicked() === ctx.pair || now < (ctx.quietBoardsUntil || 0)) emptySince = 0;
    else if (!emptySince) emptySince = now;
    else if (now - emptySince > 2500) {
      emptySince = 0;
      ctx.selectPair(other.pair, { auto: true }).then((ok) => { if (ok) ctx.ui.toast(`Now controlling arm ${other.pair}`, 'info'); });
    }
  });
  ctx.store.on('pair', () => { emptySince = 0; });
  ctx.store.on('connection', () => { emptySince = 0; });
}

// Live pose -> twin; target pose -> ghost (only when the target is meaningfully away).
// Every pair's follower is drawn (setArms); the pose / ghost calls concern the selected pair.
function wireStateToTwin(ctx) {
  let ghostOn = false;
  let arms = null;           // last state.arms, to re-mark the selection at once on a switch
  ctx.twin.onPick?.((p) => ctx.selectPair(p));   // click / tap on another arm in the 3D view
  ctx.store.on('pair', (pair) => {
    if (ghostOn) { ghostOn = false; ctx.twin.showGhost(false); }
    if (arms) ctx.twin.setArms?.(arms, pair);
  });
  ctx.store.on('state', (st) => {
    if (Array.isArray(st.arms)) { arms = st.arms; ctx.twin.setArms?.(arms, ctx.pair); }
    ctx.twin.setCalibration?.(followerGone(st) ? null : st.joints, st.leader?.joints);
    // No follower plugged in: its faint twin rests folded (rest pose); the leader stays live.
    if (followerGone(st)) {
      const rp = ctx.config.rest_pose || {};
      if (Array.isArray(rp.pose)) ctx.twin.setPose([...rp.pose.slice(0, 5), rp.grip ?? 0], 'live');
      if (ghostOn) { ghostOn = false; ctx.twin.showGhost(false); }
      const lj0 = st.leader?.joints;
      if (Array.isArray(lj0) && lj0.length === 6) ctx.twin.setLeaderPose?.(lj0.map((j) => j.pos));
      return;
    }
    const js = st.joints || [];
    if (js.length !== 6) return;
    ctx.twin.setPose(js.map((j) => j.pos), 'live');
    ctx.twin.setLocked?.(js.map((j) => !!j.locked));
    const gripped = !!st.grip?.on;
    ctx.twin.setGripped?.(gripped);
    // ctx.dragTarget (set by joints.js while a range bar is dragged) wins over the server target.
    // A gripped gripper rests where the object stops it: its ghost jaw follows the live one.
    const drag = ctx.dragTarget;
    const tgt = js.map((j, i) => (gripped && i === 5 ? j.pos : drag?.[i] ?? (j.target == null ? j.pos : j.target)));
    const far = js.some((j, i) => Math.abs(tgt[i] - j.pos) > (i === 5 ? 4 : 2.5)) && (!!st.torque || !!drag) && st.state !== 'TELEOP';  // in TELEOP the leader twin shows the intent
    ctx.twin.setPose(tgt, 'ghost');
    if (far !== ghostOn) { ghostOn = far; ctx.twin.showGhost(far); }
    // Leader twin: the leader's own pose (its visibility is driven by ui.js).
    const lj = st.leader?.joints;
    if (Array.isArray(lj) && lj.length === 6) ctx.twin.setLeaderPose?.(lj.map((j) => j.pos));
  });
  ctx.store.on('connection', (up) => {
    if (!up && ghostOn) { ghostOn = false; ctx.twin.showGhost(false); }
  });
}

// Dragging a joint or the IK handle in the 3D view -> set_target (same path as the range bars:
// 50 ms throttle with a trailing final send; ctx.dragTarget shows it on the ghost meanwhile).
function wireTwinDrag(ctx) {
  const SEND_MS = 50;
  let lastSend = 0;
  let pending = null;
  let st = null;
  let warned = false;
  const send = (pose) => {
    clearTimeout(pending);
    pending = null;
    lastSend = performance.now();
    ctx.ws.send({ cmd: 'set_target', pose: pose.map((v) => (v == null ? null : Math.round(v * 10) / 10)) });
  };
  ctx.twin.onDrag?.(({ pose, final }) => {
    if (st && (st.state === 'TELEOP' || st.state === 'ABSENT')) {
      if (!warned) { warned = true; ctx.ui.toast(st.state === 'TELEOP' ? 'Stop teleop to drag the arm' : programDrives(st) ? PROGRAM_TEXT : 'No follower arm plugged in', 'warn'); }
      ctx.dragTarget = null;
      return;
    }
    ctx.dragTarget = final ? null : pose;
    if (final) { send(pose); warned = false; return; }
    const wait = SEND_MS - (performance.now() - lastSend);
    if (wait <= 0) send(pose);
    else { clearTimeout(pending); pending = setTimeout(() => send(pose), wait); }
  });
  ctx.store.on('pair', () => {
    clearTimeout(pending);
    pending = null;
    ctx.twin.cancelDrag?.();
    ctx.dragTarget = null;
  });
  ctx.store.on('state', (s) => {
    st = s;
    // Without a follower the frame has no real ranges (0..4095): use the model's own.
    if (followerGone(s)) { ctx.twin.setLimits?.(null); return; }
    const js = s.joints;
    if (!Array.isArray(js) || js.length !== 6) return;
    ctx.twin.setLimits?.(js.map((j, i) => {
      const lo = j.soft_min ?? j.min, hi = j.soft_max ?? j.max;
      if (lo == null || hi == null || j.min == null || j.max == null) return null;
      return [rawToUser(i, lo, j.min, j.max), rawToUser(i, hi, j.min, j.max)];
    }));
  });
}

// Server events -> sounds + toasts.
function wireEvents(ctx) {
  const { ui, sound } = ctx;
  let lastBoardAt = 0;   // a board toast just said it: skip the matching "Leader connected"
  const boardAt = {};    // role -> time of its last board event (a flapping cable: one toast)
  ctx.store.on('event', (ev) => {
    const msg = ev.msg || '';
    switch (ev.kind) {
      case 'freeze': if (msg) ui.toast(msg, 'warn'); break;   // the local FREEZE path already bonked
      case 'relax': break;
      case 'armed':
        sound.blip(true);
        // Auto-arm is routine, but joints that drooped out of range while relaxed are eased back
        // in by the server: say so, otherwise that slow fold-up looks like a trick (e.g. Rest)
        // starting by itself after a jog key.
        if (ev.data?.moves?.length) ui.toast(`Arming: moving ${ev.data.moves.length} joint${ev.data.moves.length > 1 ? 's' : ''} back into range`, 'info');
        break;
      case 'fault':
        // "Motors need numbering" is not an emergency: no alarm, the banner points to the Motors tab.
        if (ev.data?.setup) { if (ui.tab !== 'motors') { sound.bonk(0.3); ui.toast(msg || 'Arm motors need numbering', 'warn'); } break; }
        sound.alarm(); ui.toast(msg || 'Arm fault', 'error'); break;
      case 'alarm': sound.alarm(); ui.toast(msg || 'Safety stop', 'error'); break;
      case 'limit': sound.bonk(0.35); break;   // soft-limit: quiet thud only, no toast
      case 'trick_done': sound.chime(); break;
      case 'saved':
        if (ev.data?.renamed) break;
        sound.chime();
        if (msg && !ev.data?.recorded) ui.toast(msg, 'ok');    // a recording: record.js shows it
        break;
      case 'record': ui.toast(msg, 'error'); break;            // it could not be saved (yet)
      case 'cal_step': break; // calibrate.js shows these
      case 'teleop':
        // Starting / stopping is already obvious from the button; only say why it ended
        // when something else ended it.
        if (!ev.data?.active && ['fault', 'calibrate'].includes(ev.data?.reason)) ui.toast(msg || 'Leader released', 'warn');
        break;
      case 'motors':
        // motors.js plays the chime and shows the step; only toast when that tab is not open.
        if (ui.tab !== 'motors' && msg) ui.toast(msg, ev.data?.phase === 'error' ? 'warn' : 'ok');
        break;
      case 'board': {
        // USB board plugged in / unplugged (the watcher found it by itself).
        const d = ev.data || {};
        const arrived = d.event === 'arrived';
        lastBoardAt = performance.now();
        // A role change from the Arms popover re-attaches boards: arms.js says it in one toast.
        if (performance.now() < (ctx.quietBoardsUntil || 0)) break;
        const who = d.role === 'follower' ? 'Follower arm' : d.role === 'leader' ? 'Leader arm' : 'Arm board';
        const role = `${d.role || 'unknown'}${d.pair && d.pair !== 'A' ? d.pair : ''}`;
        const flapping = performance.now() - (boardAt[role] ?? -1e9) < 2000;
        boardAt[role] = performance.now();
        if (!flapping) { if (arrived) sound.blip(true); else sound.blip(); }
        ui.toast(msg || `${who} ${arrived ? 'plugged in' : 'unplugged'}`,
          d.role === 'unknown' || !d.role ? 'warn' : arrived ? 'ok' : 'info', { key: `board-${role}` });
        break;
      }
      case 'leader':
        if (ev.data?.setup) { if (ui.tab !== 'motors') { sound.bonk(0.3); ui.toast(msg || 'Leader motors need numbering', 'warn'); } break; }
        if (performance.now() - lastBoardAt < 2500 || performance.now() < (ctx.quietBoardsUntil || 0)) break;
        if (ev.data?.connected && isVirtual(ctx.store.state, 'leader')) break;   // chosen in the Arms popover
        if (ev.data?.connected) { sound.blip(true); ui.toast(msg || 'Leader connected', 'ok'); }
        else { sound.bonk(0.3); ui.toast(msg || 'Lost contact with the leader', 'warn'); }
        break;
      case 'program':
        sound.blip(!!ev.data?.driving);
        ui.toast(msg, 'info', { key: 'program' });
        break;
      case 'script':
        // Scripts paused / resumed: the banner says it for this arm; a toast for the other one.
        if (ev.data?.hold && ev.data?.pair !== ctx.pair) ui.toast(`Arm ${ev.data.pair}: ${msg}`, 'warn', { key: 'script' });
        break;
      default: if (msg) ui.toast(msg, 'info');
    }
  });
}

boot().catch((err) => {
  console.error('[main] boot failed', err);
  document.body.insertAdjacentHTML('beforeend',
    `<div class="fatal">ArmLab failed to start: ${String(err?.message || err).replace(/</g, '&lt;')}</div>`);
});
