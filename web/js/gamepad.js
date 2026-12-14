// Gamepad teleop (W3C "standard" mapping), polled every animation frame.
//
//   Left stick X  -> shoulder pan        Left stick Y  -> shoulder lift
//   Right stick Y -> elbow               Right stick X -> wrist roll
//   D-pad up/down -> wrist flex          RT / LT       -> gripper open / close
//   LB / RB       -> speed -10 / +10     A = play selected trick, B = FREEZE,
//   Y = Home pose, Start = ARM (safe re-arm flow)
//
// Sticks use a 0.15 deadzone and a cubic curve (fine control near centre).
// Jog is sent like keys.js does: on change, and every 100 ms while non-zero.
// It only sends zeros once when the pad goes idle, so it never cancels a keyboard jog.
// A pad disconnecting while it was jogging (or at any time once used) freezes the arm.

import { ensureArmed } from './tricks.js';

const DEADZONE = 0.15;
const RESEND_MS = 100;
const SPEED_STEP = 10;
const B = { A: 0, B: 1, X: 2, Y: 3, LB: 4, RB: 5, LT: 6, RT: 7, BACK: 8, START: 9, UP: 12, DOWN: 13, LEFT: 14, RIGHT: 15 };

/** Deadzone with rescale, then cubic curve: keeps sign, 0 inside deadzone, 1 at full tilt. */
function shape(v) {
  const a = Math.abs(v);
  if (a < DEADZONE) return 0;
  const n = Math.min(1, (a - DEADZONE) / (1 - DEADZONE));
  return Math.sign(v) * n * n * n;
}
const btnVal = (pad, i) => (pad.buttons[i] ? pad.buttons[i].value || (pad.buttons[i].pressed ? 1 : 0) : 0);
const pressed = (pad, i) => !!pad.buttons[i]?.pressed;

export default function init(ctx) {
  if (!('getGamepads' in navigator)) return;

  let padIndex = null;
  let lastVel = [0, 0, 0, 0, 0, 0];
  let lastSend = 0;
  let prevButtons = [];
  let wasActive = false;
  let waitNeutral = false;     // after an arm switch: no jog until the sticks were let go once

  // Another arm was selected: a stick held across the switch must not drive the new arm.
  ctx.store.on('pair', () => {
    if (wasActive) ctx.ws.send({ cmd: 'jog', vel: [0, 0, 0, 0, 0, 0] });   // in case one slipped through
    waitNeutral = lastVel.some((v) => v !== 0);
    lastVel = [0, 0, 0, 0, 0, 0];
    wasActive = false;
  });

  window.addEventListener('gamepadconnected', (e) => {
    if (padIndex == null) padIndex = e.gamepad.index;
    ctx.ui.toast(`Gamepad connected: ${e.gamepad.id.split('(')[0].trim() || 'controller'}`, 'info');
    document.body.classList.add('has-gamepad');
  });

  window.addEventListener('gamepaddisconnected', (e) => {
    if (e.gamepad.index !== padIndex) return;
    padIndex = null;
    prevButtons = [];
    document.body.classList.remove('has-gamepad');
    // Safety: a lost controller must never leave the arm moving.
    ctx.ws.send({ cmd: 'jog', vel: [0, 0, 0, 0, 0, 0] });
    ctx.ws.send({ cmd: 'freeze', all: true });
    lastVel = [0, 0, 0, 0, 0, 0];
    wasActive = false;
    ctx.ui.toast('Gamepad disconnected - arm frozen', 'warn');
  });

  function edge(pad, i) {
    const now = pressed(pad, i);
    const was = !!prevButtons[i];
    return now && !was;
  }

  function onButtons(pad) {
    if (edge(pad, B.B)) { ctx.ws.send({ cmd: 'freeze', all: true }); ctx.ui.flashFreeze?.(); }   // always, also behind a dialog
    if (ctx.ui.modalOpen) { prevButtons = pad.buttons.map((b) => b.pressed); return; }
    if (edge(pad, B.A)) ctx.tricksApi?.playSelected?.();
    if (edge(pad, B.Y)) {
      ensureArmed(ctx, 'go to the Home pose').then((ok) => { if (ok) ctx.ws.send({ cmd: 'pose', name: 'home' }); });
    }
    if (edge(pad, B.START)) ensureArmed(ctx, 'arm');
    const sp = ctx.store.state?.speed_pct ?? ctx.config?.speed_default_pct ?? 100;
    if (edge(pad, B.LB)) ctx.ws.send({ cmd: 'speed', pct: Math.max(10, sp - SPEED_STEP) });
    if (edge(pad, B.RB)) ctx.ws.send({ cmd: 'speed', pct: Math.min(ctx.config?.speed_max_pct ?? 100, sp + SPEED_STEP) });
    prevButtons = pad.buttons.map((b) => b.pressed);
  }

  function readVel(pad) {
    const ax = pad.axes;
    const dpad = (pressed(pad, B.UP) ? 1 : 0) - (pressed(pad, B.DOWN) ? 1 : 0);
    const trig = btnVal(pad, B.RT) - btnVal(pad, B.LT);
    return [
      shape(ax[0] ?? 0),          // pan: stick right = +
      shape(-(ax[1] ?? 0)),       // lift: stick up = +
      shape(-(ax[3] ?? 0)),       // elbow: right stick up = +
      dpad * 0.6,                 // wrist flex: D-pad, fixed moderate speed
      shape(ax[2] ?? 0),          // wrist roll: right stick X
      (Math.abs(trig) < DEADZONE || ctx.store?.state?.grip?.on) ? 0 : trig, // gripper: RT open, LT close (not while gripped)
    ].map((v) => Math.round(v * 100) / 100);
  }

  function tick(now) {
    requestAnimationFrame(tick);
    if (padIndex == null) return;
    const pad = navigator.getGamepads()[padIndex];
    if (!pad || !pad.connected) return;
    if (pad.mapping !== 'standard' && !tick.warned) {
      tick.warned = true;
      ctx.ui.toast('Gamepad layout is non-standard; buttons may be mixed up', 'warn');
    }

    onButtons(pad);

    // Don't jog while a dialog/text field has focus.
    const tag = document.activeElement?.tagName;
    let vel = /^(INPUT|TEXTAREA|SELECT)$/.test(tag || '') ? [0, 0, 0, 0, 0, 0] : readVel(pad);
    if (ctx.ui.modalOpen) waitNeutral = true;      // and after it: only once the sticks were let go
    if (waitNeutral) {
      if (vel.some((v) => v !== 0)) vel = [0, 0, 0, 0, 0, 0];
      else waitNeutral = !!ctx.ui.modalOpen;
    }
    const active = vel.some((v) => v !== 0);
    const changed = vel.some((v, i) => v !== lastVel[i]);

    if (active && !ctx.store.state?.torque) {
      // Moving a relaxed arm: switch the motors on first (silently), then drive.
      if (!wasActive) ensureArmed(ctx, 'drive with the gamepad');
      wasActive = true;
      lastVel = vel;
      return;
    }
    if ((active && (changed || now - lastSend >= RESEND_MS)) || (!active && wasActive)) {
      ctx.ws.send({ cmd: 'jog', vel });
      lastSend = now;
    }
    lastVel = vel;
    wasActive = active;
  }
  requestAnimationFrame(tick);

  ctx.gamepad = {
    get connected() { return padIndex != null; },
    waitNeutral() { waitNeutral = true; },     // no jog until the sticks were let go once
  };
}
