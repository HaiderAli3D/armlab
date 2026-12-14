// Drive mode: pose buttons (Home / Ready / Rest), a keyboard-map diagram in the joint
// colours that lights up while keys are held (or while any jog is active), and
// fine step controls for the selected joint (set_target).

import { h, applyJointVars, icon } from './icons.js';
import { ensureArmed, jointNick } from './tricks.js';
import { hasLeader, isTeleop, leaderOf, teleopLabel, toggleTeleop, trackingError } from './leader.js';

const STEPS = [-15, -5, -1, 1, 5, 15];

const TIPS = [
  'Hold a key to jog; let go to stop. Hold Shift for slow, fine moves.',
  'Space or Esc freezes the arm instantly. The big red button does the same.',
  'Watch the range bars on the right: the arm slows down near the shaded ends.',
  'Use 1-6 to pick a joint, then the arrow keys to move it.',
  'Start slow: - and = change the speed. Try 20-40% first.',
  'Lost? Press Home for the home pose, or click Ready.',
  'A gamepad works too: sticks move the arm, B freezes, Y goes home.',
];

const POSES = [
  { name: 'home', label: 'Home', icon: 'home', desc: 'Straight up, centred' },
  { name: 'ready', label: 'Ready', icon: 'ready', desc: 'Raised, ready to work' },
  { name: 'rest', label: 'Rest', icon: 'rest', desc: 'Folded down, safe to relax' },
];

export default function init(ctx) {
  const root = ctx.ui.mount.drive;
  applyJointVars(root, ctx.config);
  root.classList.add('m-drive');
  const joints = ctx.config?.joints || [];
  let sel = 0;

  // --- poses ----------------------------------------------------------------
  const poseCol = h('div.m-dv-poses', {},
    h('h3.m-sec', {}, 'Go to pose'),
    ...POSES.map((p) => h('button.m-btn.m-btn-pose', {
      title: p.desc,
      onclick: async () => {
        if (!(await ensureArmed(ctx, `go to the ${p.label} pose`))) return;
        ctx.ws.send({ cmd: 'pose', name: p.name });
      },
    }, h('span.m-pose-ico', { html: icon(p.icon, 22) }), h('span.m-pose-txt', {}, h('b', {}, p.label), h('small', {}, p.desc)))));

  // --- keyboard map ---------------------------------------------------------
  // Column per joint: top key = + direction, bottom key = - direction (config.joints[].keys).
  const keyEls = new Map();   // key char -> element
  const colEls = [];
  const kbd = h('div.m-kbd', { 'aria-label': 'Keyboard jog map' });
  const topRow = h('div.m-kbd-row');
  const botRow = h('div.m-kbd-row.m-kbd-row-b');
  const labelRow = h('div.m-kbd-row.m-kbd-labels');
  joints.forEach((j, i) => {
    const [up, down] = j.keys || ['', ''];
    const style = { '--c': `var(--j${i + 1})` };
    const kUp = h('div.m-key', { style, dataset: { j: i } }, h('span.m-key-cap', {}, up.toUpperCase()), h('span.m-key-dir', { html: icon('up', 12) }));
    const kDn = h('div.m-key', { style, dataset: { j: i } }, h('span.m-key-cap', {}, down.toUpperCase()), h('span.m-key-dir', { html: icon('down', 12) }));
    keyEls.set(up.toLowerCase(), kUp);
    keyEls.set(down.toLowerCase(), kDn);
    topRow.append(kUp);
    botRow.append(kDn);
    const lab = h('button.m-kbd-lab', { style, title: `Select ${j.nick} (${i + 1})`, onclick: () => select(i) },
      h('span.m-kbd-num', {}, String(i + 1)), h('span', {}, j.nick || j.name));
    labelRow.append(lab);
    colEls.push({ up: kUp, down: kDn, lab });
  });
  const extras = h('div.m-kbd-extras', {},
    keyChip(['Shift'], 'fine'),
    keyChip(['Space'], 'freeze', 'danger'),
    keyChip(['1', '-', '6'], 'select'),
    keyChip(['←', '→', '↑', '↓'], 'move selected'),
    keyChip(['-', '='], 'speed'),
    keyChip(['Home', 'End'], 'poses'));
  kbd.append(topRow, botRow, labelRow, extras);
  for (const k of ['shift', ' ', 'arrowleft', 'arrowright', 'arrowup', 'arrowdown']) {
    const chip = extras.querySelector(`[data-k="${k}"]`);
    if (chip) keyEls.set(k, chip);
  }

  function keyChip(caps, label, kind = '') {
    const map = { Shift: 'shift', Space: ' ', '←': 'arrowleft', '→': 'arrowright', '↑': 'arrowup', '↓': 'arrowdown' };
    return h(`div.m-kchip${kind ? `.m-kchip-${kind}` : ''}`, {},
      ...caps.map((c) => (c === '-' && caps.length === 3
        ? h('span.m-kchip-sep', {}, '-')
        : h('kbd', { dataset: map[c] ? { k: map[c] } : {} }, c))),
      h('span', {}, label));
  }

  // --- fine controls for the selected joint ---------------------------------
  const fineNick = h('div.m-fine-nick');
  const fineVal = h('div.m-fine-val');
  const fineTgt = h('div.m-fine-tgt');
  const stepRow = h('div.m-fine-steps');
  const centreBtn = h('button.m-btn.m-btn-ghost', { onclick: () => centre() }, h('span', { html: icon('target', 16) }), 'Centre');
  const fine = h('div.m-fine', {},
    h('h3.m-sec', {}, 'Selected joint'),
    h('div.m-fine-head', {}, fineNick, h('div.m-fine-read', {}, fineVal, fineTgt)),
    stepRow,
    h('div.m-fine-foot', {},
      centreBtn,
      h('div.m-fine-pick', {}, ...joints.map((j, i) => h('button.m-jdot', {
        style: { '--c': `var(--j${i + 1})` }, title: j.nick, 'aria-label': `Select ${j.nick}`,
        onclick: () => select(i),
      }, String(i + 1))))));

  function unit(i) { return i === 5 ? '%' : '°'; }
  const stepTitle = (s) => `${s > 0 ? '+' : ''}${s}${unit(sel)}`;

  function renderSteps() {
    stepRow.replaceChildren(...STEPS.map((s) => h('button.m-btn.m-step', {
      title: gripHeld ? GRIP_HELD : stepTitle(s), disabled: gripHeld,
      onclick: () => step(s),
    }, `${s > 0 ? '+' : '−'}${Math.abs(s)}${unit(sel)}`)));
  }

  // The selected joint is a gripped gripper: the server ignores its moves, so offer none.
  const GRIP_HELD = 'The grip holds the gripper: Ungrip on its card first';
  let gripHeld = false;
  function setGripHeld(on) {
    gripHeld = on;
    stepRow.querySelectorAll('button').forEach((b, k) => { b.disabled = on; b.title = on ? GRIP_HELD : stepTitle(STEPS[k]); });
    centreBtn.disabled = on;
    if (on) centreBtn.title = GRIP_HELD; else centreBtn.removeAttribute('title');
  }

  function select(i, fromUi = true) {
    sel = Math.max(0, Math.min(5, i));
    // keep keys.js (arrow-key target) in sync
    if (fromUi && ctx.keys?.selected !== sel) ctx.keys?.select?.(sel);
    fine.style.setProperty('--c', `var(--j${sel + 1})`);
    fineNick.replaceChildren(h('span.m-dot', { style: { background: `var(--j${sel + 1})` } }), `${sel + 1} · ${jointNick(ctx, sel)}`);
    colEls.forEach((c, k) => c.lab.classList.toggle('is-sel', k === sel));
    fine.querySelectorAll('.m-jdot').forEach((b, k) => b.classList.toggle('is-sel', k === sel));
    centreBtn.lastChild.textContent = sel === 5 ? 'Half open' : 'Centre';
    renderSteps();
    updateReadout(ctx.store.state);
  }

  function baseValue(j) {
    return typeof j?.target === 'number' ? j.target : (j?.pos ?? 0);
  }

  async function sendTarget(value) {
    if (!(await ensureArmed(ctx, 'move a joint'))) return;
    const pose = [null, null, null, null, null, null];
    pose[sel] = sel === 5 ? Math.max(0, Math.min(100, value)) : value;
    ctx.ws.send({ cmd: 'set_target', pose });
    ctx.sound?.blip?.();
  }
  function step(d) {
    const j = ctx.store.state?.joints?.[sel];
    if (!j) return;
    sendTarget(baseValue(j) + d);
  }
  function centre() { sendTarget(sel === 5 ? 50 : 0); }

  function updateReadout(s) {
    const held = sel === 5 && !!s?.grip?.on;
    if (held !== gripHeld) setGripHeld(held);
    const j = s?.joints?.[sel];
    if (!j) { fineVal.textContent = '--'; fineTgt.textContent = ''; fine.classList.remove('is-oor'); return; }
    fineVal.textContent = typeof j.pos === "number" ? `${j.pos.toFixed(1)}${unit(sel)}` : "--";
    fineTgt.textContent = held ? 'gripping' : typeof j.target === 'number' ? `target ${j.target.toFixed(1)}${unit(sel)}` : '';
    fine.classList.toggle('is-oor', !!j.out_of_range);
  }

  // --- tips -----------------------------------------------------------------
  let tipIdx = 0;
  const tipText = h('span');
  const tips = h('div.m-tips', {}, h('span.m-tips-label', { html: `${icon('bolt', 14)} Teleop tips` }), tipText);
  const showTip = () => { tipText.textContent = TIPS[tipIdx % TIPS.length]; tipIdx += 1; };
  showTip();
  setInterval(showTip, 9000);

  // --- leader panel (only when a leader arm exists) ---------------------------
  const ldToggle = h('button.m-btn.m-ld-toggle', { onclick: () => toggleTeleop(ctx), 'aria-pressed': 'false' },
    h('span', { html: icon('bolt', 18) }), h('span.m-ld-tlabel', {}, 'Leader drives'), h('kbd', {}, 'O'));
  const ldState = h('span.m-ld-state');
  const ldErrVal = h('b.m-ld-errval', {}, '--');
  const ldErrFill = h('div.m-ld-errfill');
  const leaderPanel = h('div.m-ld', { hidden: true },
    ldToggle,
    ldState,
    h('div.m-ld-track', { title: 'Tracking error: the largest gap between the follower and the leader (joints 1-5)' },
      h('span.m-ld-errlbl', {}, 'Tracking'),
      h('div.m-ld-errbar', {}, ldErrFill), ldErrVal));
  leaderPanel.title = 'Move the leader, the follower copies.';

  function updateLeader(s) {
    const present = hasLeader(s) || isTeleop(s);
    leaderPanel.hidden = !present;
    root.classList.toggle('has-leader', present);
    if (!present) return;
    const on = isTeleop(s);
    const l = leaderOf(s);
    ldToggle.classList.toggle('is-on', on);
    ldToggle.setAttribute('aria-pressed', String(on));
    ldToggle.disabled = !on && (l.state !== 'LIVE' || ['CALIBRATING', 'FAULT', 'DISCONNECTED', 'ABSENT'].includes(s?.state));
    ldToggle.querySelector('.m-ld-tlabel').textContent = on ? 'Leader on' : 'Leader drives';
    const err = trackingError(s);
    ldErrVal.textContent = err == null ? '--' : `${err.toFixed(1)}°`;
    const lvl = err == null ? 'none' : err <= 3 ? 'ok' : err <= 10 ? 'warn' : 'bad';
    leaderPanel.dataset.err = lvl;
    ldErrFill.style.width = `${err == null ? 0 : Math.min(100, (err / 30) * 100)}%`;
    ldState.textContent = on ? teleopLabel(s)
      : l.state === 'LIVE' ? 'ready' : l.state === 'FAULT' ? `fault: ${l.fault || 'no reply'}`
        : l.state === 'CALIBRATING' ? 'calibrating' : 'not connected';
    ldState.dataset.kind = on ? (s.teleop?.stale ? 'warn' : s.teleop?.phase || 'follow') : l.state.toLowerCase();
    leaderPanel.title = on && s.teleop?.phase === 'catchup'
      ? 'The follower is gliding to the leader’s pose…' : 'Move the leader, the follower copies. Press O to start / stop.';
  }

  root.append(h('div.m-dv-grid', {}, poseCol, h('div.m-dv-kbd', {}, h('h3.m-sec', { html: `${icon('keyboard', 16)} Jog keys` }), kbd), h('div.m-dv-side', {}, fine, leaderPanel)), tips);

  // --- key lighting ---------------------------------------------------------
  // Own passive listeners just for the visual; keys.js does the real jogging.
  const held = new Set();
  const isTyping = (e) => /^(INPUT|TEXTAREA|SELECT)$/.test(e.target?.tagName || '') || e.target?.isContentEditable;
  window.addEventListener('keydown', (e) => {
    if (isTyping(e)) return;
    const k = e.key.toLowerCase();
    held.add(k);
    paintKeys();
  });
  window.addEventListener('keyup', (e) => { held.delete(e.key.toLowerCase()); paintKeys(); });
  window.addEventListener('blur', () => { held.clear(); paintKeys(); });

  let jogVel = [0, 0, 0, 0, 0, 0];
  function paintKeys() {
    keyEls.forEach((el, k) => el.classList.toggle('is-down', held.has(k)));
    // Light the column of any joint that is jogging (keyboard arrows, gamepad...).
    colEls.forEach((c, i) => {
      const v = jogVel[i] || 0;
      c.up.classList.toggle('is-jog', v > 0.01);
      c.down.classList.toggle('is-jog', v < -0.01);
    });
  }

  ctx.store.on('state', (s) => {
    try {
      const v = ctx.keys?.activeJog?.();
      const arr = Array.isArray(v) ? v : (Array.isArray(v?.vel) ? v.vel : null);
      const next = arr || [0, 0, 0, 0, 0, 0];
      if (next.some((x, i) => x !== jogVel[i])) { jogVel = next.slice(0, 6); paintKeys(); }
    } catch { /* optional */ }
    updateReadout(s);
    updateLeader(s);
  });

  // Another arm was selected: blank the readout until its first frame (the selected joint and
  // the step buttons are not arm-specific and stay); keys.js has dropped any held jog.
  ctx.store.on('pair', () => {
    jogVel = [0, 0, 0, 0, 0, 0];
    paintKeys();
    updateReadout(null);
  });

  // Follow keys.js selection (1-6 keys).
  ctx.keys?.onSelect?.((i) => { if (i !== sel) select(i, false); });
  select(typeof ctx.keys?.selected === 'number' ? ctx.keys.selected : 0, false);
  ctx.driveApi = { select, get selected() { return sel; } };
}
