// Motors tab: check the servo IDs of either arm and number them, one friendly step at a time.
// (PROTOCOL.md "Motor setup".)
//
//   Home    health card for the selected arm (Follower | Leader): a scan summary, six motor
//           pucks, "Number the motors", "Check motors", "Fix speed", Resume of a saved session.
//   Picker  "Already built" (chain: one cable at a time, parking ids 11..16) or
//           "Loose motors" (one motor plugged in at a time, gripper first).
//   Wizard  driven only by the state frame's `motors_setup` (the server owns the session, so a
//           page reload resumes it). Big text from `key`/`params`, a chain / plug drawing,
//           progress dots, auto re-check every 1.5 s on instruct steps, a live movement meter
//           and six joint buttons for the wiggle test, a chime on every found motor and a
//           confetti burst at the end ("Next: Calibrate" hands the arm to the Calibrate tab).
//   Sim     a small strip of simulator controls (cables / loose plug / wiggle), only in --sim.
//
// Shell contract: ctx.motors = { showArm(arm) }; ctx.twin.highlightJoint(i | null).

import { isVirtual } from './arms.js';
import { followerGone, programDrives } from './program.js';
import { h, icon, esc, applyJointVars } from './icons.js';
import { hasLeader, leaderOf } from './leader.js';

const AUTO_CHECK_MS = 1500;
const AUTO_NEXT_MS = 1600;
const LOOSE_ORDER = [6, 5, 4, 3, 2, 1];
const DETAILS_KEY = 'armlab.motorsDetails';
const ARM_KEY = 'armlab.motorsArm';

export default function init(ctx) {
  const root = ctx.ui.mount.motors;
  if (!root) return;
  applyJointVars(root, ctx.config);
  root.classList.add('m-mot');

  // ---------------------------------------------------------------- local state
  let arm = 'follower';
  try { if (localStorage.getItem(ARM_KEY) === 'leader') arm = 'leader'; } catch { /* ignore */ }
  let view = 'home';                                   // home | pick (wizard wins when a session runs)
  let details = false;
  try { details = localStorage.getItem(DETAILS_KEY) === '1'; } catch { /* ignore */ }
  const scans = { follower: null, leader: null };      // last motors_scan reply per arm
  const scanning = { follower: false, leader: false };
  const scanErr = { follower: null, leader: null };
  let checking = false;                                // a motors_setup_check is in flight
  let manualCheck = false;                             // ... and it was the big Check button
  let acting = false;                                  // begin / next / back / finish / assign in flight
  let fixing = false;
  let autoTimer = null;
  let nextTimer = null;
  let override = false;                                // user tapped a joint in the found phase
  let seenKey = null;                                  // arm|step|phase of the last frame (effects)
  let firstFrame = true;
  // Hints from the background auto-check stay hidden until the kid pressed Check, or the same
  // hint came back from 3 auto-checks in a row (≈4–5 s) — so nobody gets told off mid-action.
  const hintGate = { step: null, manual: false, key: null, count: 0 };
  let hintRowShown = false;
  let lastSig = '';
  let lastSimSig = '';
  let prevArmState = { follower: null, leader: null };
  const prevVirtual = { follower: false, leader: false };
  let pairSeq = 0;                                     // bumped when another pair is selected:
  const stale = (seq) => seq !== pairSeq;              // ... replies asked before it are dropped

  const joints = () => ctx.config?.joints || [];
  const nick = (j) => joints()[j - 1]?.nick || joints()[j - 1]?.name || `joint ${j}`;
  const jc = (j) => `var(--j${j})`;
  const J = (j) => (j >= 1 && j <= 6 ? `<b class="m-mot-jn" style="color:${jc(j)}">${esc(nick(j))}</b>` : 'that joint');
  const armWord = (a) => (a === 'leader' ? 'leader' : 'arm');
  const ArmWord = (a) => (a === 'leader' ? 'Leader' : 'Follower');
  const st = () => ctx.store.state || {};
  const session = (s = st()) => s.motors_setup || null;
  const armState = (a, s = st()) => (a === 'leader' ? leaderOf(s).state : s.state);
  // The arm's board is plugged in (follower "ABSENT" / leader "ABSENT" or "NONE" = not).
  const armPresent = (a, s = st()) => (a === 'leader' ? hasLeader(s) : !followerGone(s));
  const stateSummary = (a, s = st()) => (a === 'leader' ? leaderOf(s).setup_summary : s.setup_summary) || null;
  const isSim = () => !!(ctx.store.hello?.sim || st().sim);
  const tabOpen = () => ctx.ui.tab === 'motors';
  const errText = (err) => String(err?.message || err || 'Something went wrong');

  // ---------------------------------------------------------------- skeleton
  const segF = h('button.m-seg-btn', { onclick: () => showArm('follower'), 'aria-pressed': 'true' }, 'Follower');
  const segL = h('button.m-seg-btn', { onclick: () => showArm('leader'), 'aria-pressed': 'false' }, 'Leader');
  const seg = h('div.m-seg', { role: 'group', 'aria-label': 'Which arm' }, segF, segL);
  const armInfo = h('span.m-muted.m-arm-info');
  const detailsBtn = h('button.m-link.m-mot-details-btn', { onclick: toggleDetails, 'aria-pressed': String(details) },
    h('span', { html: icon('eye', 14) }), h('span.m-mot-dt-label', {}, 'Show details'));
  const head = h('div.m-arm-row.m-mot-head', {}, seg, armInfo, detailsBtn);
  const main = h('div.m-mot-main');
  const simStrip = h('div.m-mot-sim', { hidden: true });
  root.append(head, main, simStrip);

  function toggleDetails() {
    details = !details;
    try { localStorage.setItem(DETAILS_KEY, details ? '1' : '0'); } catch { /* ignore */ }
    detailsBtn.setAttribute('aria-pressed', String(details));
    detailsBtn.querySelector('.m-mot-dt-label').textContent = details ? 'Hide details' : 'Show details';
    render(true);
  }
  detailsBtn.querySelector('.m-mot-dt-label').textContent = details ? 'Hide details' : 'Show details';

  function showArm(a) {
    a = a === 'leader' ? 'leader' : 'follower';
    const ms = session();
    if (ms && ms.arm !== a) { ctx.ui.toast(`Motor setup is running on the ${ms.arm}. Finish or cancel it first.`, 'warn'); return; }
    if (a === 'leader' && !hasLeader(st())) {
      // Still switch: the card explains how to plug the leader in and has a search button.
    }
    const changed = a !== arm;
    arm = a;
    try { localStorage.setItem(ARM_KEY, arm); } catch { /* ignore */ }
    if (changed) view = 'home';
    render(true);
    if (changed && tabOpen()) autoScan();
  }

  // ---------------------------------------------------------------- server calls
  async function scan(a = arm, bauds = false) {
    if (scanning[a]) return;
    if (session()) return;
    if (!armPresent(a) || isVirtual(st(), a)) return;
    if (['CALIBRATING', 'MOTOR_SETUP'].includes(armState(a))) return;
    scanning[a] = true; scanErr[a] = null; render(true);
    const seq = pairSeq;
    try {
      const r = await ctx.ws.request({ cmd: 'motors_scan', arm: a, bauds });
      if (stale(seq)) return;                            // the other pair's motors: not ours
      scans[a] = { ...r, at: Date.now(), bauds };
      if (bauds) { if (r?.ok) ctx.sound?.chime?.(); else ctx.sound?.blip?.(); }
    } catch (err) {
      if (!stale(seq)) scanErr[a] = errText(err);
    } finally { if (!stale(seq)) { scanning[a] = false; render(true); } }
  }
  function autoScan() {
    if (!ctx.ws.connected) return;
    const s = scans[arm];
    if (s && Date.now() - s.at < 4000) return;
    scan(arm, false);
  }

  async function act(cmd, extra = {}, { quiet = false } = {}) {
    if (acting) return null;
    acting = true; render(true);
    const seq = pairSeq;
    try {
      const r = await ctx.ws.request({ cmd, ...extra });
      return stale(seq) ? null : r;                      // callers must not act on the old pair's reply
    } catch (err) {
      if (!quiet && !stale(seq)) { ctx.sound?.bonk?.(0.3); ctx.ui.toast(errText(err), 'warn'); }
      return null;
    } finally { if (!stale(seq)) { acting = false; render(true); } }
  }

  async function begin(method, fresh = false) {
    clearTimeout(nextTimer);
    override = false;
    ctx.sound?.blip?.(true);
    const r = await act('motors_setup_begin', { arm, method, fresh });
    if (r) view = 'home';
    render(true);
  }

  async function check(bauds) {
    if (checking) return;
    checking = true; manualCheck = bauds; render(true);
    const seq = pairSeq;
    try {
      const r = await ctx.ws.request({ cmd: 'motors_setup_check', bauds });
      if (stale(seq)) return;
      const m = r?.motors_setup;
      if (m && !r?.busy) {
        const sig = `${m.arm}|${m.step}`;
        if (hintGate.step !== sig) Object.assign(hintGate, { step: sig, manual: false, key: null, count: 0 });
        if (bauds) hintGate.manual = true;
        const hk = m.hint?.key || null;
        if (hk && hk === hintGate.key) hintGate.count += 1;
        else { hintGate.key = hk; hintGate.count = hk ? 1 : 0; }
      }
      if (bauds && !r?.busy) {
        if (r?.motors_setup?.phase === 'instruct' && r?.motors_setup?.hint) ctx.sound?.bonk?.(0.25);
      }
    } catch (err) {
      if (bauds && !stale(seq)) ctx.ui.toast(errText(err), 'warn');
    } finally { if (!stale(seq)) { checking = false; manualCheck = false; render(true); } }
  }

  const next = () => { clearTimeout(nextTimer); override = false; return act('motors_setup_next'); };
  const back = () => { clearTimeout(nextTimer); override = false; return act('motors_setup_back'); };
  async function assign(j) {
    const ms = session();
    if (ms?.phase === 'found') { override = true; clearTimeout(nextTimer); }
    else override = true;
    ctx.sound?.blip?.(true);
    await act('motors_setup_assign_joint', { joint: j });
  }
  async function cancel() {
    clearTimeout(nextTimer);
    const ms = session();
    const wasDone = ms?.phase === 'done';
    const seq = pairSeq;
    const r = await act('motors_setup_cancel', { discard: false });
    if (stale(seq)) return;
    if (r && !wasDone) ctx.ui.toast('Paused. Your progress is saved: press Resume any time.', 'info');
    view = 'home';
    scans[arm] = wasDone && ms?.done?.scan ? { ...ms.done.scan, at: Date.now() } : null;
    render(true);
    if (!wasDone) setTimeout(() => autoScan(), 600);
  }
  async function goCalibrate() {
    const a = session()?.arm || arm;
    const seq = pairSeq;
    await cancel();
    if (stale(seq)) return;
    ctx.ui.selectTab('calibrate');
    (ctx.cal || ctx.calApi)?.showArm?.(a);
  }
  async function fixBaud(w) {
    if (fixing) return;
    fixing = true; render(true);
    const seq = pairSeq;
    try {
      const r = await ctx.ws.request({ cmd: 'motors_fix_baud', arm, id: w.id, baud: w.baud });
      if (r?.scan && !stale(seq)) scans[arm] = { ...r.scan, at: Date.now() };
      ctx.sound?.chime?.();
      ctx.ui.toast(`Motor ${w.id} baud rate corrected.`, 'ok');
    } catch (err) { ctx.sound?.bonk?.(0.3); ctx.ui.toast(errText(err), 'warn'); } finally { if (!stale(seq)) { fixing = false; render(true); } }
  }

  // ---------------------------------------------------------------- copy (kid-friendly)
  function stepCopy(ms) {
    const k = ms.step;
    const total = ms.total || 6;
    const p = ms.params || {};
    const f = ms.found || {};
    const ej = ms.expected_joint;
    switch (ms.key) {
      case 'chain_step':
        if (k === 1) {
          return {
            big: 'Plug <u>one</u> cable from the board into the first motor: the base.',
            sub: 'Start with no motor cables plugged in. The cable to add glows green in the picture.',
          };
        }
        if (k < total) {
          return {
            big: `Plug <u>one</u> more cable: from the last motor into the next one (motor ${k}).`,
            sub: 'The cable to connect is highlighted in green. Connect one cable only.',
          };
        }
        return { big: 'Plug in the last cable: into the gripper motor.', sub: 'Then everything is plugged in. I’ll listen for the last motor.' };
      case 'wiggle':
        return { big: `Wiggle the ${J(ej)} gently back and forth.`, sub: 'It glows on the 3D arm. Small moves are enough.' };
      case 'assigned':
        return { big: `Got it: that’s the ${J(f.joint)}.`, sub: 'Press Next to continue.' };
      case 'found':
        return { big: `Identified: ${J(f.joint)}.`, sub: k < total ? 'Continue with the next motor.' : 'That was the last motor.' };
      case 'which_joint':
        return { big: 'Movement detected. Which joint did you move?', sub: 'Select that joint below.' };
      case 'loose_step':
        return { big: `Connect <u>only</u> the ${J(ej)} motor to the board.`, sub: 'One cable from the board to this motor. Nothing else plugged in.' };
      case 'loose_found':
        return { big: `${J(f.joint ?? ej)} assigned ID ${f.joint ?? ej}.`, sub: k < total ? 'Unplug it, put it aside, then press Next.' : 'That was the last one. Press Finish.' };
      case 'loose_already':
        return { big: `${J(f.joint ?? ej)} already has ID ${f.joint ?? ej}.`, sub: k < total ? 'Unplug it, put it aside, then press Next.' : 'That was the last one. Press Finish.' };
      case 'done':
        return { big: 'All 6 motor IDs assigned.', sub: `Next: calibrate the ${armWord(ms.arm)}, so it knows where each joint is.` };
      case 'already_good':
        return { big: 'All motors already have unique IDs.', sub: 'Nothing to change. Calibrate next if the arm is new.' };
      case 'loose_done':
        return { big: 'All 6 motor IDs assigned.', sub: 'Build the arm, plug everything in, then calibrate.' };
      default:
        return { big: esc(ms.message || p.message || ''), sub: '' };
    }
  }

  function hintCopy(hint, ms) {
    if (!hint) return null;
    const p = hint.params || {};
    const ej = ms.expected_joint;
    switch (hint.key) {
      case 'none_new':
        if (ms.method === 'loose') return 'I can’t hear a motor. Is it plugged in, and is the power on?';
        return ms.step > 1
          ? 'Waiting for you… plug in the next cable (the green one in the picture).'
          : 'I can’t hear the new motor yet. Push the cable in until it clicks.';
      case 'none_new_power':
        return 'I can’t hear a new motor. Is the cable pushed in all the way, and is the power on?';
      case 'none_new_loose':
        return 'I can’t hear a motor. Is it plugged in, and is the power on?';
      case 'too_many':
        return `I can hear ${p.n || 'several'} new motors. Unplug the last cable you added, then add motors one at a time.`;
      case 'too_many_shared':
        return 'Two new motors popped up at once. Unplug the last cable you added, then add motors one at a time.';
      case 'loose_wrong_motor':
        return `Now unplug the ${J(Number(p.id))} and connect the ${J(ej)} motor.`;
      case 'parked_glitch':
        return 'Hmm, that answer was a bit noisy. Checking again…';
      case 'too_many_loose':
        return `I can hear ${p.n || 'several'} motors. Unplug them all except the ${J(ej)}.`;
      case 'parked_missing':
        return 'I lost a motor I already numbered. Are all the cables you plugged in pushed in all the way?';
      case 'wiggle_help':
        return 'Nothing yet? Try the other joints one at a time. When the meter fills up, tap the joint you moved.';
      default:
        return esc(hint.message || '');
    }
  }

  function errorCopy(e) {
    if (!e) return { big: 'Something went wrong.', sub: '' };
    switch (e.key) {
      case 'write_failed': return { big: 'The motor didn’t take its new number.', sub: 'Check the cable is pushed in, then try again.' };
      case 'verify_failed': return { big: 'Verification failed: one motor did not respond.', sub: `Push every cable in firmly, then try again.${e.params?.summary ? ` (${esc(e.params.summary)})` : ''}` };
      case 'finish_retry': return { big: 'Final step pending', sub: 'Press Try again to write the final motor IDs.' };
      case 'too_many_ok': return { big: 'Two motors answer to the same number.', sub: 'Check that every cable is plugged in the right place, then try again.' };
      case 'id_taken': return { big: `Another motor already uses number ${esc(e.params?.id ?? '')}.`, sub: 'Press Try again. If it keeps happening, Cancel and choose “Loose motors”.' };
      case 'parked_collision': return { big: 'Two motors answer to the same number.', sub: 'Cancel, then choose “Loose motors” and number them one by one.' };
      case 'bus_error': return { big: 'Lost contact with the board.', sub: 'Check the USB cable and the power, then try again.' };
      default: return { big: esc(e.message || 'Something went wrong.'), sub: '' };
    }
  }

  // ---------------------------------------------------------------- drawings
  // Chain: board -> motor 1 -> ... -> motor 6 (chain positions). Step k: motors < k are
  // numbered (parked), k is the new glowing one, the cable INTO k is the one to plug in.
  function chainSvg(ms, opts = {}) {
    const total = 6;
    const k = ms ? ms.step : 0;
    const phase = ms?.phase;
    const done = phase === 'done';
    const reach = done ? 6 : (ms?.cable?.reach ?? k);
    const cut = null; // chain is built up by plugging in one cable per step: nothing is pulled out
    const parked = ms?.parked || {};
    const W = 650; const Hh = 182;
    const bx = 8; const by = 40; const bw = 76; const bh = 70;
    const mw = 60; const mh = 54; const gap = 34; const my = 48;
    const mx = (i) => bx + bw + gap + (i - 1) * (mw + gap);
    const portY = my + mh / 2 + 6;
    let s = `<svg class="m-mot-svg" viewBox="0 0 ${W} ${Hh}" role="img" aria-label="Motor chain picture">`;
    s += '<defs><filter id="mglow" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation="5" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter></defs>';
    // board
    s += `<rect x="${bx - 6}" y="${by + 26}" width="10" height="18" rx="2" class="m-svg-usb"/>`;
    s += `<rect x="${bx}" y="${by}" width="${bw}" height="${bh}" rx="8" class="m-svg-board"/>`;
    s += `<rect x="${bx + 22}" y="${by + 22}" width="30" height="24" rx="3" class="m-svg-chip"/>`;
    s += `<text x="${bx + bw / 2}" y="${by + bh + 20}" class="m-svg-lbl" text-anchor="middle">board</text>`;
    // cables (c = index of the motor the cable goes INTO: 1..6; source = board or motor c-1)
    for (let c = 1; c <= total; c++) {
      const x1 = c === 1 ? bx + bw : mx(c - 1) + mw;
      const x2 = mx(c);
      const y = portY;
      const sag = 40;
      const path = `M${x1} ${y} C${x1 + 14} ${y + sag}, ${x2 - 14} ${y + sag}, ${x2} ${portY}`;
      let cls = 'm-svg-cable';
      // the cable going OUT of motor `cut` is cable c = cut + 1
      if (cut != null && c === cut + 1 && !done) {
        // drawn pulled out: a red loose end hanging off motor `cut`
        const ex = x1 + 10;
        s += `<path d="M${x1} ${y} C${x1 + 12} ${y + 4}, ${ex + 4} ${y + 22}, ${ex} ${y + 46}" class="m-svg-cable m-svg-cut"/>`;
        s += `<rect x="${ex - 6}" y="${y + 44}" width="12" height="14" rx="2.5" class="m-svg-plug-cut"/>`;
        s += `<path d="M${x2 - 8} ${y + 44} C${x2 - 10} ${y + 26}, ${x2 - 8} ${y + 4}, ${x2} ${y}" class="m-svg-cable m-svg-dim"/>`;
        s += `<g class="m-svg-x" transform="translate(${ex + 18} ${y + 30})"><circle r="10"/><path d="M-4 -4L4 4M4 -4L-4 4"/></g>`;
        if (!opts.small) s += `<text x="${ex + 14}" y="${y + 76}" class="m-svg-lbl m-svg-lbl-cut" text-anchor="middle">pull out</text>`;
        continue;
      }
      if (c > reach && !done) cls += ' m-svg-dim';
      else if (!done && phase === 'instruct' && ms?.method === 'chain' && k >= 1 && c === k) {
        cls += ' m-svg-plugback';
        if (!opts.small) s += `<text x="${(x1 + x2) / 2}" y="${y + sag + 8}" class="m-svg-lbl m-svg-lbl-ok" text-anchor="middle">plug in</text>`;
      }
      s += `<path d="${path}" class="${cls}"/>`;
    }
    // motors
    for (let i = 1; i <= total; i++) {
      const x = mx(i);
      const pj = parked[String(10 + i)];
      const isNew = !done && i === k && ms;
      const numbered = done || (pj != null && (i < k || (i === k && phase === 'found')));
      const dim = !done && ms && i > reach;
      let cls = 'm-svg-motor';
      let style = '';
      if (numbered) { cls += ' is-num'; style = `--mc:${jc(pj ?? i)}`; }
      if (isNew && !numbered) {
        cls += ' is-new';
        style = phase === 'wiggle' && ms.expected_joint ? `--mc:${jc(ms.expected_joint)}` : '--mc:var(--yellow)';
      }
      if (dim) cls += ' is-dim';
      s += `<g class="${cls}" style="${style}">`;
      if (isNew && !numbered) s += `<rect x="${x - 3}" y="${my - 3}" width="${mw + 6}" height="${mh + 6}" rx="10" class="m-svg-halo" filter="url(#mglow)"/>`;
      s += `<rect x="${x}" y="${my}" width="${mw}" height="${mh}" rx="8" class="m-svg-body"/>`;
      s += `<circle cx="${x + mw / 2}" cy="${my}" r="13" class="m-svg-horn"/><circle cx="${x + mw / 2}" cy="${my}" r="3.5" class="m-svg-hub"/>`;
      const label = numbered ? '✓' : isNew ? (phase === 'wiggle' ? '~' : '?') : String(i);
      s += `<text x="${x + mw / 2}" y="${my + 38}" class="m-svg-num" text-anchor="middle">${label}</text>`;
      const under = numbered ? esc(shortNick(pj ?? i)) : isNew ? 'new' : `motor ${i}`;
      s += `<text x="${x + mw / 2}" y="${my - 22}" class="m-svg-lbl${numbered ? ' m-svg-lbl-j' : ''}" text-anchor="middle">${under}</text>`;
      s += '</g>';
    }
    s += '</svg>';
    return s;
  }
  // Distinct one-word labels for the small tray ("Wrist" twice would be useless).
  function trayNick(j) {
    const c = joints()[j - 1]?.short;
    if (c) return c;
    const n = nick(j);
    const w = n.split(/\s+/);
    if (w.length < 2) return n.length > 8 ? n.slice(0, 7) + '…' : n;
    const dupFirst = joints().some((jj, i) => i !== j - 1 && String(jj?.nick || jj?.name || '').split(/\s+/)[0] === w[0]);
    const word = dupFirst ? w[w.length - 1] : w[0];
    const t = word.charAt(0).toUpperCase() + word.slice(1);
    return t.length > 8 ? t.slice(0, 7) + '…' : t;
  }
  function shortNick(j) {
    const n = nick(j);
    return n.length > 14 ? `${n.slice(0, 13)}…` : n;
  }

  // Loose: board + ONE big motor (the joint of this step) + the others set aside.
  function looseSvg(ms) {
    const j = ms.plug?.joint ?? ms.expected_joint;
    const doneSet = new Set(ms.loose_done || []);
    const phase = ms.phase;
    const ok = phase === 'found' || phase === 'done';
    let s = '<svg class="m-mot-svg" viewBox="0 0 640 176" role="img" aria-label="One motor plugged into the board">';
    s += '<defs><filter id="mglow2" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation="6" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter></defs>';
    s += '<rect x="2" y="78" width="10" height="18" rx="2" class="m-svg-usb"/>';
    s += '<rect x="8" y="52" width="82" height="74" rx="8" class="m-svg-board"/><rect x="30" y="74" width="30" height="24" rx="3" class="m-svg-chip"/>';
    s += '<text x="49" y="146" class="m-svg-lbl" text-anchor="middle">board</text>';
    if (phase !== 'done') {
      s += '<path d="M90 108 C130 150, 150 150, 176 110" class="m-svg-cable m-svg-plugback"/>';
      s += `<g class="m-svg-motor ${ok ? 'is-num' : 'is-new'}" style="--mc:${jc(j)}">`;
      s += '<rect x="173" y="47" width="104" height="84" rx="12" class="m-svg-halo" filter="url(#mglow2)"/>';
      s += '<rect x="176" y="50" width="98" height="78" rx="11" class="m-svg-body"/>';
      s += '<circle cx="225" cy="50" r="19" class="m-svg-horn"/><circle cx="225" cy="50" r="5" class="m-svg-hub"/>';
      s += `<text x="225" y="104" class="m-svg-num m-svg-num-big" text-anchor="middle">${ok ? '✓' : j}</text>`;
      s += `<text x="225" y="154" class="m-svg-lbl m-svg-lbl-j" text-anchor="middle">${esc(nick(j))}</text>`;
      s += '</g>';
    }
    // set-aside tray
    s += '<text x="470" y="30" class="m-svg-lbl" text-anchor="middle">set aside</text>';
    s += '<rect x="318" y="40" width="304" height="104" rx="12" class="m-svg-tray"/>';
    LOOSE_ORDER.forEach((jj, idx) => {
      const x = 336 + idx * 47;
      const d = doneSet.has(jj) && (jj !== j || phase === 'done');
      const cur = jj === j && phase !== 'done';
      s += `<g class="m-svg-motor m-svg-mini ${d ? 'is-num' : cur ? 'is-cur' : 'is-dim'}" style="--mc:${jc(jj)}">`;
      s += `<rect x="${x}" y="68" width="38" height="34" rx="6" class="m-svg-body"/>`;
      s += `<circle cx="${x + 19}" cy="68" r="8" class="m-svg-horn"/>`;
      s += `<text x="${x + 19}" y="92" class="m-svg-num m-svg-num-sm" text-anchor="middle">${d ? '✓' : jj}</text>`;
      s += `<text x="${x + 19}" y="124" class="m-svg-lbl m-svg-lbl-xs" text-anchor="middle">${esc(trayNick(jj))}</text>`;
      s += '</g>';
    });
    s += '</svg>';
    return s;
  }

  // Method picker drawings
  const PICK_CHAIN = `<svg viewBox="0 0 220 120" class="m-mot-pick-svg" aria-hidden="true">
    <path d="M4 112h212" stroke="#2a2c31" stroke-width="2"/>
    <rect x="58" y="96" width="44" height="14" rx="3" fill="#3a3d43"/>
    <path d="M80 96 L80 70 L128 30 L178 52 L196 74" class="m-pk-arm"/>
    <path d="M196 74 l14 4 M196 74 l8 14" stroke="#33363c" stroke-width="6" stroke-linecap="round"/>
    <rect x="8" y="94" width="30" height="16" rx="3" class="m-svg-board"/>
    <path d="M38 102 C50 112, 64 112, 72 100 M86 94 C92 86, 90 80, 86 76 M86 64 C98 50, 112 40, 120 36 M136 32 C150 36, 160 42, 166 48 M182 58 C186 62, 188 64, 190 66" class="m-pk-wire"/>
    ${[[80, 98], [80, 70], [128, 30], [172, 50], [186, 62], [198, 76]].map(([x, y], i) => `<rect x="${x - 9}" y="${y - 7}" width="18" height="14" rx="3" class="m-pk-motor" style="fill:var(--j${i + 1})"/>`).join('')}
  </svg>`;
  const PICK_LOOSE = `<svg viewBox="0 0 220 120" class="m-mot-pick-svg" aria-hidden="true">
    <rect x="8" y="76" width="44" height="30" rx="5" class="m-svg-board"/>
    <path d="M52 92 C72 112, 82 108, 92 90" class="m-svg-cable m-svg-plugback"/>
    <rect x="84" y="62" width="36" height="30" rx="5" class="m-pk-motor" style="fill:var(--j6)"/>
    <circle cx="102" cy="62" r="7" class="m-pk-horn"/>
    ${[[146, 30, 2], [178, 44, 3], [150, 76, 4], [186, 92, 5], [160, 104, 1]].map(([x, y, j]) => `<g opacity=".55"><rect x="${x - 13}" y="${y - 10}" width="26" height="20" rx="4" class="m-pk-motor" style="fill:var(--j${j})"/></g>`).join('')}
  </svg>`;

  // ---------------------------------------------------------------- views
  function puck(id, status, sub) {
    const inRange = id >= 1 && id <= 6;
    const badge = { ok: icon('check', 14), missing: '?', hiding: '…', dup: '!', baud: icon('bolt', 13), extra: '!' }[status] || '';
    const isSvg = badge.startsWith('<');
    return h(`div.m-mot-puck.is-${status}`, { style: inRange ? { '--mc': jc(id) } : {}, title: sub },
      h('span.m-mot-puck-n', {}, String(id)),
      h('span.m-mot-puck-name', {}, inRange ? nick(id) : `number ${id}`),
      h('span.m-mot-puck-badge', { html: isSvg ? badge : null }, isSvg ? null : badge),
      h('span.m-mot-puck-sub', {}, sub));
  }

  function healthPucks(sc) {
    const okIds = new Set((sc?.motors || []).filter((m) => (m.baud ?? 1_000_000) === 1_000_000).map((m) => m.id));
    const dups = new Set(sc?.duplicates || []);
    const wb = new Map((sc?.wrong_baud || []).map((w) => [w.id, w.baud]));
    const out = [];
    const firstDup = [...dups].sort((a, b) => a - b)[0];
    for (let id = 1; id <= 6; id++) {
      if (dups.has(id)) out.push(puck(id, 'dup', 'several motors'));
      else if (okIds.has(id)) out.push(puck(id, 'ok', 'OK'));
      else if (wb.has(id)) out.push(puck(id, 'baud', 'wrong speed'));
      // With shared numbers the "missing" motors are almost surely the ones sharing it.
      else if (dups.size) out.push(puck(id, 'hiding', `hiding (sharing number ${firstDup})`));
      else out.push(puck(id, 'missing', sc ? 'not heard' : '…'));
    }
    for (const id of sc?.unexpected_ids || []) out.push(puck(id, 'extra', 'odd number'));
    for (const [id] of wb) if (id < 1 || id > 6) out.push(puck(id, 'baud', 'wrong speed'));
    for (const id of dups) if (id < 1 || id > 6) out.push(puck(id, 'dup', 'several motors'));
    return h('div.m-mot-pucks', {}, ...out);
  }

  function summaryText(sc) {
    if (!sc) return '';
    switch (sc.key) {
      case 'all_good': return 'All 6 motors respond with unique IDs.';
      case 'no_motors': return 'I can’t hear any motors. Is the power plugged in and the cable connected?';
      default: return sc.summary || '';
    }
  }

  function renderHome() {
    const s = st();
    const present = armPresent(arm, s);
    const aState = armState(arm);
    const saved = s.motors_setup_saved && s.motors_setup_saved.arm === arm ? s.motors_setup_saved : null;
    let sc = scans[arm];
    if (!sc && stateSummary(arm)) sc = stateSummary(arm);
    if (aState === 'NEEDS_SETUP' && stateSummary(arm) && (!sc || sc.ok)) sc = stateSummary(arm);
    const busy = scanning[arm];

    if (isVirtual(s, arm)) {
      return h('div.m-mot-card.m-mot-health.is-none', {},
        h('div.m-mot-badge', { html: icon('motor', 40) }),
        h('div.m-mot-hl-text', {},
          h('div.m-mot-kicker', {}, `${ArmWord(arm)} motors`),
          h('h2.m-mot-title', {}, 'A virtual arm has no motors to set up'),
          h('p.m-mot-say-sub', {}, `To check or number real motors, click ${ArmWord(arm)} at the top and choose Real.`)));
    }

    if (!present) {
      const off = arm === 'leader' && leaderOf(s).state === 'NONE';
      const other = arm === 'leader' ? 'follower' : 'leader';
      return h('div.m-mot-card.m-mot-health.is-none', {},
        h('div.m-mot-badge', { html: icon('cable', 40) }),
        h('div.m-mot-hl-text', {},
          h('div.m-mot-kicker', {}, `${ArmWord(arm)} motors`),
          h('h2.m-mot-title', {}, off ? 'The leader arm is turned off' : `Plug in the ${arm === 'leader' ? 'leader' : 'follower'} arm`),
          h('p.m-mot-say-sub', {}, off ? 'ArmLab was started without a leader (--no-leader).'
            : `Plug its USB cable into the computer and switch on its power. It is found by itself${arm === 'leader' ? '' : ' (12 V supply)'}.`)),
        armPresent(other, s) ? h('div.m-mot-hl-actions', {},
          h('button.m-btn.m-btn-big', { onclick: () => showArm(other) }, `Show the ${other}`)) : null);
    }

    let kind = 'wait'; let title = 'Listening for motors…'; let badgeIcon = 'search';
    if (!busy && sc) {
      if (sc.ok) { kind = 'ok'; title = 'All motors OK'; badgeIcon = 'check'; } else if (sc.key === 'no_motors') { kind = 'bad'; title = 'No motors heard'; badgeIcon = 'cable'; } else if (!(sc.duplicates || []).length && !(sc.unexpected_ids || []).length && !(sc.wrong_baud || []).length) { kind = 'warn'; title = 'Some motors aren’t plugged in'; badgeIcon = 'cable'; } else { kind = 'warn'; title = 'Motor IDs need assigning'; badgeIcon = 'motor'; }
    } else if (!busy && scanErr[arm]) { kind = 'warn'; title = 'Couldn’t check right now'; badgeIcon = 'info'; } else if (!busy && !sc) { kind = 'wait'; title = 'Not checked yet'; }
    const sumLine = busy ? (scans[arm]?.bauds === false || !scans[arm] ? 'Asking every motor for its number…' : 'Asking every motor at every speed (a few seconds)…')
      : scanErr[arm] ? scanErr[arm] : sc ? summaryText(sc) : `Press Check motors to see the ${armWord(arm)}’s motors.`;
    const wrong = sc?.wrong_baud || [];
    const numberBtn = h(`button.m-btn.m-btn-big${sc?.ok ? '.m-btn-ghost' : '.m-btn-primary'}`, {
      onclick: () => { view = 'pick'; ctx.sound?.blip?.(); render(true); }, disabled: acting || aState === 'CALIBRATING',
      title: aState === 'CALIBRATING' ? 'Finish calibration first' : null,
    }, h('span', { html: icon('motor', 20) }), sc?.ok ? 'Reassign motor IDs' : 'Assign motor IDs');
    const checkBtn = h('button.m-btn.m-btn-big.m-mot-check-btn', { onclick: () => scan(arm, true), disabled: busy || aState === 'CALIBRATING' },
      h('span', { html: icon(busy ? 'clock' : 'refresh', 20), class: busy ? 'm-spin' : null }), busy ? 'Checking…' : 'Check motors');
    const fixBtn = wrong.length === 1 && !sc?.ok
      ? h('button.m-btn.m-btn-big.m-btn-primary', { onclick: () => fixBaud(wrong[0]), disabled: fixing },
        h('span', { html: icon('bolt', 20) }), fixing ? 'Fixing…' : `Fix speed of motor ${wrong[0].id}`)
      : null;

    const card = h(`div.m-mot-card.m-mot-health.is-${kind}`, {},
      h('div.m-mot-badge', { html: icon(badgeIcon, 40), class: busy ? 'is-busy' : null }),
      h('div.m-mot-hl-text', {},
        h('div.m-mot-kicker', {}, `${ArmWord(arm)} motors`),
        h('h2.m-mot-title', {}, title),
        h('p.m-mot-say-sub', {}, sumLine),
        healthPucks(busy && !sc ? null : sc)),
      h('div.m-mot-hl-actions', {}, fixBtn, numberBtn, checkBtn));

    const kids = [card];
    if (saved) {
      kids.unshift(h('div.m-mot-card.m-mot-resume', {},
        h('span', { html: icon('clock', 22) }),
        h('div', {}, h('b', {}, `You stopped at step ${saved.step} of ${saved.total || 6}.`),
          h('span.m-muted', {}, ` ${saved.method === 'loose' ? 'Loose motors' : 'One cable at a time'} · ${saved.parked_count ?? 0} motor${saved.parked_count === 1 ? '' : 's'} done`)),
        h('button.m-btn.m-btn-primary', { onclick: () => begin(saved.method, false), disabled: acting }, h('span', { html: icon('play', 16) }), 'Resume'),
        h('button.m-btn.m-btn-ghost', { onclick: () => { view = 'pick'; render(true); }, disabled: acting }, 'Start over')));
    }
    if (aState === 'CALIBRATING') kids.push(h('div.m-hint', {}, h('span', { html: icon('warn', 16) }), h('span', {}, 'Calibration is running on this arm. Finish or cancel it in the Calibrate tab first.')));
    if (details && sc) kids.push(scanDetails(sc));
    return h('div.m-mot-home', {}, ...kids);
  }

  function scanDetails(sc) {
    const row = (k, v) => h('tr', {}, h('th', {}, k), h('td', {}, v));
    const fmtB = (b) => (b >= 1_000_000 ? `${b / 1_000_000}M` : `${Math.round(b / 1000)}k`);
    return h('div.m-mot-card.m-mot-details', {},
      h('h3.m-sec', { html: `${icon('info', 14)} Technical details` }),
      h('table.m-mot-dtable', {}, h('tbody', {},
        row('Answering', (sc.motors || []).map((m) => `ID ${m.id}${m.model != null ? ` (model ${m.model})` : ''} @ ${fmtB(m.baud ?? 1_000_000)}`).join(', ') || 'none'),
        row('Shared IDs', (sc.duplicates || []).join(', ') || 'none'),
        row('Missing', (sc.missing || []).join(', ') || 'none'),
        row('Wrong baud', (sc.wrong_baud || []).map((w) => `ID ${w.id} @ ${fmtB(w.baud)}`).join(', ') || 'none'),
        row('Unexpected', (sc.unexpected_ids || []).join(', ') || 'none'),
        row('Scanned', `IDs 0–252 at ${(sc.bauds_checked || [sc.baud || 1_000_000]).map(fmtB).join(', ')} baud${sc.ms != null ? ` in ${(sc.ms / 1000).toFixed(1)} s` : ''}`),
        row('Result key', sc.key || '-'))));
  }

  function renderPick() {
    const saved = st().motors_setup_saved;
    const fresh = !!(saved && saved.arm === arm);
    const card = (method, title, text, svg, foot) => h('button.m-mot-pick', { onclick: () => begin(method, fresh), disabled: acting },
      h('div.m-mot-pick-art', { html: svg }),
      h('div.m-mot-pick-title', {}, title),
      h('div.m-mot-pick-text', {}, text),
      h('div.m-mot-pick-foot', {}, foot));
    return h('div.m-mot-pickwrap', {},
      h('div.m-mot-pick-head', {},
        h('button.m-btn.m-btn-ghost', { onclick: () => { view = 'home'; render(true); } }, h('span', { html: icon('left', 16) }), 'Back'),
        h('h2.m-mot-title', {}, `How is your ${armWord(arm)} right now?`)),
      h('div.m-mot-picks', {},
        card('chain', 'It’s already built', 'All the motors are on the arm and wired together. I’ll guide you one cable at a time.', PICK_CHAIN, 'About 3 minutes'),
        card('loose', 'Loose motors', 'The motors aren’t on the arm yet. You plug in one motor at a time.', PICK_LOOSE, 'Gripper first, then down the arm')),
      arm === 'follower' ? h('div.m-mot-note', {}, h('span', { html: icon('hand', 18) }), 'The arm will go limp. Rest it on the table first.') : null);
  }

  function progressDots(ms) {
    const total = ms.total || 6;
    const parked = ms.parked || {};
    const doneSet = new Set(ms.loose_done || []);
    const dots = [];
    for (let i = 1; i <= total; i++) {
      let j = null;
      let isDone = ms.phase === 'done' || i < ms.step || (i === ms.step && ms.phase === 'found');
      if (ms.method === 'chain') j = parked[String(10 + i)] ?? (ms.phase === 'done' ? i : null);
      else { j = LOOSE_ORDER[i - 1]; if (!doneSet.has(j) && ms.phase !== 'done') isDone = isDone && doneSet.has(j); }
      const cur = i === ms.step && ms.phase !== 'done';
      dots.push(h(`span.m-mot-dot${isDone ? '.is-done' : ''}${cur ? '.is-cur' : ''}`, {
        style: isDone && j ? { '--mc': jc(j) } : {}, title: `Step ${i}`,
      }, isDone ? h('span', { html: icon('check', 12) }) : null));
    }
    return h('div.m-mot-dots', { 'aria-label': `Step ${ms.step} of ${total}` }, ...dots);
  }

  function jointButtons(ms) {
    const parked = ms.parked || {};
    const mine = String(10 + ms.step);
    const taken = new Map(Object.entries(parked).filter(([pid, j]) => pid !== mine && j != null).map(([pid, j]) => [j, pid]));
    const chosen = ms.phase === 'found' ? ms.found?.joint : null;
    return h('div.m-mot-jbtns', {},
      ...[1, 2, 3, 4, 5, 6].map((j) => h(`button.m-mot-jbtn${chosen === j ? '.is-on' : ''}${ms.expected_joint === j && ms.phase === 'wiggle' ? '.is-exp' : ''}`, {
        style: { '--mc': jc(j) }, onclick: () => assign(j), disabled: acting || taken.has(j),
        title: taken.has(j) ? 'Already done' : `This is the ${nick(j)}`,
      }, h('span.m-mot-jbtn-n', {}, String(j)), h('span.m-mot-jbtn-name', {}, nick(j)),
      taken.has(j) ? h('span.m-mot-jbtn-tick', { html: icon('check', 12) }) : null)));
  }

  const meter = { el: null, fill: null, label: null };
  function wiggleMeter(ms) {
    meter.fill = h('div.m-mot-meter-fill', { style: { '--mc': jc(ms.expected_joint || 3) } });
    meter.label = h('span.m-mot-meter-lbl');
    meter.el = h('div.m-mot-meter', {},
      h('div.m-mot-meter-track', {}, meter.fill, h('span.m-mot-meter-goal', { html: icon('check', 14) })),
      meter.label);
    updateMeter(ms);
    return meter.el;
  }
  function updateMeter(ms) {
    if (!meter.el || !ms?.wiggle) return;
    const lv = Math.max(0, Math.min(1, Number(ms.wiggle.level) || 0));
    meter.fill.style.width = `${Math.max(3, lv * 100)}%`;
    meter.el.classList.toggle('is-moving', !!ms.wiggle.moving);
    meter.label.textContent = ms.wiggle.moving ? 'Movement detected. Keep going…' : lv > 0.05 ? 'A bit more…' : 'Waiting for movement…';
  }

  function renderWizard(ms) {
    const total = ms.total || 6;
    const copy = ms.phase === 'error' ? errorCopy(ms.error) : stepCopy(ms);
    let hint = ms.phase !== 'error' ? hintCopy(ms.hint, ms) : null;
    let softHint = false;
    if (hint && ms.phase === 'instruct') {
      const fresh = hintGate.step === `${ms.arm}|${ms.step}`;
      const manual = fresh && hintGate.manual;
      const repeated = fresh && hintGate.key === ms.hint?.key && hintGate.count >= 3;
      if (!manual && !repeated) hint = null;
      softHint = !manual;
    }
    const hintEl = (txt) => h(`div.m-mot-hint${softHint ? '.is-soft' : ''}`, { html: `${icon('info', 18)}<span>${txt}</span>` });
    const picture = h('div.m-mot-pic', { html: ms.method === 'loose' ? looseSvg(ms) : chainSvg(ms) });

    const say = h('div.m-mot-say');
    const actions = h('div.m-mot-actions');
    const backBtn = (label = 'Back') => h('button.m-btn.m-btn-ghost', { onclick: back, disabled: acting }, h('span', { html: icon('left', 16) }), label);

    if (ms.phase === 'done') {
      say.append(
        h('div.m-mot-done-badge', { html: icon('check', 44) }),
        h('h2.m-mot-big', { html: copy.big }),
        h('p.m-mot-say-sub', { html: copy.sub }));
      if (ms.key === 'loose_done') {
        // The arm still has to be built: closing is the main action, calibrating comes later.
        actions.append(
          h('button.m-btn.m-btn-primary.m-btn-big', { onclick: cancel, disabled: acting }, h('span', { html: icon('check', 20) }), 'Got it'),
          h('button.m-btn.m-btn-big.m-btn-ghost', { onclick: goCalibrate, disabled: acting }, h('span', { html: icon('ruler', 18) }), 'Calibrate'));
      } else {
        actions.append(
          h('button.m-btn.m-btn-primary.m-btn-big', { onclick: goCalibrate, disabled: acting }, h('span', { html: icon('ruler', 20) }), 'Next: Calibrate'),
          h('button.m-btn.m-btn-big.m-btn-ghost', { onclick: cancel, disabled: acting }, 'Close'));
      }
    } else if (ms.phase === 'error') {
      say.classList.add('is-error');
      say.append(h('div.m-mot-kicker.m-mot-kicker-err', { html: `${icon('warn', 16)} Error` }),
        h('h2.m-mot-big', { html: copy.big }), h('p.m-mot-say-sub', { html: copy.sub }));
      actions.append(
        h('button.m-btn.m-btn-primary.m-btn-big', { onclick: () => check(true), disabled: checking || acting },
          h('span', { html: icon('refresh', 20), class: checking ? 'm-spin' : null }), checking ? 'Trying…' : 'Try again'),
        backBtn());
    } else if (ms.phase === 'wiggle') {
      say.append(h('div.m-mot-kicker', { html: `${icon('wiggle', 16)} Wiggle test` }),
        h('h2.m-mot-big', { html: copy.big }), h('p.m-mot-say-sub', { html: copy.sub }), wiggleMeter(ms));
      if (hint) say.append(hintEl(hint));
    } else if (ms.phase === 'found') {
      say.classList.add('is-found');
      say.append(h('div.m-mot-found-row', {}, h('div.m-mot-found-badge', { style: { '--mc': jc(ms.found?.joint ?? ms.expected_joint) }, html: icon('check', 34) }),
        h('h2.m-mot-big', { html: copy.big })), h('p.m-mot-say-sub', { html: copy.sub }));
      const last = ms.step >= total;
      const needPick = ms.method === 'chain' && ms.found && ms.found.joint == null;
      actions.append(
        needPick ? null : h('button.m-btn.m-btn-primary.m-btn-big', { onclick: next, disabled: acting },
          last ? 'Finish' : 'Next', h('span', { html: icon('right', 20) })),
        backBtn());
    } else {
      // instruct
      say.append(h('div.m-mot-kicker', { html: `${icon(ms.method === 'loose' ? 'cable' : 'chain', 16)} Step ${ms.step} of ${total}` }),
        h('h2.m-mot-big', { html: copy.big }), h('p.m-mot-say-sub', { html: copy.sub }));
      if (hint) say.append(hintEl(hint));
      const listening = h('span.m-mot-listen', {}, h('span.m-mot-listen-dot'), checking && manualCheck ? 'Checking every speed…' : 'Listening… I check by myself');
      actions.append(
        h('button.m-btn.m-btn-primary.m-btn-big', { onclick: () => check(true), disabled: (checking && manualCheck) || acting },
          h('span', { html: icon('refresh', 20), class: checking && manualCheck ? 'm-spin' : null }), 'Check'),
        ms.step > 1 ? backBtn() : null,
        listening);
    }
    say.append(actions);
    for (const n of [...actions.childNodes]) if (n.nodeType === 3 && n.textContent === 'null') n.remove();

    const who = ms.arm === 'leader' ? 'leader' : 'arm';
    const headTitle = ms.method === 'loose' ? `Numbering the ${who}’s motors one by one` : `Numbering the ${who}’s motors`;
    const kids = [
      h('div.m-mot-wiz-head', {},
        h('h3.m-sec', { html: `${icon('motor', 16)} ${esc(headTitle)}` }),
        progressDots(ms),
        h('span.m-mot-wiz-tools', {}, detailsBtn,
          ms.phase !== 'done' ? h('button.m-btn.m-btn-ghost.m-mot-cancel', { onclick: cancel, disabled: acting, title: 'Stop for now (progress is saved)' }, h('span', { html: icon('x', 16) }), 'Cancel') : null)),
      h(`div.m-mot-wiz-body.is-${ms.phase}`, {}, say, picture),
    ];
    if (ms.method === 'chain' && (ms.phase === 'wiggle' || ms.phase === 'found')) {
      kids.push(h('div.m-mot-jrow', {},
        h('div.m-mot-jrow-head', {},
          h('span.m-mot-jrow-lbl', {}, ms.phase === 'wiggle' ? 'A different joint moved? Tap it:'
            : ms.found?.joint == null ? 'Which joint did you move? Tap it:' : 'Not right? Tap the joint that moved:'),
          ms.phase === 'wiggle' ? h('button.m-link.m-mot-backlink', { onclick: back, disabled: acting }, h('span', { html: icon('left', 14) }), 'Back a step') : null),
        jointButtons(ms)));
    }
    if (ms.arm === 'follower' && ms.phase !== 'done') kids.push(h('div.m-mot-note.m-mot-note-sm', {}, h('span', { html: icon('hand', 16) }), 'The arm is limp. Keep it resting on the table.'));
    if (details) kids.push(wizDetails(ms));
    // The joint buttons are the answer to the wiggle hint / "which joint?": keep them in view.
    const wantRow = ms.method === 'chain' && ((ms.phase === 'wiggle' && !!ms.hint)
      || (ms.phase === 'found' && ms.found?.joint == null));
    if (wantRow && !hintRowShown) {
      requestAnimationFrame(() => main.querySelector('.m-mot-jrow')?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' }));
    }
    hintRowShown = wantRow;
    return h('div.m-mot-wiz', {}, ...kids);
  }

  function wizDetails(ms) {
    const row = (k, v) => h('tr', {}, h('th', {}, k), h('td', {}, v));
    const f = ms.found;
    const parked = Object.entries(ms.parked || {}).map(([p, j]) => `${p}→${j ?? '?'}`).join(', ') || 'none';
    return h('div.m-mot-card.m-mot-details', {},
      h('h3.m-sec', { html: `${icon('info', 14)} Technical details` }),
      h('table.m-mot-dtable', {}, h('tbody', {},
        row('Session', `${ms.arm} · ${ms.method} · step ${ms.step}/${ms.total} · ${ms.phase} · key ${ms.key}`),
        f ? row('Found', `ID ${f.from_id} @ ${f.from_baud} → ID ${f.id}${f.joint ? ` = joint ${f.joint}` : ''}${f.auto ? ' (wiggle)' : ''}`) : null,
        ms.method === 'chain' ? row('Parked', parked) : row('Done', (ms.loose_done || []).join(', ') || 'none'),
        ms.wiggle ? row('Wiggle', `ID ${ms.wiggle.id} · ${Number(ms.wiggle.delta || 0).toFixed(1)}° · level ${Number(ms.wiggle.level || 0).toFixed(2)} · ${Number(ms.wiggle.since_s || 0).toFixed(1)} s`) : null,
        ms.hint ? row('Hint', `${ms.hint.key}: ${ms.hint.message || ''}`) : null,
        ms.error ? row('Error', `${ms.error.key}: ${ms.error.message || ''}`) : null,
        ms.last_scan ? row('Last scan', `${ms.last_scan.summary || ms.last_scan.key} (${ms.last_scan.ms ?? '?'} ms)`) : null)));
  }

  // ---------------------------------------------------------------- sim strip
  function renderSim(force = false) {
    const s = st();
    const sim = isSim();
    simStrip.hidden = !sim;
    if (!sim) return;
    const w = s.sim_wiring?.[arm] || null;
    const sig = JSON.stringify([arm, w]);
    if (!force && sig === lastSimSig) return;
    lastSimSig = sig;
    const send = (cmd, extra) => ctx.ws.request({ cmd, arm, ...extra }).catch((e) => ctx.ui.toast(errText(e), 'warn'));
    const cableBtns = [0, 1, 2, 3, 4, 5, 6].map((n) => h(`button.m-mot-simb${w && !w.loose && w.connected_upto === n ? '.is-on' : ''}`, {
      onclick: () => send('sim_cable', { connected_upto: n }), title: n === 0 ? 'No motor cables plugged in' : `Motors 1..${n} reachable`,
    }, String(n)));
    const plugBtns = [null, 1, 2, 3, 4, 5, 6].map((j) => h(`button.m-mot-simb${w && w.loose && (w.plugged ?? null) === j ? '.is-on' : ''}`, {
      onclick: () => send('sim_plug', { joint: j }), style: j ? { '--mc': jc(j) } : {},
    }, j == null ? 'none' : String(j)));
    const wigBtns = [1, 2, 3, 4, 5, 6].map((j) => h('button.m-mot-simb.m-mot-simb-j', {
      onclick: () => send('sim_wiggle', { joint: j }), style: { '--mc': jc(j) }, title: `Wiggle the ${nick(j)}`,
    }, String(j)));
    simStrip.replaceChildren(
      h('span.m-mot-sim-tag', {}, 'SIM'),
      h('span.m-mot-sim-grp', {}, h('span.m-mot-sim-lbl', {}, 'Chain plugged up to'), ...cableBtns),
      h('span.m-mot-sim-grp', {}, h('span.m-mot-sim-lbl', {}, 'Loose motor'), ...plugBtns),
      h('span.m-mot-sim-grp', {}, h('span.m-mot-sim-lbl', {}, 'Wiggle'), ...wigBtns),
      ...(w ? [] : [h('span.m-muted', {}, '(no wiring info)')]));
  }

  // ---------------------------------------------------------------- render
  function syncHead() {
    const s = st();
    const ms = session(s);
    const present = hasLeader(s);
    segF.setAttribute('aria-pressed', String(arm === 'follower'));
    segL.setAttribute('aria-pressed', String(arm === 'leader'));
    segF.disabled = !!ms && ms.arm !== 'follower';
    segL.disabled = !!ms && ms.arm !== 'leader';
    const aState = armState(arm, s);
    const l = leaderOf(s);
    const port = arm === 'leader' ? (l.sim ? 'virtual leader' : l.port) : (s.sim || s.virtual ? 'virtual arm' : s.port);
    armInfo.textContent = arm === 'follower' && programDrives(s) ? 'virtual arm · driven by a program'
      : !armPresent(arm, s) ? 'not plugged in' : `${port || ''}${aState ? ` · ${String(aState).toLowerCase().replace('_', ' ')}` : ''}`;
  }

  function render(force = false) {
    const s = st();
    const ms = session(s);
    if (ms && ms.arm !== arm) { arm = ms.arm; }
    syncHead();
    renderSim(force);
    const sig = JSON.stringify(ms ? {
      ms: { ...ms, wiggle: ms.wiggle ? { id: ms.wiggle.id } : null, busy: undefined, last_scan: details ? ms.last_scan?.ms : null },
      checking, manualCheck, acting, details, gate: [hintGate.step, hintGate.manual, hintGate.key, hintGate.count >= 3],
    } : {
      arm, view, scan: scans[arm]?.at, scanning: scanning[arm], err: scanErr[arm], acting, fixing, details,
      saved: s.motors_setup_saved, st: armState(arm, s), sum: stateSummary(arm, s)?.key, present: hasLeader(s),
    });
    if (force || sig !== lastSig) {
      lastSig = sig;
      meter.el = null;
      if (!ms && detailsBtn.parentNode !== head) head.append(detailsBtn);
      head.hidden = !!ms;
      main.replaceChildren(ms ? renderWizard(ms) : view === 'pick' ? renderPick() : renderHome());
    } else if (ms?.phase === 'wiggle') updateMeter(ms);
    syncTwin(ms);
    syncTimers(ms);
  }

  function syncTwin(ms) {
    let hl = null;
    if (ms && tabOpen()) {
      if (ms.phase === 'wiggle') hl = (ms.expected_joint ?? 0) - 1;
      else if (ms.phase === 'found') hl = ms.method === 'chain' && ms.found && ms.found.joint == null ? null : (ms.found?.joint ?? ms.expected_joint ?? 0) - 1;
      else if (ms.method === 'loose' && ms.phase === 'instruct') hl = ((ms.plug?.joint ?? ms.expected_joint) || 0) - 1;
      // chain: the motor at this place in the chain is probably this joint (SO-101 default wiring)
      else if (ms.method === 'chain' && ms.phase === 'instruct') hl = (ms.expected_joint || 0) - 1;
    }
    ctx.twin?.highlightJoint?.(hl != null && hl >= 0 ? hl : null);
  }

  function syncTimers(ms) {
    const want = !!(ms && ms.phase === 'instruct' && tabOpen() && ctx.ws.connected);
    if (want && !autoTimer) {
      autoTimer = setInterval(() => {
        const m = session();
        if (!m || m.phase !== 'instruct' || !tabOpen() || checking || acting || document.hidden) return;
        check(false);
      }, AUTO_CHECK_MS);
    } else if (!want && autoTimer) { clearInterval(autoTimer); autoTimer = null; }
  }

  // Effects on phase changes: chime on found, confetti on done, soft bonk on error.
  function effects(ms) {
    const key = ms ? `${ms.arm}|${ms.method}|${ms.step}|${ms.phase}` : null;
    if (key === seenKey) return;
    const prev = seenKey;
    seenKey = key;
    if (firstFrame) { firstFrame = false; return; }
    if (!ms) { clearTimeout(nextTimer); override = false; return; }
    if (ms.phase === 'found') {
      ctx.sound?.chime?.();
      // Auto-advance after a short moment, unless the user picked the joint by hand.
      clearTimeout(nextTimer);
      // Loose: the kid still has to unplug the motor, so they press Next themselves.
      const autoOk = ms.method === 'chain' && ms.found?.auto && ms.found?.joint != null;
      if (autoOk && !override) {
        const stepAt = ms.step;
        nextTimer = setTimeout(() => {
          const m = session();
          if (m && m.phase === 'found' && m.step === stepAt && !override && !acting) next();
        }, AUTO_NEXT_MS);
      }
    } else {
      override = false;
      clearTimeout(nextTimer);
    }
    if (ms.phase === 'done' && prev && !prev.endsWith('|done')) {
      ctx.sound?.chime?.();
      setTimeout(() => ctx.sound?.chime?.(), 380);
      requestAnimationFrame(() => confetti(main.querySelector('.m-mot-done-badge') || main));
      if (ms.done?.scan) scans[ms.arm] = { ...ms.done.scan, at: Date.now() };
    }
    if (ms.phase === 'error') ctx.sound?.bonk?.(0.4);
    if (ms.phase === 'wiggle' && prev && prev.endsWith('|instruct')) ctx.sound?.blip?.(true);
  }

  function confetti(anchor) {
    if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return;
    const box = root.getBoundingClientRect();
    const a = anchor.getBoundingClientRect();
    const layer = h('div.m-mot-confetti', { 'aria-hidden': 'true' });
    layer.style.left = `${a.left - box.left + a.width / 2}px`;
    layer.style.top = `${a.top - box.top + a.height / 2 + root.scrollTop}px`;
    for (let i = 0; i < 44; i++) {
      const ang = (Math.PI * 2 * i) / 44 + Math.random() * 0.3;
      const dist = 90 + Math.random() * 170;
      layer.append(h('i', {
        style: {
          '--dx': `${Math.cos(ang) * dist}px`, '--dy': `${Math.sin(ang) * dist * 0.7 - 40}px`,
          '--rot': `${Math.round(Math.random() * 720 - 360)}deg`, '--d': `${Math.round(Math.random() * 120)}ms`,
          background: `var(--j${(i % 6) + 1})`,
        },
        class: i % 3 === 0 ? 'is-round' : null,
      }));
    }
    root.append(layer);
    setTimeout(() => layer.remove(), 1900);
  }

  // ---------------------------------------------------------------- wiring
  ctx.store.on('state', (s) => {
    const ms = session(s);
    // An arm that just dropped into NEEDS_SETUP: forget the old "all good" scan.
    let plugChanged = false;
    for (const a of ['follower', 'leader']) {
      const now = armState(a, s);
      if (now !== prevArmState[a] && now === 'NEEDS_SETUP') scans[a] = null;
      // Board unplugged / plugged in: the old scan belongs to another board (or none).
      if (now !== prevArmState[a] && (now === 'ABSENT' || prevArmState[a] === 'ABSENT')) scans[a] = null;
      if (now !== prevArmState[a] && (prevArmState[a] == null || now === 'ABSENT' || prevArmState[a] === 'ABSENT')) plugChanged = true;
      prevArmState[a] = now;
      // Real <-> virtual (the ABSENT frame in between may be missed): another arm altogether.
      if (isVirtual(s, a) !== prevVirtual[a]) {
        prevVirtual[a] = isVirtual(s, a);
        scans[a] = null; scanErr[a] = null; plugChanged = true;
        if (a === arm) { view = 'home'; lastSig = ''; }
      }
    }
    // The shown arm is not plugged in but the other one is (after a plug / unplug): show that one.
    const other = arm === 'leader' ? 'follower' : 'leader';
    if (plugChanged && !ms && !armPresent(arm, s) && armPresent(other, s)) { arm = other; view = 'home'; render(true); }
    if (plugChanged && !ms && tabOpen() && armPresent(arm, s)) setTimeout(autoScan, 900);
    effects(ms);
    if (tabOpen() || ms) render(false);
  });
  ctx.store.on('hello', () => render(true));
  // Another pair was selected (no page reload): every scan, flag, timer and wizard effect
  // here belongs to the old pair's boards. Start clean; the Follower | Leader choice stays.
  // (A setup session keeps running on the server and shows again when its pair is selected.)
  ctx.store.on('pair', () => {
    pairSeq += 1;
    for (const a of ['follower', 'leader']) { scans[a] = null; scanning[a] = false; scanErr[a] = null; }
    checking = false; manualCheck = false; acting = false; fixing = false;
    clearInterval(autoTimer); autoTimer = null;
    clearTimeout(nextTimer); nextTimer = null;
    override = false;
    seenKey = null; firstFrame = true;                 // no chime / confetti for a session already under way
    Object.assign(hintGate, { step: null, manual: false, key: null, count: 0 });
    hintRowShown = false;
    prevArmState = { follower: null, leader: null };   // the first frame then re-scans (plugChanged)
    view = 'home';
    render(true);
  });
  ctx.store.on('connection', (up) => {
    if (!up) { clearInterval(autoTimer); autoTimer = null; checking = false; acting = false; }
    render(true);
    if (up && tabOpen()) setTimeout(autoScan, 800);
  });
  ctx.ui.onTab((t) => {
    if (t === 'motors') { render(true); autoScan(); } else {
      ctx.twin?.highlightJoint?.(null);
      if (autoTimer) { clearInterval(autoTimer); autoTimer = null; }
    }
  });

  ctx.motors = { showArm, get arm() { return arm; } };
  render(true);
  if (tabOpen()) setTimeout(autoScan, 600);
}
