// ws.js - WebSocket client for the ArmLab server (see PROTOCOL.md).
// - Auto-reconnects with backoff, so the page survives server restarts.
// - Sends the {"cmd":"hb"} heartbeat every 100 ms while connected (tricks no longer stop
//   without it; only a held jog is stopped by the jog watchdog). The plain heartbeat also
//   comes from hb-worker.js (own socket, unthrottled in hidden tabs / during main-thread
//   stalls); an active jog is re-sent from the main thread only, so a stalled page stops it.
// - request(obj) attaches a "req" id and resolves with reply.data (rejects on ok:false).
// - on(type, fn): server frame types ('hello', 'state', 'event', 'reply') plus the
//   local pseudo-events 'open' and 'close'. Returns an unsubscribe function.

const HB_MS = 100;
const REQ_TIMEOUT_MS = 15000;

const PAIR_KEY = 'armlab.pair';
// The selected pair lives in memory (so another tab cannot change it under this page) and is
// remembered in localStorage for the next visit.
let pairNow = 'A';
try { pairNow = localStorage.getItem(PAIR_KEY) === 'B' ? 'B' : 'A'; } catch { /* ignore */ }
/** 'A' | 'B': the leader -> follower pair this page controls (remembered per browser). */
export function currentPair() { return pairNow; }
/** Remember the selected pair. The switch itself is the server's select_pair (main.js). */
export function setCurrentPair(pair) {
  if (pair !== 'A' && pair !== 'B') return;
  pairNow = pair;
  try { localStorage.setItem(PAIR_KEY, pair); } catch { /* ignore */ }
}

/** Socket URL for the pair selected right now (computed again for every connect). */
export function defaultWsUrl() {
  // ?ws=ws://host:port/ws overrides (handy when the page is served by a static server).
  const q = new URLSearchParams(location.search).get('ws');
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  // The pair this page drives (PROTOCOL.md "Pairs"): the server then sends that pair's frames.
  const u = new URL(q || `${proto}//${location.host}/ws`, location.href);
  if (currentPair() === 'B') u.searchParams.set('pair', 'B');
  else u.searchParams.delete('pair');
  return u.toString();
}

// url: a string, or a function returning one. It is asked again on every (re)connect, so a
// dropped connection comes back on the pair the user selected in the meantime.
export function createWS(url = defaultWsUrl) {
  const urlNow = () => (typeof url === 'function' ? url() : url);
  const listeners = new Map(); // type -> Set<fn>
  const pending = new Map();   // req id -> {resolve, reject, timer}
  let sock = null;
  let connected = false;
  let nextReq = 1;
  let backoff = 400;
  let hbTimer = null;
  let jogProvider = null;      // () => vel[6] | null, resent with each heartbeat while non-zero
  let hbWorker = null;

  function hbUrl() {
    const u = new URL(urlNow(), location.href);
    u.searchParams.set('role', 'hb');
    return u.toString();
  }
  function startWorker() {
    try {
      hbWorker = hbWorker || new Worker(new URL('./hb-worker.js', import.meta.url));
      hbWorker.postMessage({ url: hbUrl() });
    } catch (err) {
      hbWorker = null;   // no Worker support: the main-thread heartbeat below still runs
      console.warn('[ws] heartbeat worker unavailable', err);
    }
  }
  function stopWorker() { try { hbWorker?.postMessage('stop'); } catch { /* ignore */ } }

  function emit(type, payload) {
    const set = listeners.get(type);
    if (!set) return;
    for (const fn of [...set]) {
      try { fn(payload); } catch (err) { console.error(`[ws] listener for "${type}" failed`, err); }
    }
  }

  function connect() {
    try {
      sock = new WebSocket(urlNow());
    } catch (err) {
      scheduleReconnect();
      return;
    }
    sock.onopen = () => {
      connected = true;
      backoff = 400;
      clearInterval(hbTimer);
      hbTimer = setInterval(heartbeat, HB_MS);
      startWorker();
      emit('open');
    };
    sock.onmessage = (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      if (msg.type === 'reply' && msg.req != null && pending.has(msg.req)) {
        const p = pending.get(msg.req);
        pending.delete(msg.req);
        clearTimeout(p.timer);
        if (msg.ok) p.resolve(msg.data ?? {});
        else p.reject(new Error(msg.error || 'Command failed'));
      }
      if (msg.type) emit(msg.type, msg);
    };
    sock.onclose = () => {
      const was = connected;
      connected = false;
      clearInterval(hbTimer);
      stopWorker();
      // Fail outstanding requests: their replies can never arrive on a new socket.
      for (const [, p] of pending) { clearTimeout(p.timer); p.reject(new Error('Disconnected')); }
      pending.clear();
      if (was) emit('close');
      scheduleReconnect();
    };
    sock.onerror = () => { /* onclose follows and handles reconnect */ };
  }

  function scheduleReconnect() {
    setTimeout(connect, backoff);
    backoff = Math.min(backoff * 1.6, 3000);
  }

  function heartbeat() {
    send({ cmd: 'hb' });
    // PROTOCOL: an active jog is re-sent with every heartbeat.
    if (jogProvider) {
      const vel = jogProvider();
      if (vel && vel.some((v) => v !== 0)) send({ cmd: 'jog', vel });
    }
  }

  function send(obj) {
    if (!connected || !sock || sock.readyState !== WebSocket.OPEN) return false;
    sock.send(JSON.stringify(obj));
    return true;
  }

  function request(obj) {
    return new Promise((resolve, reject) => {
      const req = nextReq++;
      if (!send({ ...obj, req })) { reject(new Error('Not connected')); return; }
      const timer = setTimeout(() => {
        pending.delete(req);
        reject(new Error(`No reply to "${obj.cmd}"`));
      }, REQ_TIMEOUT_MS);
      pending.set(req, { resolve, reject, timer });
    });
  }

  function on(type, fn) {
    if (!listeners.has(type)) listeners.set(type, new Set());
    listeners.get(type).add(fn);
    return () => listeners.get(type)?.delete(fn);
  }

  connect();

  return {
    send,
    request,
    on,
    get connected() { return connected; },
    get url() { return urlNow(); },
    /** Register a function returning the current jog vector; it is re-sent with every heartbeat. */
    setJogProvider(fn) { jogProvider = fn; },
  };
}
