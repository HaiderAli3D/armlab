// Teach mode: relax the arm, pose it by hand, snapshot keyframes (K) into a filmstrip,
// edit per-frame durations, reorder/delete, play back (optionally looping) and save
// the result as a user trick.
//
// With a leader arm: "Record from leader" captures the follower's motion while the leader
// drives it (record_start / record_stop, 10 Hz). A recording is ONE filmstrip item
// {rec: true, keyframes, duration, frames}; it plays (and saves) with interp "linear".
// K also adds a keyframe while the leader drives (TELEOP).

import { h, applyJointVars, icon } from './icons.js';
import { ensureArmed, sleep } from './tricks.js';
import { hasLeader, isTeleop, leaderLive } from './leader.js';

const DRAFT_KEY = 'armlab.teach.draft';   // per-viewer convenience: survive a reload
const DEG_PER_TICK = 360 / 4096;
const MAX_KEYFRAMES = 3000;               // server limit per trick (PROTOCOL.md)
const isRec = (f) => !!f?.rec;
const dur = (f) => (isRec(f) ? Number(f.duration) || 0 : Number(f.t) || 0);

export default function init(ctx) {
  const root = ctx.ui.mount.teach;
  applyJointVars(root, ctx.config);
  root.classList.add('m-teach');

  let frames = loadDraft();     // [{pose:[5 deg], grip:%, t:s} | {rec:true, keyframes, duration, frames}]
  let recBusy = false;          // record_start / record_stop in flight
  let wasRecording = false;
  let leaderShown = false;      // empty-strip hint mentions the leader only when one exists
  let loop = false;
  let lastK = 0;
  let stopGhost = null;      // stop fn of the hover ghost preview
  let armSeq = 0;            // bumped when another arm is selected (stale replies check it)
  let myPair = ctx.pair;     // the arm the live state above belongs to

  // --- layout ---------------------------------------------------------------
  const banner = h('div.m-banner.m-banner-warn', { role: 'status' },
    h('span', { html: icon('hand', 22) }),
    h('b', {}, 'Arm is limp - support it'),
    h('span', {}, 'Hold the arm while you pose it. Press K (or Add keyframe) at each pose.'));
  banner.hidden = true;

  const startBtn = h('button.m-btn.m-btn-warn', { onclick: startTeach }, h('span', { html: icon('hand', 18) }), 'Start teaching');
  const addBtn = h('button.m-btn.m-btn-primary', { onclick: addFrame, title: 'Snapshot the current pose (K)' },
    h('span', { html: icon('camera', 18) }), 'Add keyframe', h('kbd', {}, 'K'));
  const playBtn = h('button.m-btn', { onclick: playFrames }, h('span', { html: icon('play', 16) }), 'Play');
  const stopBtn = h('button.m-btn.m-btn-danger', { onclick: stopPlay, hidden: true }, h('span', { html: icon('stop', 16) }), 'Stop');
  const loopBtn = h('button.m-btn.m-toggle', { onclick: toggleLoop, 'aria-pressed': 'false', title: 'Repeat playback until stopped' },
    h('span', { html: icon('loop', 16) }), 'Loop');
  const clearBtn = h('button.m-btn.m-btn-ghost', { onclick: clearAll, title: 'Remove all keyframes' }, h('span', { html: icon('trash', 16) }), 'Clear');
  const nameIn = h('input.m-input', { type: 'text', placeholder: 'Name your trick', maxlength: '32', 'aria-label': 'Trick name' });
  const saveBtn = h('button.m-btn', { onclick: saveTrick }, h('span', { html: icon('save', 16) }), 'Save as trick');
  // No stopPropagation: keys.js must still see Esc (FREEZE); it already ignores other keys
  // while a text/number field has focus.
  nameIn.addEventListener('keydown', (e) => { if (e.key === 'Enter') saveTrick(); });

  // Record from leader (shown only when a leader arm exists)
  const recBtn = h('button.m-btn.m-btn-rec', { onclick: toggleRecord, title: 'Record the motion while the leader drives (starts Leader drives if needed)' },
    h('span.m-rec-dot'), h('span.m-rec-label', {}, 'Record from leader'));
  const recTime = h('span.m-rec-time');
  const recGroup = h('div.m-tc-group.m-tc-rec', { hidden: true }, recBtn, recTime);

  const info = h('span.m-muted.m-tc-info');
  const strip = h('div.m-strip', { 'aria-label': 'Keyframes' });

  root.append(
    banner,
    h('div.m-tc-bar', {},
      h('div.m-tc-group', {}, startBtn, addBtn),
      recGroup,
      h('div.m-tc-group', {}, playBtn, stopBtn, loopBtn, clearBtn),
      h('div.m-tc-group.m-tc-save', {}, nameIn, saveBtn)),
    h('div.m-tc-head', {}, h('h3.m-sec', { html: `${icon('film', 16)} Filmstrip` }), info),
    strip);

  // --- helpers --------------------------------------------------------------
  function saveDraft() { try { localStorage.setItem(DRAFT_KEY, JSON.stringify(frames)); } catch { /* ignore */ } }
  function loadDraft() {
    try {
      const v = JSON.parse(localStorage.getItem(DRAFT_KEY) || '[]');
      return Array.isArray(v) ? v.filter((f) => Array.isArray(f.pose) || (isRec(f) && Array.isArray(f.keyframes))) : [];
    } catch { return []; }
  }
  const total = () => frames.reduce((s, f) => s + dur(f), 0);
  /** Keyframes sent to the server: recordings expand into their 0.1 s samples. */
  const hasRec = () => frames.some(isRec);
  // In a linear (recorded) trick, hand keyframes and the first sample of each take (the join
  // from the previous item) are cosine-eased, so they don't start or stop with a jolt.
  const flatten = () => {
    const mixed = hasRec();
    return frames.flatMap((f) => (isRec(f)
      ? f.keyframes.map((k, i) => ({ pose: k.pose, grip: k.grip, t: k.t, ...(mixed && i === 0 ? { ease: true } : {}) }))
      : [{ pose: f.pose, grip: f.grip, t: f.t, ...(mixed ? { ease: true } : {}) }]));
  };
  const interpOf = () => (hasRec() ? 'linear' : 'cosine');
  const asSix = (f) => [...f.pose.slice(0, 5).map((v) => v ?? 0), f.grip ?? 50];

  /** Half-span of joint i in user units (deg), from live state min/max. */
  function halfSpan(i) {
    const j = ctx.store.state?.joints?.[i];
    if (!j || j.max == null) return 180;
    return Math.max(1, ((j.max - j.min) / 2) * DEG_PER_TICK);
  }

  function miniBars(f) {
    const vals = asSix(f);
    return h('div.m-mini', {}, ...vals.map((v, i) => {
      // Joints 0-4: bipolar bar from the centre. Gripper: 0..100 from the left.
      let left; let width;
      if (i === 5) { left = 0; width = Math.max(0, Math.min(100, v)); } else {
        const frac = Math.max(-1, Math.min(1, v / halfSpan(i)));
        left = frac < 0 ? 50 + frac * 50 : 50;
        width = Math.abs(frac) * 50;
      }
      return h('div.m-mini-row', { title: `${ctx.config?.joints?.[i]?.nick || i + 1}: ${v.toFixed(0)}${i === 5 ? '%' : '°'}` },
        h('div.m-mini-track', { class: i === 5 ? 'is-grip' : '' },
          h('div.m-mini-fill', { style: { left: `${left}%`, width: `${Math.max(width, 2)}%`, background: `var(--j${i + 1})` } })));
    }));
  }

  function render() {
    const n = frames.length;
    const nRec = frames.filter(isRec).length;
    const nKey = n - nRec;
    const parts = [];
    if (nKey) parts.push(`${nKey} keyframe${nKey === 1 ? '' : 's'}`);
    if (nRec) parts.push(`${nRec} recording${nRec === 1 ? '' : 's'}`);
    info.textContent = n ? `${parts.join(' + ')} · ${total().toFixed(1)} s at 100% speed${nRec ? ' · smooth (linear) playback' : ''}` : '';
    if (!n) {
      const lead = hasLeader(ctx.store.state);
      strip.replaceChildren(h('div.m-strip-empty', {},
        h('span', { html: icon('film', 28) }),
        h('div', {}, h('b', {}, 'No keyframes yet.'), ' Click ', h('b', {}, 'Start teaching'),
          ', pose the arm by hand, then press ', h('kbd', {}, 'K'), ' for each pose.',
          lead ? h('span', {}, ' Or click ', h('b', {}, 'Record from leader'), ' and move the leader arm.') : null)));
    } else {
      strip.replaceChildren(...frames.map((f, idx) => {
        if (isRec(f)) return recTile(f, idx, n);
        const tIn = h('input.m-input.m-dur', {
          type: 'number', min: '0.2', max: '10', step: '0.1', value: Number(f.t).toFixed(1),
          'aria-label': `Duration of keyframe ${idx + 1} in seconds`,
          onchange: (e) => {
            const v = Math.max(0.2, Math.min(10, parseFloat(e.target.value) || 1));
            f.t = Math.round(v * 10) / 10; e.target.value = f.t.toFixed(1); saveDraft(); render();
          },
        });
        return h('div.m-frame', {
          dataset: { i: idx },
          onmouseenter: () => ghost(f),
          onmouseleave: unghost,
        },
        h('div.m-frame-top', {}, h('span.m-frame-n', {}, String(idx + 1)),
          h('div.m-frame-ctl', {},
            h('button.m-icon-btn', { title: 'Move earlier', 'aria-label': 'Move earlier', disabled: idx === 0, html: icon('left', 14), onclick: () => move(idx, -1) }),
            h('button.m-icon-btn', { title: 'Move later', 'aria-label': 'Move later', disabled: idx === n - 1, html: icon('right', 14), onclick: () => move(idx, 1) }),
            h('button.m-icon-btn.m-danger-hover', { title: 'Delete keyframe', 'aria-label': 'Delete keyframe', html: icon('x', 14), onclick: () => del(idx) }))),
        miniBars(f),
        h('label.m-frame-dur', {}, h('span', { html: icon('clock', 12) }), tIn, h('span', {}, 's')));
      }));
    }
    playBtn.disabled = n === 0;
    const nFlat = nKey + frames.reduce((s, f) => s + (isRec(f) ? f.keyframes.length : 0), 0);
    saveBtn.disabled = nFlat < 2;
    saveBtn.title = nFlat < 2 ? 'Add at least 2 keyframes' : 'Save as a trick in the Tricks tab';
    clearBtn.disabled = n === 0;
  }

  /** One filmstrip item for a whole leader recording: sparkline of the 6 joints over time. */
  function recTile(f, idx, n) {
    const kfs = f.keyframes;
    const W = 220; const H = 64;
    const step = Math.max(1, Math.ceil(kfs.length / 220));
    const lines = [0, 1, 2, 3, 4, 5].map((i) => {
      const pts = [];
      for (let k = 0; k < kfs.length; k += step) {
        const kf = kfs[k];
        const v = i === 5 ? kf.grip : kf.pose?.[i];
        if (typeof v !== 'number') continue;
        const frac = i === 5 ? v / 50 - 1 : Math.max(-1, Math.min(1, v / halfSpan(i)));
        const x = kfs.length > 1 ? (k / (kfs.length - 1)) * W : W / 2;
        pts.push(`${x.toFixed(1)},${(H / 2 - frac * (H / 2 - 4)).toFixed(1)}`);
      }
      return `<polyline points="${pts.join(' ')}" fill="none" stroke="var(--j${i + 1})" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round" opacity=".9"/>`;
    }).join('');
    const spark = h('div.m-rec-spark', {
      html: `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" width="100%" height="100%"><line x1="0" y1="${H / 2}" x2="${W}" y2="${H / 2}" stroke="currentColor" stroke-width="1" opacity=".25"/>${lines}</svg>`,
    });
    return h('div.m-frame.m-frame-rec', { dataset: { i: idx }, onmouseenter: () => ghost(f), onmouseleave: unghost },
      h('div.m-frame-top', {}, h('span.m-rec-badge', {}, h('span.m-rec-dot'), 'REC'),
        h('div.m-frame-ctl', {},
          h('button.m-icon-btn', { title: 'Move earlier', 'aria-label': 'Move earlier', disabled: idx === 0, html: icon('left', 14), onclick: () => move(idx, -1) }),
          h('button.m-icon-btn', { title: 'Move later', 'aria-label': 'Move later', disabled: idx === n - 1, html: icon('right', 14), onclick: () => move(idx, 1) }),
          h('button.m-icon-btn.m-danger-hover', { title: 'Delete recording', 'aria-label': 'Delete recording', html: icon('x', 14), onclick: () => del(idx) }))),
      spark,
      h('div.m-rec-foot', {}, h('b', {}, `Recording ${Number(f.duration || 0).toFixed(1)} s`), h('span.m-muted', {}, `${f.frames ?? kfs.length} frames`)));
  }

  // Hold the ghost on a frame's pose. A one-keyframe "preview" is used instead of
  // setPose(..,'ghost') because the shell keeps driving the ghost with the live target.
  function ghost(f) {
    unghost();
    try {
      if (isRec(f)) {
        // Whole recording on the ghost, starting from its first sample.
        const k0 = f.keyframes[0];
        stopGhost = ctx.twin?.previewKeyframes?.(f.keyframes, k0 ? [...k0.pose, k0.grip] : null) || null;
        return;
      }
      const p = asSix(f);
      stopGhost = ctx.twin?.previewKeyframes?.([{ pose: p.slice(0, 5), grip: p[5], t: 1 }], p) || null;
    } catch { /* optional */ }
  }
  function unghost() {
    if (stopGhost) { try { stopGhost(); } catch { /* ignore */ } stopGhost = null; }
  }

  function move(i, d) {
    const j = i + d;
    if (j < 0 || j >= frames.length) return;
    [frames[i], frames[j]] = [frames[j], frames[i]];
    saveDraft(); render();
  }
  function del(i) { frames.splice(i, 1); unghost(); saveDraft(); render(); }

  async function clearAll() {
    if (!frames.length) return;
    if (!(await ctx.ui.confirm('Clear the filmstrip?', `<p>Remove all ${frames.length} item${frames.length === 1 ? '' : 's'}?</p>`, { ok: 'Clear', danger: true }))) return;
    frames = []; saveDraft(); render();
  }

  // --- actions --------------------------------------------------------------
  async function startTeach() {
    try {
      await ctx.ws.request({ cmd: 'teach_start' });
      ctx.ui.toast('Arm relaxed - pose it by hand and press K', 'info');
    } catch (err) { ctx.ui.toast(`Could not start teaching: ${err?.message || err}`, 'error'); }
  }

  async function addFrame() {
    const st = ctx.store.state?.state;
    if (st !== 'TEACH' && st !== 'TELEOP') {
      ctx.ui.toast(hasLeader(ctx.store.state)
        ? 'Click "Start teaching" (or turn on Leader drives) first.'
        : 'Click "Start teaching" first so you can move the arm by hand.', 'warn');
      return;
    }
    try {
      const r = await ctx.ws.request({ cmd: 'teach_snapshot' });
      const p = r?.pose;
      if (!Array.isArray(p) || p.length < 6) throw new Error('no pose in reply');
      frames.push({ pose: p.slice(0, 5).map((v) => round1(v)), grip: round1(p[5]), t: 1.0 });
      saveDraft(); render();
      ctx.sound?.blip?.();
      strip.lastElementChild?.scrollIntoView?.({ behavior: 'smooth', inline: 'end', block: 'nearest' });
      strip.lastElementChild?.classList.add('is-new');
    } catch (err) { ctx.ui.toast(`Snapshot failed: ${err?.message || err}`, 'error'); }
  }

  async function playFrames() {
    if (!frames.length) return;
    unghost();
    const kfs = flatten();
    if (kfs.length > MAX_KEYFRAMES) { ctx.ui.toast(`Too long to play: ${kfs.length} keyframes (max ${MAX_KEYFRAMES})`, 'warn'); return; }
    if (!(await ensureArmed(ctx, 'play your keyframes'))) return;
    try {
      await ctx.ws.request({ cmd: 'play', name: 'teach', keyframes: kfs, interp: interpOf() });
    } catch (err) { ctx.ui.toast(`Playback failed: ${err?.message || err}`, 'error'); }
  }

  function stopPlay() { loop = false; syncLoop(); ctx.ws.send({ cmd: 'stop' }); }

  function toggleLoop() { loop = !loop; syncLoop(); }
  function syncLoop() { loopBtn.setAttribute('aria-pressed', String(loop)); loopBtn.classList.toggle('is-on', loop); }

  // --- record from leader ----------------------------------------------------
  async function toggleRecord() {
    if (recBusy) return;
    const s = ctx.store.state;
    if (s?.teleop?.recording) { await fetchRecording(); return; }
    if (!leaderLive(s)) { ctx.ui.toast('The leader arm is not ready', 'warn'); return; }
    recBusy = true; syncRec(s);
    unghost();
    const seq = armSeq;
    try {
      await ctx.ws.request({ cmd: 'record_start' });
      if (seq === armSeq) wasRecording = true;   // (not when the arm was switched meanwhile)
      ctx.sound?.blip?.(true);
    } catch (err) { ctx.ui.toast(`Could not record: ${err?.message || err}`, 'error'); } finally { recBusy = false; syncRec(ctx.store.state); }
  }

  /** record_stop: also used when recording ended by itself (FREEZE, full...), to keep the take.
   *  `pair` names the arm to ask when it is no longer the selected one (arm switch). */
  async function fetchRecording(quiet = false, pair = null) {
    if (recBusy) return;
    recBusy = true; syncRec(ctx.store.state);
    try {
      const r = await ctx.ws.request(pair ? { cmd: 'record_stop', pair } : { cmd: 'record_stop' });
      const kfs = Array.isArray(r?.keyframes) ? r.keyframes.filter((k) => Array.isArray(k.pose)) : [];
      if (kfs.length < 2) { if (!quiet) ctx.ui.toast('Nothing recorded: move the leader while recording', 'warn'); return; }
      frames.push({ rec: true, keyframes: kfs, duration: Number(r.duration) || kfs.length * (kfs[0].t || 0.1), frames: r.frames ?? kfs.length, interp: r.interp || 'linear' });
      saveDraft(); render();
      ctx.sound?.chime?.();
      strip.lastElementChild?.scrollIntoView?.({ behavior: 'smooth', inline: 'end', block: 'nearest' });
      strip.lastElementChild?.classList.add('is-new');
    } catch (err) {
      if (!quiet) ctx.ui.toast(`Recording failed: ${err?.message || err}`, 'error');
    } finally { recBusy = false; wasRecording = false; syncRec(ctx.store.state); }
  }

  function syncRec(s) {
    const present = hasLeader(s) || isTeleop(s);
    recGroup.hidden = !present;
    if (!present) return;
    const rec = !!s?.teleop?.recording;
    recBtn.classList.toggle('is-on', rec);
    recBtn.querySelector('.m-rec-label').textContent = rec ? 'Stop recording' : 'Record from leader';
    recBtn.disabled = recBusy || (!rec && !leaderLive(s));
    recTime.textContent = rec ? `${Number(s.teleop.rec_s || 0).toFixed(1)} s` : '';
    recTime.hidden = !rec;
  }

  async function saveTrick() {
    const name = nameIn.value.trim();
    const kfs = flatten();
    if (kfs.length < 2) { ctx.ui.toast('Add at least 2 keyframes first', 'warn'); return; }
    if (kfs.length > MAX_KEYFRAMES) { ctx.ui.toast(`Too long to save: ${kfs.length} keyframes (max ${MAX_KEYFRAMES})`, 'warn'); return; }
    if (!name) { nameIn.focus(); ctx.ui.toast('Give your trick a name', 'warn'); return; }
    const slug = name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 24) || 'trick';
    const trick = {
      id: `user-${slug}-${Date.now().toString(36).slice(-4)}`,
      name,
      icon: 'spark',
      desc: hasRec() ? `Recorded from the leader · ${total().toFixed(1)} s` : `Taught by hand · ${frames.length} keyframes`,
      builtin: false,
      interp: interpOf(),
      source: hasRec() ? 'leader' : 'teach',
      keyframes: kfs,
    };
    try {
      await ctx.ws.request({ cmd: 'save_trick', trick });
      // (the server's 'saved' event shows the toast + chime)
      ctx.ui.selectTab?.('tricks');
      nameIn.value = '';
      ctx.tricksApi?.refresh?.();
    } catch (err) { ctx.ui.toast(`Save failed: ${err?.message || err}`, 'error'); }
  }

  // Keys from the central handler (keys.js lower-cases them; return true = consumed).
  // K works from any tab while teaching; P / L / Delete only on the Teach tab.
  const onTeachTab = () => ctx.ui.tab === 'teach';
  ctx.keys?.onKey?.('k', () => {
    const now = performance.now();
    if (now - lastK < 250) return true;       // swallow accidental double taps
    lastK = now;
    const st = ctx.store.state?.state;
    if (st !== 'TEACH' && st !== 'TELEOP' && !onTeachTab()) return false;
    addFrame();
    return true;
  });
  ctx.keys?.onKey?.('p', () => { if (!onTeachTab()) return false; playFrames(); return true; });
  ctx.keys?.onKey?.('l', () => { if (!onTeachTab()) return false; toggleLoop(); return true; });
  ctx.keys?.onKey?.('delete', () => {
    if (!onTeachTab() || !frames.length) return false;
    // Delete the hovered frame if any, else the last one.
    const hov = strip.querySelector('.m-frame:hover');
    del(hov ? Number(hov.dataset.i) : frames.length - 1);
    return true;
  });

  // --- live state -----------------------------------------------------------
  ctx.store.on('state', (s) => {
    banner.hidden = s.state !== 'TEACH';
    root.classList.toggle('is-teaching', s.state === 'TEACH');
    startBtn.classList.toggle('is-on', s.state === 'TEACH');
    startBtn.lastChild.textContent = s.state === 'TEACH' ? 'Teaching...' : 'Start teaching';
    addBtn.disabled = s.state !== 'TEACH' && s.state !== 'TELEOP';
    addBtn.title = s.state === 'TELEOP' ? 'Snapshot the follower pose while the leader drives (K)' : 'Snapshot the current pose (K)';
    root.classList.toggle('is-recording', !!s.teleop?.recording);
    // Recording ended without our Stop (FREEZE, relax, full...): keep the take.
    const rec = !!s.teleop?.recording;
    if (rec) wasRecording = true;
    else if (wasRecording && !recBusy) fetchRecording(true);
    syncRec(s);
    const lp = hasLeader(s);
    if (lp !== leaderShown) { leaderShown = lp; if (!frames.length) render(); }

    const p = s.playing;
    const playingTeach = !!p && p.name === 'teach';
    playBtn.hidden = playingTeach;
    stopBtn.hidden = !playingTeach;

    // Highlight the keyframe currently being played (approximate, from progress).
    let cur = -1;
    if (playingTeach && frames.length) {
      const tt = (p.progress || 0) * total();
      let acc = 0;
      cur = frames.findIndex((f) => (acc += dur(f)) >= tt);
    }
    strip.querySelectorAll('.m-frame').forEach((el, i) => el.classList.toggle('is-cur', i === cur));
  });

  // Another arm was selected. The filmstrip (unsaved work) stays; everything that mirrors the
  // old arm's live state is reset so nothing is sent to the new arm by mistake: a running
  // leader recording is stopped on the OLD arm and kept as a take, looping ends, and the
  // banner / buttons fall back to "not teaching" until the new arm's first frame.
  ctx.store.on('pair', (p) => {
    const prev = myPair;
    myPair = p || ctx.pair;
    armSeq += 1;
    const recording = wasRecording;
    wasRecording = false;
    if (recording && prev && prev !== myPair) fetchRecording(true, prev);
    if (loop) { loop = false; syncLoop(); }
    unghost();
    banner.hidden = true;
    root.classList.remove('is-teaching', 'is-recording');
    startBtn.classList.remove('is-on');
    startBtn.lastChild.textContent = 'Start teaching';
    addBtn.disabled = true;
    playBtn.hidden = false;
    stopBtn.hidden = true;
    strip.querySelectorAll('.m-frame.is-cur').forEach((el) => el.classList.remove('is-cur'));
    syncRec(null);
  });

  ctx.store.on('event', (ev) => {
    // Any freeze / relax / fault cancels looping.
    if (['freeze', 'relax', 'fault', 'alarm'].includes(ev.kind) && loop) { loop = false; syncLoop(); }
    // Loop: restart ONLY after a natural finish. The server sends trick_done only then; a
    // {cmd:'stop'} from any Stop button (stage playbar, Tricks bar, gamepad) ends playback
    // without it, so those stops also end the loop.
    if (ev.kind === 'trick_done' && ev.data?.name === 'teach' && loop) {
      sleep(400).then(() => {
        const st = ctx.store.state;
        if (loop && st?.torque && !st.playing && st.state !== 'FAULT') playFrames();
      });
    }
  });

  syncLoop();
  render();
}

function round1(v) { return typeof v === 'number' ? Math.round(v * 10) / 10 : v; }
