// leader.js - shared helpers for the optional leader arm (see PROTOCOL.md "Leader arm").
//
// The state frame always carries `leader` (state "NONE" when there is no leader at all) and
// `teleop` (null unless the follower is in TELEOP). Everything here tolerates an old server
// that sends neither key: it then behaves as "no leader".

import { PROGRAM_TEXT } from './program.js';

export const NO_LEADER = Object.freeze({
  state: 'NONE', connected: false, port: null, usb_serial: null, sim: false,
  fault: null, age_ms: null, uncalibrated: false, joints: [], setup_summary: null,
});

/** The leader object of a state frame (never null). */
export function leaderOf(st) { return st?.leader || NO_LEADER; }

/**
 * A leader board is plugged in (its Leader may be DISCONNECTED / FAULT / NEEDS_SETUP).
 * "NONE" = leader disabled, "ABSENT" = enabled but no leader board plugged in.
 */
export function hasLeader(st) {
  const s = leaderOf(st).state;
  return !!s && s !== 'NONE' && s !== 'ABSENT';
}

/** The leader is streaming fresh poses (teleop can start). */
export function leaderLive(st) { return leaderOf(st).state === 'LIVE'; }

export function isTeleop(st) { return st?.state === 'TELEOP'; }

/**
 * Tracking error in degrees: max over joints 0..4 of |follower pos - leader mapped|.
 * In TELEOP the server's err_deg (measured against the clamped target) is preferred; it is
 * null while the leader frame is stale. Returns null when there is nothing to compare.
 */
export function trackingError(st) {
  const tp = st?.teleop;
  if (tp) return tp.stale ? null : (typeof tp.err_deg === 'number' ? tp.err_deg : null);
  const lj = leaderOf(st).joints || [];
  const fj = st?.joints || [];
  let worst = null;
  for (let i = 0; i < 5; i++) {
    const a = fj[i]?.pos;
    const b = lj[i]?.mapped ?? lj[i]?.pos;
    if (typeof a !== 'number' || typeof b !== 'number') continue;
    const d = Math.abs(a - b);
    if (worst == null || d > worst) worst = d;
  }
  return worst;
}

/** Leader pose in leader user units (6 values, null where unknown). */
export function leaderPose(st) {
  const lj = leaderOf(st).joints || [];
  return [0, 1, 2, 3, 4, 5].map((i) => (typeof lj[i]?.pos === 'number' ? lj[i].pos : null));
}

let inflight = null;

export function startTeleop(ctx) {
  if (inflight) return inflight;
  ctx.keys?.stopAllJog?.();
  inflight = ctx.ws.request({ cmd: 'teleop_start' })
    .then((r) => { ctx.sound?.blip?.(true); return r; })
    .catch((err) => { ctx.ui.toast(`Leader drives: ${err?.message || err}`, 'error'); return null; })
    .finally(() => { inflight = null; });
  return inflight;
}

export function stopTeleop(ctx) {
  return ctx.ws.request({ cmd: 'teleop_stop' })
    .then(() => ctx.sound?.blip?.())
    .catch((err) => ctx.ui.toast(`Could not release the leader: ${err?.message || err}`, 'error'));
}

/** LEADER DRIVES on/off (top-bar button, Drive panel, O key). */
export function toggleTeleop(ctx) {
  const st = ctx.store.state;
  if (!ctx.ws.connected) { ctx.ui.toast('Not connected to the server', 'error'); return null; }
  if (isTeleop(st)) return stopTeleop(ctx);
  if (st?.state === 'ABSENT') { ctx.ui.toast(st.program?.driving ? PROGRAM_TEXT : 'Plug in the follower arm first', 'info'); return null; }
  if (!hasLeader(st)) { ctx.ui.toast('Plug in the leader arm first', 'info'); return null; }
  return startTeleop(ctx);
}

/** Short human label of the teleop phase for buttons. */
export function teleopLabel(st) {
  const tp = st?.teleop;
  if (!isTeleop(st) || !tp) return null;
  if (tp.stale) return 'leader lost: holding';
  if (tp.phase === 'catchup') {
    return tp.recording ? 'catching up… (recording starts when following)' : 'catching up…';
  }
  return tp.recording ? `recording ${Number(tp.rec_s || 0).toFixed(1)} s` : 'following';
}
