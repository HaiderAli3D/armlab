// Teach mode: record a movement and repeat it exactly (PROTOCOL.md "Recorded movements").
//
// Press Record (or C), move the arm any way you like - a joint bar, the blue ball in the 3D view,
// the jog keys, the leader arm, or by hand with "Move by hand" on - and press Stop recording. The
// server starts the take at the first movement, saves it, and repeats it with the same timing.
// Below: every movement of yours (and tricks taught with poses in older versions), with Play,
// Repeat, Rename and Delete in sight. record.js holds the shared parts (ctx.recorder, the C key,
// the REC chip that shows on the other tabs).

import { h, applyJointVars, icon } from './icons.js';
import { ensureArmed, livePose } from './tricks.js';
import { leaderLive, isTeleop, toggleTeleop } from './leader.js';
import { clock, jointLines, nameField, ENDED } from './record.js';

const DRAFT_KEY = 'armlab.teach.draft';   // the pose filmstrip of older versions, never saved
const isRec = (t) => t.kind === 'recording';
const isPose = (t) => !!t.pose;
const length = (t) => (isRec(t) ? Number(t.duration) || 0 : (t.keyframes || []).reduce((s, k) => s + (Number(k.t) || 0), 0));

export default function init(ctx) {
  const root = ctx.ui.mount.teach;
  applyJointVars(root, ctx.config);
  root.classList.add('m-teach');

  let tricks = Array.isArray(ctx.store.tricks) ? ctx.store.tricks.slice() : [];
  let saved = null;          // { trick, field, reason } while the "Saved" row is up
  let newId = null;          // the tile to point out once
  let stopPreview = null;
  let handBusy = false;

  // --- layout ---------------------------------------------------------------
  const banner = h('div.m-banner.m-banner-warn', { role: 'status', hidden: true },
    h('span', { html: icon('hand', 22) }),
    h('b', {}, 'Arm is limp - support it'),
    h('span', {}, 'Move it by hand. While recording, that is recorded too.'));
  const recTxt = h('span', {}, 'Record');
  const recTime = h('span.m-rec-t');
  const recBtn = h('button.m-btn.m-btn-big.m-recbtn', { onclick: () => ctx.recorder?.toggle(), 'aria-keyshortcuts': 'C' },
    h('span.rec-ic'), recTxt, recTime, h('kbd', {}, 'C'));
  const handBtn = h('button.m-btn.m-btn-big.m-toggle.m-handbtn', {
    onclick: toggleHand, 'aria-pressed': 'false',
    title: 'The motors let go, so that you can move the arm by hand. Support it first.',
  }, h('span', { html: icon('hand', 18) }), 'Move by hand');
  let poseBusy = false;
  const poseBtn = h('button.m-btn.m-btn-big.m-posebtn', {
    onclick: savePose, title: 'Save where the arm is now. Click the pose later to go back there and hold.',
  }, h('span', { html: icon('target', 18) }), 'Save pose');
  const poseCount = h('span.m-muted');
  const poseGrid = h('div.m-tk-grid.m-pose-grid');
  const poseEmpty = h('p.m-muted.m-tk-empty', {}, 'No poses yet. Put the arm where you want it and press Save pose.');
  const sayTitle = h('b');
  const sayMore = h('span');
  const say = h('div.m-rec-say', {}, sayTitle, sayMore);
  const leadBtn = h('button.m-btn', { onclick: () => toggleTeleop(ctx), title: 'The follower copies the leader arm (O)', hidden: true },
    h('span', { html: icon('hand', 16) }), 'Leader drives');
  const savedRow = h('div.m-rec-saved', { hidden: true });
  const count = h('span.m-muted');
  const grid = h('div.m-tk-grid.m-mv-grid');
  const empty = h('p.m-muted.m-tk-empty', {}, 'Nothing yet. Press Record and move the arm.');
  const draftNote = h('div.m-mv-draft', { hidden: true });

  root.append(
    banner,
    h('div.m-rec-bar', {}, recBtn, handBtn, poseBtn, say, leadBtn),
    savedRow,
    draftNote,
    h('div.m-tc-head', {}, h('h3.m-sec', { html: `${icon('target', 16)} Your poses` }), poseCount),
    poseGrid, poseEmpty,
    h('div.m-tc-head', {}, h('h3.m-sec', { html: `${icon('film', 16)} Your movements` }), count),
    grid, empty);

  // --- the recorder -----------------------------------------------------------
  function renderBar(st) {
    const phase = st?.rec?.phase || null;
    const why = phase ? null : ctx.recorder?.blocked(st);
    const limp = st?.state === 'TEACH';
    recBtn.dataset.phase = phase || 'ready';
    recBtn.classList.toggle('is-blocked', !!why);
    recBtn.setAttribute('aria-disabled', String(!!why));
    recBtn.title = why || (phase === 'recording' ? 'Stop and save (C)' : phase ? 'Waiting for the first movement. Click to cancel (C)'
      : 'Record a movement: it starts when the arm moves (C)');
    recTxt.textContent = phase === 'recording' ? 'Stop recording' : phase ? 'Move the arm…' : 'Record';
    recTime.textContent = phase === 'recording' ? clock(st.rec.t) : '';
    poseBtn.disabled = poseBusy || !!phase || !st || st.state === 'ABSENT';
    poseBtn.title = phase ? 'Stop the recording first'
      : (!st || st.state === 'ABSENT') ? 'No arm connected'
        : 'Save where the arm is now. Click the pose later to go back there and hold.';
    handBtn.classList.toggle('is-on', limp);
    handBtn.setAttribute('aria-pressed', String(limp));
    const virt = !!st?.virtual && !limp;            // nobody can take hold of that one
    handBtn.disabled = handBusy || virt || (!limp && !!why && !phase);
    handBtn.title = virt ? 'A virtual arm cannot be moved by hand: use the joint bars, the blue ball or the leader'
      : 'The motors let go, so that you can move the arm by hand. Support it first.';
    banner.hidden = !limp;
    root.classList.toggle('is-teaching', limp);
    leadBtn.hidden = !(leaderLive(st) && !isTeleop(st) && !limp && st?.state !== 'PLAYING');

    let title; let more;
    if (phase === 'recording') {
      title = 'Recording…';
      more = limp ? 'Move the arm by hand. Press Stop recording or C when you are done.'
        : 'Press Stop recording or C when you are done. Pauses are kept.';
    } else if (phase === 'waiting') {
      if (st.playing) [title, more] = ['Going to the start pose…', 'Recording starts when you move the arm after that.'];
      else if (isTeleop(st) && st.teleop?.phase === 'catchup') [title, more] = ['Catching up with the leader…', 'Recording starts when you move it after that.'];
      else if (isTeleop(st)) [title, more] = ['Recording starts when the arm moves.', 'Move the leader arm.'];
      else if (limp) [title, more] = ['Recording starts when you move the arm.', 'Move it by hand.'];
      else [title, more] = ['Recording starts when the arm moves.', `Drag a joint bar or the blue ball in the 3D view${leaderLive(st) ? ', use the leader arm' : ''}, or switch on Move by hand.`];
    } else if (why) {
      [title, more] = ['Can’t record now', why];
    } else {
      [title, more] = ['Record a movement, then repeat it exactly.', 'Press Record, then move the arm any way you like: joint bars, the blue ball, the keys, the leader arm, or by hand.'];
    }
    if (sayTitle.textContent !== title) sayTitle.textContent = title;
    if (sayMore.textContent !== more) sayMore.textContent = more;
    if (phase && saved) closeSaved();
  }

  /** Move by hand: the motors let go (TEACH), or hold again where the arm is. */
  async function toggleHand() {
    if (handBusy) return;
    const limp = ctx.store.state?.state === 'TEACH';
    handBusy = true;
    renderBar(ctx.store.state);
    try {
      if (limp) await ensureArmed(ctx, 'hold the arm');
      else {
        await ctx.ws.request({ cmd: 'teach_start' });
        ctx.ui.toast('Arm limp: support it and move it by hand', 'info');
      }
    } catch (err) {
      ctx.ui.toast(`Could not ${limp ? 'hold the arm' : 'let go of the arm'}: ${err?.message || err}`, 'error');
    } finally { handBusy = false; renderBar(ctx.store.state); }
  }

  /** Save pose: the server stores where the arm is now (PROTOCOL.md "Saved poses"). */
  async function savePose() {
    if (poseBusy) return;
    poseBusy = true;
    renderBar(ctx.store.state);
    try { await ctx.ws.request({ cmd: 'save_pose' }); } catch (err) {
      ctx.ui.toast(`Could not save the pose: ${err?.message || err}`, 'error');
    } finally { poseBusy = false; renderBar(ctx.store.state); }
  }

  function showSaved(trick, reason) {
    const field = nameField(ctx, trick);
    saved = { trick, field };
    if (isPose(trick)) {
      savedRow.replaceChildren(
        h('span.rec-ok', { html: icon('check', 16) }),
        h('span.m-rec-in', {}, 'Pose saved as'),
        field,
        h('button.m-btn.m-btn-primary', { title: 'Move the arm to this pose and hold it there', onclick: () => goPose(trick) },
          h('span', { html: icon('target', 14) }), 'Go to pose'),
        h('button.m-icon-btn', { title: 'Close (it stays saved)', 'aria-label': 'Close', html: icon('x', 14), onclick: closeSaved }));
      savedRow.hidden = false;
      return;
    }
    savedRow.replaceChildren(
      h('span.rec-ok', { html: icon('check', 16) }),
      h('span.m-rec-in', {}, 'Saved as'),
      field,
      h('span.m-muted.m-rec-meta', {}, `${clock(trick.duration)} · ${ENDED[reason] || 'original speed'}`),
      h('button.m-btn.m-btn-primary', { onclick: () => ctx.tricksApi?.play(trick.id) }, h('span', { html: icon('play', 14) }), 'Play'),
      h('button.m-btn', { title: 'Play it again and again until you stop it', onclick: () => ctx.tricksApi?.play(trick.id, { loop: true }) },
        h('span', { html: icon('loop', 14) }), 'Repeat'),
      h('button.m-icon-btn', { title: 'Close (it stays saved)', 'aria-label': 'Close', html: icon('x', 14), onclick: closeSaved }));
    savedRow.hidden = false;
  }
  function closeSaved() { saved = null; savedRow.hidden = true; savedRow.replaceChildren(); }

  // --- your movements ---------------------------------------------------------
  function mine() {
    return tricks.filter((t) => t.builtin === false && !t.idle && !isPose(t))
      .sort((a, b) => isRec(b) - isRec(a) || (isRec(a) ? String(b.created).localeCompare(String(a.created)) : a.name.localeCompare(b.name)));
  }

  function tile(trick) {
    const rec = isRec(trick);
    const name = h('span.m-tk-name', {}, trick.name);
    const el = h('div.m-tk-tile.m-tk-rec', {
      dataset: { id: trick.id }, role: 'group', 'aria-label': trick.name,
      onmouseenter: () => preview(trick), onmouseleave: endPreview,
    },
    h('button.m-tk-spark', { title: `Play "${trick.name}"`, 'aria-label': `Play ${trick.name}`, onclick: () => play(trick),
      html: jointLines(rec ? trick.preview || [] : trick.keyframes || []) }),
    h('div.m-tk-recname', {}, name,
      h('button.m-icon-btn', { title: 'Rename', 'aria-label': `Rename ${trick.name}`, html: icon('pencil', 14), onclick: () => {
        const field = nameField(ctx, trick, { onDone: () => render() });
        name.replaceWith(field);
        field.focus();
        field.select();
      } })),
    h('div.m-tk-dur', rec ? { title: 'Plays as recorded: the Speed slider only changes the move to its start' } : {},
      rec ? `${clock(trick.duration)} · original speed` : `~${length(trick).toFixed(1)} s · poses`),
    h('div.m-tk-acts', {},
      h('button.m-btn.m-tk-play', { onclick: () => (el.classList.contains('is-playing') ? ctx.tricksApi?.stop() : play(trick)) }, 'Play'),
      rec ? h('button.m-btn.m-tk-again', { title: 'Play it again and again until you stop it', onclick: () => play(trick, true) }, h('span', { html: icon('loop', 14) }), 'Repeat') : null,
      h('button.m-icon-btn.m-danger-hover', { title: 'Delete', 'aria-label': `Delete ${trick.name}`, html: icon('trash', 15), onclick: () => ctx.tricksApi?.remove(trick.id) })),
    h('div.m-tk-tilebar'));
    if (trick.id === newId) { el.classList.add('is-new'); newId = null; }
    return el;
  }

  function poses() {
    return tricks.filter((t) => t.builtin === false && isPose(t))
      .sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
  }

  function goPose(trick) { endPreview(); ctx.tricksApi?.play(trick.id); }

  function poseTile(trick) {
    const name = h('span.m-tk-name', {}, trick.name);
    const el = h('div.m-tk-tile.m-tk-pose', {
      dataset: { id: trick.id }, role: 'group', 'aria-label': trick.name,
      onmouseenter: () => preview(trick), onmouseleave: endPreview,
    },
    h('button.m-tk-ico', { title: `Go to "${trick.name}" and hold`, 'aria-label': `Go to ${trick.name}`,
      onclick: () => goPose(trick), html: icon('target', 26) }),
    h('div.m-tk-recname', {}, name,
      h('button.m-icon-btn', { title: 'Rename', 'aria-label': `Rename ${trick.name}`, html: icon('pencil', 14), onclick: () => {
        const field = nameField(ctx, trick, { onDone: () => render() });
        name.replaceWith(field);
        field.focus();
        field.select();
      } })),
    h('div.m-tk-acts', {},
      h('button.m-btn.m-tk-play', { title: 'Move the arm to this pose and hold it there', onclick: () => goPose(trick) }, 'Go'),
      h('button.m-icon-btn.m-danger-hover', { title: 'Delete', 'aria-label': `Delete ${trick.name}`, html: icon('trash', 15), onclick: () => ctx.tricksApi?.remove(trick.id) })),
    h('div.m-tk-tilebar'));
    if (trick.id === newId) { el.classList.add('is-new'); newId = null; }
    return el;
  }

  function play(trick, loop = false) { endPreview(); ctx.tricksApi?.play(trick.id, loop ? { loop } : undefined); }

  function preview(trick) {
    if (ctx.store.state?.playing && !ctx.store.state?.idle) return;    // don't fight a real run
    endPreview();
    try {
      const p0 = isRec(trick) ? trick.preview?.[0] : null;
      stopPreview = p0
        ? ctx.twin?.previewKeyframes?.(trick.preview, [...p0.pose, p0.grip], { exact: true }) || null
        : ctx.twin?.previewKeyframes?.(trick.keyframes || [], livePose(ctx.store.state), { interp: trick.interp || 'cosine' }) || null;
    } catch (e) { console.warn('preview failed', e); }
  }
  function endPreview() {
    if (stopPreview) { try { stopPreview(); } catch { /* ignore */ } stopPreview = null; }
  }

  // Never replace the tiles under a pressed mouse button (the click that ends a rename would be
  // lost with its button), nor while a name is being typed: that render comes right after.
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
    if ((grid.contains(document.activeElement) || poseGrid.contains(document.activeElement))
      && document.activeElement.matches('.rec-name')) return;
    const ps = poses();
    poseGrid.replaceChildren(...ps.map(poseTile));
    poseEmpty.hidden = ps.length > 0;
    poseCount.textContent = ps.length ? `${ps.length}` : '';
    const list = mine();
    grid.replaceChildren(...list.map(tile));
    empty.hidden = list.length > 0;
    count.textContent = list.length ? `${list.length}` : '';
    syncPlaying(ctx.store.state);
  }

  function syncPlaying(st) {
    const p = st?.playing;
    poseGrid.querySelectorAll('.m-tk-tile').forEach((el) => {
      el.classList.toggle('is-playing', !!p && !st.idle && el.dataset.id === p.name);
    });
    grid.querySelectorAll('.m-tk-tile').forEach((el) => {
      const on = !!p && !st.idle && el.dataset.id === p.name;
      el.classList.toggle('is-playing', on);
      if (on) el.style.setProperty('--prog', `${Math.round(Math.max(0, Math.min(1, p.progress || 0)) * 100)}%`);
      const b = el.querySelector('.m-tk-play');
      if (b && b.textContent !== (on ? 'Stop' : 'Play')) b.textContent = on ? 'Stop' : 'Play';
    });
  }

  // --- poses from the old Teach tab that were never saved ------------------------
  function draftPoses() {
    try {
      const v = JSON.parse(localStorage.getItem(DRAFT_KEY) || '[]');
      return Array.isArray(v) ? v.filter((f) => Array.isArray(f.pose) || (f?.rec && Array.isArray(f.keyframes))) : [];
    } catch { return []; }
  }
  function renderDraft() {
    const frames = draftPoses();
    const n = frames.reduce((s, f) => s + (f.rec ? f.keyframes.length : 1), 0);
    draftNote.hidden = n < 2;
    if (n < 2) return;
    draftNote.replaceChildren(
      h('span', { html: icon('info', 16) }),
      h('span', {}, `You have ${frames.length} unsaved pose${frames.length === 1 ? '' : 's'} from an older version of Teach.`),
      h('button.m-btn', { onclick: keepDraft }, 'Save them as a movement'),
      h('button.m-btn.m-btn-ghost', { onclick: dropDraft }, 'Discard'));
  }
  async function keepDraft() {
    const frames = draftPoses();          // (another tab may have saved them meanwhile)
    if (!frames.length) { renderDraft(); return; }
    const mixed = frames.some((f) => f.rec);
    const keyframes = frames.flatMap((f) => (f.rec
      ? f.keyframes.map((k, i) => ({ pose: k.pose, grip: k.grip, t: k.t, ...(i === 0 ? { ease: true } : {}) }))
      : [{ pose: f.pose, grip: f.grip, t: f.t, ...(mixed ? { ease: true } : {}) }]));
    try {
      await ctx.ws.request({ cmd: 'save_trick', trick: {
        id: `taught-${Date.now().toString(36)}`, name: 'Taught poses', icon: 'spark', builtin: false,
        desc: `Taught by hand · ${frames.length} poses`, interp: mixed ? 'linear' : 'cosine', source: 'teach', keyframes,
      } });
      dropDraft();
    } catch (err) { ctx.ui.toast(`Could not save them: ${err?.message || err}`, 'error'); }
  }
  function dropDraft() {
    try { localStorage.removeItem(DRAFT_KEY); } catch { /* ignore */ }
    renderDraft();
  }

  // --- live updates -----------------------------------------------------------
  ctx.store.on('state', (st) => { renderBar(st); syncPlaying(st); });
  ctx.store.on('connection', (on) => { if (!on) renderBar(null); });
  ctx.store.on('pair', () => { closeSaved(); endPreview(); renderBar(null); });
  ctx.store.on('hello', () => {
    if (Array.isArray(ctx.store.tricks)) { tricks = ctx.store.tricks.slice(); render(); }
  });
  ctx.store.on('event', (ev) => {
    const d = ev.data || {};
    if (ev.kind !== 'saved') return;
    if (Array.isArray(d.tricks)) tricks = d.tricks;
    if (d.pose && d.trick && d.pair === ctx.pair) {
      newId = d.trick.id;
      showSaved(d.trick);
    } else if (d.recorded && d.pair === ctx.pair && !ctx.store.state?.rec) {
      newId = d.trick.id;
      showSaved(d.trick, d.reason);
    } else if (saved && d.deleted === saved.trick.id) closeSaved();
    else if (saved && d.renamed && d.trick?.id === saved.trick.id) saved.field.setName(d.trick.name);
    render();
  });

  window.addEventListener('storage', (e) => { if (e.key === DRAFT_KEY || e.key === null) renderDraft(); });

  renderBar(ctx.store.state);
  renderDraft();
  render();
}
