// Calibrate mode: read-only calibration table with live position, LeRobot export,
// and the re-calibration wizard (opened with the Re-calibrate button).
//
// Fast 2-click wizard:
//   Re-calibrate -> cal_begin (silent backup, arm limp) -> step 1 "Set middle"
//   Set middle   -> cal_middle (writes offsets AND starts the sweep) -> step 2 live min/max bars
//   Done         -> cal_done (stops the sweep, writes the limits at once; unswept joints keep
//                   their old range). Cancel (cal_cancel) any time; "Revert to previous
//                   calibration" (cal_revert, latest backup) is always available.
//
// Follower | Leader switch: the table, Export, Revert and the wizard act on the selected arm;
// every cal_* command carries "arm". One wizard at a time: while it runs, the switch is locked
// to the wizard's arm. "Swap arms" (swap_arms) exchanges which board is which (roles can also
// be set per board in the top bar's Arms popover, arms.js).

import { isVirtual } from './arms.js';
import { h, applyJointVars, icon } from './icons.js';
import { hasLeader, leaderOf } from './leader.js';
import { followerGone, programDrives } from './program.js';

const DEG_PER_TICK = 360 / 4096;
const SWEEP_OK_FRAC = 0.6;    // joint shown "done" when new span > 60% of old span
const WRIST_ROLL = 4;         // full-turn joint, nothing to sweep

const spanOf = (min, max) => (max ?? 0) - (min ?? 0);
const deg = (ticks) => ticks * DEG_PER_TICK;
const oldMin = (o) => o?.min ?? o?.range_min ?? o?.min_limit;
const oldMax = (o) => o?.max ?? o?.range_max ?? o?.max_limit;

export default function init(ctx) {
  const root = ctx.ui.mount.calibrate;
  applyJointVars(root, ctx.config);
  root.classList.add('m-cal');
  const joints = ctx.config?.joints || [];
  let arm = 'follower';         // arm shown in the table / used for Export / Revert / new wizard
  let wizArm = null;            // arm of the running wizard (fixed at cal_begin)
  let armSeq = 0;               // bumped when another pair is selected (stale replies check it)
  const jointsOf = (s, a) => (a === 'leader' ? leaderOf(s).joints || [] : s?.joints || []);
  const armName = (a) => (a === 'leader' ? 'leader' : 'follower');

  // =========================================================================
  // Follower | Leader switch, Swap arms, uncalibrated-leader hint
  const segF = h('button.m-seg-btn', { onclick: () => showArm('follower'), 'aria-pressed': 'true' }, 'Follower');
  const segL = h('button.m-seg-btn', { onclick: () => showArm('leader'), 'aria-pressed': 'false' }, 'Leader');
  const seg = h('div.m-seg', { role: 'group', 'aria-label': 'Arm to calibrate' }, segF, segL);
  const swapLink = h('button.m-link.m-swap', { onclick: doSwap, title: 'The boards are the wrong way round? Swap which one is the leader.' },
    h('span', { html: icon('loop', 13) }), 'Swap arms');
  const armInfo = h('span.m-muted.m-arm-info');
  const switchRow = h('div.m-arm-row', {}, seg, armInfo, swapLink);
  const uncalHint = h('div.m-hint', { hidden: true },
    h('span', { html: icon('warn', 16) }),
    h('span', {}, h('b', {}, 'Leader isn’t calibrated:'), ' run Re-calibrate on the leader so teleop maps correctly.'),
    h('button.m-btn.m-btn-ghost.m-hint-btn', { onclick: () => showArm('leader') }, 'Show leader'));

  function showArm(a) {
    a = a === 'leader' ? 'leader' : 'follower';
    if (step > 0 && wizArm && a !== wizArm) { ctx.ui.toast(`Calibration is running on the ${wizArm}`, 'warn'); return; }
    if (a === 'leader' && !hasLeader(ctx.store.state)) { ctx.ui.toast('Plug in the leader arm first', 'info'); return; }
    if (a === 'follower' && followerGone(ctx.store.state)) { ctx.ui.toast('Plug in the follower arm first', 'info'); return; }
    if (a !== arm) { exportOut.hidden = true; exportOut.replaceChildren(); }
    arm = a;
    syncSwitch(ctx.store.state);
    updateTable(ctx.store.state);
  }

  function syncSwitch(s) {
    const present = hasLeader(s);
    const fPresent = !followerGone(s);
    if (!present && arm === 'leader' && step === 0) { arm = 'follower'; exportOut.hidden = true; }
    // Only the leader is plugged in: show the leader.
    if (!fPresent && present && arm === 'follower' && step === 0) { arm = 'leader'; exportOut.hidden = true; updateTable(s); }
    switchRow.hidden = !present && fPresent && arm === 'follower';
    segF.setAttribute('aria-pressed', String(arm === 'follower'));
    segL.setAttribute('aria-pressed', String(arm === 'leader'));
    segL.disabled = !present || (step > 0 && wizArm === 'follower');
    segF.disabled = (step > 0 && wizArm === 'leader') || !fPresent;
    const l = leaderOf(s);
    const f = ctx.store.hello?.follower;
    const virt = isVirtual(s, arm);
    const anyVirt = isVirtual(s, 'follower') || isVirtual(s, 'leader');
    armInfo.textContent = arm === 'leader'
      ? `${l.sim ? 'virtual leader' : (l.port || '')}${l.usb_serial ? ` · USB ${l.usb_serial}` : ''}${l.state !== 'LIVE' ? ` · ${String(l.state).toLowerCase()}` : ''}`
      : programDrives(s) ? 'driven by a program' : !fPresent ? 'not plugged in'
        : `${s?.sim || virt ? 'virtual arm' : (s?.port || f?.port || '')}${f?.usb_serial ? ` · USB ${f.usb_serial}` : ''}`;
    swapLink.disabled = !present || !fPresent || anyVirt || step > 0;
    swapLink.title = !present || !fPresent ? 'Swap needs both arms plugged in (roles can also be set from the Arms list on the top bar)'
      : anyVirt ? 'Swap needs two real arms'
      : 'The boards are the wrong way round? Swap which one is the leader.';
    uncalHint.hidden = !(present && (l.uncalibrated ?? ctx.store.hello?.leader_uncalibrated));
    uncalHint.querySelector('.m-hint-btn').hidden = arm === 'leader';
    secTitle.innerHTML = `${icon('ruler', 16)} ${arm === 'leader' ? 'Leader' : 'Follower'} calibration (read from the motors)`;
    unlockText.textContent = virt ? 'A virtual arm needs no calibration.' : UNLOCK_TEXT;
    exportBtn.disabled = virt || exporting;
    revertLink.disabled = virt;
    recalBtn.disabled = virt || (arm === 'leader' && l.state !== 'LIVE') || (arm === 'follower' && !fPresent);
    recalBtn.title = virt ? 'A virtual arm needs no calibration' : recalBtn.disabled ? `The ${arm} must be plugged in` : 'Start re-calibration (a backup is saved automatically)';
  }

  async function doSwap() {
    swapLink.disabled = true;
    try {
      ctx.quietBoardsUntil = performance.now() + 4000;
      const r = await ctx.ws.request({ cmd: 'swap_arms' });
      const port = (role) => (r?.boards || []).find((b) => b.role === role && b.present !== false)?.port || r?.[role]?.port || '?';
      ctx.ui.toast(`Swapped: follower ${port('follower')}, leader ${port('leader')}`, 'ok');
    } catch (err) { ctx.ui.toast(`Swap failed: ${err?.message || err}`, 'error'); } finally { syncSwitch(ctx.store.state); }
  }

  // =========================================================================
  // Read-only table
  const rows = joints.map((j, i) => {
    const cells = {
      offset: h('td.m-num'), min: h('td.m-num'), max: h('td.m-num'), span: h('td.m-num'), raw: h('td.m-num'),
      marker: h('div.m-rng-mark'), soft: h('div.m-rng-soft'),
    };
    cells.tr = h('tr', { style: { '--c': `var(--j${i + 1})` } },
      h('td', {}, h('span.m-dot', { style: { background: `var(--j${i + 1})` } })),
      h('td.m-cal-nick', {}, j.nick || j.name, h('small', {}, j.name)),
      h('td.m-num', {}, String(j.id)),
      cells.offset, cells.min, cells.max, cells.span, cells.raw,
      h('td.m-cal-bar', {}, h('div.m-rng', {}, cells.soft, h('div.m-rng-mid'), cells.marker)));
    return cells;
  });
  const secTitle = h('h3.m-sec', { html: `${icon('ruler', 16)} Calibration (read from the motors)` });
  const table = h('table.m-table', {},
    h('thead', {}, h('tr', {}, ...['', 'Joint', 'ID', 'Offset', 'Min', 'Max', 'Span', 'Raw now', 'Where in range'].map((t) => h('th', {}, t)))),
    h('tbody', {}, ...rows.map((r) => r.tr)));

  function updateTable(s) {
    jointsOf(s, arm).forEach((j, i) => {
      const r = rows[i];
      if (!r) return;
      r.offset.textContent = j.offset ?? '-';
      r.min.textContent = j.min ?? '-';
      r.max.textContent = j.max ?? '-';
      r.span.textContent = j.max != null ? `${deg(spanOf(j.min, j.max)).toFixed(0)}°` : '-';
      r.raw.textContent = j.raw ?? '-';
      const span = Math.max(1, spanOf(j.min, j.max));
      const f = (j.raw - j.min) / span;
      r.marker.style.left = `${Math.max(-2, Math.min(102, f * 100))}%`;
      r.tr.classList.toggle('is-oor', !!j.out_of_range);
      r.soft.hidden = j.soft_min == null;
      if (j.soft_min != null) {
        r.soft.style.left = `${((j.soft_min - j.min) / span) * 100}%`;
        r.soft.style.right = `${((j.max - j.soft_max) / span) * 100}%`;
      }
    });
  }

  /** Blank the table (another pair was selected: its numbers come with its first frame). */
  function clearTable() {
    for (const r of rows) {
      for (const k of ['offset', 'min', 'max', 'span', 'raw']) r[k].textContent = '-';
      r.marker.style.left = '50%';
      r.soft.hidden = true;
      r.tr.classList.remove('is-oor');
    }
  }

  // --- export ---------------------------------------------------------------
  const exportOut = h('div.m-export', { hidden: true });
  const exportBtn = h('button.m-btn', { onclick: doExport }, h('span', { html: icon('download', 16) }), 'Export LeRobot JSON');
  let exporting = false;
  async function doExport() {
    exporting = true;
    exportBtn.disabled = true;
    const seq = armSeq;
    try {
      const r = await ctx.ws.request({ cmd: 'cal_export', arm });
      if (seq !== armSeq) return;   // that was the other pair's file: don't show it here
      const text = JSON.stringify(r?.json ?? {}, null, 2);
      const copyBtn = h('button.m-btn.m-btn-ghost', {
        onclick: async () => {
          try { await navigator.clipboard.writeText(text); ctx.ui.toast('Calibration JSON copied', 'ok'); } catch { ctx.ui.toast('Clipboard blocked - copy from the box', 'warn'); }
        },
      }, h('span', { html: icon('copy', 16) }), 'Copy JSON');
      exportOut.replaceChildren(
        h('div.m-export-path', {}, h('span.m-muted', {}, 'Saved to '), h('code', {}, r?.path || '(unknown path)')),
        copyBtn,
        h('details', {}, h('summary', {}, 'Show JSON'), h('pre.m-pre', {}, text)));
      exportOut.hidden = false;
    } catch (err) { ctx.ui.toast(`Export failed: ${err?.message || err}`, 'error'); } finally { exporting = false; syncSwitch(ctx.store.state); }
  }

  // =========================================================================
  // Re-calibrate entry: one click starts at once (silent backup on the server).
  const recalBtn = h('button.m-btn', { title: 'Start re-calibration (a backup is saved automatically)', onclick: () => startWizard() },
    h('span', { html: icon('ruler', 16) }), 'Re-calibrate');
  const revertLink = h('button.m-link', { onclick: doRevert, title: 'Write the latest backup back to the motors' },
    'Revert to previous calibration');
  const UNLOCK_TEXT = 'Only needed if a joint was re-assembled or the readings look wrong.';
  const unlockText = h('p.m-muted', {}, UNLOCK_TEXT);
  const unlockBox = h('div.m-unlock', {},
    h('div.m-unlock-title', { html: `${icon('ruler', 18)} Re-calibration` }),
    unlockText,
    recalBtn, h('p.m-small', {}, revertLink));

  // =========================================================================
  // Wizard
  const STEPS = ['Middle pose', 'Move every joint'];
  let step = 0;                 // 0 = closed, 1..2
  let oldCal = null;            // [{min,max}] snapshot before we start (old range ghost bars)
  let sweep = null;             // {min:[6], max:[6]} latest from state.cal
  let busy = false;
  let ending = false;           // cancel/revert in flight: don't auto-resume from a stale frame
  let stopGhost = null;         // stop fn for the middle-pose ghost
  const endGhost = () => { if (stopGhost) { try { stopGhost(); } catch { /* ignore */ } stopGhost = null; } };

  const stepper = h('ol.m-stepper');
  const body = h('div.m-wiz-body');
  const cancelBtn = h('button.m-btn.m-btn-ghost', { onclick: cancelWizard }, h('span', { html: icon('x', 16) }), 'Cancel');
  const wizard = h('div.m-wizard', { hidden: true },
    h('div.m-wiz-head', {}, h('h3.m-sec', { html: `${icon('ruler', 16)} Re-calibrate` }), stepper, cancelBtn),
    body);

  function openWizard(n) {
    unlockBox.hidden = true;
    wizard.hidden = false;
    goto(n);
  }

  function closeWizard() {
    wizard.hidden = true;
    unlockBox.hidden = false;
    step = 0;
    sweep = null;
    wizArm = null;
    endGhost();
    syncSwitch(ctx.store.state);
  }

  async function send(cmd, extra = {}) {
    busy = true; renderBody();
    try { return await ctx.ws.request({ cmd, arm: wizArm || arm, ...extra }); } finally { busy = false; renderBody(); }
  }

  const fail = (what) => (err) => ctx.ui.toast(`${what} failed: ${err?.message || err}`, 'error');

  async function startWizard() {
    if (busy) return;
    wizArm = arm;
    oldCal = jointsOf(ctx.store.state, arm).map((j) => ({ min: j.min, max: j.max }));
    sweep = null;
    openWizard(1);
    ctx.sound?.blip?.();
    const seq = armSeq;
    try { await send('cal_begin'); } catch (err) { fail('Re-calibrate')(err); if (seq === armSeq) closeWizard(); }
    syncSwitch(ctx.store.state);
  }

  async function cancelWizard() {
    ending = true;
    const a = wizArm || arm;
    closeWizard();
    try { await ctx.ws.request({ cmd: 'cal_cancel', arm: a }); ctx.ui.toast('Calibration cancelled', 'info'); } catch (err) { fail('Cancel')(err); } finally { ending = false; }
  }

  async function setMiddle() {
    const seq = armSeq;
    try { await send('cal_middle'); if (seq === armSeq) goto(2); } catch (err) { fail('Set middle')(err); }
  }

  async function done() {
    const seq = armSeq;
    try {
      const r = await send('cal_done');
      if (seq === armSeq) closeWizard();
      // The server's "saved" event shows the "Calibration saved" toast.
      for (const w of r?.warnings || []) ctx.ui.toast(`Calibration warning: ${w}`, 'warn');
    } catch (err) { fail('Save')(err); }
  }

  async function doRevert() {
    if (busy) return;
    ending = true;
    try {
      const a = wizArm || arm;
      closeWizard();
      await ctx.ws.request({ cmd: 'cal_revert', arm: a });   // "Calibration restored" toast comes as an event
    } catch (err) { fail('Revert')(err); } finally { ending = false; }
  }

  function goto(n) {
    step = n;
    stepper.replaceChildren(...STEPS.map((t, i) => h('li', {
      class: i + 1 < step ? 'is-done' : (i + 1 === step ? 'is-cur' : ''),
    }, h('span.m-step-n', { html: i + 1 < step ? icon('check', 14) : String(i + 1) }), h('span', {}, t))));
    // Step 1 shows the target "middle" pose (all zeros) on the ghost.
    endGhost();
    if (step === 1) {
      try { stopGhost = ctx.twin?.previewKeyframes?.([{ pose: [0, 0, 0, 0, 0], grip: 50, t: 1 }], [0, 0, 0, 0, 0, 50]) || null; } catch { /* optional */ }
    }
    renderBody(true);
  }

  // The follower's gripper is gripping: the server leaves it out of the calibration.
  function gripNote() {
    return wizArm !== 'leader' && ctx.store.state?.grip?.on
      ? ' The gripper is gripping, so it keeps holding and keeps its calibration.' : '';
  }

  function renderBody(rebuild = false) {
    if (step === 1) {
      body.replaceChildren(h('div.m-wiz-step', {},
        h('p.m-wiz-lead', {}, 'Put the arm in the middle pose, then click Set middle'),
        h('p.m-muted', {}, `${wizArm === 'leader' ? 'Calibrating the LEADER arm. ' : ''}The motors are limp now. Match the see-through ghost arm: upright, elbow bent, wrist straight, gripper half open.${gripNote()}`),
        h('button.m-btn.m-btn-primary.m-btn-big', { disabled: busy, onclick: setMiddle },
          busy ? 'Working...' : 'Set middle', h('span', { html: icon('right', 20) }))));
    } else if (step === 2) {
      renderSweep(rebuild);
    }
  }

  // --- step 2: sweep (already running on the server) -------------------------
  let sweepRows = [];
  const doneBtn = h('button.m-btn.m-btn-primary.m-btn-big', { onclick: done },
    h('span', { html: icon('save', 18) }), 'Done');

  function renderSweep(rebuild) {
    if (rebuild || !sweepRows.length) {
      sweepRows = joints.map((j, i) => {
        const fill = h('div.m-sw-fill', { style: { background: `var(--j${i + 1})` } });
        const ghostOld = h('div.m-sw-old');
        const live = h('div.m-sw-live');
        const status = h('span.m-sw-status');
        const row = h('div.m-sw-row', { style: { '--c': `var(--j${i + 1})` } },
          h('span.m-sw-name', {}, h('span.m-dot', { style: { background: `var(--j${i + 1})` } }), j.nick || j.name),
          h('div.m-sw-track', {}, ghostOld, fill, live),
          status);
        return { row, fill, ghostOld, live, status };
      });
      body.replaceChildren(h('div.m-wiz-step.m-wiz-sweep', {},
        h('p.m-wiz-lead', {}, `Move each ${wizArm === 'leader' ? 'leader ' : ''}joint all the way to both ends, then click Done`),
        h('p.m-muted', {}, `The bars grow as you go. A joint you skip keeps its old range. Wrist roll is a full turn: skip it.${gripNote()}`),
        h('div.m-sw-list', {}, ...sweepRows.map((r) => r.row)),
        doneBtn));
    }
    const s = ctx.store.state;
    const cal = s?.cal;
    if (cal?.min && cal?.max) sweep = { min: cal.min.slice(), max: cal.max.slice() };
    sweepRows.forEach((r, i) => {
      const o = cal?.old?.[i] ? { min: oldMin(cal.old[i]), max: oldMax(cal.old[i]) } : oldCal?.[i];
      if (o?.min != null) {
        r.ghostOld.style.left = `${(o.min / 4096) * 100}%`;
        r.ghostOld.style.width = `${(spanOf(o.min, o.max) / 4096) * 100}%`;
      }
      const raw = jointsOf(s, wizArm || arm)[i]?.raw;
      if (raw != null) r.live.style.left = `${(raw / 4096) * 100}%`;
      if (i === WRIST_ROLL) {
        r.fill.style.left = '0%'; r.fill.style.width = '100%';
        r.row.classList.add('is-skip', 'is-ok');
        r.status.textContent = 'full turn - skip';
        return;
      }
      const mn = sweep?.min?.[i];
      const mx = sweep?.max?.[i];
      if (mn != null && mx != null && mx >= mn) {
        r.fill.style.left = `${(mn / 4096) * 100}%`;
        r.fill.style.width = `${(spanOf(mn, mx) / 4096) * 100}%`;
        const ratio = o?.min != null ? spanOf(mn, mx) / Math.max(1, spanOf(o.min, o.max)) : 0;
        r.row.classList.toggle('is-ok', ratio > SWEEP_OK_FRAC);
        r.status.textContent = `${deg(spanOf(mn, mx)).toFixed(0)}°${ratio > SWEEP_OK_FRAC ? ' ✓' : ''}`;
      } else {
        r.fill.style.width = '0%';
        r.status.textContent = 'move me';
      }
    });
    doneBtn.disabled = busy;
  }

  // =========================================================================
  root.append(h('div.m-cal-grid', {},
    h('div.m-cal-main', {},
      switchRow,
      uncalHint,
      h('div.m-cal-head', {},
        secTitle,
        exportBtn),
      exportOut,
      h('div.m-table-wrap', {}, table)),
    h('div.m-cal-side', {}, unlockBox, wizard)));

  // The wizard lives on the server (state frames carry `cal` while it runs). After a page
  // reload / reconnect mid-wizard, reopen it at the matching step so it can be finished or
  // cancelled instead of leaving the arm stuck in CALIBRATING.
  const RESUME_STEP = { begin: 1, middle: 2, sweep: 2 };
  ctx.store.on('state', (s) => {
    updateTable(s);
    const calArm = s.cal?.arm === 'leader' ? 'leader' : 'follower';
    const armCalibrating = (a) => (a === 'leader' ? leaderOf(s).state === 'CALIBRATING' : s.state === 'CALIBRATING');
    if (step === 0 && !busy && !ending && armCalibrating(calArm) && RESUME_STEP[s.cal?.step]) {
      oldCal = (s.cal.old || []).map((o) => ({ min: oldMin(o), max: oldMax(o) }));
      wizArm = calArm;
      arm = calArm;
      openWizard(RESUME_STEP[s.cal.step]);
    } else if (step > 0 && !busy && !s.cal && !armCalibrating(wizArm || 'follower')) {
      closeWizard();   // ended elsewhere (other tab, server restart)
    }
    syncSwitch(s);
    if (step === 2) renderSweep(false);
  });
  // Another pair was selected: this panel now shows another arm. Close the wizard HERE only
  // (no cal_cancel: the old arm's calibration keeps running on the server and is resumed by
  // the block above when the user comes back to it), drop the old arm's export and numbers.
  ctx.store.on('pair', () => {
    armSeq += 1;
    busy = false;
    ending = false;
    oldCal = null;
    sweepRows = [];
    if (step > 0) closeWizard();
    exportOut.hidden = true;
    exportOut.replaceChildren();
    clearTable();
    syncSwitch(ctx.store.state);
  });

  ctx.store.on('event', (ev) => {
    // Something else (e.g. a reconnect) ended calibration under us: tell the user.
    if (ev.kind === 'leader' && !ev.data?.connected && step > 0 && wizArm === 'leader') ctx.ui.toast('Lost the leader during calibration - reconnect it, then use Revert to previous calibration if needed', 'error');
    if (ev.kind === 'fault' && step > 0 && wizArm !== 'leader') ctx.ui.toast('Fault during calibration - check the arm, then use Revert to previous calibration if needed', 'error');
  });
  updateTable(ctx.store.state);
  syncSwitch(ctx.store.state);
  ctx.store.on('hello', () => syncSwitch(ctx.store.state));
  ctx.calApi = { showArm, get arm() { return arm; } };
  ctx.cal = ctx.calApi;   // contract name (motors.js "Next: Calibrate" hands the arm over)
}
