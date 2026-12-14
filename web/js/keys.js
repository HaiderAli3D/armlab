// keys.js - the one central keyboard handler.
//
// Built-in bindings (see help overlay in index.html):
//   jog keys from config.joints[i].keys = [plus, minus]  (Q/A, W/S, E/D, R/F, T/G, Y/H)
//   Shift            fine jog (25 % of the jog speed)
//   1..6             select joint;  arrows Up/Right = +, Down/Left = - on the selected joint
//   Space / Esc      FREEZE (Esc always works, even inside text fields)
//   - / =            speed -10 / +10 %
//   Home / End       "home" / "rest" pose (main keys only; numpad keys always act as digits)
//   Tab              next dock tab (Shift+Tab previous)
//   `                toggle the big "show" layout
//   M                mute,  F1 or ?  help overlay
//   O                LEADER DRIVES on / off (teleop from the leader arm)
//   P, C            no built-in action: Tricks (P) and the recorder (C) subscribe via onKey().
//
// onKey(key, fn): key is the lower-cased KeyboardEvent.key ('p', 'k', 'delete', 'enter', ' ' ...)
// or '*' for every key. fn(event) runs before the built-in action; return true to consume the
// key (skip the built-in). Returns an unsubscribe function.

const FINE = 0.25;
const NO_JOG = '0,0,0,0,0,0';

export function createKeys(ctx) {
  const handlers = new Map();     // key -> Set<fn>
  const selectFns = new Set();
  const held = new Map();         // joint index -> {plus:bool, minus:bool} from letter keys
  const arrowHeld = { plus: false, minus: false };
  let shift = false;
  let selected = 0;
  let lastSent = NO_JOG;

  function jointKeyMap() {
    // Rebuilt on demand so a late hello frame (new config) is picked up.
    const m = new Map();
    (ctx.config.joints || []).forEach((j, i) => {
      if (!j.keys) return;
      m.set(String(j.keys[0]).toLowerCase(), { i, sign: 1 });
      m.set(String(j.keys[1]).toLowerCase(), { i, sign: -1 });
    });
    return m;
  }

  function activeJog() {
    const vel = [0, 0, 0, 0, 0, 0];
    const mag = shift ? FINE : 1;
    for (const [i, h] of held) vel[i] += ((h.plus ? 1 : 0) - (h.minus ? 1 : 0)) * mag;
    vel[selected] += ((arrowHeld.plus ? 1 : 0) - (arrowHeld.minus ? 1 : 0)) * mag;
    if (ctx.store?.state?.grip?.on) vel[5] = 0;   // the grip holds the gripper
    return vel.map((v) => Math.max(-1, Math.min(1, v)));
  }

  // Send a jog only when the vector changed; ws.js re-sends it with every heartbeat while active.
  function pushJog() {
    const vel = activeJog();
    const sig = vel.join(',');
    if (sig === lastSent) return;
    lastSent = sig;
    // No follower plugged in: jog keys quietly do nothing (the stage says "Plug in the follower").
    if (ctx.store?.state?.state === 'ABSENT') return;
    // A jog while relaxed arms the motors first (server side), no prompt.
    ctx.ws.send({ cmd: 'jog', vel });
  }

  // Poses need torque on: the shared helper arms silently when relaxed.
  async function goPose(name) {
    if (ctx.store?.state?.state === 'ABSENT') return;
    try {
      const { ensureArmed } = await import('./tricks.js');
      if (!(await ensureArmed(ctx, `go to the ${name} pose`))) return;
    } catch (err) { console.error(err); }
    ctx.ws.send({ cmd: 'pose', name });
  }

  function stopAllJog() {
    held.clear();
    arrowHeld.plus = arrowHeld.minus = false;
    pushJog();
  }

  function select(i) {
    if (i < 0 || i > 5) return;
    if (i !== selected) {
      // Moving the selection while an arrow is held would jump the jog to another joint.
      arrowHeld.plus = arrowHeld.minus = false;
      pushJog();
    }
    selected = i;
    for (const fn of selectFns) { try { fn(i); } catch (e) { console.error(e); } }
  }

  function dispatch(key, ev) {
    let consumed = false;
    for (const k of [key, '*']) {
      const set = handlers.get(k);
      if (!set) continue;
      for (const fn of [...set]) {
        try { if (fn(ev) === true) consumed = true; } catch (e) { console.error('[keys] handler failed', e); }
      }
    }
    return consumed;
  }

  function isTyping(ev) {
    const t = ev.target;
    if (!t || !(t instanceof HTMLElement)) return false;
    if (t.isContentEditable) return true;
    const tag = t.tagName;
    if (tag === 'TEXTAREA' || tag === 'SELECT') return true;
    if (tag === 'INPUT') {
      const type = (t.getAttribute('type') || 'text').toLowerCase();
      // A focused slider (e.g. the Speed slider) owns its native arrow / Home / End keys.
      if (type === 'range') return /^(Arrow|Page|Home$|End$)/.test(ev.key);
      return !['checkbox', 'radio', 'button', 'submit'].includes(type);
    }
    return false;
  }

  function freeze() {
    stopAllJog();
    ctx.ws.send({ cmd: 'freeze', all: true });
    ctx.ui?.flashFreeze?.();
  }

  function onKeyDown(ev) {
    // Esc is the always-available stop, even while typing or with a dialog open.
    if (ev.key === 'Escape') { freeze(); dispatch('escape', ev); return; }
    // Mac: while Cmd is down the key-up of other keys never arrives, so a held jog would go on.
    if (ev.key === 'Meta') stopAllJog();
    if (ev.ctrlKey || ev.altKey || ev.metaKey) return;
    if (isTyping(ev)) return;
    let key = ev.key.toLowerCase();
    // Numpad with NumLock off reports Numpad1 as "End", Numpad7 as "Home", Numpad2/4/6/8 as
    // arrows, so "1 = select shoulder pan" on the numpad used to start the REST pose. Map the
    // numpad by its physical code instead: digits select joints, never poses.
    const np = /^Numpad(\d)$/.exec(ev.code || '');
    if (np) key = np[1];
    // Space is FREEZE everywhere outside text fields, also with help / a dialog open (motion
    // continues behind them). preventDefault so it doesn't click a focused dialog button;
    // dialogs stay usable with Enter / the mouse.
    if (key === ' ') { ev.preventDefault(); if (!ev.repeat) { freeze(); dispatch(' ', ev); } return; }
    if (ev.key === 'Shift') { shift = true; pushJog(); return; }
    if (ctx.ui?.modalOpen) return; // dialogs own the keyboard (Esc / Space handled above)

    const jm = jointKeyMap().get(key);
    if (jm) {
      ev.preventDefault();
      if (ev.repeat) return;
      const h = held.get(jm.i) || { plus: false, minus: false };
      if (jm.sign > 0) h.plus = true; else h.minus = true;
      held.set(jm.i, h);
      pushJog();
      return;
    }
    if (ev.repeat && !['-', '=', '+', '_'].includes(key)) {
      if (key.startsWith('arrow')) ev.preventDefault();
      return;
    }
    if (dispatch(key, ev)) { ev.preventDefault(); return; }

    switch (key) {
      case '1': case '2': case '3': case '4': case '5': case '6':
        select(Number(key) - 1); break;
      case 'arrowup': case 'arrowright':
        ev.preventDefault(); arrowHeld.plus = true; pushJog(); break;
      case 'arrowdown': case 'arrowleft':
        ev.preventDefault(); arrowHeld.minus = true; pushJog(); break;
      case '-': case '_': ctx.ui?.nudgeSpeed?.(-10); break;
      case '=': case '+': ctx.ui?.nudgeSpeed?.(10); break;
      case 'home': ev.preventDefault(); goPose('home'); break;
      case 'end': ev.preventDefault(); goPose('rest'); break;
      case 'backspace': ev.preventDefault(); stopAllJog(); ctx.ui?.relax?.(); break;
      case 'tab': ev.preventDefault(); ctx.ui?.cycleTab?.(ev.shiftKey ? -1 : 1); break;
      case '`': ctx.ui?.toggleShow?.(); break;
      case 'o': ctx.ui?.toggleTeleop?.(); break;
      case 'w': ctx.webcam?.toggle?.(); break;
      case 'm': {
        const m = ctx.sound.toggleMute();
        ctx.ui?.toast?.(m ? 'Sound off' : 'Sound on', 'info');
        ctx.ui?.syncMute?.();
        break;
      }
      case 'f1': case '?': ev.preventDefault(); ctx.ui?.toggleHelp?.(); break;
      default: break;
    }
  }

  function onKeyUp(ev) {
    if (ev.key === 'Shift') { shift = false; pushJog(); return; }
    const key = ev.key.toLowerCase();
    const jm = jointKeyMap().get(key);
    if (jm) {
      const h = held.get(jm.i);
      if (h) { if (jm.sign > 0) h.plus = false; else h.minus = false; }
      pushJog();
      return;
    }
    if (key === 'arrowup' || key === 'arrowright') { arrowHeld.plus = false; pushJog(); }
    if (key === 'arrowdown' || key === 'arrowleft') { arrowHeld.minus = false; pushJog(); }
  }

  // Capture phase: a module's keydown handler (stopPropagation) can never swallow Esc / Space.
  window.addEventListener('keydown', onKeyDown, { capture: true });
  window.addEventListener('keyup', onKeyUp);
  // Never leave a jog running when the window loses focus (key-up would be missed).
  window.addEventListener('blur', () => { shift = false; stopAllJog(); });
  document.addEventListener('visibilitychange', () => { if (document.hidden) stopAllJog(); });

  ctx.ws.setJogProvider?.(() => (ctx.store?.state?.state === 'ABSENT' ? null : activeJog()));

  // Another arm was selected (no page reload): a key held across the switch must never jog
  // the new arm. Forget every held key (its key-up then does nothing, auto-repeat is ignored)
  // and, if a jog was running, zero it on the new arm in case a heartbeat re-sent it there
  // before the switch was confirmed. The server stops the old arm's jog itself.
  ctx.store?.on?.('pair', () => {
    const wasJogging = lastSent !== NO_JOG;
    held.clear();
    arrowHeld.plus = arrowHeld.minus = false;
    lastSent = NO_JOG;
    if (wasJogging) ctx.ws.send({ cmd: 'jog', vel: [0, 0, 0, 0, 0, 0] });
  });

  return {
    onKey(key, fn) {
      const k = String(key).toLowerCase();
      if (!handlers.has(k)) handlers.set(k, new Set());
      handlers.get(k).add(fn);
      return () => handlers.get(k)?.delete(fn);
    },
    activeJog,
    get selected() { return selected; },
    select,
    onSelect(fn) { selectFns.add(fn); return () => selectFns.delete(fn); },
    stopAllJog,
  };
}
