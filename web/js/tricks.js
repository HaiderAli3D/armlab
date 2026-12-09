// Tricks mode: grid of trick tiles with ghost preview on hover, click to play at once,
// progress + Stop, and the "Yours" section: recorded movements and tricks saved from Teach mode.
//
// Also exports shared helpers used by drive.js, teach.js, keys.js and gamepad.js:
//   ensureArmed(ctx, why)  -> Promise<bool>   (silently arms a relaxed arm, no dialogs)
//   livePose(state)        -> [6 user values] (pos of every joint)
//   ctx.tricksApi          = { playSelected(), play(id, {loop}), remove(id), stop(), refresh(), list() }

import { h, applyJointVars, icon, trickIcon, esc } from './icons.js';
import { clock, jointLines, nameField } from './record.js';
import { PROGRAM_TEXT, programDrives } from './program.js';

// ---------------------------------------------------------------------------
// Shared helpers

/** Current measured pose as 6 user-unit values (degrees x5, gripper %). */
export function livePose(state) {
  const j = state?.joints;
  if (!j || j.length < 6) return [0, 0, 0, 0, 0, 50];
  return j.slice(0, 6).map((x) => (typeof x.pos === 'number' ? x.pos : 0));
}

/** Nickname for joint i from config (falls back to name). */
export function jointNick(ctx, i) {
  const j = ctx.config?.joints?.[i];
  return j?.nick || j?.name || `Joint ${i + 1}`;
}

let armInFlight = null;   // { pair, promise }: the arm request in flight and the pair it is for

/**
 * Make sure torque is on before a motion command: arms silently when relaxed (the server
 * eases any out-of-range joint back in on its own). Resolves true when the arm is holding.
 * The `why` argument is kept for callers; it is only used in the error toast.
 * Resolves false when another arm (pair) was selected meanwhile, so the caller's follow-up
 * command (play, pose, set_target...) never lands on the arm the user switched to.
 */
export function ensureArmed(ctx, why = 'do that') {
  if (programDrives(ctx.store.state)) {          // before `torque`: that is the program's
    ctx.ui.toast(PROGRAM_TEXT, 'info', { key: 'program' });
    return Promise.resolve(false);
  }
  if (ctx.store.state?.torque) return Promise.resolve(true);
  // No follower plugged in: nothing to arm. Stay quiet; the stage and panels already say so.
  if (ctx.store.state?.state === 'ABSENT') return Promise.resolve(false);
  const pair = ctx.pair;
  const samePair = () => ctx.pair === pair;
  if (armInFlight?.pair === pair) return armInFlight.promise;   // gamepad + click double-trigger guard
  const promise = (async () => {
    try {
      await ctx.ws.request({ cmd: 'arm', confirm: true });
      await waitFor(() => !samePair() || ctx.store.state?.torque, 1500);
      return samePair() && !!ctx.store.state?.torque;
    } catch (err) {
      if (samePair()) ctx.ui.toast(`Could not ${why}: ${err?.message || err}`, 'error');
      return false;
    } finally {
      if (armInFlight?.promise === promise) armInFlight = null;
    }
  })();
  armInFlight = { pair, promise };
  return promise;
}

export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function waitFor(pred, ms) {
  const t0 = performance.now();
  while (!pred() && performance.now() - t0 < ms) await sleep(50);
}

/** Seconds at 100% speed (sum of keyframe t). */
const isRec = (trick) => trick.kind === 'recording';
/** The Play button of a recording's tile stops it while it plays. */
function setPlayLabel(tile, on) {
  const b = tile.querySelector('.m-tk-play');
  if (b && b.textContent !== (on ? 'Stop' : 'Play')) b.textContent = on ? 'Stop' : 'Play';
}
function baseDuration(trick) {
  return (trick.keyframes || []).reduce((s, k) => s + (Number(k.t) || 0), 0);
}

// ---------------------------------------------------------------------------

export default function init(ctx) {
  const root = ctx.ui.mount.tricks;
  applyJointVars(root, ctx.config);
  root.classList.add('m-tricks');

  let tricks = Array.isArray(ctx.store.tricks) ? ctx.store.tricks.slice() : [];
  let selectedId = null;
  let busy = false;              // arming / play request in flight
  let busySeq = 0;               // bumped on an arm switch: an older request no longer owns `busy`
  let stopPreview = null;
  let wasPlaying = false;

  // --- layout ---------------------------------------------------------------
  const statusBar = h('div.m-tk-status');
  const progFill = h('div.m-prog-fill');
  const progName = h('span.m-tk-pname', {}, '');
  const stopBtn = h('button.m-btn.m-btn-danger', { onclick: () => stop(), title: 'Stop trick' }, h('span', { html: icon('stop', 16) }), 'Stop');
  statusBar.append(
    h('div.m-tk-pinfo', {}, h('span.m-tk-label', {}, 'Playing'), progName),
    h('div.m-prog', {}, progFill),
    stopBtn,
  );
  const hint = h('div.m-tk-hint', {},
    h('span', { html: icon('info', 16) }),
    'Hover a tile to preview it on the ghost. Click to play.');
  const builtinGrid = h('div.m-tk-grid');
  // Idle animations: gentle loops the arm can be left doing (PROTOCOL.md "Idle animations").
  const AUTO_CHOICES = [[0, 'Off'], [30, 'After 30 s'], [120, 'After 2 min'], [600, 'After 10 min']];
  const autoSel = h('select.m-tk-auto', {
    'aria-label': 'Start idling by itself when the arm is left alone',
    title: 'Only an arm that is already armed and holding starts idling by itself',
    onchange: (e) => setAuto(Number(e.target.value)),
  }, ...AUTO_CHOICES.map(([v, t]) => h('option', { value: String(v) }, t)));
  const idleHead = h('div.m-tk-idlehead', {},
    h('h3.m-sec', {}, 'Idle'),
    h('span.m-muted', {}, 'Keeps going until you stop it or move the arm.'),
    h('label.m-tk-autolab', {}, 'When left alone', autoSel));
  const idleGrid = h('div.m-tk-grid.m-tk-idlegrid');
  const userHead = h('h3.m-sec', {}, 'Yours');
  const userGrid = h('div.m-tk-grid');
  const userEmpty = h('p.m-muted.m-tk-empty', {}, 'Nothing yet. Press Record above the 3D view and move the arm, or build a move from poses in Teach.');
  const builtinHead = h('h3.m-sec', {}, 'Built in');
  root.append(h('div.m-tk-top', {}, hint, statusBar), userHead, userGrid, userEmpty, builtinHead, builtinGrid, idleHead, idleGrid);

  // --- rendering ------------------------------------------------------------
  function speedPct() { return ctx.store.state?.speed_pct || ctx.config?.speed_default_pct || 100; }

  function durationLabel(trick) {
    const s = baseDuration(trick) / (speedPct() / 100);
    return `~${s < 10 ? s.toFixed(1) : s.toFixed(0)} s`;
  }

  function tile(trick) {
    const del = trick.builtin === false
      ? h('button.m-tk-del', {
        title: `Delete "${trick.name}"`, 'aria-label': `Delete ${trick.name}`, html: icon('trash', 16),
        onclick: (e) => { e.stopPropagation(); remove(trick); },
      })
      : null;
    const el = h('button.m-tk-tile', {
      dataset: { id: trick.id },
      title: trick.desc || trick.name,
      onclick: () => play(trick.id),
      onmouseenter: () => preview(trick),
      onmouseleave: endPreview,
      onfocus: () => { selectedId = trick.id; markSelected(); preview(trick); },
      onblur: endPreview,
    },
    h('div.m-tk-ico', { html: icon(trickIcon(trick), 30) }),
    h('div.m-tk-body', {},
      h('div.m-tk-name', {}, trick.name || trick.id),
      h('div.m-tk-desc', {}, trick.desc || ''),
      h('div.m-tk-meta', {},
        h('span.m-tk-dur', {}, h('span', { html: icon('clock', 13) }), h('span.m-tk-durv', {}, durationLabel(trick))))),
    h('div.m-tk-tilebar'),
    del);
    return el;
  }

  /** A recorded movement: its joints over time, and everything you can do with it in sight. */
  function recTile(trick) {
    const name = h('span.m-tk-name', {}, trick.name);
    const el = h('div.m-tk-tile.m-tk-rec', {
      dataset: { id: trick.id }, role: 'group', 'aria-label': trick.name,
      onmouseenter: () => preview(trick), onmouseleave: endPreview,
    },
    h('button.m-tk-spark', { title: `Play "${trick.name}"`, 'aria-label': `Play ${trick.name}`, onclick: () => play(trick.id), html: jointLines(trick.preview || []) }),
    h('div.m-tk-recname', {}, name,
      h('button.m-icon-btn', { title: 'Rename', 'aria-label': `Rename ${trick.name}`, html: icon('pencil', 14), onclick: () => {
        const field = nameField(ctx, trick, { onDone: () => render() });
        name.replaceWith(field);
        field.focus();
        field.select();
      } })),
    h('div.m-tk-dur', { title: 'Plays as recorded: the Speed slider only changes the move to its start' }, `${clock(trick.duration)} · original speed`),
    h('div.m-tk-acts', {},
      h('button.m-btn.m-tk-play', { onclick: () => (el.classList.contains('is-playing') ? stop() : play(trick.id)) }, 'Play'),
      h('button.m-btn.m-tk-again', { title: 'Play it again and again until you stop it', onclick: () => play(trick.id, { loop: true }) }, h('span', { html: icon('loop', 14) }), 'Repeat'),
      h('button.m-icon-btn.m-danger-hover', { title: 'Delete', 'aria-label': `Delete ${trick.name}`, html: icon('trash', 15), onclick: () => remove(trick) })),
    h('div.m-tk-tilebar'));
    return el;
  }

  const SHUFFLE = { id: '__shuffle', name: 'Shuffle', icon: 'loop', idle: true, keyframes: [],
    desc: 'One idle move after another, at random' };

  function idleTile(trick) {
    const shuffle = trick.id === SHUFFLE.id;
    return h('button.m-tk-tile.m-tk-idle', {
      dataset: { id: trick.id },
      title: trick.desc || trick.name,
      onclick: () => idle(shuffle ? null : trick.id),
      onmouseenter: () => { if (!shuffle) preview(trick); },
      onmouseleave: endPreview,
    },
    h('div.m-tk-ico', { html: icon(trickIcon(trick), 30) }),
    h('div.m-tk-body', {},
      h('div.m-tk-name', {}, trick.name || trick.id),
      h('div.m-tk-desc', {}, trick.desc || ''),
      h('div.m-tk-meta', {}, h('span.m-tk-dur', {}, h('span', { html: icon('loop', 13) }), h('span', {}, shuffle ? 'mix' : 'loops')))),
    h('div.m-tk-tilebar'));
  }

  // Never replace the tiles under a pressed mouse button (the click that ends a rename would be
  // lost with its button): that render comes right after the click.
  let pressed = false;
  let renderLater = false;
  window.addEventListener('pointerdown', () => { pressed = true; }, true);
  for (const type of ['pointerup', 'pointercancel']) {
    window.addEventListener(type, () => {
      pressed = false;
      if (renderLater) { renderLater = false; setTimeout(render, 0); }
    }, true);
  }

  function render() {
    if (pressed) { renderLater = true; return; }
    if (root.contains(document.activeElement) && document.activeElement.matches('.rec-name')) return;   // renaming: after that
    const idles = tricks.filter((t) => t.idle);
    const builtin = tricks.filter((t) => t.builtin !== false && !t.idle);
    // recorded movements first, the newest in front
    const mine = tricks.filter((t) => t.builtin === false && !t.idle)
      .sort((a, b) => isRec(b) - isRec(a) || (isRec(a) ? String(b.created).localeCompare(String(a.created)) : 0));
    idleHead.hidden = idleGrid.hidden = idles.length === 0;
    idleGrid.replaceChildren(...(idles.length > 1 ? [SHUFFLE] : []).concat(idles).map(idleTile));
    builtinGrid.replaceChildren(...builtin.map(tile));
    userGrid.replaceChildren(...mine.map((t) => (isRec(t) ? recTile(t) : tile(t))));
    userEmpty.hidden = mine.length > 0;
    if (!builtin.length) builtinGrid.append(h('p.m-muted', {}, 'No tricks loaded from the server.'));
    markSelected();
  }

  function markSelected() {
    root.querySelectorAll('.m-tk-tile').forEach((t) => t.classList.toggle('is-selected', t.dataset.id === selectedId));
  }

  function refreshDurations() {
    root.querySelectorAll('.m-tk-tile').forEach((el) => {
      const t = tricks.find((x) => x.id === el.dataset.id);
      const v = el.querySelector('.m-tk-durv');
      if (t && v && !isRec(t)) v.textContent = durationLabel(t);
    });
  }

  // --- preview --------------------------------------------------------------
  function preview(trick) {
    if (busy || (ctx.store.state?.playing && !ctx.store.state?.idle)) return;    // don't fight a real run
    endPreview();
    try {
      // previewKeyframes owns ghost visibility and hands it back on stop().
      const p0 = isRec(trick) ? trick.preview?.[0] : null;
      if (p0) {
        stopPreview = ctx.twin?.previewKeyframes?.(trick.preview, [...p0.pose, p0.grip], { exact: true }) || null;
        return;
      }
      stopPreview = ctx.twin?.previewKeyframes?.(trick.keyframes || [], livePose(ctx.store.state),
        { loop: !!trick.idle, interp: trick.interp || 'cosine' }) || null;
    } catch (e) { console.warn('preview failed', e); }
  }
  function endPreview() {
    if (stopPreview) { try { stopPreview(); } catch { /* ignore */ } stopPreview = null; }
  }

  // --- play -----------------------------------------------------------------
  async function play(id, { loop = false } = {}) {
    const trick = tricks.find((t) => t.id === id);
    if (!trick || busy) return;
    selectedId = id; markSelected();
    endPreview();
    if (ctx.store.state?.playing && !ctx.store.state?.idle) { ctx.ui.toast('A trick is already playing. Stop it first.', 'warn'); return; }
    busy = true;
    const seq = busySeq;
    try {
      // The server arms a relaxed arm by itself; ensureArmed just keeps the UI in step.
      if (!(await ensureArmed(ctx, `play "${trick.name}"`))) return;
      const r = await ctx.ws.request(loop ? { cmd: 'play', name: trick.id, loop } : { cmd: 'play', name: trick.id });
      if (r?.note) ctx.ui.toast(r.note, 'warn');
    } catch (err) {
      ctx.ui.toast(`Could not play: ${err?.message || err}`, 'error');
    } finally {
      if (seq === busySeq) busy = false;
    }
  }

  function stop() {
    ctx.ws.send({ cmd: 'stop' });
  }

  /** Start an idle animation: one trick looping (id), or a random mix (null). Clicking the
   *  one that is running stops it. */
  async function idle(id) {
    if (busy) return;
    const cur = ctx.store.state?.idle;
    if (cur && ((id === null && cur.mode === 'shuffle') || (id !== null && cur.mode === 'loop' && cur.name === id))) { stop(); return; }
    endPreview();
    if (ctx.store.state?.playing && !cur) { ctx.ui.toast('A trick is already playing. Stop it first.', 'warn'); return; }
    busy = true;
    const seq = busySeq;
    try {
      if (!(await ensureArmed(ctx, 'start idling'))) return;
      await ctx.ws.request(id === null ? { cmd: 'idle_start' } : { cmd: 'idle_start', name: id });
    } catch (err) {
      ctx.ui.toast(`Could not start idling: ${err?.message || err}`, 'error');
    } finally {
      if (seq === busySeq) busy = false;
    }
  }

  async function setAuto(seconds) {
    try {
      await ctx.ws.request({ cmd: 'idle_auto', seconds });
      ctx.ui.toast(seconds > 0 ? 'The arm will idle by itself when it is armed and left alone' : 'Idling by itself is off', 'info');
    } catch (err) { ctx.ui.toast(err?.message || String(err), 'warn'); }
  }

  async function remove(trick) {
    const ok = await ctx.ui.confirm('Delete trick?', `<p>Delete <b>${esc(trick.name)}</b>? This can't be undone.</p>`, { ok: 'Delete', danger: true });
    if (!ok) return;
    try {
      await ctx.ws.request({ cmd: 'delete_trick', id: trick.id });
      tricks = tricks.filter((t) => t.id !== trick.id);
      render();
      refresh();
    } catch (err) { ctx.ui.toast(`Delete failed: ${err?.message || err}`, 'error'); }
  }

  /** Reload tricks from GET /api/config (returns config + tricks list). */
  async function refresh() {
    try {
      const r = await fetch('/api/config', { cache: 'no-store' });
      const data = await r.json();
      const list = data.tricks || data?.config?.tricks;
      if (Array.isArray(list)) { tricks = list; render(); }
    } catch (e) { console.warn('trick refresh failed', e); }
  }

  // --- live updates -----------------------------------------------------------
  let lastSpeed = null;
  ctx.store.on('state', (s) => {
    const p = s.playing;
    statusBar.classList.toggle('is-on', !!p);
    hint.hidden = !!p;
    const idl = s.idle || null;
    const lab = statusBar.querySelector('.m-tk-label');
    if (lab) lab.textContent = idl ? 'Idling' : 'Playing';
    idleGrid.querySelectorAll('.m-tk-idle').forEach((el) => {
      const on = !!idl && (el.dataset.id === SHUFFLE.id ? idl.mode === 'shuffle' : idl.name === el.dataset.id);
      el.classList.toggle('is-idling', on);
    });
    if (document.activeElement !== autoSel) {
      const sec = Number(s.idle_after_s) || 0;
      const want = String(AUTO_CHOICES.reduce((best, [v]) => (Math.abs(v - sec) < Math.abs(best - sec) ? v : best), 0));
      if (autoSel.value !== want) autoSel.value = want;
    }
    if (p) {
      const pct = Math.max(0, Math.min(1, p.progress || 0)) * 100;
      progFill.style.width = `${pct}%`;
      const t = tricks.find((x) => x.id === p.name || x.name === p.name);
      progName.textContent = t ? t.name : p.name;
      root.querySelectorAll('.m-tk-tile').forEach((el) => {
        const on = t && el.dataset.id === t.id;
        el.classList.toggle('is-playing', !!on);
        if (on) el.style.setProperty('--prog', `${pct}%`);
        setPlayLabel(el, !!on);
      });
    } else if (wasPlaying) {
      root.querySelectorAll('.m-tk-tile.is-playing').forEach((el) => { el.classList.remove('is-playing'); setPlayLabel(el, false); });
    }
    wasPlaying = !!p;
    if (s.speed_pct !== lastSpeed) { lastSpeed = s.speed_pct; refreshDurations(); }
  });

  // Another arm was selected: what was playing / idling / arming belongs to the old arm. The
  // tricks list and the selected tile are not arm-specific and stay.
  ctx.store.on('pair', () => {
    busySeq += 1;
    busy = false;
    endPreview();
    wasPlaying = false;
    lastSpeed = null;
    statusBar.classList.remove('is-on');
    hint.hidden = false;
    progFill.style.width = '0%';
    progName.textContent = '';
    root.querySelectorAll('.m-tk-tile.is-playing, .m-tk-tile.is-idling')
      .forEach((el) => { el.classList.remove('is-playing', 'is-idling'); setPlayLabel(el, false); });
  });

  // A fresh hello (e.g. after a reconnect) carries the current tricks list.
  ctx.store.on('hello', () => {
    if (Array.isArray(ctx.store.tricks)) { tricks = ctx.store.tricks.slice(); render(); }
  });

  ctx.store.on('event', (ev) => {
    if (ev.kind !== 'saved') return;
    if (Array.isArray(ev.data?.tricks)) { tricks = ev.data.tricks; render(); } else refresh();
  });

  // Shared API for gamepad (A = play selected) and teach (refresh after save).
  ctx.tricksApi = {
    list: () => tricks.slice(),
    play,
    stop,
    remove: (id) => { const t = tricks.find((x) => x.id === id); if (t) remove(t); },
    refresh,
    playSelected: () => play(selectedId || tricks[0]?.id),
    get selected() { return selectedId; },
  };

  // P = play the selected trick (only while the Tricks tab is showing).
  ctx.keys?.onKey?.('p', () => {
    if (ctx.ui.tab !== 'tricks') return false;
    ctx.tricksApi.playSelected();
    return true;
  });

  render();
  if (!tricks.length) refresh();
}
