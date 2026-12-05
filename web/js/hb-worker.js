// hb-worker.js - sends the {"cmd":"hb"} heartbeat from a dedicated Worker.
//
// Why a Worker: main-thread timers are throttled to 1/s in hidden or fully covered windows
// (e.g. slides on the projector), and long main-thread stalls (mesh loading) delay them. The
// server no longer stops tricks on a missing heartbeat, but the heartbeat is still sent so the
// page counts as alive as long as it is open.
//
// It uses its own socket (/ws?role=hb): the server only accepts heartbeats on it and sends
// nothing back. Jogs are NOT sent from here on purpose: the jog watchdog runs on the jog
// messages the main thread re-sends, so a hung or hidden page still stops a held jog.
//
// Messages from the page: {url} to start (or switch URL), 'stop' to close.

const HB_MS = 100;
let url = null;
let sock = null;
let timer = null;
let backoff = 400;
let retry = null;

function connect() {
  clearTimeout(retry);
  if (!url) return;
  try { sock = new WebSocket(url); } catch { schedule(); return; }
  sock.onopen = () => {
    backoff = 400;
    clearInterval(timer);
    timer = setInterval(() => {
      if (sock && sock.readyState === WebSocket.OPEN) sock.send('{"cmd":"hb"}');
    }, HB_MS);
  };
  sock.onclose = () => { clearInterval(timer); sock = null; schedule(); };
  sock.onerror = () => { /* onclose follows */ };
}

function schedule() {
  if (!url) return;
  retry = setTimeout(connect, backoff);
  backoff = Math.min(backoff * 1.6, 3000);
}

function close() {
  url = null;
  clearTimeout(retry);
  clearInterval(timer);
  if (sock) { sock.onclose = null; try { sock.close(); } catch { /* ignore */ } sock = null; }
}

self.onmessage = (ev) => {
  if (ev.data === 'stop') { close(); return; }
  if (ev.data && ev.data.url) { close(); url = ev.data.url; connect(); }
};
