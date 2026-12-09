// program.js - somebody else's Python program drives the virtual follower (PROTOCOL.md "Programs").
//
// While it does, the follower's state is ABSENT, so everything in the page that moves the arm is off
// by itself. st.program says why, and st.joints are the live ones.
// - programDrives(st): a program has the arm. followerGone(st): there really is no follower to show.
// - disconnectProgram(ctx) / allowPrograms(ctx), PROGRAM_TEXT.
// - createProgramBox(ctx): the block in the Arms popover (port name, install command, buttons).

import { h, icon } from './icons.js';

export const programDrives = (st) => !!st?.program?.driving;
export const followerGone = (st) => st?.state === 'ABSENT' && !programDrives(st);
export const PROGRAM_TEXT = 'A program is driving this arm. Disconnect it to use ArmLab’s controls.';

const request = async (ctx, cmd, done) => {
  try {
    await ctx.ws.request({ cmd, pair: ctx.pair || 'A' });
    ctx.sound?.blip?.(true);
    ctx.ui.toast(done, 'ok', { key: 'program' });
  } catch (err) { ctx.ui.toast(err?.message || String(err), 'warn'); }
};
export const disconnectProgram = (ctx) => request(ctx, 'program_disconnect', 'Program disconnected. To let programs in again, click Follower at the top.');
export const allowPrograms = (ctx) => request(ctx, 'program_allow', 'Programs can connect again');

/** Copy `text`, shown in the input `field`. The clipboard can be blocked: then the text is selected. */
async function copyField(ctx, field, text) {
  try { await navigator.clipboard.writeText(text); } catch {
    field.focus(); field.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch { /* not allowed either */ }
    if (!ok) { ctx.ui.toast('Could not copy. The command is selected: press Ctrl+C (Mac: Cmd+C).', 'warn'); return; }
  }
  ctx.ui.toast('Command copied. Run it in a terminal.', 'ok');
}

export function createProgramBox(ctx) {
  const line = h('p.arms-prog-line');
  const field = h('input.arms-prog-cmd', { type: 'text', readonly: true, spellcheck: 'false', 'aria-label': 'Install command', onfocus: (e) => e.target.select() });
  const install = h('div.arms-prog-install', {},
    h('p.arms-note', {}, 'Once, in the Python your program uses:'),
    h('div.arms-prog-row', {}, field,
      h('button.btn.btn-small', { onclick: () => copyField(ctx, field, field.value) }, h('span', { html: icon('copy', 14) }), 'Copy')));
  const btn = h('button.btn.btn-small', { onclick: () => action?.(ctx) });
  let action = null;
  let sig = '';
  const el = h('div.arms-prog', { hidden: true },
    h('div.arms-move-head', {}, h('span.arms-sub', {}, 'Your own Python program'), btn), line, install);

  /** Returns true when the block changed its height. */
  function update(st) {
    const p = ctx.ws.connected ? st?.program : null;
    const wheel = ctx.store.hello?.port_wheel;
    const now = JSON.stringify([p, wheel]);
    if (now === sig) return false;
    sig = now;
    el.hidden = !p;
    if (!p) return true;
    el.classList.toggle('is-on', p.driving);
    line.replaceChildren(...(p.driving
      ? [p.connected ? 'It is driving this arm on port ' : 'It has closed port ', h('code', {}, p.port), p.connected ? '.' : '. ArmLab takes over in a moment.']
      : p.allowed ? ['It can use this arm like a real SO-101: open port ', h('code', {}, p.port), '.']
        : ['Programs are disconnected from this arm.']));
    action = p.driving ? disconnectProgram : p.allowed ? null : allowPrograms;
    btn.hidden = !action;
    btn.textContent = p.driving ? 'Disconnect program' : 'Let programs connect';
    install.hidden = p.driving || !p.allowed || !wheel;
    // Always this computer, whatever address the page was opened with: the port is local only.
    field.value = `python -m pip install http://127.0.0.1:${window.location.port || 80}${wheel || ''}`;
    return true;
  }
  return { el, update };
}
