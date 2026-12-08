// update.js - "A new ArmLab is ready" dialog. Standalone: it only talks to /api/update, so a
// problem here can never stop the rest of the page.
//
// The server checks GitHub in the background (server/updater.py). Nothing changes until the
// user clicks "Update now": the server downloads the installer, starts it in its own window
// and closes; the installer copies the new files and starts ArmLab again. This page waits for
// the server to come back and then reloads itself.
//
// In the desktop app (st.desktop) the window closes instead, and the setup program opens the
// new one; the server reports the download progress, and an error when the user stayed.
//
// The dialog covers the whole page, FREEZE button included (Space / Esc still freeze), so it
// waits until no arm is moving and no other dialog is open before it appears. While it is open,
// the server starts no idle animation by itself (holdIdle).
//
// "Check for updates" in the sidebar (and in the desktop app's Help menu) asks GitHub right away.
// While an update is waiting, for example after "Later", that button says "Update ready".

const $ = (id) => document.getElementById(id);
const dialog = $('updateDialog');
const card = $('updateCard');
const msg = $('updateMsg');
const title = $('updateTitle');
const btn = $('updateBtn');
const later = $('updateLater');
const checkBtn = $('updateCheck');
const SNOOZE_KEY = 'armlab.updateSnoozed';
const RECHECK_MS = 30 * 60 * 1000;
const HOLD_IDLE_MS = 10000;     // server/app.py UPDATE_HOLD_S must stay well above this
const BUSY_STATES = ['MOVING', 'PLAYING', 'TELEOP', 'TEACH', 'CALIBRATING', 'MOTOR_SETUP'];
const STATE_WAIT_MS = 15000;    // a page that never hears from the arms can still be updated
let latest = null;      // the version on offer
let available = false;
let checking = false;
let desktop = false;
let waiting = null;     // timer: an update is ready but this is a bad moment
let focusBefore = null;

const inField = () => /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName || '');

function armsBusy() {
  const st = window.armlab?.store?.state;
  if (!st && performance.now() < STATE_WAIT_MS) return true;      // page just loaded: an arm may be moving
  // idle: between two idle animations the arm holds for a moment
  return [st, ...(st?.arms || [])].some((a) => a && (a.teleop || a.playing || a.idle || a.program === true || a.program?.driving
    || BUSY_STATES.includes(a.state) || BUSY_STATES.includes(a.leader?.state)));
}

const badMoment = () => window.armlab?.ui?.modalOpen || inField() || armsBusy();

function holdIdle() {
  if (dialog && !dialog.hidden) fetch('/api/update/open', { method: 'POST' }).catch(() => {});
}

function open() {
  clearTimeout(waiting);
  if (!dialog.hidden) return;
  if (badMoment()) { waiting = setTimeout(open, 1500); return; }
  focusBefore = document.activeElement;
  dialog.hidden = false;
  holdIdle();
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

function paintButton() {
  if (!checkBtn) return;
  checkBtn.setAttribute('aria-disabled', String(checking));     // not disabled: it would lose the focus
  checkBtn.classList.toggle('on', available);
  checkBtn.title = available ? 'A new ArmLab is ready' : 'Check for updates';
  checkBtn.querySelector('span').textContent = checking ? 'Checking…' : available ? 'Update ready' : 'Check for updates';
}

function show(st) {
  if (!dialog || !st) return;
  available = !!st.available;
  paintButton();
  const logo = document.querySelector('.topbar');
  if (logo && st.version) logo.title = `ArmLab ${st.version}`;
  desktop = !!st.desktop;
  if (dialog.dataset.busy) return;
  const snoozed = sessionStorage.getItem(SNOOZE_KEY) === st.latest;
  if (!st.available || snoozed) { close(); return; }
  latest = st.latest;
  title.textContent = 'A new ArmLab is ready';
  msg.textContent = `Built ${st.latest}. Updating takes about a minute; your calibration, tricks and arm settings are kept.`;
  open();
}

function failed(text) {
  delete dialog.dataset.busy;
  title.textContent = 'Could not update';
  msg.textContent = text;
}

// Desktop: follow the download, then the close question. Ends when this window closes.
async function followDesktop() {
  while (dialog.dataset.busy) {
    await new Promise((r) => setTimeout(r, 400));
    const st = await getStatus();
    if (!st || !dialog.dataset.busy) continue;
    if (!st.applying && st.error) failed(`${st.error} You can try again.`);
    else if (st.progress != null) msg.textContent = st.progress < 100 ? `Downloading: ${st.progress}%` : 'ArmLab closes now, updates and opens again.';
  }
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
  msg.textContent = desktop ? 'Downloading.' : 'Downloading. An installer window opens, then ArmLab restarts and this page reloads by itself.';
  let hint = 'Check the internet connection and try again.';
  try {
    const post = fetch('/api/update', { method: 'POST' });
    if (desktop) setTimeout(followDesktop, 300);
    const r = await post;
    const res = await r.json().catch(() => ({}));
    if (r.status === 409) hint = 'Press Space to stop it, then try again.';
    if (!r.ok || !res.ok) throw new Error(res.error || 'Update failed.');
    if (!desktop) waitAndReload();
  } catch (e) {
    failed(`${e.message} ${hint}`);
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

async function checkNow() {
  if (checking || !dialog?.hidden) return;
  const say = (text, kind) => window.armlab?.ui?.toast(text, kind, { key: 'update' });
  checking = true;
  paintButton();
  say('Checking for updates…', 'info');
  let st = null;
  try {
    const r = await fetch('/api/update/check', { method: 'POST' });
    if (r.ok) st = await r.json();
  } catch { /* said below */ } finally {
    checking = false;
    paintButton();
  }
  const busy = armsBusy();
  if (st?.available) {        // also when this check failed: an earlier one found it
    sessionStorage.removeItem(SNOOZE_KEY);
    // The Help menu leaves the focus in a field, and the dialog would wait for it. A text field
    // only loses it when the dialog opens right now: otherwise the next letters would jog the arm.
    if (document.activeElement?.type === 'range' || (inField() && !busy && !window.armlab?.ui?.modalOpen)) document.activeElement.blur();
  }
  show(st);
  if (st?.available) {
    if (dialog.hidden) say(`A new ArmLab is ready. ${busy ? 'You can install it as soon as the arms are free.' : 'Close the open window to install it.'}`, 'info');
  } else if (!st || st.check_failed) say('Could not check for updates. Check the internet connection or try again later.', 'warn');
  else if (!st.enabled) say('This development copy does not update itself', 'info');
  else say('ArmLab is up to date', 'ok');
}
checkBtn?.addEventListener('click', checkNow);
window.addEventListener('armlab-check-update', checkNow);     // Help > Check for updates (desktop app)

async function tick() { show(await getStatus()); }
tick();
// The server's first check may still be running when the page loads.
setTimeout(tick, 8000);
setInterval(tick, RECHECK_MS);
setInterval(holdIdle, HOLD_IDLE_MS);
