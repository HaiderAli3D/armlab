// ui.js - app shell: top bar, stage overlays, dock tabs, toasts, confirm dialog, help, show layout.
//
// createUI(ctx) returns the `ctx.ui` object:
//   toast(msg, kind = 'info'|'ok'|'warn'|'error')
//   confirm(title, html) -> Promise<bool>
//   mount: { drive, tricks, teach, calibrate, motors, maths }   DOM containers for the mode modules
//   selectTab(name), onTab(fn) -> unsub, tab (current name), cycleTab(+1|-1)
//   plus internals used by main.js / keys.js: render(state), setConnection(bool, hello),
//   flashFreeze(), nudgeSpeed(d), toggleShow(), toggleHelp(), syncMute(), modalOpen,
//   onPair(pair) (main.js: the page now controls another arm).
// The stage overlay #armTabs has one pill per arm; clicking a pill (or the arm itself in the
// 3D view) selects the arm this page controls (ctx.selectPair).

import { leaderOf, hasLeader, isTeleop, teleopLabel, toggleTeleop } from './leader.js';
import { followerAbsent, boardsOf, boardNeedsAttention, isVirtual } from './arms.js';
import { PROGRAM_TEXT, disconnectProgram, followerGone, programDrives } from './program.js';
import { createScriptBadge, resumeScripts, scriptsHeld, scriptsOf } from './scripts.js';

const TABS = ['drive', 'tricks', 'teach', 'calibrate', 'motors', 'maths'];
const TAB_KEY = 'armlab.tab';
const SHOW_KEY = 'armlab.show';
const LEADER_TWIN_KEY = 'armlab.leaderTwin';
const PICK_HINT_KEY = 'armlab.pickHint';

const STATE_LABEL = {
  RELAXED: 'Relaxed', HOLDING: 'Holding', MOVING: 'Moving', PLAYING: 'Playing',
  TEACH: 'Teach', TELEOP: 'Teleop', CALIBRATING: 'Calibrating', FAULT: 'Fault', DISCONNECTED: 'No arm',
  CONNECTING: 'Connecting', NEEDS_SETUP: 'Needs setup', MOTOR_SETUP: 'Motor setup', ABSENT: 'No follower', PROGRAM: 'Program',
};

const $ = (id) => document.getElementById(id);

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

export function createUI(ctx) {
  const tabFns = new Set();
  let tab = 'drive';
  let modalOpen = false;
  let lastState = null;
  let speedTouchedAt = 0;
  let speedSendTimer = null;
  let dismissedAlerts = '';

  // ---------------- toasts ----------------
  const toastsEl = $('toasts');
  // opts.key: a toast with the same key that is still showing is updated in place (no stacking).
  const keyed = new Map();
  function toast(msg, kind = 'info', opts = {}) {
    const ttl = kind === 'error' ? 6000 : kind === 'warn' ? 4500 : 2800;
    const old = opts.key ? keyed.get(opts.key) : null;
    if (old && old.el.isConnected) {
      old.el.className = `toast toast-${kind} in`;
      old.el.textContent = msg;
      clearTimeout(old.timer);
      old.timer = setTimeout(() => hide(old.el, opts.key), ttl);
      return;
    }
    const el = document.createElement('div');
    el.className = `toast toast-${kind}`;
    el.textContent = msg;
    toastsEl.appendChild(el);
    while (toastsEl.children.length > 4) toastsEl.firstChild.remove();
    requestAnimationFrame(() => el.classList.add('in'));
    const timer = setTimeout(() => hide(el, opts.key), ttl);
    if (opts.key) keyed.set(opts.key, { el, timer });
  }
  function hide(el, key) {
    el.classList.remove('in');
    setTimeout(() => el.remove(), 300);
    if (key && keyed.get(key)?.el === el) keyed.delete(key);
  }

  // ---------------- confirm dialog ----------------
  const modal = $('modal');
  let modalResolve = null;
  function closeModal(result) {
    if (!modalResolve) return;
    modal.hidden = true;
    modalOpen = false;
    const r = modalResolve;
    modalResolve = null;
    r(result);
  }
  function confirm(title, html = '', { ok = 'Confirm', cancel = 'Cancel', danger = false } = {}) {
    if (modalResolve) closeModal(false);
    $('modalTitle').textContent = title;
    $('modalBody').innerHTML = html;
    $('modalOk').textContent = ok;
    $('modalCancel').textContent = cancel;
    $('modalOk').classList.toggle('btn-danger', danger);
    modal.hidden = false;
    modalOpen = true;
    setTimeout(() => $('modalOk').focus(), 30);
    return new Promise((res) => { modalResolve = res; });
  }
  $('modalOk').addEventListener('click', () => closeModal(true));
  $('modalCancel').addEventListener('click', () => closeModal(false));
  modal.addEventListener('pointerdown', (e) => { if (e.target === modal) closeModal(false); });
  window.addEventListener('keydown', (e) => {
    if (!modalOpen) return;
    if (e.key === 'Escape') closeModal(false);          // keys.js also sends FREEZE on Esc
    else if (e.key === 'Enter' && document.activeElement?.id !== 'modalCancel') { e.preventDefault(); closeModal(true); }
  });

  // ---------------- help overlay ----------------
  const help = $('help');
  function fillHelp() {
    const ul = $('helpJog');
    ul.innerHTML = '';
    (ctx.config?.joints || []).forEach((j, i) => {
      const li = document.createElement('li');
      const k = (j.keys || ['?', '?']).map((x) => `<kbd>${escapeHtml(String(x).toUpperCase())}</kbd>`).join(' ');
      li.innerHTML = `${k}<span><i class="sw" style="background:${escapeHtml(j.color)}"></i>${i + 1}. ${escapeHtml(j.nick || j.name)}</span>`;
      ul.appendChild(li);
    });
  }
  function toggleHelp(force) {
    const open = force ?? help.hidden;
    if (open) fillHelp();
    help.hidden = !open;
    modalOpen = open || !!modalResolve;
  }
  $('helpBtn').addEventListener('click', () => toggleHelp(true));
  $('helpClose').addEventListener('click', () => toggleHelp(false));
  help.addEventListener('pointerdown', (e) => { if (e.target === help) toggleHelp(false); });
  window.addEventListener('keydown', (e) => {
    if (help.hidden) return;
    if (e.key === 'F1' || e.key === '?') {
      // Stop keys.js from re-opening it; Esc is left to propagate so it still sends FREEZE.
      e.preventDefault();
      e.stopImmediatePropagation();
      toggleHelp(false);
    } else if (e.key === 'Escape') toggleHelp(false);
  }, true);

  // ---------------- tabs ----------------
  const mount = {};
  for (const t of TABS) mount[t] = $(`mount-${t}`);
  function selectTab(name) {
    if (!TABS.includes(name)) return;
    tab = name;
    document.querySelectorAll('.tab').forEach((b) => b.setAttribute('aria-selected', String(b.dataset.tab === name)));
    for (const t of TABS) mount[t].hidden = t !== name;
    document.body.dataset.tab = name;
    try { localStorage.setItem(TAB_KEY, name); } catch { /* ignore */ }
    for (const fn of tabFns) { try { fn(name); } catch (e) { console.error(e); } }
    if (lastState) renderBanner(lastState);   // the motor-setup banner hides on the Motors tab
  }
  function cycleTab(d = 1) {
    const i = TABS.indexOf(tab);
    selectTab(TABS[(i + d + TABS.length) % TABS.length]);
  }
  document.querySelectorAll('.tab').forEach((b) => b.addEventListener('click', () => selectTab(b.dataset.tab)));

  // Friendly empty state for the follower-only panels while no follower is plugged in
  // (CSS shows it and hides the panel's own content under body.follower-absent).
  const EMPTY_COPY = {
    drive: 'Driving moves the follower arm.',
    tricks: 'Tricks are played on the follower arm.',
    teach: 'Teach records movements of the follower arm.',
  };
  for (const t of Object.keys(EMPTY_COPY)) {
    const el = document.createElement('div');
    el.className = 'absent-empty';
    el.innerHTML = `<svg class="ic"><use href="#i-plug"/></svg><div><b>Plug in the follower arm</b>`
      + `<span>${EMPTY_COPY[t]} Plug in its USB cable and 12 V power; it appears by itself. No arm? Click Follower at the top and choose Virtual.</span></div>`
      + `<div class="absent-empty-actions"><button class="btn btn-small btn-ghost" data-go="motors">Motors tab</button>`
      + `<button class="btn btn-small btn-ghost" data-go="calibrate">Calibrate</button></div>`;
    el.addEventListener('click', (e) => {
      const go = e.target.closest('[data-go]')?.dataset.go;
      if (go) selectTab(go);
    });
    mount[t].prepend(el);
    const prog = document.createElement('div');
    prog.className = 'absent-empty program-empty';
    prog.innerHTML = `<svg class="ic"><use href="#i-plug"/></svg><div><b>A program is driving the arm</b>`
      + `<span>These controls are back when it closes its port.</span></div>`
      + `<div class="absent-empty-actions"><button class="btn btn-small">Disconnect program</button></div>`;
    prog.querySelector('button').addEventListener('click', () => disconnectProgram(ctx));
    mount[t].prepend(prog);
  }

  // ---------------- show layout ----------------
  function toggleShow(force) {
    const on = force ?? !document.body.classList.contains('show');
    document.body.classList.toggle('show', on);
    $('showBtn').classList.toggle('on', on);
    try { localStorage.setItem(SHOW_KEY, on ? '1' : '0'); } catch { /* ignore */ }
  }
  $('showBtn').addEventListener('click', () => toggleShow());

  // ---------------- mute ----------------
  function syncMute() {
    const m = ctx.sound?.muted;
    $('muteBtn').querySelector('use').setAttribute('href', m ? '#i-mute' : '#i-sound');
    $('muteBtn').classList.toggle('on', !!m);
  }
  $('muteBtn').addEventListener('click', () => { ctx.sound.toggleMute(); syncMute(); });

  // ---------------- speed ----------------
  const speed = $('speed');
  const speedOut = $('speedOut');
  function paintSpeed(v) {
    speedOut.textContent = `${v}%`;
    speed.style.setProperty('--fill', `${((v - 10) / 90) * 100}%`);
  }
  function setSpeed(v, send = true) {
    v = Math.max(10, Math.min(Number(ctx.config?.speed_max_pct) || 100, Math.round(v / 5) * 5));
    speed.value = v;
    paintSpeed(v);
    speedTouchedAt = performance.now();
    if (send) {
      clearTimeout(speedSendTimer); // throttle while dragging the slider
      speedSendTimer = setTimeout(() => ctx.ws.send({ cmd: 'speed', pct: v }), 60);
    }
  }
  speed.addEventListener('input', () => setSpeed(Number(speed.value)));
  function nudgeSpeed(d) { setSpeed(Number(speed.value) + d); ctx.sound?.blip(); }

  // ---------------- FREEZE / RELAX / ARM ----------------
  const flash = $('freezeFlash');
  function flashFreeze() {
    flash.classList.remove('go');
    void flash.offsetWidth; // restart the CSS animation
    flash.classList.add('go');
    ctx.sound?.bonk();
    const driven = (lastState?.arms || []).filter((a) => a.program).map((a) => a.pair);
    if (driven.includes(ctx.pair)) toast('FREEZE does not stop your program. Use Disconnect program.', 'info', { key: 'program' });
    else if (driven.length) toast(`FREEZE does not stop the program on arm ${driven[0]}. Select that arm, then Disconnect program.`, 'info', { key: 'program' });
  }
  $('freezeBtn').addEventListener('click', () => {
    ctx.keys?.stopAllJog?.();
    ctx.ws.send({ cmd: 'freeze', all: true });
    flashFreeze();
  });

  // RELAX: one click, motors go limp.
  const relaxBtn = $('relaxBtn');
  function relax() {
    ctx.keys?.stopAllJog?.();
    relaxBtn.classList.add('done');
    setTimeout(() => relaxBtn.classList.remove('done'), 600);
    ctx.ws.send({ cmd: 'relax' });
    ctx.sound?.blip();
  }
  relaxBtn.addEventListener('click', relax);

  // ARM: switches the motors on at once. Joints resting outside their range are eased back
  // in by the server (no confirm dialog).
  const armBtn = $('armBtn');
  let arming = false;
  armBtn.addEventListener('click', async () => {
    if (arming) return;
    if (!ctx.ws.connected) { toast('Not connected to the server', 'error'); return; }
    arming = true;
    armBtn.classList.add('busy');
    try {
      // A real arm that took over from a virtual one moves only after this click (motion_block).
      await ctx.ws.request({ cmd: 'arm', confirm: true, unlock: !!lastState?.motion_block });
    } catch (err) {
      toast(`Arm failed: ${err.message}`, 'error');
    } finally {
      arming = false;
      armBtn.classList.remove('busy');
    }
  });

  // ---------------- stage overlays ----------------
  $('playStop').addEventListener('click', () => ctx.ws.send({ cmd: 'stop' }));
  $('viewBtn').addEventListener('click', () => ctx.twin?.resetView());
  $('ikBtn')?.addEventListener('click', () => {
    const on = !ctx.twin?.ikHandle;
    ctx.twin?.setIkHandle?.(on);
    $('ikBtn').setAttribute('aria-pressed', String(on));
    toast(on ? 'IK handle on' : 'IK handle off');
  });
  // (the 3D view may not exist yet: read the remembered setting directly)
  if ($('ikAxesBtn')) $('ikAxesBtn').setAttribute('aria-pressed', String(localStorage.getItem('armlab.ikAxes') !== '0'));
  $('ikAxesBtn')?.addEventListener('click', () => {
    const on = $('ikAxesBtn').getAttribute('aria-pressed') !== 'true';
    ctx.twin?.setIkAxes?.(on);
    $('ikAxesBtn').setAttribute('aria-pressed', String(on));
    toast(on ? 'IK arrows on' : 'IK arrows off');
  });
  $('orbitBtn').addEventListener('click', () => {
    const on = !ctx.twin?.autoOrbit;
    ctx.twin?.setAutoOrbit(on);
    $('orbitBtn').setAttribute('aria-pressed', String(on));
    toast(on ? 'Idle auto-orbit on' : 'Idle auto-orbit off');
  });

  // ---------------- arm pills (which arm this page controls) ----------------
  const armTabs = $('armTabs');
  const armTabsRow = $('armTabsRow');
  const armTabsHint = $('armTabsHint');
  const armPills = new Map();   // pair id -> { btn, word }, built once so focus survives updates
  let lastArms = null;          // { arms, pairs } of the last state frame
  let multiArm = false;         // two or more arms to choose from: chips say "Follower B"
  let hintSeen = false;
  try { hintSeen = localStorage.getItem(PICK_HINT_KEY) === '1'; } catch { /* ignore */ }
  const pairTag = () => (multiArm || (ctx.pair && ctx.pair !== 'A') ? ` ${ctx.pair || 'A'}` : '');

  function armPill(pair) {
    let p = armPills.get(pair);
    if (p) return p;
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'arm-tab';
    btn.dataset.pair = pair;
    btn.innerHTML = `<i class="arm-tab-dot"></i><b><span class="arm-tab-arm">Arm </span>${escapeHtml(pair)}</b><span class="arm-tab-word"></span>`;
    btn.addEventListener('click', () => ctx.selectPair?.(pair));
    p = { btn, word: btn.querySelector('.arm-tab-word') };
    armPills.set(pair, p);
    // keep the pills in pair order (A left of B, like the arms in the 3D view)
    const after = [...armTabsRow.children].find((el) => el.dataset.pair > pair);
    armTabsRow.insertBefore(btn, after || null);
    return p;
  }
  // [dot kind, friendly word] for one entry of state.arms
  function armStatus(a, boards) {
    if (!a.present) return ['off', boards > 0 ? 'No follower' : 'Not plugged in'];
    if (a.rec) return ['rec', a.rec === 'recording' ? 'Recording' : 'Ready to record'];
    if (a.program) return ['busy', 'Program driving'];
    if (a.teleop) return ['busy', 'Leader driving'];
    if (a.idle) return ['busy', 'Idling'];
    if (a.playing) return ['busy', 'Playing'];
    if (a.state === 'FAULT' || a.state === 'DISCONNECTED') return ['fault', 'Fault'];
    if (a.state === 'NEEDS_SETUP' || a.state === 'MOTOR_SETUP') return ['setup', STATE_LABEL[a.state]];
    return [a.torque ? 'on' : 'ok', STATE_LABEL[a.state] || String(a.state || '').toLowerCase()];
  }
  function renderArmTabs(src) {
    if (src && Array.isArray(src.arms)) lastArms = { arms: src.arms, pairs: src.pairs };
    if (!armTabs) return;
    const arms = lastArms?.arms || [];
    const boards = Object.fromEntries((Array.isArray(lastArms?.pairs) ? lastArms.pairs : []).map((p) => [p.id, p.boards || 0]));
    // An arm gets a pill when its follower is plugged in. So does the selected arm, and a pair
    // with only its leader plugged in (it is not drawn in 3D, the pill is the way to reach it).
    const shown = arms.filter((a) => a.present || a.pair === ctx.pair || boards[a.pair] > 0);
    multiArm = shown.length >= 2;
    const show = multiArm || (shown.length === 1 && ctx.pair !== 'A');
    armTabs.hidden = !show;
    document.body.classList.toggle('multi-arm', multiArm);
    document.body.dataset.pair = ctx.pair || 'A';
    const ids = new Set(shown.map((a) => a.pair));
    for (const [id, p] of armPills) if (!ids.has(id)) p.btn.hidden = true;
    if (!show) return;
    for (const a of shown) {
      const p = armPill(a.pair);
      const on = a.pair === ctx.pair;
      const [kind, word] = armStatus(a, boards[a.pair] || 0);
      p.btn.hidden = false;
      p.btn.setAttribute('aria-pressed', String(on));
      if (p.btn.dataset.kind !== kind) p.btn.dataset.kind = kind;
      if (p.word.textContent !== word) p.word.textContent = word;
      const title = on ? `Arm ${a.pair}: you are controlling this arm` : `Arm ${a.pair} (${word.toLowerCase()}): click to control it`;
      if (p.btn.title !== title) p.btn.title = title;
    }
    armTabsHint.hidden = hintSeen || !multiArm;
  }
  // main.js: the page now controls another arm. Frames of the old arm are forgotten; the
  // pills re-mark at once (the first state frame of the new arm follows within a moment).
  function onPair(pair) {
    lastState = null;
    dismissedAlerts = '';
    speedTouchedAt = 0;
    hideBanner();
    $('playbar').hidden = true;
    if (!hintSeen && ctx.pairPicked?.() === pair) {   // the user has found out how: hint done
      hintSeen = true;
      try { localStorage.setItem(PICK_HINT_KEY, '1'); } catch { /* ignore */ }
    }
    renderArmTabs(null);
  }

  // ---------------- leader: chip, LEADER DRIVES button, 3D toggle ----------------
  const leaderChip = $('leaderChip');
  const leaderBtn = $('leaderBtn');
  const leaderTwinBtn = $('leaderTwinBtn');
  let leaderTwinOn = true;
  try { leaderTwinOn = localStorage.getItem(LEADER_TWIN_KEY) !== '0'; } catch { /* ignore */ }
  leaderTwinBtn.setAttribute('aria-pressed', String(leaderTwinOn));
  leaderTwinBtn.addEventListener('click', () => {
    leaderTwinOn = !leaderTwinOn;
    leaderTwinBtn.setAttribute('aria-pressed', String(leaderTwinOn));
    try { localStorage.setItem(LEADER_TWIN_KEY, leaderTwinOn ? '1' : '0'); } catch { /* ignore */ }
    if (lastState) renderLeader(lastState);
  });
  leaderBtn.addEventListener('click', () => toggleTeleop(ctx));
  // Both arm chips open the "Arms" popover (arms.js): detected boards, roles, quick actions.
  leaderChip.addEventListener('click', () => ctx.arms?.toggle(leaderChip));
  const recheckBtn = $('recheckBtn');
  if (recheckBtn) recheckBtn.addEventListener('click', async () => {
    if (recheckBtn.disabled) return;
    recheckBtn.disabled = true;
    const lbl = recheckBtn.querySelector('span'); const old = lbl.textContent;
    lbl.textContent = 'Checking…';
    try {
      const r = await ctx.ws.request({ cmd: 'recheck_arms' });
      toast(r?.summary || 'Arms rechecked', 'ok');
    } catch (e) { toast(e?.message || String(e), 'warn'); }
    finally { recheckBtn.disabled = false; lbl.textContent = old; }
  });
  $('conn').addEventListener('click', () => ctx.arms?.toggle($('conn')));

  const LEADER_CHIP = {
    NONE: ['none', 'No leader', 'turned off'],
    ABSENT: ['absent', 'Leader', 'not plugged in'],
    DISCONNECTED: ['down', 'Leader', 'not connected'],
    LIVE: ['up', 'Leader', ''],
    CALIBRATING: ['cal', 'Leader', 'calibrating'],
    FAULT: ['fault', 'Leader fault', 'click to reconnect'],
    NEEDS_SETUP: ['setup', 'Leader', 'motors need numbering'],
    MOTOR_SETUP: ['cal', 'Leader', 'motor setup'],
  };
  function renderLeader(st) {
    const l = leaderOf(st);
    let [conn, label, sub] = LEADER_CHIP[l.state] || LEADER_CHIP.NONE;
    // A board given the leader role only as a guess, with no motor answering: waiting for
    // motor power, not a fault (grey, not red).
    const lGuess = l.state === 'FAULT' && guessedBoard(st, 'leader');
    if (lGuess) [conn, label, sub] = ['absent', 'Leader?', 'no motor power'];
    const virt = isVirtual(st, 'leader');
    leaderChip.classList.toggle('is-virtual', virt);   // CSS adds "(virtual)" to the label
    label = label.replace(/^Leader/, `Leader${pairTag()}`);   // "Leader B" when there are two arms
    leaderChip.dataset.conn = l.state === 'LIVE' && l.sim ? 'sim' : conn;
    const uncal = !!l.uncalibrated && l.state === 'LIVE';
    // The port line is hidden on narrow screens, so the warning goes on the label itself.
    $('leaderLabel').textContent = uncal ? `${label} !` : label;
    $('leaderPort').textContent = l.state === 'LIVE' ? (l.sim ? 'virtual leader' : (l.port || 'connected')) : sub;
    leaderChip.title = l.state === 'NONE' ? 'The leader arm is turned off (--no-leader). Click for the Arms list.'
      : l.state === 'ABSENT' ? 'No leader arm plugged in. It is found by itself when you plug it in. Click for the Arms list.'
      : lGuess ? 'A board is plugged in but no motor answers: switch on the arm’s motor power. Click for the Arms list.'
      : l.state === 'FAULT' ? `Leader: ${l.fault || 'fault'}. Click to reconnect.`
        : l.state === 'NEEDS_SETUP' ? 'The leader motors need numbering. Click to open the Motors tab.'
        : virt ? 'Virtual leader. Click to move it or to use the real one.'
        : `Leader arm ${l.port || ''}${l.usb_serial ? ` (USB ${l.usb_serial})` : ''}${l.uncalibrated ? ' · not calibrated' : ''}`;
    leaderChip.classList.toggle('warn', uncal);

    // LEADER DRIVES: hidden without a leader (the app looks exactly as before).
    const present = hasLeader(st);
    const on = isTeleop(st);
    leaderBtn.hidden = (!present || followerAbsent(st)) && !on;
    leaderBtn.classList.toggle('on', on);
    leaderBtn.classList.toggle('catchup', on && st.teleop?.phase === 'catchup');
    leaderBtn.classList.toggle('stale', on && !!st.teleop?.stale);
    leaderBtn.classList.toggle('rec', on && st.rec?.phase === 'recording');
    leaderBtn.setAttribute('aria-pressed', String(on));
    const blocked = !on && (l.state !== 'LIVE' || ['CALIBRATING', 'FAULT', 'DISCONNECTED', 'NEEDS_SETUP', 'MOTOR_SETUP', 'ABSENT'].includes(st.state));
    leaderBtn.disabled = blocked;
    $('leaderSub').textContent = on ? teleopLabel(st)
      : l.state === 'LIVE' ? (st.state === 'CALIBRATING' ? 'calibrating' : 'off · press O')
        : l.state === 'CALIBRATING' ? 'leader calibrating'
          : l.state === 'NEEDS_SETUP' ? 'leader needs setup' : 'leader not ready';

    // 3D leader twin
    leaderTwinBtn.hidden = !present;
    const show = present && leaderTwinOn;
    $('lgLeader').hidden = !show;
    ctx.twin?.showLeader?.(show);
  }

  // SCRIPT badge (scripts.js): a Python script drives the arm through ArmLab
  const scriptBadge = createScriptBadge(ctx, $('scriptBadge'));

  const banner = $('banner');
  const bannerBtn = $('bannerBtn');
  let bannerAction = null;
  bannerBtn.addEventListener('click', () => bannerAction?.());
  const BANNER_ICON = { setup: '#i-motors', script: '#i-pause' };
  function showBanner(kind, title, msg, btnLabel = null, action = null) {
    banner.hidden = false;
    banner.dataset.kind = kind;
    $('bannerIcon')?.querySelector('use')?.setAttribute('href', BANNER_ICON[kind] || '#i-stop');
    $('bannerTitle').textContent = title;
    $('bannerMsg').textContent = msg || '';
    bannerBtn.hidden = !btnLabel;
    bannerBtn.textContent = btnLabel || '';
    bannerAction = action;
  }
  const hideBanner = () => { banner.hidden = true; };

  // ---------------- connection + state rendering ----------------
  const conn = $('conn');
  function setConnection(connected, hello = null) {
    conn.dataset.conn = connected ? 'up' : 'down';
    document.body.classList.toggle('offline-mode', !connected);
    if (!connected) {
      conn.classList.remove('is-virtual');
      conn.title = 'Follower arm (click for the Arms list)';
      $('connLabel').textContent = 'Connecting…';
      $('connPort').textContent = 'server offline';
      setStatePill('CONNECTING');
      $('offline').hidden = false;
      armBtn.disabled = true;
      document.body.classList.remove('follower-absent');
      $('absentNote').hidden = true;
      if (armTabs) armTabs.hidden = true;   // stale until the next state frame
      scriptBadge.update(null);
      renderLeader(null);
    } else {
      $('offline').hidden = true;
      if (hello) helloInfo = hello;
      renderFollower(lastState);
    }
  }

  // The board holding ``role`` got it as a guess (how 'fallback': no motor answered yet).
  function guessedBoard(st, role) {
    return boardsOf(st).some((b) => b.present && b.role === role && b.how === 'fallback');
  }

  // Follower chip: grey "not plugged in" when ABSENT, red only for real faults.
  let helloInfo = null;
  function renderFollower(st) {
    if (!ctx.ws?.connected && !helloInfo) return;
    const virt = !!(st ? st.virtual : helloInfo?.virtual);
    const sim = virt || !!(st?.sim ?? helloInfo?.sim);
    const s = st?.state;
    const who = `Follower${pairTag()}`;   // "Follower B" when there are two arms
    let mode; let label = sim && !virt ? `${who} (sim)` : who; let sub;
    const fGuess = s === 'FAULT' && guessedBoard(st, 'follower');
    const prog = programDrives(st);
    if (prog) { mode = 'sim'; sub = 'program driving'; }
    else if (s === 'ABSENT') { mode = 'absent'; label = who; sub = 'not plugged in'; }
    else if (fGuess) { mode = 'absent'; label = `${who}?`; sub = 'no motor power'; }
    else if (s === 'FAULT' || s === 'DISCONNECTED') { mode = 'fault'; label = `${who} fault`; sub = 'click for details'; }
    else if (s === 'NEEDS_SETUP' || s === 'MOTOR_SETUP') { mode = 'setup'; sub = s === 'NEEDS_SETUP' ? 'motors need numbering' : 'motor setup'; }
    else { mode = sim ? 'sim' : 'up'; sub = sim ? 'virtual arm' : (st?.port || helloInfo?.port || 'SO-101'); }
    conn.dataset.conn = mode;
    conn.classList.toggle('is-virtual', virt);
    $('connLabel').textContent = label;
    $('connPort').textContent = sub;
    conn.title = prog ? `${PROGRAM_TEXT} Click for the Arms list.`
      : s === 'ABSENT' ? 'No follower arm plugged in. It is found by itself when you plug it in. Click for the Arms list.'
      : fGuess ? 'A board is plugged in but no motor answers: switch on the arm’s motor power. Click for the Arms list.'
      : virt ? 'Virtual follower. Click to use the real one.'
      : `Follower arm${st?.port ? ` ${st.port}` : ''}. Click for the Arms list.`;
    const absent = s === 'ABSENT' && !prog;
    document.body.classList.toggle('program-drives', prog);
    document.body.classList.toggle('follower-absent', absent);
    $('absentNote').hidden = !absent;
    armBtn.disabled = absent || prog || !ctx.ws?.connected;
    relaxBtn.disabled = absent || prog;
    ctx.twin?.setFollowerDim?.(absent);
    // A board that needs a role decision (two followers, or no motor answered): amber edge.
    const attn = boardsOf(st).some(boardNeedsAttention);
    conn.classList.toggle('attn', attn);
    leaderChip.classList.toggle('attn', attn);
  }

  function setStatePill(s) {
    const pill = $('statePill');
    if (pill.dataset.state === s) return;
    pill.dataset.state = s;
    $('stateText').textContent = (STATE_LABEL[s] || s).toUpperCase();
    document.body.dataset.state = s;
  }

  function level(v, warn, crit) {
    if (v == null) return 'ok';
    return v >= crit ? 'crit' : v >= warn ? 'warn' : 'ok';
  }

  function render(st) {
    lastState = st;
    const cfg = ctx.config || {};
    setStatePill(programDrives(st) ? 'PROGRAM' : st.state || 'DISCONNECTED');
    renderArmTabs(st);
    renderFollower(st);
    scriptBadge.update(st);

    // speed: follow the server unless the user just touched the slider
    if (st.speed_pct != null && performance.now() - speedTouchedAt > 800 && Number(speed.value) !== st.speed_pct) {
      speed.value = st.speed_pct;
      paintSpeed(st.speed_pct);
    }

    // hottest servo (plain number, no warning colours) / worst load chips
    const js = followerGone(st) ? [] : (st.joints || []);   // no follower: no stale readings
    let tMax = null; let lMax = null; let tJ = 0; let lJ = 0;
    js.forEach((j, i) => {
      if (j.temp != null && (tMax == null || j.temp > tMax)) { tMax = j.temp; tJ = i; }
      if (j.load != null && (lMax == null || Math.abs(j.load) > lMax)) { lMax = Math.abs(j.load); lJ = i; }
    });
    const tc = $('tempChip');
    tc.querySelector('.chip-val').textContent = tMax == null ? '--' : `${Math.round(tMax)}°C`;
    tc.dataset.level = 'ok';
    tc.title = tMax == null ? 'Hottest servo' : `Hottest: ${cfg.joints?.[tJ]?.nick || `joint ${tJ + 1}`}`;
    const lc = $('loadChip');
    lc.querySelector('.chip-val').textContent = lMax == null ? '--' : `${Math.round(lMax)}%`;
    lc.dataset.level = level(lMax, cfg.load_warn_pct ?? 50, cfg.load_crit_pct ?? 75);
    lc.title = lMax == null ? 'Highest load' : `Highest load: ${cfg.joints?.[lJ]?.nick || `joint ${lJ + 1}`}`;

    // ARM button reflects torque
    const armed = !!st.torque && !st.motion_block && !programDrives(st);      // blocked: it waits for this very button
    armBtn.classList.toggle('armed', armed);
    $('armLabel').textContent = armed ? 'ARMED' : 'ARM';
    armBtn.querySelector('use').setAttribute('href', armed ? '#i-check' : '#i-power');

    renderLeader(st);

    // playing progress
    const pb = $('playbar');
    if (st.playing) {
      pb.hidden = false;
      const p = st.playing;
      const what = p.title || p.name || 'Trick';
      $('playName').textContent = st.idle ? `Idling · ${what}`
        : p.phase === 'lead' || p.phase === 'settle' ? `To the start · ${what}` : p.phase && p.loop ? `Repeating · ${what}` : what;
      $('playFill').style.width = `${Math.round((st.playing.progress || 0) * 100)}%`;
    } else pb.hidden = true;

    renderBanner(st);
  }

  // banners: fault > no arm > motors need numbering > real arm waits for ARM > scripts paused >
  // safety stops (load auto-freeze, when enabled)
  function goMotors(arm) {
    selectTab('motors');
    ctx.motors?.showArm?.(arm);
  }
  function renderBanner(st) {
    const alerts = (st.alerts || []).join(' · ');
    const lState = leaderOf(st).state;
    const setupArm = st.motors_setup ? null
      : st.state === 'NEEDS_SETUP' ? 'follower' : lState === 'NEEDS_SETUP' ? 'leader' : null;
    if (st.state === 'FAULT') {
      showBanner('fault', 'Arm fault', alerts || 'Lost contact with the servos. Check the USB cable and power.', 'Reconnect',
        () => { ctx.ws.send({ cmd: 'reconnect' }); toast('Reconnecting…'); });
    } else if (st.state === 'DISCONNECTED') {
      showBanner('fault', 'Arm not connected', 'Plug in the USB cable and the 12 V power supply.', 'Reconnect',
        () => { ctx.ws.send({ cmd: 'reconnect' }); toast('Reconnecting…'); });
    } else if (setupArm && tab !== 'motors') {
      const sum = setupArm === 'leader' ? leaderOf(st).setup_summary : st.setup_summary;
      // only missing motors (e.g. after numbering loose motors): nothing to number, just plug in
      const onlyMissing = sum && !(sum.duplicates || []).length && !(sum.unexpected_ids || []).length;
      const who = setupArm === 'leader' ? 'Leader' : 'Arm';
      showBanner('setup', onlyMissing ? `${who} motors: plug them all in` : `${who} motors need numbering`,
        sum?.summary
          || 'Some motors share a number or are missing. The Motors tab fixes it step by step.', 'Open Motors',
        () => goMotors(setupArm));
    } else if (st.motion_block && !['CALIBRATING', 'MOTOR_SETUP'].includes(st.state)) {
      showBanner('setup', 'Real arm connected', 'It replaced the virtual arm and stays still until you click ARM.', 'ARM',
        () => armBtn.click());
    } else if (scriptsHeld(st)) {
      // A person stopped the arm (FREEZE, RELAX, STOP) or it faulted: its scripts stay still.
      const mine = scriptsOf(st).filter((s) => s.pair === (st.pair || 'A'));
      const who = mine.length === 1 ? `“${mine[0].name}”` : `${mine.length} scripts`;
      showBanner('script', 'Scripts paused', `${who} may not move the arm until you resume ${mine.length === 1 ? 'it' : 'them'}.`,
        'Resume scripts', () => resumeScripts(ctx));
    } else if (alerts && alerts !== dismissedAlerts && st.state !== 'ABSENT') {
      showBanner('alert', 'Safety stop', alerts, 'Dismiss', () => { dismissedAlerts = alerts; hideBanner(); });
    } else {
      hideBanner();
    }
  }

  // ---------------- restore persisted view prefs ----------------
  try {
    const saved = localStorage.getItem(TAB_KEY);
    if (TABS.includes(saved)) tab = saved;
    if (localStorage.getItem(SHOW_KEY) === '1') toggleShow(true);
  } catch { /* ignore */ }
  selectTab(tab);
  syncMute();
  paintSpeed(Number(speed.value));

  return {
    toast,
    confirm,
    mount,
    selectTab,
    cycleTab,
    onTab(fn) { tabFns.add(fn); return () => tabFns.delete(fn); },
    get tab() { return tab; },
    get modalOpen() { return modalOpen || !$('updateDialog').hidden || !!window.armlabDesktop?.dialogOpen; },
    render,
    setConnection,
    onPair,
    setLoading(on) { $('stageLoading').hidden = !on; },
    flashFreeze,
    relax,
    nudgeSpeed,
    setSpeed,
    toggleShow,
    toggleHelp,
    syncMute,
    get lastState() { return lastState; },
    toggleTeleop: () => toggleTeleop(ctx),
  };
}
