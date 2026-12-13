// Recording a movement (PROTOCOL.md "Recorded movements"). The Teach tab (teach.js) is the recorder;
// this module holds what is shared:
//   ctx.recorder = { toggle(), blocked(state) }   start (only from Teach) / stop (from anywhere)
//   the C key, and the REC chip above the 3D view while a recording waits or runs and the Teach tab
//   is not showing (click it to stop), so that a take is never out of sight.
//   helpers: clock(), jointLines(), nameField(), ENDED.
// The server records and saves; the page only draws state.rec, so a reload, a second tab or a lost
// connection never costs a take.

import { h } from './icons.js';
import { PROGRAM_TEXT, programDrives } from './program.js';

/** 12.34 -> "0:12.3" */
export function clock(secs) {
  const tenths = Math.floor((Number(secs) || 0) * 10 + 1e-6);
  return `${Math.floor(tenths / 600)}:${String(Math.floor(tenths / 10) % 60).padStart(2, '0')}.${tenths % 10}`;
}

/** SVG with one line per joint over time. points: [{pose:[5 deg], grip:%, t}], `span(i)`: the
 *  degrees from the middle that reach the edge. */
export function jointLines(points, span = () => 110, W = 220, H = 64) {
  let total = 0;
  const at = points.map((p, i) => { if (i) total += Number(p.t) || 0; return total; });
  const step = Math.max(1, Math.ceil(points.length / W));
  const lines = [0, 1, 2, 3, 4, 5].map((i) => {
    const pts = [];
    for (let k = 0; k < points.length; k += step) {
      const v = i === 5 ? points[k].grip : points[k].pose?.[i];
      if (typeof v !== 'number') continue;
      const frac = Math.max(-1, Math.min(1, i === 5 ? v / 50 - 1 : v / span(i)));
      pts.push(`${(total ? (at[k] / total) * W : W / 2).toFixed(1)},${(H / 2 - frac * (H / 2 - 4)).toFixed(1)}`);
    }
    return `<polyline points="${pts.join(' ')}" fill="none" stroke="var(--j${i + 1})" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round" opacity=".9" vector-effect="non-scaling-stroke"/>`;
  }).join('');
  return `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" width="100%" height="100%" aria-hidden="true"><line x1="0" y1="${H / 2}" x2="${W}" y2="${H / 2}" stroke="currentColor" stroke-width="1" opacity=".25"/>${lines}</svg>`;
}

/** A text field that renames a saved movement: Enter or leaving it saves, Esc puts the name back
 *  (and freezes, like everywhere). It never takes the focus by itself: Space must stay FREEZE. */
export function nameField(ctx, trick, { onDone } = {}) {
  const el = h('input.rec-name', { type: 'text', maxlength: '60', spellcheck: 'false', 'aria-label': 'Name of the movement' });
  let name = trick.name;
  el.value = name;
  el.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') el.value = name;
    if (e.key === 'Enter' || e.key === 'Escape') el.blur();
  });
  el.addEventListener('blur', async () => {
    const next = el.value.trim();
    if (next && next !== name) {
      try {
        const r = await ctx.ws.request({ cmd: 'rename_trick', id: trick.id, name: next });
        name = r?.trick?.name || next;
      } catch (err) { ctx.ui.toast(`Could not rename: ${err?.message || err}`, 'error'); }
    }
    el.value = name;
    onDone?.();
  });
  el.setName = (n) => { name = n; if (document.activeElement !== el) el.value = n; };
  return el;
}

export const ENDED = {
  freeze: 'stopped by FREEZE', relax: 'the arm was relaxed', lost: 'the arm was disconnected',
  sleep: 'the computer was asleep or too busy', full: '5 minutes is the longest',
};

export default function init(ctx) {
  const chip = document.getElementById('recBtn');
  const time = chip.querySelector('.rec-time');
  const status = document.getElementById('recStatus');

  let busy = false;          // rec_start / rec_stop in flight
  let lastToggle = -1e9;     // a double click is one click
  let mine = false;          // this page pressed Record (an arm switch cancels a waiting one)
  let pair = ctx.pair;
  let phase = null;          // of the last frame: null | 'waiting' | 'recording'

  /** Why Record can't start now (null: it can). */
  function blocked(st) {
    if (!ctx.ws.connected || !st) return 'Not connected to the server';
    if (programDrives(st)) return PROGRAM_TEXT;
    if (st.state === 'ABSENT') return 'Plug in the follower arm, or click Follower at the top and choose Virtual';
    if (st.state === 'FAULT' || st.state === 'DISCONNECTED') return 'The arm is not connected';
    if (st.state === 'NEEDS_SETUP' || st.state === 'MOTOR_SETUP') return 'Finish the motor setup first';
    if (st.state === 'CALIBRATING') return 'Finish the calibration first';
    if (st.motion_block) return 'Click ARM first';
    if (st.playing && !st.idle) return 'Stop the movement first';
    return null;
  }

  async function toggle() {
    if (busy || performance.now() - lastToggle < 400) return;
    const st = ctx.store.state;
    const stop = !!st?.rec;
    const why = stop ? null : blocked(st);
    if (why) { ctx.ui.toast(why, 'info', { key: 'rec' }); return; }
    busy = true;
    lastToggle = performance.now();
    try {
      if (stop) {
        const r = await ctx.ws.request({ cmd: 'rec_stop' });
        if (!r?.saving) ctx.ui.toast('Recording cancelled: the arm did not move', 'info', { key: 'rec' });
      } else {
        mine = true;
        await ctx.ws.request({ cmd: 'rec_start' });
        ctx.sound?.blip?.(true);
      }
    } catch (err) {
      ctx.ui.toast(`Could not ${stop ? 'stop' : 'record'}: ${err?.message || err}`, 'error');
    } finally { busy = false; }
  }
  ctx.recorder = { toggle, blocked };
  chip.addEventListener('click', toggle);
  // C records in Teach, and stops a recording wherever you are.
  ctx.keys?.onKey?.('c', () => {
    if (!ctx.store.state?.rec && ctx.ui.tab !== 'teach') return false;
    toggle();
    return true;
  });

  function render(st) {
    const now = st?.rec?.phase || null;
    chip.hidden = !now || ctx.ui.tab === 'teach';
    chip.dataset.phase = now || 'ready';
    time.textContent = now === 'recording' ? clock(st.rec.t) : 'waiting';
    chip.title = now === 'recording' ? 'Recording: click to stop and save (C)' : 'Waiting for the arm to move: click to cancel (C)';
    chip.setAttribute('aria-label', now === 'recording' ? 'Stop recording' : 'Cancel recording');
    if (now !== phase) {
      if (now) status.textContent = now === 'recording' ? 'Recording' : 'Waiting for the first movement';
      else if (phase === 'waiting') status.textContent = 'Not recording';
      if (now === 'recording') ctx.sound?.blip?.(true);
      if (!now) mine = false;
      phase = now;
    }
  }
  ctx.store.on('state', render);
  ctx.ui.onTab?.(() => render(ctx.store.state));
  ctx.store.on('connection', (on) => { if (!on) render(null); });

  // Another arm was selected. A take goes on (its pill says so; the server saves it), but one that
  // still waits is cancelled, so that nothing starts recording out of sight.
  ctx.store.on('pair', (p) => {
    if (mine && phase === 'waiting') ctx.ws.send({ cmd: 'rec_stop', pair, only_waiting: true });
    pair = p || ctx.pair;
    phase = null;
    mine = false;
    render(null);
  });

  ctx.store.on('event', (ev) => {
    const d = ev.data || {};
    if (ev.kind === 'saved' && d.recorded) {
      status.textContent = `Saved as ${d.trick.name}`;
      // On the Teach tab of this arm the panel shows it; anywhere else a toast says where it went.
      if (d.pair !== ctx.pair || ctx.ui.tab !== 'teach') {
        ctx.ui.toast(`${d.pair === ctx.pair ? '' : `Arm ${d.pair}: `}${d.trick.name} saved in Teach`, 'ok');
      }
    } else if (ev.kind === 'teleop' && !d.active && d.reason === 'move' && phase === 'recording') {
      ctx.ui.toast('Leader released. Still recording.', 'info');
    }
  });

  render(ctx.store.state);
}
