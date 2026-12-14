// Webcam view: a floating card over the 3D stage showing a camera on this computer (for example the
// one mounted on the arm). Page only: the camera never goes through the server or the arm buses.
// Move it by its header, resize it from the corner, double-click the header for the default spot.
// Remembered per browser: armlab.camOn, camId, camMirror, camBox ({x, y, w} in px).

const K = { on: 'armlab.camOn', id: 'armlab.camId', mirror: 'armlab.camMirror', box: 'armlab.camBox' };
const MIN_W = 180;

function load(k) { try { return localStorage.getItem(k); } catch { return null; } }
function save(k, v) {
  try { if (v == null) localStorage.removeItem(k); else localStorage.setItem(k, v); } catch { /* ignore */ }
}

export function initWebcam(ctx) {
  const btn = document.getElementById('camBtn');
  const card = document.getElementById('webcam');
  if (!btn || !card) return { toggle() {} };

  card.innerHTML = `
    <div class="cam-head" title="Drag to move (double-click: default spot)">
      <span class="cam-title">Camera</span>
      <select class="cam-pick" aria-label="Which camera"></select>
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
    <div class="cam-grip" title="Drag to resize" aria-hidden="true"></div>`;

  const $ = (s) => card.querySelector(s);
  const head = $('.cam-head'), pick = $('.cam-pick'), mirrorBtn = $('.cam-mirror');
  const video = $('.cam-video'), msg = $('.cam-msg'), grip = $('.cam-grip');
  const stage = document.getElementById('stage') || document.body; // bounds; the card itself sits on <body>

  let stream = null, on = false, ratio = 16 / 9, token = 0;
  let mirror = load(K.mirror) === '1';

  // ---------------- box (position / size) ----------------
  let box = null;
  try { box = JSON.parse(load(K.box) || 'null'); } catch { box = null; }

  function defaultBox() {
    const r = stage.getBoundingClientRect();
    const cs = getComputedStyle(document.documentElement);
    const px = (v) => parseFloat(cs.getPropertyValue(v)) || 0;
    const w = Math.round(Math.min(360, Math.max(MIN_W, r.width * 0.28)));
    const right = px('--f-right') || 16, top = px('--f-top') || 80;
    return { x: Math.max(8, r.width - right - w - 12), y: top + 8, w };
  }

  function place() {
    if (!box) box = defaultBox();
    const r = stage.getBoundingClientRect();
    const headH = head.offsetHeight || 34;
    const w = Math.min(Math.max(MIN_W, box.w), Math.max(MIN_W, r.width - 16));
    const h = w / ratio + headH;
    box.w = w;
    box.x = Math.min(Math.max(8, box.x), Math.max(8, r.width - w - 8));
    box.y = Math.min(Math.max(8, box.y), Math.max(8, r.height - h - 8));
    card.style.left = `${box.x}px`;
    card.style.top = `${box.y}px`;
    card.style.width = `${w}px`;
    card.style.setProperty('--cam-ratio', String(ratio));
  }
  const keep = () => save(K.box, JSON.stringify({ x: Math.round(box.x), y: Math.round(box.y), w: Math.round(box.w) }));

  function drag(el, onMove) {
    el.addEventListener('pointerdown', (ev) => {
      if (ev.button !== 0 || ev.target.closest('select,button')) return;
      ev.preventDefault();
      el.setPointerCapture(ev.pointerId);
      const start = { px: ev.clientX, py: ev.clientY, ...box };
      card.classList.add('is-dragging');
      const move = (e) => { onMove(start, e.clientX - start.px, e.clientY - start.py); place(); };
      const up = () => {
        el.removeEventListener('pointermove', move);
        el.removeEventListener('pointerup', up);
        el.removeEventListener('pointercancel', up);
        card.classList.remove('is-dragging');
        keep();
      };
      el.addEventListener('pointermove', move);
      el.addEventListener('pointerup', up);
      el.addEventListener('pointercancel', up);
    });
  }
  drag(head, (s, dx, dy) => { box.x = s.x + dx; box.y = s.y + dy; });
  drag(grip, (s, dx, dy) => { box.w = s.w + Math.max(dx, dy * ratio); });
  head.addEventListener('dblclick', (ev) => {
    if (ev.target.closest('select,button')) return;
    box = defaultBox(); place(); save(K.box, null);
  });
  window.addEventListener('resize', () => { if (on) place(); });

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

  video.addEventListener('loadedmetadata', () => {
    if (video.videoWidth && video.videoHeight) { ratio = video.videoWidth / video.videoHeight; place(); }
  });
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
    btn.setAttribute('aria-pressed', String(on));
    save(K.on, on ? '1' : null);
    if (on) { place(); start(); } else { token++; stopStream(); }
  }
  btn.addEventListener('click', () => toggle());
  $('.cam-x').addEventListener('click', () => toggle(false));
  window.addEventListener('pagehide', () => stopStream());

  if (load(K.on) === '1') toggle(true);
  return { toggle };
}
