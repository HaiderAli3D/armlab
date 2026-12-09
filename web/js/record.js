// Record a movement: one button above the 3D view (and the C key), whatever moves the arm: sliders,
// the 3D handle, jog keys, gamepad or the leader (PROTOCOL.md "Recorded movements").
//
// The server records and saves; this page only draws state.rec, so a reload, a second tab or a lost
// connection never costs a take. Under the 3D view one card (#recCard) says what starts the
// recording while it waits, and offers the saved movement when it is done (the "saved" event, so a
// take ended by FREEZE or a fault gets the same card).

import { h, icon } from './icons.js';
import { isTeleop, leaderLive, toggleTeleop } from './leader.js';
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

/** A text field that renames a saved trick: Enter or leaving it saves, Esc puts the name back (and
 *  freezes, like everywhere). It never takes the focus by itself: Space must stay FREEZE. */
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

const ENDED = {
  freeze: 'stopped by FREEZE', relax: 'the arm was relaxed', lost: 'the arm was disconnected',
  sleep: 'the computer was asleep or too busy', full: '5 minutes is the longest',
};

export default function init(ctx) {
  const btn = document.getElementById('recBtn');
  const txt = btn.querySelector('.rec-txt');
  const time = btn.querySelector('.rec-time');
  const card = document.getElementById('recCard');
  const status = document.getElementById('recStatus');

  let busy = false;          // rec_start / rec_stop in flight
  let lastToggle = -1e9;     // a double click is one click
  let mine = false;          // this page pressed Record (an arm switch cancels a waiting one)
  let pair = ctx.pair;
  let phase = null;          // of the last frame: null | 'waiting' | 'recording'
  let shown = '';            // what the card shows now: '' | 'wait:<variant>' | 'saved:<id>'
  let saved = null;          // { trick, field, play, repeat } while the saved card is up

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
        closeSaved();
        mine = true;
        await ctx.ws.request({ cmd: 'rec_start' });
        ctx.sound?.blip?.(true);
      }
    } catch (err) {
      ctx.ui.toast(`Could not ${stop ? 'stop' : 'record'}: ${err?.message || err}`, 'error');
    } finally { busy = false; }
  }
  btn.addEventListener('click', toggle);
  ctx.keys?.onKey?.('c', () => { toggle(); return true; });

  // --- the card ---------------------------------------------------------------
  function show(what, ...kids) {
    if (shown === what) return;
    shown = what;
    card.className = `reccard${what ? ` is-${what.split(':')[0]}` : ''}`;
    card.replaceChildren(...kids);
    card.hidden = !what;
  }

  function waitCard(st) {
    const lead = leaderLive(st) && !isTeleop(st) && st.state !== 'PLAYING';
    const [kind, title, more] = st.playing ? ['play', 'Going to the start pose…', 'Recording starts when you move the arm after that.']
      : isTeleop(st) && st.teleop?.phase === 'catchup' ? ['catch', 'Catching up with the leader…', 'Recording starts when you move it after that.']
        : isTeleop(st) ? ['leader', 'Recording starts when the arm moves.', 'Move the leader arm.']
          : st.state === 'TEACH' ? ['teach', 'Recording starts when the arm moves by itself.', 'Moving it by hand is not recorded: drag a joint bar or the handle in the 3D view.']
            : ['any', 'Recording starts when the arm moves.', `Drag a joint bar or the handle in the 3D view${leaderLive(st) ? ', or use the leader arm' : ''}.`];
    show(`wait:${kind}:${lead}`,
      h('span.rec-ring'),
      h('div.rec-text', {}, h('b', {}, title), h('span', {}, more)),
      h('div.rec-acts', {},
        lead ? h('button.btn.btn-small', { onclick: () => toggleTeleop(ctx), title: 'The follower copies the leader arm (O)' }, 'Leader drives') : null,
        h('button.btn.btn-small.btn-ghost', { onclick: toggle }, 'Cancel')));
  }

  function savedCard(trick, reason) {
    const play = h('button.btn.btn-small.btn-primary', { onclick: () => ctx.tricksApi?.play(trick.id) },
      h('span', { html: icon('play', 14) }), 'Play');
    const repeat = h('button.btn.btn-small', { title: 'Play it again and again until you stop it', onclick: () => ctx.tricksApi?.play(trick.id, { loop: true }) },
      h('span', { html: icon('loop', 14) }), 'Repeat');
    const field = nameField(ctx, trick);
    saved = { trick, field, play, repeat };
    show(`saved:${trick.id}`,
      h('div.rec-row', {},
        h('span.rec-ok', { html: icon('check', 16) }),
        h('span.rec-in', {}, 'Saved in ', h('button.rec-link', { onclick: () => ctx.ui.selectTab('tricks') }, 'Tricks')),
        field,
        h('button.icon-btn.rec-x', { title: 'Close (it stays saved)', 'aria-label': 'Close', html: icon('x', 14), onclick: closeSaved })),
      h('div.rec-row', {}, play, repeat,
        h('span.rec-meta', {}, `${clock(trick.duration)} · ${ENDED[reason] || 'original speed'}`),
        h('button.btn.btn-small.btn-ghost', { onclick: () => ctx.tricksApi?.remove(trick.id) },
          h('span', { html: icon('trash', 14) }), 'Delete')));
    syncPlay(ctx.store.state);
  }
  function closeSaved() {
    saved = null;
    if (shown.startsWith('saved')) show('');
  }
  function syncPlay(st) {
    if (!saved) return;
    saved.play.disabled = saved.repeat.disabled = !!st?.playing && !st.idle;
  }

  // --- live state -------------------------------------------------------------
  function render(st) {
    const now = st?.rec?.phase || null;
    const why = now ? null : blocked(st);
    btn.dataset.phase = now || 'ready';
    btn.classList.toggle('is-blocked', !!why);
    btn.setAttribute('aria-disabled', String(!!why));
    txt.textContent = now === 'recording' ? 'Stop recording' : now ? 'Move the arm…' : 'Record';
    time.textContent = now === 'recording' ? clock(st.rec.t) : '';
    btn.title = why || (now === 'recording' ? 'Stop and save (C)' : now ? 'Waiting for the first movement. Click to cancel (C)'
      : 'Record a movement: it starts when the arm moves (C)');
    btn.setAttribute('aria-label', now === 'recording' ? 'Stop recording' : now ? 'Cancel recording' : 'Record a movement');
    if (now !== phase) {
      if (now) status.textContent = now === 'recording' ? 'Recording' : 'Waiting for the first movement';
      else if (phase === 'waiting') status.textContent = 'Not recording';
      if (now === 'recording') ctx.sound?.blip?.(true);
      if (now) saved = null;
      else mine = false;
      phase = now;
    }
    if (now === 'waiting') waitCard(st);
    else if (!saved) show('');
    syncPlay(st);
  }
  ctx.store.on('state', render);
  ctx.store.on('connection', (on) => { if (!on) { closeSaved(); render(null); } });

  // Another arm was selected. A take goes on (its pill says so; the server saves it), but one that
  // still waits is cancelled, so that nothing starts recording out of sight.
  ctx.store.on('pair', (p) => {
    if (mine && phase === 'waiting') ctx.ws.send({ cmd: 'rec_stop', pair, only_waiting: true });
    pair = p || ctx.pair;
    phase = null;
    mine = false;
    closeSaved();
    render(null);
  });

  ctx.store.on('event', (ev) => {
    const d = ev.data || {};
    if (ev.kind === 'saved' && d.recorded) {
      if (d.pair === ctx.pair && !ctx.store.state?.rec) {
        savedCard(d.trick, d.reason);
        status.textContent = `Saved as ${d.trick.name}`;
      } else {
        ctx.ui.toast(`${d.pair === ctx.pair ? '' : `Arm ${d.pair}: `}${d.trick.name} saved in Tricks`, 'ok');
      }
    } else if (ev.kind === 'saved' && saved) {
      if (d.deleted === saved.trick.id) closeSaved();
      else if (d.renamed && d.trick?.id === saved.trick.id) saved.field.setName(d.trick.name);
    } else if (ev.kind === 'teleop' && !d.active && d.reason === 'move' && phase === 'recording') {
      ctx.ui.toast('Leader released. Still recording.', 'info');
    }
  });

  render(ctx.store.state);
}
