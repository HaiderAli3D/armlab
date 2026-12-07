// update.js - "A new ArmLab is ready" dialog. Standalone: it only talks to /api/update, so a
// problem here can never stop the rest of the page.
//
// The server checks GitHub in the background (server/updater.py). Nothing changes until the
// user clicks "Update now": the server downloads the installer, starts it in its own window
// and closes; the installer copies the new files and starts ArmLab again. This page waits for
// the server to come back and then reloads itself.
//
// The dialog covers the whole page, FREEZE button included (Space / Esc still freeze), so it
// waits until no arm is moving and no other dialog is open before it appears.

const $ = (id) => document.getElementById(id);
const dialog = $('updateDialog');
const card = $('updateCard');
const msg = $('updateMsg');
const title = $('updateTitle');
const btn = $('updateBtn');
const later = $('updateLater');
const SNOOZE_KEY = 'armlab.updateSnoozed';
const RECHECK_MS = 30 * 60 * 1000;
const BUSY_STATES = ['MOVING', 'PLAYING', 'TELEOP', 'TEACH', 'CALIBRATING', 'MOTOR_SETUP'];
let latest = null;      // the version on offer
let waiting = null;     // timer: an update is ready but this is a bad moment
let focusBefore = null;

function badMoment() {
  const ctx = window.armlab;
  if (ctx?.ui?.modalOpen) return true;
  if (/^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName || '')) return true;
  const st = ctx?.store?.state;
  return [st, ...(st?.arms || [])].some((a) => a && (a.teleop || a.playing || BUSY_STATES.includes(a.state)));
}

function open() {
  clearTimeout(waiting);
  if (!dialog.hidden) return;
  if (badMoment()) { waiting = setTimeout(open, 1500); return; }
  focusBefore = document.activeElement;
  dialog.hidden = false;
  document.querySelector('.app')?.setAttribute('inert', '');
  card.focus();         // not the button: a stray Enter must not start the update
}

function close() {
  clearTimeout(waiting);
  if (dialog.hidden) return;
  dialog.hidden = true;
  document.querySelector('.app')?.removeAttribute('inert');
  focusBefore?.focus?.();
}

async function getStatus() {
  try {
    const r = await fetch('/api/update', { cache: 'no-store' });
    return r.ok ? await r.json() : null;
  } catch { return null; }
}

function show(st) {
  if (!dialog || !st) return;
  const logo = document.querySelector('.topbar');
  if (logo && st.version) logo.title = `ArmLab ${st.version}`;
  if (dialog.dataset.busy) return;
  const snoozed = sessionStorage.getItem(SNOOZE_KEY) === st.latest;
  if (!st.available || snoozed) { close(); return; }
  latest = st.latest;
  title.textContent = 'A new ArmLab is ready';
  msg.textContent = `Built ${st.latest}. Updating takes about a minute; your calibration, tricks and arm settings are kept.`;
  open();
}

async function waitAndReload() {
  // The old server goes away first, then the installer starts the new one.
  let wentDown = false;
  for (let i = 0; i < 600; i++) {
    await new Promise((r) => setTimeout(r, 1000));
    const st = await getStatus();
    if (!st) { wentDown = true; continue; }
    if (wentDown && !st.applying) { location.reload(); return; }
  }
  delete dialog.dataset.busy;
  msg.textContent = 'This is taking long. Look at the installer window for messages.';
}

btn?.addEventListener('click', async () => {
  dialog.dataset.busy = '1';
  card.focus();
  title.textContent = 'Updating ArmLab...';
  msg.textContent = 'Downloading. An installer window opens, then ArmLab restarts and this page reloads by itself.';
  try {
    const r = await fetch('/api/update', { method: 'POST' });
    const res = await r.json().catch(() => ({}));
    if (!r.ok || !res.ok) throw new Error(res.error || 'Update failed.');
    waitAndReload();
  } catch (e) {
    delete dialog.dataset.busy;
    title.textContent = 'Could not update';
    msg.textContent = `${e.message} Check the internet connection and try again.`;
  }
});

function snooze() {
  if (latest) sessionStorage.setItem(SNOOZE_KEY, latest);
  close();
}
later?.addEventListener('click', snooze);
window.addEventListener('keydown', (e) => {     // keys.js also sends FREEZE on Esc
  if (e.key === 'Escape' && !dialog.hidden && !dialog.dataset.busy) snooze();
});

async function tick() { show(await getStatus()); }
tick();
// The server's first check may still be running when the page loads.
setTimeout(tick, 8000);
setInterval(tick, RECHECK_MS);
