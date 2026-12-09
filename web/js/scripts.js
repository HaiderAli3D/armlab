// scripts.js - Python scripts that drive the arm through ArmLab (PROTOCOL.md "Scripts").
//
// A script is a websocket client without an Origin header, i.e. a program, not this page. While
// one is connected the top bar shows a SCRIPT badge; clicking it lists the scripts, each with
// Disconnect. A person's FREEZE / RELAX / STOP (or a fault) pauses the scripts of that arm
// (st.script_hold) until Resume scripts: ui.js shows that banner.
// - scriptsOf(st), scriptsHeld(st), resumeScripts(ctx), disconnectScript(ctx, script)
// - createScriptBadge(ctx, el): wires the badge `el` and its popover; returns { update(st) }.

import { h, icon } from './icons.js';

export const scriptsOf = (st) => (Array.isArray(st?.scripts) ? st.scripts : []);
/** Scripts on this page's arm are paused (the frame's script_hold is about the page's pair). */
export const scriptsHeld = (st) => !!st?.script_hold && scriptsOf(st).some((s) => s.pair === (st.pair || 'A'));

export async function resumeScripts(ctx) {
  try {
    await ctx.ws.request({ cmd: 'script_resume', pair: ctx.pair || 'A' });
    ctx.sound?.blip?.(true);
    ctx.ui.toast('Scripts can move the arm again', 'ok', { key: 'script' });
  } catch (err) { ctx.ui.toast(err?.message || String(err), 'warn'); }
}

export async function disconnectScript(ctx, s) {
  try {
    await ctx.ws.request({ cmd: 'script_disconnect', id: s.id });
    ctx.sound?.blip?.();
    ctx.ui.toast(`Script “${s.name}” disconnected`, 'ok', { key: 'script' });
  } catch (err) { ctx.ui.toast(err?.message || String(err), 'warn'); }
}

export function createScriptBadge(ctx, el) {
  const name = el.querySelector('.script-name');
  const sub = el.querySelector('.conn-port');
  const list = h('div.arms-arms');
  const resume = h('button.btn.btn-small', { onclick: () => resumeScripts(ctx) }, 'Resume scripts');
  const pop = h('div.arms-pop.scripts-pop', { id: 'scriptsPop', role: 'dialog', 'aria-label': 'Scripts', hidden: true },
    h('div.arms-head', {}, h('b', {}, 'Scripts'), h('span.arms-muted', {}, 'Python programs on this computer'),
      h('button.arms-x', { onclick: () => hide(), 'aria-label': 'Close', html: icon('x', 16) })),
    list,
    h('div.scripts-foot', {},
      h('p.arms-note', {}, 'FREEZE, RELAX and STOP pause the scripts of that arm until you resume them.'),
      resume));
  document.body.append(pop);
  let open = false;
  let last = null;        // last state frame
  let sig = '';
  let known = null;       // ids seen in the previous frame (null: none yet, so no toasts)

  function place() {
    const r = el.getBoundingClientRect();
    const w = pop.offsetWidth || 360;
    pop.style.left = `${Math.max(8, Math.min(window.innerWidth - w - 8, r.left))}px`;
    pop.style.top = `${r.bottom + 8}px`;
  }
  function show() { open = true; pop.hidden = false; sig = ''; fill(); place(); el.setAttribute('aria-expanded', 'true'); }
  function hide() { open = false; pop.hidden = true; el.setAttribute('aria-expanded', 'false'); }
  el.addEventListener('click', () => (open ? hide() : show()));
  document.addEventListener('pointerdown', (e) => { if (open && !pop.contains(e.target) && !el.contains(e.target)) hide(); });
  window.addEventListener('keydown', (e) => { if (open && e.key === 'Escape') hide(); });
  window.addEventListener('resize', () => { if (open) place(); });

  function fill() {
    const all = scriptsOf(last);
    const held = scriptsHeld(last);
    const now = JSON.stringify([all, held, ctx.pair]);
    if (now === sig) return;
    sig = now;
    list.replaceChildren(...all.map((s) => {
      const mine = s.pair === (ctx.pair || 'A');
      const what = mine && held ? 'paused' : s.jogging ? 'jogging' : 'connected';
      return h(`div.arms-arm${mine && held ? '.is-warn' : ''}`, {},
        h('span.arms-arm-name.script-row-name', { title: s.name }, s.name),
        h('span.arms-arm-state', {}, `Arm ${s.pair} · ${what}`),
        h('button.btn.btn-small', { onclick: () => disconnectScript(ctx, s) }, 'Disconnect'));
    }));
    resume.hidden = !held;
  }

  /** Called with every state frame (null: no connection). */
  function update(st) {
    last = st;
    const all = scriptsOf(st);
    const held = scriptsHeld(st);
    // a script that comes or goes is said once (not the ones already there when the page opened)
    const ids = new Map(all.map((s) => [s.id, s.name]));
    if (known && st) {
      for (const [id, n] of ids) if (!known.has(id)) { ctx.sound?.blip?.(true); ctx.ui.toast(`Script “${n}” connected`, 'info', { key: 'script' }); }
      for (const [id, n] of known) if (!ids.has(id)) ctx.ui.toast(`Script “${n}” disconnected`, 'info', { key: 'script' });
    }
    known = st ? ids : null;
    el.hidden = !all.length;
    if (!all.length) { if (open) hide(); return; }
    const text = all.length === 1 ? all[0].name : `${all.length} scripts`;
    if (name.textContent !== text) name.textContent = text;
    el.dataset.held = String(held);
    sub.textContent = held ? 'paused' : all.some((s) => s.jogging) ? 'jogging' : 'connected';
    el.title = held ? 'Scripts are paused: they may not move the arm until you resume them. Click for the list.'
      : `${all.length === 1 ? `Script “${all[0].name}” is` : `${all.length} scripts are`} connected and may move the arm. Click to disconnect.`;
    if (open) fill();
  }
  return { update };
}
