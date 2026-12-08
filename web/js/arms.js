// arms.js - board detection & hot-plug UI (see PROTOCOL.md "Board detection & hot-plug").
//
// - followerAbsent(st) / boardsOf(st): helpers shared by the shell and the mode modules.
// - createArmsPopover(ctx): the small "Arms" popover opened from the Follower / Leader chips.
//   It lists the detected USB boards (port, role, how the role was found, motor voltage) with a
//   role dropdown (Follower / Leader / Ignore -> set_board_role), a status line + quick action
//   per arm with a Real | Virtual choice (virtual_arm), sliders that move a virtual leader
//   (virtual_leader_pose), how to use a virtual follower from the user's own program (program.js),
//   and, in the simulator only, plug / unplug switches for the sim boards.
// - isVirtual(st, role): that arm is a virtual one chosen here (not the --sim simulator).
// Everything tolerates an older server that sends no `boards` and no "ABSENT" state.

import { h, icon } from './icons.js';
import { leaderOf } from './leader.js';
import { rawToUser } from './joints.js';
import { createProgramBox, programDrives } from './program.js';

/** The follower board is not plugged in (not an error). */
export function followerAbsent(st) { return st?.state === 'ABSENT'; }

/** A virtual arm chosen in the Arms popover ("Virtual arms" in PROTOCOL.md); false with --sim. */
export function isVirtual(st, role) {
  return role === 'leader' ? !!leaderOf(st).sim && !st?.sim : !!st?.virtual;
}

/** Detected boards of a state frame (or hello), present ones only. */
export function boardsOf(src) {
  const b = Array.isArray(src?.boards) ? src.boards : [];
  return b.filter((x) => x && x.present !== false);
}

/** A board needs the user's eye: two boards claim one role, or no motor answered. */
export function boardNeedsAttention(b) {
  return !b.aside && (b.how === 'conflict' || b.role === 'unknown' || b.how === 'unknown');
}

const HOW_TEXT = {
  known: 'remembered',
  voltage: 'found by motor voltage',
  manual: 'set by you',
  fallback: 'guessed (no motor power)',
  conflict: 'both pairs already have one',
  unknown: 'no motor answered',
};
const ROLE_TEXT = { follower: 'Follower', leader: 'Leader', ignore: 'Ignored', unknown: 'Unknown' };

const fmtVolt = (v) => (typeof v === 'number' && Number.isFinite(v) ? `${v.toFixed(1)} V` : null);

export function createArmsPopover(ctx, anchors) {
  const pop = h('div.arms-pop', { id: 'armsPop', role: 'dialog', 'aria-label': 'Arms', hidden: true });
  // Built once. Only `armsBox` and `boardsBox` are filled again by render(): the sliders between
  // them must stay in the page, or a drag would end whenever a reading changes.
  const armsBox = h('div.arms-arms');
  const boardsBox = h('div');
  const mover = createLeaderMover(ctx);
  const program = createProgramBox(ctx);
  pop.append(
    h('div.arms-head', {}, h('b', {}, 'Arms'), h('span.arms-muted', {}, 'found automatically'),
      h('button.arms-x', { onclick: () => hide(), 'aria-label': 'Close', html: icon('x', 16) })),
    armsBox, program.el, mover.el, boardsBox);
  document.body.append(pop);
  let open = false;
  let anchor = null;
  let busy = false;
  let lastSig = '';

  function place() {
    if (!anchor) return;
    const r = anchor.getBoundingClientRect();
    const w = pop.offsetWidth || 420;
    const left = Math.max(8, Math.min(window.innerWidth - w - 8, r.left));
    pop.style.left = `${left}px`;
    pop.style.top = `${r.bottom + 8}px`;
  }

  function show(from) {
    anchor = from || anchors[0];
    open = true;
    pop.hidden = false;
    lastSig = '';
    render(true);
    place();
    anchors.forEach((a) => a.setAttribute('aria-expanded', String(a === anchor)));
  }
  function hide() {
    if (!open) return;
    open = false;
    pop.hidden = true;
    anchors.forEach((a) => a.setAttribute('aria-expanded', 'false'));
  }
  function toggle(from) { if (open && anchor === from) hide(); else show(from); }

  document.addEventListener('pointerdown', (e) => {
    if (!open) return;
    // LEADER DRIVES is the next click after choosing a virtual leader: keep its sliders open.
    if (!mover.el.hidden && e.target.closest?.('#leaderBtn')) return;
    if (pop.contains(e.target) || anchors.some((a) => a.contains(e.target))) return;
    hide();
  });
  window.addEventListener('keydown', (e) => { if (open && e.key === 'Escape') hide(); });
  window.addEventListener('resize', () => { if (open) place(); });

  async function setRole(b, role, pair) {
    if (busy) return;
    busy = true; render(true);
    ctx.quietBoardsUntil = performance.now() + 4000;
    try {
      const msg = { cmd: 'set_board_role', usb_serial: b.usb_serial || b.port, role };
      // A board that had no pair yet joins the pair this page controls.
      if (role !== 'ignore') msg.pair = pair || b.pair || ctx.pair || 'A';
      await ctx.ws.request(msg);
      ctx.sound?.blip?.(true);
      const where = b.port ? ` (${b.port})` : '';
      const tag = twoPairs() && msg.pair ? ` of pair ${msg.pair}` : '';
      ctx.ui.toast(role === 'ignore' ? `Board${where} ignored` : `Board${where} is now the ${role}${tag}`, 'ok');
    } catch (err) {
      ctx.ui.toast(err?.message || String(err), 'warn');
    } finally { busy = false; render(true); }
  }

  /** A second pair exists (a board in pair B, or this page controls pair B). */
  function twoPairs() {
    const boards = boardsOf(ctx.store.state || ctx.store.hello).filter((b) => !b.aside);
    return ctx.pair === 'B' || boards.some((b) => b.pair === 'B')
      || boards.filter((b) => b.role === 'follower').length > 1
      || boards.filter((b) => b.role === 'leader').length > 1;
  }

  async function setVirtual(role, on) {
    if (busy) return;
    busy = true; render(true);
    ctx.quietBoardsUntil = performance.now() + 4000;
    try {
      const r = await ctx.ws.request({ cmd: 'virtual_arm', arm: role, on, pair: ctx.pair || 'A' });
      ctx.sound?.blip?.(true);
      const real = !on && boardsOf(r).some((b) => b.role === role && b.pair === (ctx.pair || 'A'));
      const next = on ? (role === 'leader' ? '. Move it with the sliders.' : '')
        : !real ? '. Plug it in: it is found by itself.' : role === 'follower' ? '. Click ARM to use it.' : '';
      ctx.ui.toast(`Using ${on ? 'a virtual' : 'the real'} ${role}${next}`, 'ok');
    } catch (err) {
      ctx.ui.toast(err?.message || String(err), 'warn');
    } finally {
      ctx.quietBoardsUntil = performance.now() + 500;   // a real arm plugged in next is news again
      busy = false; render(true);
    }
  }

  function kindSwitch(role, st) {
    const virt = isVirtual(st, role);
    const off = role === 'leader' && leaderOf(st).state === 'NONE';
    const btn = (on, label, title) => h('button.arms-seg-btn', {
      'aria-pressed': String(virt === on), title, disabled: busy || off || !ctx.ws.connected,
      onclick: () => { if (virt !== on) setVirtual(role, on); },
    }, label);
    return h('div.arms-seg', { role: 'group', 'aria-label': `Real or virtual ${role}` },
      btn(false, 'Real', `Use the ${role} arm on the USB cable`),
      btn(true, 'Virtual', `Use a virtual ${role}: no hardware needed`));
  }

  async function simUsb(arm, plugged, pair = 'A') {
    if (busy) return;
    busy = true; render(true);
    try { await ctx.ws.request({ cmd: 'sim_usb', arm, plugged, pair }); } catch (err) { ctx.ui.toast(err?.message || String(err), 'warn'); } finally { busy = false; render(true); }
  }

  function boardRow(b) {
    const attn = boardNeedsAttention(b);
    const roleSel = h('select.arms-role', {
      'aria-label': `Role of the board on ${b.port || 'USB'}`,
      disabled: busy || !ctx.ws.connected,
      onchange: (e) => setRole(b, e.target.value),
    },
    ...(b.role === 'unknown' || b.how === 'conflict' || b.aside ? [h('option', { value: '', selected: true, disabled: true }, b.aside ? 'Not used' : b.how === 'conflict' ? `${ROLE_TEXT[b.role] || 'Unknown'}?` : 'Choose…')] : []),
    ...['follower', 'leader', 'ignore'].map((r) => h('option', { value: r, selected: b.role === r && b.how !== 'conflict' && !b.aside }, r === 'ignore' ? 'Ignore' : ROLE_TEXT[r])));
    const volt = fmtVolt(b.volt);
    const isArm = (b.role === 'follower' || b.role === 'leader') && b.how !== 'conflict' && !b.aside;
    const pairSel = isArm && twoPairs() ? h('select.arms-role.arms-pair', {
      'aria-label': `Pair of the board on ${b.port || 'USB'}`,
      title: 'Which pair this arm belongs to (leader A drives follower A, leader B drives follower B)',
      disabled: busy || !ctx.ws.connected,
      onchange: (e) => setRole(b, b.role, e.target.value),
    }, ...['A', 'B'].map((p) => h('option', { value: p, selected: (b.pair || 'A') === p }, `Pair ${p}`))) : null;
    return h(`div.arms-board${attn ? '.is-attn' : ''}`, { dataset: { role: b.role || 'unknown', pair: b.pair || '' } },
      h('span.arms-dot'),
      h('div.arms-bmain', {},
        h('div.arms-bline', {}, h('b.arms-port', {}, b.port || 'USB'), volt ? h('span.arms-volt', {}, volt) : null,
          b.usb_serial ? h('span.arms-serial', { title: 'USB serial number' }, b.usb_serial) : null),
        h('div.arms-how', {}, b.aside ? `Not used: virtual ${b.role} chosen` : b.how === 'conflict'
          ? `Both pairs already have a ${b.role === 'leader' ? 'leader' : 'follower'}: pick a role for this one`
          : b.role === 'unknown' ? 'No motor answered (motor power off?): pick a role'
            : HOW_TEXT[b.how] || '')),
      pairSel, roleSel);
  }

  function armLine(which, st) {
    const isF = which === 'follower';
    const s = isF ? st?.state : leaderOf(st).state;
    const virt = isVirtual(st, which);
    const port = virt ? 'virtual' : isF ? st?.port : leaderOf(st).port;
    let text; let kind = 'ok'; let btn = null;
    if (!st) { text = 'waiting for the server'; kind = 'off'; }
    else if (isF && programDrives(st)) { text = 'driven by a program · virtual'; }
    else if (s === 'ABSENT') { text = 'not plugged in'; kind = 'off'; }
    else if (s === 'NONE') { text = 'turned off'; kind = 'off'; }
    else if (s === 'FAULT' || s === 'DISCONNECTED') {
      text = (isF ? (st.alerts || [])[0] : leaderOf(st).fault) || 'not answering';
      kind = 'bad';
      btn = h('button.btn.btn-small', { onclick: () => { ctx.ws.request({ cmd: 'reconnect', arm: which }).catch((e) => ctx.ui.toast(e?.message || String(e), 'warn')); ctx.ui.toast('Reconnecting…'); } }, 'Reconnect');
    } else if (s === 'NEEDS_SETUP' || s === 'MOTOR_SETUP') {
      text = s === 'NEEDS_SETUP' ? 'motors need numbering' : 'motor setup';
      kind = 'warn';
      btn = h('button.btn.btn-small', { onclick: () => { hide(); ctx.ui.selectTab('motors'); ctx.motors?.showArm?.(which); } }, 'Motors');
    } else {
      text = `${String(s || '').toLowerCase().replace('_', ' ')}${port ? ` · ${port}` : ''}`;
      if (!virt) btn = h('button.btn.btn-small.btn-ghost', { onclick: () => { hide(); ctx.ui.selectTab('calibrate'); ctx.calApi?.showArm?.(which); } }, 'Calibrate');
    }
    const tag = twoPairs() ? ` ${ctx.pair || 'A'}` : '';
    return h(`div.arms-arm.is-${kind}`, {}, h('span.arms-arm-name', {}, `${isF ? 'Follower' : 'Leader'}${tag}`), h('span.arms-arm-state', { title: text }, text), btn,
      st && !st.sim ? kindSwitch(which, st) : null);
  }

  function simBlock(st) {
    const all = Array.isArray(st?.boards) ? st.boards : [];
    const plugged = (serial) => all.some((b) => b.usb_serial === serial && b.present !== false);
    const sw = (arm, serial, label, pair = 'A') => {
      const on = plugged(serial);
      return h('button.arms-sim-sw', {
        'aria-pressed': String(on), disabled: busy || !ctx.ws.connected,
        onclick: () => simUsb(arm, !on, pair),
        title: on ? `Unplug the virtual ${arm}` : `Plug in the virtual ${arm}`,
      }, h('span.arms-sim-knob'), h('span', {}, label), h('small', {}, on ? 'plugged in' : 'unplugged'));
    };
    return h('div.arms-sim', {},
      h('div.arms-sub', {}, 'Simulator USB'),
      h('div.arms-sim-row', {}, sw('follower', 'SIMF', 'Follower'), sw('leader', 'SIML', 'Leader')),
      h('div.arms-sim-row', {}, sw('follower', 'SIMF2', 'Follower B', 'B'), sw('leader', 'SIML2', 'Leader B', 'B')));
  }

  function render(force = false) {
    if (!open) return;
    const st = ctx.store.state;
    // shown or hidden: the popover has another height
    if (mover.update(st)) force = true;
    if (program.update(st)) force = true;
    const boards = boardsOf(st || ctx.store.hello).filter((b) => !b.virtual);
    const sim = !!(ctx.store.hello?.sim || st?.sim);
    const sig = JSON.stringify([boards, st?.state, leaderOf(st).state, st?.port, leaderOf(st).port, leaderOf(st).fault, (st?.alerts || [])[0], busy, sim, ctx.ws.connected,
      isVirtual(st, 'follower'), isVirtual(st, 'leader'), twoPairs(),
      sim ? (st?.boards || []).map((b) => [b.usb_serial, b.present]) : 0]);
    if (!force && sig === lastSig) return;
    lastSig = sig;
    const list = boards.length
      ? h('div.arms-list', {}, ...boards.map(boardRow))
      : h('div.arms-empty', {}, h('span', { html: icon('cable', 22) }),
        h('span', {}, h('b', {}, 'No arm boards plugged in.'), ' Plug in an arm’s USB cable: it is found by itself.'));
    armsBox.replaceChildren(armLine('follower', st), armLine('leader', st));
    boardsBox.replaceChildren(...[
      h('div.arms-sub', {}, 'USB boards'),
      list,
      boards.length ? h('p.arms-note', {}, twoPairs()
        ? 'Each leader drives the follower of its own pair. Change a board’s role or pair here; it is remembered.'
        : 'Wrong way round? Change the role here; it is remembered for this board.') : null,
      sim ? simBlock(st) : null].filter(Boolean));
    place();
  }

  ctx.store?.on?.('state', () => render());
  ctx.store?.on?.('hello', () => render());
  ctx.store?.on?.('connection', () => render(true));
  ctx.store?.on?.('pair', () => render(true));   // another arm selected: its status lines

  return { show, hide, toggle, render, get open() { return open; } };
}

const SEND_MS = 50;

/** Six sliders that move a virtual leader, as a hand would move a real one. */
function createLeaderMover(ctx) {
  const rows = [];            // { input, out, min, max }
  const asked = Array(6).fill(null);   // where the user wants a joint, until it has got there
  let pose = Array(6).fill(null);      // not sent yet (null = leave that joint)
  let timer = 0;
  let sentAt = -1e9;
  const list = h('div.arms-move-list');
  const el = h('div.arms-move', { hidden: true },
    h('div.arms-move-head', {}, h('span.arms-sub', {}, 'Move the virtual leader'),
      h('button.btn.btn-small.btn-ghost', { onclick: () => [0, 0, 0, 0, 0, 50].forEach(ask), title: 'Every joint to the middle of its range' }, 'Centre')),
    list);

  function flush() {
    clearTimeout(timer); timer = 0;
    if (pose.every((v) => v == null)) return;
    sentAt = performance.now();
    ctx.ws.send({ cmd: 'virtual_leader_pose', pose });
    pose = Array(6).fill(null);
  }
  function ask(v, i) {
    asked[i] = v;
    pose[i] = v;
    paint(i, v);
    if (!timer) timer = setTimeout(flush, Math.max(0, SEND_MS - (performance.now() - sentAt)));
  }
  function forget() {
    clearTimeout(timer); timer = 0;
    pose = Array(6).fill(null);
    asked.fill(null);
  }
  function paint(i, v) {
    const r = rows[i];
    if (Number(r.input.value) !== v) r.input.value = v;
    r.input.style.setProperty('--fill', `${((Number(r.input.value) - r.min) / (r.max - r.min || 1)) * 100}%`);
  }
  function build() {
    list.replaceChildren(...[0, 1, 2, 3, 4, 5].map((i) => {
      const j = ctx.config?.joints?.[i] || {};
      const name = j.nick || j.name || `Joint ${i + 1}`;
      const input = h('input', { type: 'range', min: 0, max: 100, step: 1, 'aria-label': `Virtual leader: ${name}`, oninput: (e) => ask(Number(e.target.value), i) });
      const out = h('output.arms-move-out');
      rows[i] = { input, out, min: 0, max: 100 };
      return h('label.arms-move-row', {}, h('span.arms-move-name', {}, name), input, out);
    }));
  }

  /** New readings. Returns true when the block was shown or hidden. */
  function update(st) {
    const l = leaderOf(st);
    const show = isVirtual(st, 'leader') && l.state === 'LIVE' && ctx.ws.connected;
    const changed = el.hidden === show;
    if (changed) { el.hidden = !show; forget(); if (show) build(); }
    if (!show) return changed;
    l.joints.forEach((j, i) => {
      const r = rows[i];
      if (!r || typeof j.pos !== 'number') return;
      const min = Math.round(rawToUser(i, j.min, j.min, j.max));
      const max = Math.round(rawToUser(i, j.max, j.min, j.max));
      if (r.min !== min || r.max !== max) { r.min = min; r.max = max; r.input.min = min; r.input.max = max; }
      const text = `${Math.round(j.pos) || 0}${i === 5 ? '%' : '°'}`;
      if (r.out.textContent !== text) r.out.textContent = text;
      // The joint follows at the speed of a hand: the thumb stays where the user put it meanwhile.
      if (asked[i] != null && pose[i] == null && Math.abs(j.pos - asked[i]) < 0.6 && !r.input.matches(':active')) asked[i] = null;
      paint(i, asked[i] ?? Math.round(j.pos));
    });
    return changed;
  }
  ctx.store?.on?.('pair', forget);          // never to the other pair's leader
  ctx.store?.on?.('connection', forget);
  ctx.store?.on?.('state', (st) => { if (timer && !isVirtual(st, 'leader')) forget(); });
  return { el, update };
}
