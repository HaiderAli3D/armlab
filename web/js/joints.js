// joints.js - the right-hand joint rail: one card per servo, driven by state frames.
//
// Range bar (horizontal, raw ticks): the visible domain is min..max plus a little
// "outside" margin on each side so a joint resting past its limit is still drawn
// (hatched red). Inside: shaded soft-margin zones at both ends, a middle tick, a
// filled gauge from the middle (or from closed, for the gripper) to the live marker,
// and a hollow ring at the goal. Dragging on the bar sends set_target.

import { followerGone, programDrives } from './program.js';
import { icon } from './icons.js';

const DEG_PER_TICK = 360 / 4096;
const PAD_FRAC = 0.07;        // outside-limit margin drawn on each side, fraction of span
const SEND_MS = 50;           // set_target throttle while dragging

function fmt(v, digits = 1) {
  if (v == null || Number.isNaN(v)) return '--';
  const s = Number(v).toFixed(digits);
  return v > 0 && Number(s) !== 0 ? `+${s}` : s.replace('-0.0', '0.0');
}

function el(tag, cls, html) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (html != null) e.innerHTML = html;
  return e;
}

/** raw ticks -> user units (deg for 0..4, % open for the gripper), per PROTOCOL.md. */
export function rawToUser(i, raw, min, max) {
  if (i === 5) return ((raw - min) / (max - min)) * 100;
  return (raw - (min + max) / 2) * DEG_PER_TICK;
}
export function userToRaw(i, val, min, max) {
  if (i === 5) return min + (val / 100) * (max - min);
  return val / DEG_PER_TICK + (min + max) / 2;
}

export default function init(ctx) {
  const rail = ctx.ui.mount.rail || document.getElementById('rail');
  const cards = [];
  let lastState = null;
  let lockAll = null;

  function build() {
    rail.innerHTML = '';
    cards.length = 0;
    const all = el('button', 'jc-lockall');
    all.type = 'button';
    all.textContent = '🔒 Lock all';
    all.addEventListener('click', () => {
      ctx.ws.send({ cmd: 'lock', joint: 'all', on: !cards.every((c) => c.locked) });
    });
    rail.appendChild(all);
    lockAll = all;
    (ctx.config.joints || []).forEach((j, i) => {
      const unit = i === 5 ? '%' : '°';
      const keys = (j.keys || []).map((k) => `<kbd>${String(k).toUpperCase()}</kbd>`).join('');
      const card = el('div', 'jcard');
      card.style.setProperty('--jc', j.color || '#888');
      card.dataset.i = i;
      card.innerHTML = `
        <div class="jc-head">
          <span class="jc-num">${i + 1}</span>
          <span class="jc-name"></span>
          <span class="jc-badge" hidden></span>
          <button class="jc-lock" type="button" title="Lock this motor: nothing moves it until unlocked">🔓</button>
          <span class="jc-keys" title="Jog keys: + / -">${keys}</span>
        </div>
        <div class="jc-main">
          <span class="jc-val">--<small>${unit}</small></span>
          <span class="jc-tgt" title="Target"></span>
          <span class="jc-lead" title="Leader arm (mapped to this joint)"></span>
          ${i === 5 ? '<button class="jc-grip" type="button" aria-pressed="false"></button>' : ''}
        </div>
        <div class="jc-bar" title="Drag to set a target">
          <div class="bar-track">
            <div class="bar-out bar-out-lo"></div><div class="bar-out bar-out-hi"></div>
            <div class="bar-soft bar-soft-lo"></div><div class="bar-soft bar-soft-hi"></div>
            <div class="bar-fill"></div>
            <div class="bar-mid"></div>
            <div class="bar-tgt"></div>
            <div class="bar-leader" hidden></div>
            <div class="bar-live"></div>
          </div>
          <div class="bar-scale"><span class="sc-lo"></span><span class="sc-mid">${i === 5 ? '' : '0°'}</span><span class="sc-hi"></span></div>
        </div>
        <div class="jc-meta">
          <span><em>raw</em><b class="m-raw">--</b></span>
          <span><em>off</em><b class="m-off">--</b></span>
          <span><em class="m-lbl-opt">range</em><b class="m-rng">--</b></span>
          <span><em class="m-lbl-opt">temp</em><b class="m-tmp">--</b></span>
          <span><em class="m-lbl-opt">load</em><b class="m-load">--</b></span>
        </div>`;
      card.querySelector('.jc-name').textContent = j.nick || j.name;
      rail.appendChild(card);
      const q = (s) => card.querySelector(s);
      const c = {
        card, unit,
        val: q('.jc-val'), tgt: q('.jc-tgt'), badge: q('.jc-badge'),
        bar: q('.jc-bar'), track: q('.bar-track'),
        outLo: q('.bar-out-lo'), outHi: q('.bar-out-hi'), softLo: q('.bar-soft-lo'), softHi: q('.bar-soft-hi'),
        lead: q('.jc-lead'), leadM: q('.bar-leader'),
        fill: q('.bar-fill'), mid: q('.bar-mid'), tgtM: q('.bar-tgt'), live: q('.bar-live'),
        scLo: q('.sc-lo'), scHi: q('.sc-hi'),
        raw: q('.m-raw'), off: q('.m-off'), rng: q('.m-rng'), tmp: q('.m-tmp'), load: q('.m-load'),
        geom: null, dragging: false,
        cancelDrag: null, lock: q('.jc-lock'), locked: false,       // set by wireDrag: drop a drag without sending anything
        grip: q('.jc-grip'), gripped: false, gripBusy: false, gripKey: '',
      };
      cards.push(c);
      card.querySelector('.jc-head').addEventListener('click', () => ctx.keys?.select?.(i));
      c.lock.addEventListener('click', (e) => {
        e.stopPropagation();
        ctx.ws.send({ cmd: 'lock', joint: i, on: !c.locked });
      });
      if (c.grip) wireGrip(c);
      wireDrag(c, i);
    });
    markSelected(ctx.keys?.selected ?? 0);
  }

  // Bar geometry for one joint from the latest state: raw -> % across the track.
  function geometry(js) {
    const span = Math.max(1, js.max - js.min);
    const pad = span * PAD_FRAC;
    const lo = js.min - pad;
    const hi = js.max + pad;
    return { lo, hi, pct: (raw) => ((raw - lo) / (hi - lo)) * 100, raw: (pct) => lo + (pct / 100) * (hi - lo) };
  }

  // Grip / Ungrip on the gripper card. The server holds the grip and ignores every other
  // gripper command meanwhile; update() shows what it reports.
  const gripPct = (st) => Math.round(st?.grip?.effort_pct ?? ctx.store.hello?.servo?.grip_effort_pct ?? 20);
  function paintGrip(c, on, pct) {
    const key = `${on}|${pct}`;
    if (key === c.gripKey) return;
    c.gripKey = key;
    c.grip.innerHTML = `${icon('pick', 13)}<span>${on ? 'Ungrip' : 'Grip'}</span>`;
    c.grip.setAttribute('aria-pressed', String(on));
    c.grip.title = on ? `Gripping at ${pct} %: click to let go`
      : `Close the gripper and hold whatever is in it at ${pct} % effort. Nothing else moves the gripper until Ungrip.`;
  }
  function wireGrip(c) {
    paintGrip(c, false, gripPct(lastState));
    c.grip.disabled = !lastState;   // until the arm's first frame
    c.grip.addEventListener('click', async (e) => {
      e.stopPropagation();
      if (c.gripBusy) return;
      const on = !c.gripped;
      c.gripBusy = true;
      c.grip.disabled = true;
      try {
        await ctx.ws.request({ cmd: 'grip', on });
      } catch (err) {
        ctx.ui.toast(`Could not ${on ? 'grip' : 'let go'}: ${err?.message || err}`, 'error');
      } finally {
        c.gripBusy = false;
        if (lastState) updateGrip(lastState);
        else c.grip.disabled = true;
      }
    });
  }

  function wireDrag(c, i) {
    let lastSend = 0;
    let pendingTimer = null;
    const valueAt = (ev) => {
      const js = lastState?.joints?.[i];
      if (!js || !c.geom) return null;
      const r = c.track.getBoundingClientRect();
      const pct = Math.max(0, Math.min(100, ((ev.clientX - r.left) / r.width) * 100));
      let raw = c.geom.raw(pct);
      raw = Math.max(js.soft_min ?? js.min, Math.min(js.soft_max ?? js.max, raw)); // server clamps too
      return rawToUser(i, raw, js.min, js.max);
    };
    const send = (v, final = false) => {
      const pose = [null, null, null, null, null, null];
      pose[i] = Math.round(v * 10) / 10;
      const now = performance.now();
      clearTimeout(pendingTimer);
      if (final || now - lastSend >= SEND_MS) {
        lastSend = now;
        ctx.ws.send({ cmd: 'set_target', pose });
      } else {
        pendingTimer = setTimeout(() => send(v, true), SEND_MS);
      }
    };
    c.bar.addEventListener('pointerdown', (ev) => {
      if (ev.button !== 0) return;
      const v = valueAt(ev);
      if (v == null) return;
      ctx.keys?.select?.(i);
      // Dragging while relaxed: the server arms the motors first (no prompt).
      c.dragging = true;
      c.card.classList.add('dragging');
      c.bar.setPointerCapture(ev.pointerId);
      showDragTarget(c, i, v);
      send(v);
    });
    c.bar.addEventListener('pointermove', (ev) => {
      if (!c.dragging) return;
      const v = valueAt(ev);
      if (v == null) return;
      showDragTarget(c, i, v);
      send(v);
    });
    const end = (ev) => {
      if (!c.dragging) return;
      c.dragging = false;
      c.card.classList.remove('dragging');
      ctx.dragTarget = null;
      const v = valueAt(ev);
      if (v != null) send(v, true);
    };
    c.bar.addEventListener('pointerup', end);
    c.bar.addEventListener('pointercancel', end);
    // Arm switch mid-drag: no trailing set_target (it would move the newly selected arm).
    c.cancelDrag = () => {
      clearTimeout(pendingTimer);
      pendingTimer = null;
      c.dragging = false;
    };
  }

  // Immediate local feedback while dragging, before the server echoes the new target.
  function showDragTarget(c, i, v) {
    const js = lastState?.joints?.[i];
    if (!js || !c.geom) return;
    c.tgtM.style.left = `${c.geom.pct(userToRaw(i, v, js.min, js.max))}%`;
    c.tgt.textContent = `→ ${fmt(v, i === 5 ? 0 : 1)}${c.unit}`;
    c.tgt.classList.add('on');
    // main.js shows this on the twin's ghost while the drag lasts.
    ctx.dragTarget = [null, null, null, null, null, null];
    ctx.dragTarget[i] = v;
  }

  function markSelected(sel) {
    cards.forEach((c, i) => c.card.classList.toggle('selected', i === sel));
  }

  function update(st) {
    lastState = st;
    const cfg = ctx.config;
    (st.joints || []).forEach((js, i) => {
      const c = cards[i];
      if (!c || js == null) return;
      const isGrip = i === 5;
      const gripped = isGrip && !!st.grip?.on;   // the server holds it: no target, bar or lock
      const g = geometry(js);
      c.geom = g;
      c.card.classList.add('has-data');

      // big readout
      const v = js.pos;
      c.val.firstChild.nodeValue = isGrip ? (v == null ? '--' : `${Math.round(v)}`) : fmt(v, 1);
      const diff = js.target != null && v != null ? Math.abs(js.target - v) : 0;
      if (gripped) {
        c.tgt.classList.add('on');
        c.tgt.textContent = 'gripping';
      } else if (!c.dragging) {
        const showT = diff > (isGrip ? 1.5 : 0.8);
        c.tgt.classList.toggle('on', showT);
        if (showT) c.tgt.textContent = `→ ${fmt(js.target, isGrip ? 0 : 1)}${c.unit}`;
      }

      // bar
      const pLive = Math.max(0, Math.min(100, g.pct(js.raw)));
      const pMin = g.pct(js.min);
      const pMax = g.pct(js.max);
      const pSoftLo = g.pct(js.soft_min ?? js.min);
      const pSoftHi = g.pct(js.soft_max ?? js.max);
      const pMid = g.pct((js.min + js.max) / 2);
      c.outLo.style.width = `${pMin}%`;
      c.outHi.style.left = `${pMax}%`; c.outHi.style.width = `${100 - pMax}%`;
      c.softLo.style.left = `${pMin}%`; c.softLo.style.width = `${pSoftLo - pMin}%`;
      c.softHi.style.left = `${pSoftHi}%`; c.softHi.style.width = `${pMax - pSoftHi}%`;
      c.mid.style.left = `${pMid}%`;
      c.mid.hidden = isGrip;
      const from = isGrip ? pMin : pMid;
      c.fill.style.left = `${Math.min(from, pLive)}%`;
      c.fill.style.width = `${Math.abs(pLive - from)}%`;
      c.live.style.left = `${pLive}%`;
      if (!c.dragging && js.goal_raw != null) c.tgtM.style.left = `${Math.max(0, Math.min(100, g.pct(js.goal_raw)))}%`;
      c.tgtM.hidden = gripped || (!st.torque && !c.dragging); // no goal is meaningful with torque off

      // leader marker (diamond) + readout, from leader.joints[i].mapped (follower units)
      const lj = st.leader?.connected ? st.leader.joints?.[i] : null;
      const m = typeof lj?.mapped === 'number' ? lj.mapped : null;
      c.leadM.hidden = m == null;
      c.lead.classList.toggle('on', m != null);
      if (m != null) {
        c.leadM.style.left = `${Math.max(0, Math.min(100, g.pct(userToRaw(i, m, js.min, js.max))))}%`;
        c.lead.textContent = `leader ${fmt(m, isGrip ? 0 : 1)}${c.unit}`;
      } else c.lead.textContent = '';
      c.card.classList.toggle('teleop', st.state === 'TELEOP');

      // scale labels in user units
      c.scLo.textContent = isGrip ? 'closed' : `${fmt(rawToUser(i, js.min, js.min, js.max), 0)}°`;
      c.scHi.textContent = isGrip ? 'open' : `${fmt(rawToUser(i, js.max, js.min, js.max), 0)}°`;

      // small text
      c.raw.textContent = js.raw ?? '--';
      c.off.textContent = js.offset ?? '--';
      c.rng.textContent = followerGone(st) ? '--' : `${js.min}–${js.max}`;
      c.tmp.textContent = js.temp == null ? '--' : `${Math.round(js.temp)}°C`;
      c.load.textContent = js.load == null ? '--' : `${Math.round(js.load)}%`;
      const lWarn = cfg.load_warn_pct ?? 50;
      c.load.classList.toggle('hot', js.load != null && Math.abs(js.load) >= lWarn);

      // states
      c.card.classList.toggle('oor', !!js.out_of_range);
      if (lockAll && i === 5) {
        const every = (st.joints || []).length > 0 && st.joints.every((j) => j.locked);
        lockAll.textContent = every ? '🔓 Unlock all' : '🔒 Lock all';
      }
      c.locked = !!js.locked;
      c.card.classList.toggle('locked', c.locked);
      c.lock.textContent = c.locked ? '🔒' : '🔓';
      c.lock.title = gripped ? 'The grip holds the gripper'
        : c.locked ? 'Locked: click to unlock' : 'Lock this motor: nothing moves it until unlocked';
      c.lock.disabled = gripped;
      c.card.classList.toggle('moving', !!js.moving);
      // Gripping squeezes on purpose (strain) and wins over LOCKED; a lost signal still shows.
      const badge = gripped && js.warn !== 'comm' ? 'GRIPPING'
        : js.locked ? 'LOCKED' : js.warn === 'comm' ? 'NO SIGNAL' : js.out_of_range ? 'OUT OF RANGE'
          : js.warn === 'load' ? 'STRAIN' : js.warn === 'range' ? 'AT LIMIT' : '';
      c.badge.hidden = !badge;
      c.badge.textContent = badge;
      c.badge.classList.toggle('is-grip', badge === 'GRIPPING');
    });
    updateGrip(st);
  }

  // Outside the joint loop: with no follower the frame may carry no joints at all.
  function updateGrip(st) {
    const c = cards[5];
    if (!c?.grip) return;
    c.gripped = !!st.grip?.on;
    c.card.classList.toggle('gripped', c.gripped);
    paintGrip(c, c.gripped, gripPct(st));
    // while a program drives, only Ungrip (Grip is refused there anyway)
    c.grip.disabled = c.gripBusy || followerGone(st) || (programDrives(st) && !c.gripped);
  }

  build();
  ctx.keys?.onSelect?.(markSelected);
  ctx.store.on('state', update);
  ctx.store.on('hello', () => { build(); if (lastState) update(lastState); });
  // Another arm was selected: end any drag and start from empty cards, so no value, range or
  // drag geometry of the old arm is shown (or dragged against) until the new arm's first frame.
  ctx.store.on('pair', () => {
    cards.forEach((c) => c.cancelDrag?.());
    ctx.dragTarget = null;
    lastState = null;
    build();
  });
  ctx.store.on('connection', (up) => rail.classList.toggle('stale', !up));
  rail.classList.toggle('stale', !ctx.ws.connected);
}
