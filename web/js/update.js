// update.js - "A new ArmLab is ready" bar. Standalone: it only talks to /api/update, so a
// problem here can never stop the rest of the page.
//
// The server checks GitHub in the background (server/updater.py). Nothing changes until the
// user clicks "Update now": the server downloads the installer, starts it in its own window
// and closes; the installer copies the new files and starts ArmLab again. This page waits for
// the server to come back and then reloads itself.

const $ = (id) => document.getElementById(id);
const bar = $('updateBar');
const msg = $('updateMsg');
const title = $('updateTitle');
const btn = $('updateBtn');
const later = $('updateLater');
const SNOOZE_KEY = 'armlab.updateSnoozed';
const RECHECK_MS = 30 * 60 * 1000;

async function getStatus() {
  try {
    const r = await fetch('/api/update', { cache: 'no-store' });
    return r.ok ? await r.json() : null;
  } catch { return null; }
}

function show(st) {
  if (!bar || !st) return;
  const logo = document.querySelector('.topbar');
  if (logo && st.version) logo.title = `ArmLab ${st.version}`;
  if (bar.dataset.busy) return;
  const snoozed = sessionStorage.getItem(SNOOZE_KEY) === st.latest;
  if (!st.available || snoozed) { bar.hidden = true; return; }
  title.textContent = 'A new ArmLab is ready';
  msg.textContent = `Built ${st.latest}. Updating takes about a minute; your calibration, tricks and arm settings are kept.`;
  bar.hidden = false;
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
  msg.textContent = 'This is taking long. Look at the installer window for messages.';
}

btn?.addEventListener('click', async () => {
  bar.dataset.busy = '1';
  title.textContent = 'Updating ArmLab...';
  msg.textContent = 'Downloading. An installer window opens, then ArmLab restarts and this page reloads by itself.';
  try {
    const r = await fetch('/api/update', { method: 'POST' });
    const res = await r.json().catch(() => ({}));
    if (!r.ok || !res.ok) throw new Error(res.error || 'Update failed.');
    waitAndReload();
  } catch (e) {
    delete bar.dataset.busy;
    title.textContent = 'Could not update';
    msg.textContent = `${e.message} Check the internet connection and try again.`;
  }
});

later?.addEventListener('click', async () => {
  const st = await getStatus();
  if (st?.latest) sessionStorage.setItem(SNOOZE_KEY, st.latest);
  bar.hidden = true;
});

async function tick() { show(await getStatus()); }
tick();
// The server's first check may still be running when the page loads.
setTimeout(tick, 8000);
setInterval(tick, RECHECK_MS);
