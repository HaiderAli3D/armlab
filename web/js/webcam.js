// Webcam view: while on, the 3D view's open area splits in two, the arm on one side and a camera on
// this computer (for example the one mounted on the arm) on the other. Page only: the camera never
// goes through the server or the arm buses. Drag the divider to resize (double-click: half and
// half); the swap button changes sides.
// Remembered per browser: armlab.camOn, camId, camMirror, camSplit (3D share), camSide.

const K = { on: 'armlab.camOn', id: 'armlab.camId', mirror: 'armlab.camMirror', split: 'armlab.camSplit', side: 'armlab.camSide' };
const MIN_SPLIT = 0.2, MAX_SPLIT = 0.8;

function load(k) { try { return localStorage.getItem(k); } catch { return null; } }
function save(k, v) {
  try { if (v == null) localStorage.removeItem(k); else localStorage.setItem(k, v); } catch { /* ignore */ }
}

export function initWebcam(ctx) {
  const btn = document.getElementById('camBtn');
  const card = document.getElementById('webcam');
  if (!btn || !card) return { toggle() {} };

  card.innerHTML = `
    <div class="cam-head">
      <span class="cam-title">Camera</span>
      <select class="cam-pick" aria-label="Which camera"></select>
      <button class="icon-btn cam-swap" title="Swap sides with the 3D view" aria-label="Swap sides">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M4 8h15M15 4l4 4-4 4"/><path d="M20 16H5M9 12l-4 4 4 4"/></svg>
      </button>
      <button class="icon-btn cam-mirror" title="Mirror the picture" aria-pressed="false">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v18"/><path d="M9 7L4 12l5 5z"/><path d="M15 7l5 5-5 5z"/></svg>
      </button>
      <button class="icon-btn cam-x" title="Close camera (W)" aria-label="Close camera">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>
      </button>
    </div>
    <div class="cam-body">
      <video class="cam-video" autoplay muted playsinline></video>
      <div class="cam-msg" hidden></div>
    </div>
    <div class="cam-divider" title="Drag to resize (double-click: half and half)" aria-hidden="true"></div>`;

  const $ = (s) => card.querySelector(s);
  const pick = $('.cam-pick'), mirrorBtn = $('.cam-mirror'), swapBtn = $('.cam-swap');
  const video = $('.cam-video'), msg = $('.cam-msg'), divider = $('.cam-divider');
  const stage = document.getElementById('stage') || document.body;

  let stream = null, on = false, token = 0;
  let mirror = load(K.mirror) === '1';

  // ---------------- split (3D share, which side) ----------------
  // body.cam-on narrows the scene's open area (--f-left / --f-right in styles.css) to the 3D pane,
  // so twin.js re-frames the arm there; the camera pane fills the rest of the open area.
  const clamp = (v) => Math.min(MAX_SPLIT, Math.max(MIN_SPLIT, v));
  let split = clamp(parseFloat(load(K.split)) || 0.5);
  let side = load(K.side) === 'left' ? 'left' : 'right';
  save('armlab.camBox', null); // old floating-card position

  function applySplit() {
    document.body.style.setProperty('--cam-split', String(split));
    document.body.dataset.cam = side;
  }
  applySplit();

  // the whole open area (both panes), measured on a hidden element so a CSS page scale is respected
  const area = document.createElement('div');
  area.className = 'cam-area';
  area.setAttribute('aria-hidden', 'true');
  stage.append(area);

  divider.addEventListener('pointerdown', (ev) => {
    if (ev.button !== 0) return;
    ev.preventDefault();
    divider.setPointerCapture(ev.pointerId);
    document.body.classList.add('cam-resizing');
    const move = (e) => {
      const r = area.getBoundingClientRect();
      if (r.width < 1) return;
      const f = (e.clientX - r.left) / r.width; // 0..1 from the left edge of the open area
      split = clamp(side === 'right' ? f : 1 - f);
      applySplit();
    };
    const up = () => {
      divider.removeEventListener('pointermove', move);
      divider.removeEventListener('pointerup', up);
      divider.removeEventListener('pointercancel', up);
      document.body.classList.remove('cam-resizing');
      save(K.split, split.toFixed(3));
    };
    divider.addEventListener('pointermove', move);
    divider.addEventListener('pointerup', up);
    divider.addEventListener('pointercancel', up);
  });
  divider.addEventListener('dblclick', () => { split = 0.5; applySplit(); save(K.split, null); });
  swapBtn.addEventListener('click', () => {
    side = side === 'right' ? 'left' : 'right';
    applySplit();
    save(K.side, side === 'left' ? 'left' : null);
  });

  // ---------------- camera ----------------
  function say(text) { msg.textContent = text || ''; msg.hidden = !text; video.hidden = !!text; }

  function stopStream() {
    if (stream) stream.getTracks().forEach((t) => t.stop());
    stream = null;
    video.srcObject = null;
  }

  async function listCameras() {
    if (!navigator.mediaDevices?.enumerateDevices) return [];
    const cams = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === 'videoinput');
    const cur = stream?.getVideoTracks()[0]?.getSettings().deviceId || load(K.id) || '';
    pick.innerHTML = '';
    cams.forEach((c, i) => {
      const o = document.createElement('option');
      o.value = c.deviceId;
      o.textContent = c.label || `Camera ${i + 1}`;
      if (c.deviceId && c.deviceId === cur) o.selected = true;
      pick.append(o);
    });
    pick.hidden = cams.length < 2;
    return cams;
  }

  async function start() {
    const my = ++token;
    stopStream();
    if (!navigator.mediaDevices?.getUserMedia) { say('This window cannot open cameras.'); return; }
    say('Starting camera…');
    const id = load(K.id);
    const want = { width: { ideal: 1280 }, height: { ideal: 720 } };
    let s = null;
    try {
      s = await navigator.mediaDevices.getUserMedia({ video: id ? { ...want, deviceId: { exact: id } } : want, audio: false });
    } catch (err) {
      if (id && (err.name === 'OverconstrainedError' || err.name === 'NotFoundError')) {
        try { s = await navigator.mediaDevices.getUserMedia({ video: want, audio: false }); } catch (e2) { err = e2; }
      }
      if (!s) {
        if (my !== token) return;
        say({
          NotAllowedError: 'Camera blocked. Allow it when asked; on Windows also check Settings › Privacy & security › Camera › "Let desktop apps access your camera".',
          SecurityError: 'Camera blocked by the system settings.',
          NotFoundError: 'No camera found. Plug one in and it will appear here.',
          NotReadableError: 'The camera is busy: close any other app that is using it, then press W twice.',
          AbortError: 'The camera is busy: close any other app that is using it, then press W twice.',
        }[err.name] || `Camera did not start (${err.name || err}).`);
        listCameras().catch(() => {});
        return;
      }
    }
    if (my !== token || !on) { s.getTracks().forEach((t) => t.stop()); return; }
    stream = s;
    const track = s.getVideoTracks()[0];
    track.addEventListener('ended', () => { if (on && stream === s) { stopStream(); say('Camera unplugged.'); } });
    video.srcObject = s;
    say('');
    listCameras().catch(() => {});
  }

  pick.addEventListener('change', () => { save(K.id, pick.value || null); start(); });
  navigator.mediaDevices?.addEventListener?.('devicechange', () => {
    if (!on) return;
    listCameras().then((cams) => { if (!stream && cams.length) start(); }).catch(() => {});
  });

  function setMirror(v) {
    mirror = v;
    card.classList.toggle('is-mirror', v);
    mirrorBtn.setAttribute('aria-pressed', String(v));
    save(K.mirror, v ? '1' : null);
  }
  mirrorBtn.addEventListener('click', () => setMirror(!mirror));
  setMirror(mirror);

  function toggle(force) {
    const next = typeof force === 'boolean' ? force : !on;
    if (next === on) return;
    on = next;
    card.hidden = !on;
    document.body.classList.toggle('cam-on', on);
    btn.setAttribute('aria-pressed', String(on));
    save(K.on, on ? '1' : null);
    if (on) start(); else { token++; stopStream(); }
  }
  btn.addEventListener('click', () => toggle());
  $('.cam-x').addEventListener('click', () => toggle(false));
  window.addEventListener('pagehide', () => stopStream());

  if (load(K.on) === '1') toggle(true);
  return { toggle };
}
