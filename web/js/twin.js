// twin.js - live 3D digital twin of the SO-101 (three.js + urdf-loader).
//
// createTwin(container, config) returns immediately; meshes stream in afterwards.
// Public API (PROTOCOL / main.js ctx.twin):
//   setPose(user6, which = 'live' | 'ghost')   user units: deg x5 + gripper % open
//   showGhost(bool)                            translucent clone (target pose / previews)
//   previewKeyframes(kfs, startPose) -> stop() loops a trick on the ghost
//   addTrailPoint()                            push the gripper tip into the fading trail
//   setAutoOrbit(bool)                         enable/disable idle auto-orbit
//   setLeaderPose(user6), showLeader(bool)     second, blue-grey instance for the leader arm
//                                              (placed LEADER_OFFSET beside the follower)
//   highlightJoint(i | null)                   pulses the parts moved by joint i (config colour),
//                                              on the follower and the leader twin; null clears
//   setArms(arms, selected)                    state.arms + the selected pair id: every present
//                                              pair's follower is drawn in one row. The selected
//                                              pair is the main robot (setPose/showGhost/... always
//                                              concern it); the others are muted, clickable copies.
//   onPick(fn) -> off()                        fn(pairId) when a non-selected arm is clicked/tapped
//   userToUrdf(i, value) -> radians
//   resetView(), retint(), ready (Promise), dispose()

import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { STLLoader } from 'three/addons/loaders/STLLoader.js';
import URDFLoader from 'urdf-loader';

const URDF_URL = './vendor/so101/so101_new_calib.urdf';
const URDF_JOINTS = ['shoulder_pan', 'shoulder_lift', 'elbow_flex', 'wrist_flex', 'wrist_roll', 'gripper'];
// Which joint moves each link (index into config.joints); -1 = static base.
const LINK_JOINT = {
  base_link: -1,
  shoulder_link: 0,
  upper_arm_link: 1,
  lower_arm_link: 2,
  wrist_link: 3,
  gripper_link: 4,
  moving_jaw_so101_v1_link: 5,
};
const GRIP_LOWER = -0.174533;
const GRIP_UPPER = 1.74533;
const TRAIL_SECS = 3;
const TRAIL_MAX = 240;
const IDLE_ORBIT_MS = 20000;
const DEFAULT_POSE = [0, 0, 0, 0, 0, 30];
const HOME_CAM = { pos: new THREE.Vector3(0.36, 0.3, 0.56), target: new THREE.Vector3(0.1, 0.11, 0) };

// Leader arm: drawn beside the follower in one neutral blue-grey, with a floating label.
const LEADER_OFFSET = new THREE.Vector3(0.38, 0, 0);   // to the right, seen from the home view
const LEADER_COLOR = '#7c8aa3';
const PAIR_CAM = { pos: new THREE.Vector3(0.5, 0.42, 0.72), target: new THREE.Vector3(0.19, 0.1, -0.06) };

const BASE_COLOR = '#b9b4a8';   // warm "PLA grey" for the static base
const SERVO_COLOR = '#16181c';  // near-black servo bodies

/** Joint colour pulled to ~70 % saturation so printed parts look like real filament, not neon. */
function filament(hex) {
  const c = new THREE.Color(hex);
  const hsl = {};
  c.getHSL(hsl);
  c.setHSL(hsl.h, hsl.s * 0.7, Math.min(hsl.l, 0.6));
  return c;
}

// --- Subtle grid floor: shader plane with anti-aliased lines fading out radially. ---
function makeFloor() {
  const geo = new THREE.PlaneGeometry(4, 4);
  geo.rotateX(-Math.PI / 2);
  const mat = new THREE.ShaderMaterial({
    transparent: true,
    depthWrite: false,
    uniforms: {
      uColor: { value: new THREE.Color('#8fa3bf') },
      uMinor: { value: 0.025 },
      uMajor: { value: 0.1 },
      uFade: { value: 0.75 },
      uCenter: { value: new THREE.Vector2(0, 0) },   // fade centre (x, z): middle of the arm row
    },
    vertexShader: /* glsl */`
      varying vec2 vXZ;
      void main() {
        vec4 wp = modelMatrix * vec4(position, 1.0);
        vXZ = wp.xz;
        gl_Position = projectionMatrix * viewMatrix * wp;
      }`,
    fragmentShader: /* glsl */`
      uniform vec3 uColor; uniform float uMinor; uniform float uMajor; uniform float uFade; uniform vec2 uCenter;
      varying vec2 vXZ;
      float gridLine(vec2 p, float size) {
        vec2 g = abs(fract(p / size - 0.5) - 0.5) / fwidth(p / size);
        return 1.0 - min(min(g.x, g.y), 1.0);
      }
      void main() {
        float d = length(vXZ - uCenter);
        float fade = 1.0 - smoothstep(0.05, uFade, d);
        float a = gridLine(vXZ, uMinor) * 0.10 + gridLine(vXZ, uMajor) * 0.22;
        // faint red/green axis hints like a CAD floor
        float ax = (1.0 - min(abs(vXZ.y) / fwidth(vXZ.y), 1.0));
        float az = (1.0 - min(abs(vXZ.x) / fwidth(vXZ.x), 1.0));
        vec3 col = uColor;
        col = mix(col, vec3(0.9, 0.35, 0.35), ax * 0.6);
        col = mix(col, vec3(0.35, 0.6, 0.95), az * 0.6);
        a = max(a, max(ax, az) * 0.35);
        gl_FragColor = vec4(col, a * fade);
      }`,
  });
  const mesh = new THREE.Mesh(geo, mat);
  mesh.renderOrder = -1;
  return mesh;
}

/** Flat text label lying on the floor in front of an arm's base (canvas texture). */
function makeLabel(text, color) {
  const cv = document.createElement('canvas');
  cv.width = 512; cv.height = 128;
  const g = cv.getContext('2d');
  g.font = '700 64px Bahnschrift, "Segoe UI", system-ui, sans-serif';
  g.textAlign = 'center';
  g.textBaseline = 'middle';
  if (g.letterSpacing !== undefined) g.letterSpacing = '10px';
  const tex = new THREE.CanvasTexture(cv);
  // Redraw with another text/colour (no-op when nothing changed).
  let shown = '';
  const setText = (t, c) => {
    if (shown === `${t}|${c}`) return;
    shown = `${t}|${c}`;
    g.clearRect(0, 0, cv.width, cv.height);
    g.fillStyle = c;
    g.fillText(t, 256, 66);
    tex.needsUpdate = true;
  };
  setText(text, color);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.anisotropy = 4;
  const mat = new THREE.MeshBasicMaterial({ map: tex, transparent: true, depthWrite: false, opacity: 0.85, toneMapped: false });
  const mesh = new THREE.Mesh(new THREE.PlaneGeometry(0.16, 0.04), mat);
  mesh.rotation.x = -Math.PI / 2;   // lies on the floor, reads from the home view (+z)
  mesh.renderOrder = 2;
  mesh.userData.setText = setText;
  return mesh;
}

function disposeLabel(mesh) {
  mesh.material.map?.dispose();
  mesh.material.dispose();
  mesh.geometry.dispose();
}

// Other (non-selected) arms: same filament colours, washed out so the selected arm stands out.
const MUTE_GREY = new THREE.Color('#737b8a');
function mutedColor(c) {
  const hsl = {};
  c.getHSL(hsl);
  c.setHSL(hsl.h, hsl.s * 0.4, hsl.l * 0.7);
  return c.lerp(MUTE_GREY, 0.25);
}

export function createTwin(container, config) {
  // ---------- renderer / scene / camera ----------
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: 'high-performance' });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.05;
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFShadowMap;
  renderer.setClearColor(0x000000, 0); // the CSS stage background shows through
  container.appendChild(renderer.domElement);
  renderer.domElement.classList.add('twin-canvas');

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(38, 1, 0.01, 20);
  camera.position.copy(HOME_CAM.pos);

  const controls = new OrbitControls(camera, renderer.domElement);
  controls.target.copy(HOME_CAM.target);
  controls.enableDamping = true;
  controls.dampingFactor = 0.08;
  controls.minDistance = 0.18;
  controls.maxDistance = 2.0;
  controls.maxPolarAngle = Math.PI * 0.495; // never look from under the floor
  controls.autoRotateSpeed = 0.6;
  controls.update();

  // ---------- soft studio lighting ----------
  scene.add(new THREE.HemisphereLight(0xdfe8ff, 0x1a1c22, 1.1));
  const key = new THREE.DirectionalLight(0xffffff, 2.4);
  key.position.set(0.6, 1.2, 0.5);
  key.castShadow = true;
  key.shadow.mapSize.set(2048, 2048);
  key.shadow.camera.left = -0.5; key.shadow.camera.right = 0.5;
  key.shadow.camera.top = 0.5; key.shadow.camera.bottom = -0.5;
  key.shadow.camera.near = 0.1; key.shadow.camera.far = 3;
  key.shadow.radius = 6;
  key.shadow.bias = -0.0004;
  scene.add(key);
  const fill = new THREE.DirectionalLight(0xbcd2ff, 0.7);
  fill.position.set(-0.8, 0.5, 0.3);
  scene.add(fill);
  const rim = new THREE.DirectionalLight(0xffe2c4, 1.2);
  rim.position.set(-0.3, 0.6, -0.9);
  scene.add(rim);

  const floor = makeFloor();
  scene.add(floor);
  scene.add(key.target);   // the key light follows the middle of the arm row (see relayout)
  const shadowPlane = new THREE.Mesh(
    new THREE.PlaneGeometry(3, 3).rotateX(-Math.PI / 2),
    new THREE.ShadowMaterial({ opacity: 0.35 }),
  );
  shadowPlane.receiveShadow = true;
  shadowPlane.position.y = 0.0005;
  scene.add(shadowPlane);

  // ---------- trail at the gripper tip ----------
  const trail = [];  // {p: Vector3, t: ms}
  const trailGeo = new THREE.BufferGeometry();
  const trailPos = new Float32Array(TRAIL_MAX * 3);
  const trailCol = new Float32Array(TRAIL_MAX * 4);
  trailGeo.setAttribute('position', new THREE.BufferAttribute(trailPos, 3));
  trailGeo.setAttribute('color', new THREE.BufferAttribute(trailCol, 4)); // rgba -> per-vertex fade
  const trailLine = new THREE.Line(trailGeo, new THREE.LineBasicMaterial({
    vertexColors: true, transparent: true, depthWrite: false,
  }));
  trailLine.frustumCulled = false;
  trailLine.renderOrder = 5;
  scene.add(trailLine);
  const trailColor = new THREE.Color('#ffffff');
  const tipDot = new THREE.Mesh(
    new THREE.SphereGeometry(0.004, 16, 12),
    new THREE.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.9 }),
  );
  scene.add(tipDot);

  // ---------- robot loading ----------
  const geomCache = new Map(); // url -> Promise<BufferGeometry>, shared by live + ghost
  const stl = new STLLoader();
  function loadGeometry(url) {
    if (!geomCache.has(url)) {
      geomCache.set(url, new Promise((res, rej) => stl.load(url, (g) => { g.computeVertexNormals(); res(g); }, undefined, rej)));
    }
    return geomCache.get(url);
  }

  const servoMat = new THREE.MeshStandardMaterial({ color: SERVO_COLOR, roughness: 0.55, metalness: 0.15 });
  const ghostMat = new THREE.MeshStandardMaterial({
    color: 0xd6ebff, emissive: 0x5b9dff, emissiveIntensity: 0.55,
    transparent: true, opacity: 0.3, depthWrite: false, roughness: 0.4,
  });

  async function loadRobot(isGhost) {
    const pending = [];
    const loader = new URDFLoader();
    loader.loadMeshCb = (path, manager, material, done) => {
      const p = loadGeometry(path).then((geo) => {
        const mesh = new THREE.Mesh(geo, isGhost ? ghostMat : servoMat);
        mesh.userData.servo = /sts3215/i.test(path);
        mesh.castShadow = !isGhost;
        mesh.receiveShadow = !isGhost;
        if (isGhost) mesh.renderOrder = 10;
        done(mesh);
      }).catch((err) => done(null, err));
      pending.push(p);
    };
    const robot = await loader.loadAsync(URDF_URL);
    await Promise.all(pending);
    robot.rotation.x = -Math.PI / 2; // URDF is Z-up, three.js is Y-up
    for (const name of URDF_JOINTS) {
      const j = robot.joints[name];
      if (j) j.ignoreLimits = true; // show what the servo really does, even past the URDF limits
    }
    return robot;
  }

  // Paint each link's meshes (not descending into child links, which are painted separately).
  // `look` (optional) = { color(c) -> c, roughness, servo, made: [] } paints a variant with its
  // own materials (collected in `made`); the default is the main robot's look.
  function tint(robot, look = null) {
    const joints = config.joints || [];
    const servo = look?.servo || servoMat;
    for (const [linkName, ji] of Object.entries(LINK_JOINT)) {
      const link = robot.links[linkName];
      if (!link) continue;
      const color = ji < 0 ? new THREE.Color(BASE_COLOR) : filament(joints[ji]?.color || '#888888');
      const printed = new THREE.MeshStandardMaterial({
        color: look ? look.color(color) : color,
        roughness: look?.roughness ?? 0.62, metalness: 0.0,
      });
      look?.made.push(printed);
      const walk = (obj) => {
        for (const child of obj.children) {
          if (child.isURDFJoint) continue;
          if (child.isMesh) child.material = child.userData.servo ? servo : printed;
          walk(child);
        }
      };
      walk(link);
    }
  }

  let live = null;
  let ghost = null;
  // The selected pair's follower (live + ghost) lives in this group so it can stand in its
  // pair's place in the row; with a single arm the group stays at the origin.
  const mainGroup = new THREE.Group();
  scene.add(mainGroup);
  let leader = null;          // URDF robot inside leaderGroup (loaded after the follower)
  let leaderWanted = false;
  const leaderPose = DEFAULT_POSE.slice();
  let leaderDirty = false;
  const leaderGroup = new THREE.Group();
  leaderGroup.position.copy(LEADER_OFFSET);
  leaderGroup.visible = false;
  scene.add(leaderGroup);
  const leaderPrinted = new THREE.MeshStandardMaterial({ color: LEADER_COLOR, roughness: 0.68, metalness: 0.05 });
  const leaderBase = new THREE.MeshStandardMaterial({ color: '#5d6676', roughness: 0.7, metalness: 0.05 });
  const followerLabel = makeLabel('FOLLOWER', '#ffb347');
  followerLabel.position.set(0, 0.006, 0.12);
  followerLabel.visible = false;
  scene.add(followerLabel);
  const leaderLabel = makeLabel('LEADER', '#a9c2ff');
  leaderLabel.position.set(0, 0.006, 0.12);
  leaderGroup.add(leaderLabel);
  let tipLink = null;
  // Follower not plugged in: the live robot is drawn as a faint grey silhouette.
  let followerDim = false;
  const dimSaved = new Map();   // mesh -> material while dimmed
  const dimMat = new THREE.MeshStandardMaterial({
    color: 0x8a93a3, roughness: 0.8, metalness: 0, transparent: true, opacity: 0.16, depthWrite: false,
  });
  function dimApply() {
    if (!live) return;
    live.traverse((o) => {
      if (!o.isMesh) return;
      if (followerDim) { if (!dimSaved.has(o)) dimSaved.set(o, o.material); o.material = dimMat; o.castShadow = false; }
      else if (dimSaved.has(o)) { o.material = dimSaved.get(o); o.castShadow = true; }
    });
    if (!followerDim) dimSaved.clear();
    followerLabel.material.opacity = followerDim ? 0.35 : 0.85;
    tipDot.visible = !followerDim;
    trailLine.visible = !followerDim;
  }
  const livePose = DEFAULT_POSE.slice();
  const ghostPose = DEFAULT_POSE.slice();
  let ghostWanted = false;
  let preview = null;   // {stop} while a keyframe preview owns the ghost
  let poseDirty = true;

  function userToUrdf(i, value) {
    const j = (config.joints || [])[i] || {};
    const dir = j.dir === -1 ? -1 : 1;
    if (i === 5) {
      let pct = Number(value) || 0;
      if (dir === -1) pct = 100 - pct;
      const jt = live?.joints?.gripper;
      const lo = jt?.limit?.lower ?? GRIP_LOWER;
      const hi = jt?.limit?.upper ?? GRIP_UPPER;
      return lo + (pct / 100) * (hi - lo);
    }
    return dir * (Number(value) || 0) * Math.PI / 180;
  }

  function applyPose(robot, pose) {
    if (!robot) return;
    for (let i = 0; i < 6; i++) {
      const v = pose[i];
      if (v == null || Number.isNaN(v)) continue;
      robot.joints[URDF_JOINTS[i]]?.setJointValue(userToUrdf(i, v));
    }
  }

  function tintLeader(robot) {
    robot.traverse((o) => {
      if (!o.isMesh) return;
      o.material = o.userData.servo ? servoMat : leaderPrinted;
    });
    const base = robot.links.base_link;
    if (base) {
      for (const child of base.children) if (child.isMesh && !child.userData.servo) child.material = leaderBase;
    }
  }

  const ready = Promise.all([loadRobot(false), loadRobot(true)]).then(([r, g]) => {
    live = r;
    ghost = g;
    tint(live);
    ghost.visible = false;
    mainGroup.add(live);
    mainGroup.add(ghost);
    tipLink = live.links.gripper_frame_link || live.links.gripper_link;
    if (followerDim) dimApply();
    applyPose(live, livePose);
    applyPose(ghost, ghostPose);
    ghost.visible = ghostWanted;
    poseDirty = true;
    container.classList.add('twin-ready');
    // The leader instance streams in afterwards (geometry is cached, so this is quick); a
    // failure here never affects the follower twin.
    loadRobot(false).then((lr) => {
      leader = lr;
      tintLeader(leader);
      leaderGroup.add(leader);
      applyPose(leader, leaderPose);
      if (hlIndex != null) hlApply();
    }).catch((err) => console.warn('[twin] leader model failed', err));
    return true;
  });

  // ---------- joint highlight (motor setup wiggle test) ----------
  // The printed parts moved by joint i get a glowing material whose emission pulses in the
  // render loop. Original materials are remembered per mesh and put back on clear.
  let hlIndex = null;
  const hlSaved = new Map();   // mesh -> original material
  const hlMat = new THREE.MeshStandardMaterial({ roughness: 0.45, metalness: 0.0 });
  function hlMeshes(robot, i, fn) {
    if (!robot) return;
    for (const [linkName, ji] of Object.entries(LINK_JOINT)) {
      if (ji !== i) continue;
      const link = robot.links[linkName];
      if (!link) continue;
      const walk = (obj) => {
        for (const child of obj.children) {
          if (child.isURDFJoint) continue;
          if (child.isMesh && !child.userData.servo) fn(child);
          walk(child);
        }
      };
      walk(link);
    }
  }
  function hlRestore() {
    for (const [mesh, mat] of hlSaved) mesh.material = mat;
    hlSaved.clear();
  }
  function hlApply() {
    hlRestore();
    if (hlIndex == null) return;
    const c = filament((config.joints || [])[hlIndex]?.color || '#ffd23f');
    hlMat.color.copy(c);
    hlMat.emissive.copy(c);
    for (const robot of [live, leader]) {
      hlMeshes(robot, hlIndex, (m) => { if (!hlSaved.has(m)) hlSaved.set(m, m.material); m.material = hlMat; });
    }
  }
  function highlightJoint(i) {
    const n = Number.isInteger(i) && i >= 0 && i < 6 ? i : null;
    if (n === hlIndex) return;
    hlIndex = n;
    hlApply();
  }

  // ---------- interaction / idle auto-orbit ----------
  let autoOrbitEnabled = true;
  let lastInteract = performance.now();
  let userMoved = false;      // the user orbited/zoomed since the last frameHome()
  let movedBeforeStart = false;   // userMoved before the current press (a plain click restores it)
  let startAt = 0;
  controls.addEventListener('start', () => {
    movedBeforeStart = userMoved;
    startAt = performance.now();
    userMoved = true;
    lastInteract = performance.now();
    controls.autoRotate = false;
  });
  renderer.domElement.addEventListener('wheel', () => { userMoved = true; lastInteract = performance.now(); controls.autoRotate = false; }, { passive: true });

  // ---------- resize ----------
  function resize() {
    const w = container.clientWidth || 1;
    const h = container.clientHeight || 1;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    // Keep the arm comfortably framed on narrow stages by widening the FOV a little.
    camera.fov = w / h < 1.2 ? 46 : 38;
    camera.updateProjectionMatrix();
  }
  const ro = new ResizeObserver(resize);
  ro.observe(container);
  resize();

  // ---------- trail ----------
  const tmpV = new THREE.Vector3();
  function addTrailPoint() {
    if (!tipLink) return;
    tipLink.getWorldPosition(tmpV);
    const now = performance.now();
    const last = trail[trail.length - 1];
    if (last && last.p.distanceToSquared(tmpV) < 1e-8) { last.t = Math.max(last.t, now - 1); return; }
    trail.push({ p: tmpV.clone(), t: now });
    if (trail.length > TRAIL_MAX) trail.shift();
  }
  function updateTrail(now) {
    while (trail.length && now - trail[0].t > TRAIL_SECS * 1000) trail.shift();
    const n = trail.length;
    for (let k = 0; k < n; k++) {
      const { p, t } = trail[k];
      trailPos[k * 3] = p.x; trailPos[k * 3 + 1] = p.y; trailPos[k * 3 + 2] = p.z;
      const a = Math.max(0, 1 - (now - t) / (TRAIL_SECS * 1000));
      trailCol[k * 4] = trailColor.r; trailCol[k * 4 + 1] = trailColor.g; trailCol[k * 4 + 2] = trailColor.b;
      trailCol[k * 4 + 3] = a * a * 0.95;
    }
    trailGeo.setDrawRange(0, n);
    trailGeo.attributes.position.needsUpdate = true;
    trailGeo.attributes.color.needsUpdate = true;
    if (tipLink) { tipLink.getWorldPosition(tipDot.position); tipDot.visible = !followerDim; } else tipDot.visible = false;
  }

  // ---------- several arms in one scene ----------
  // Every drawn pair (present pairs + the selected one) has a fixed place in a row along x,
  // sorted by pair id, so arms never swap places when the selection changes. The selected
  // pair is the main robot (mainGroup); each other present pair gets a muted extra instance.
  // When the leader is shown the row is spaced twice as wide and the leader stands in the gap
  // next to its follower (right of even slots, left of odd ones): A [leader] B.
  const ARM_PITCH = LEADER_OFFSET.x;
  const LABEL_SELECTED = () => getComputedStyle(container).getPropertyValue('--accent').trim() || '#ff9f1c';
  let selectedId = 'A';
  let drawnIds = ['A'];
  const row = { x0: 0, x1: 0, multi: false };
  let layoutSig = 'A|false|0';
  const extras = new Map();      // pair id -> { id, group, robot, mats, pose, dirty }
  const armLabels = new Map();   // pair id -> floor label ("ARM A"), only shown with 2+ arms
  const pickFns = new Set();
  let hoverId = null;

  function slotX(id) {
    const k = Math.max(0, drawnIds.indexOf(id));
    return k * (leaderWanted && drawnIds.length > 1 ? 2 * ARM_PITCH : ARM_PITCH);
  }

  function hoverApply(ex) {
    const on = ex.id === hoverId;
    for (const m of ex.mats) {
      m.emissive.set(on ? LABEL_SELECTED() : '#000000');
      m.emissiveIntensity = on ? 0.2 : 1;
    }
  }
  function setHover(id) {
    if (id === hoverId) return;
    hoverId = id;
    for (const ex of extras.values()) hoverApply(ex);
    renderer.domElement.style.cursor = id ? 'pointer' : '';
    updateLabels();
  }

  function tintExtra(ex) {
    for (const m of ex.mats) m.dispose();
    const servo = servoMat.clone();
    ex.mats = [servo];
    tint(ex.robot, { color: mutedColor, roughness: 0.8, servo, made: ex.mats });
    hoverApply(ex);
  }
  function ensureExtra(id) {
    let ex = extras.get(id);
    if (ex) return ex;
    const group = new THREE.Group();
    group.userData.pairId = id;
    group.visible = false;
    scene.add(group);
    ex = { id, group, robot: null, mats: [], pose: DEFAULT_POSE.slice(), dirty: true };
    extras.set(id, ex);
    // Loaded lazily after the main robot (geometry is cached by then).
    ready.then(() => loadRobot(false)).then((r) => {
      if (disposed) return;
      ex.robot = r;
      tintExtra(ex);
      group.add(r);
      ex.dirty = true;
    }).catch((err) => console.warn('[twin] extra arm model failed', err));
    return ex;
  }

  function updateLabels() {
    const multi = drawnIds.length > 1;
    // With several arms the "ARM x" labels replace FOLLOWER, and LEADER says whose it is.
    followerLabel.visible = leaderWanted && !multi;
    leaderLabel.userData.setText(multi ? `LEADER ${selectedId}` : 'LEADER', '#a9c2ff');
    for (const lb of armLabels.values()) lb.visible = false;
    if (!multi) return;
    for (const id of drawnIds) {
      let lb = armLabels.get(id);
      if (!lb) {
        lb = makeLabel(`ARM ${id}`, '#9aa3b2');
        lb.userData.pairId = id;
        scene.add(lb);
        armLabels.set(id, lb);
      }
      const sel = id === selectedId;
      lb.userData.setText(`ARM ${id}`, sel ? LABEL_SELECTED() : id === hoverId ? '#e8edf7' : '#9aa3b2');
      lb.material.opacity = sel && followerDim ? 0.35 : 0.85;
      lb.position.set(slotX(id), 0.006, 0.12);
      lb.visible = true;
    }
  }

  function relayout() {
    const multi = drawnIds.length > 1;
    const mx = slotX(selectedId);
    if (mainGroup.position.x !== mx) {
      mainGroup.position.x = mx;
      trail.length = 0;        // trail points are world positions of the old place
      poseDirty = true;
    }
    const side = Math.max(0, drawnIds.indexOf(selectedId)) % 2 === 0 ? 1 : -1;
    leaderGroup.position.set(mx + side * LEADER_OFFSET.x, LEADER_OFFSET.y, LEADER_OFFSET.z);
    followerLabel.position.x = mx;
    for (const ex of extras.values()) {
      ex.group.visible = multi && ex.id !== selectedId && drawnIds.includes(ex.id);
      if (ex.group.visible) ex.group.position.x = slotX(ex.id);
    }
    if (hoverId != null && !extras.get(hoverId)?.group.visible) setHover(null);
    row.multi = multi;
    row.x0 = 0;
    row.x1 = slotX(drawnIds[drawnIds.length - 1]);
    if (leaderWanted) row.x1 = Math.max(row.x1, leaderGroup.position.x);
    // Floor fade and key-light shadows follow the row (unchanged with a single arm).
    const cx = multi ? (row.x0 + row.x1) / 2 : 0;
    const grow = multi ? (row.x1 - row.x0) / 2 : 0;
    floor.material.uniforms.uCenter.value.set(cx, 0);
    floor.material.uniforms.uFade.value = 0.75 + grow;
    key.position.set(0.6 + cx, 1.2, 0.5);
    key.target.position.set(cx, 0, 0);
    const sc = key.shadow.camera;
    sc.left = sc.bottom = -(0.5 + grow);
    sc.right = sc.top = 0.5 + grow;
    sc.updateProjectionMatrix();
    updateLabels();
    // Re-frame when the set of drawn arms changed (not on a mere selection change), unless
    // the user has been orbiting.
    const sig = `${drawnIds.join()}|${leaderWanted}|${row.x1}`;
    if (sig !== layoutSig) {
      layoutSig = sig;
      if (!userMoved) frameHome();
    }
  }

  function setArms(arms, selected) {
    const list = Array.isArray(arms) ? arms.filter((a) => a && a.pair != null) : [];
    const sel = selected != null ? String(selected) : selectedId;
    const ids = list.filter((a) => a.present).map((a) => String(a.pair));
    if (!ids.includes(sel)) ids.push(sel);   // the selected pair is always drawn (dim if absent)
    ids.sort();
    const selChanged = sel !== selectedId;
    const setChanged = ids.join() !== drawnIds.join();
    if (selChanged) {
      selectedId = sel;
      setHover(null);
      trail.length = 0;
      // Show the newly selected arm in its own pose right away, not the previous arm's.
      const mine = list.find((a) => String(a.pair) === sel);
      if (Array.isArray(mine?.joints)) {
        for (let i = 0; i < 6; i++) {
          const v = mine.joints[i];
          if (v != null && !Number.isNaN(v)) livePose[i] = Number(v);
        }
        poseDirty = true;
      }
    }
    drawnIds = ids;
    for (const a of list) {
      if (!a.present || String(a.pair) === sel) continue;
      const ex = ensureExtra(String(a.pair));
      if (!Array.isArray(a.joints)) continue;
      for (let i = 0; i < 6; i++) {
        const v = a.joints[i];
        if (v == null || Number.isNaN(v) || Number(v) === ex.pose[i]) continue;
        ex.pose[i] = Number(v);
        ex.dirty = true;       // applied in the render loop, only when something changed
      }
    }
    if (selChanged || setChanged) relayout();
  }

  // ---------- picking a non-selected arm (click / tap, never an orbit drag) ----------
  const PICK_SLOP_PX = 5;
  const PICK_MAX_MS = 400;
  const raycaster = new THREE.Raycaster();
  const ndc = new THREE.Vector2();
  const canvasEl = renderer.domElement;
  /** Pair id of the non-selected arm (or its floor label) under a client point, else null. */
  function pairAt(clientX, clientY) {
    const targets = [];
    for (const ex of extras.values()) if (ex.group.visible && ex.robot) targets.push(ex.group);
    for (const [id, lb] of armLabels) if (lb.visible && id !== selectedId) targets.push(lb);
    if (!targets.length) return null;
    if (live && !followerDim) targets.push(live);   // the selected arm hides what is behind it
    const r = canvasEl.getBoundingClientRect();
    if (!r.width || !r.height) return null;
    ndc.set(((clientX - r.left) / r.width) * 2 - 1, -((clientY - r.top) / r.height) * 2 + 1);
    raycaster.setFromCamera(ndc, camera);
    const hit = raycaster.intersectObjects(targets, true)[0];
    for (let o = hit?.object; o; o = o.parent) if (o.userData.pairId != null) return o.userData.pairId;
    return null;
  }
  let press = null;      // {x, y, t, id} of the primary pointer while it is down
  let hoverAt = null;    // latest mouse position to hover-test in the next frame
  const onPtrDown = (e) => {
    press = e.isPrimary && (e.pointerType !== 'mouse' || e.button === 0)
      ? { x: e.clientX, y: e.clientY, t: performance.now(), id: e.pointerId } : null;
  };
  const onPtrMove = (e) => {
    if (e.pointerType === 'mouse' && e.buttons === 0) hoverAt = { x: e.clientX, y: e.clientY };
  };
  const onPtrUp = (e) => {
    const p = press;
    press = null;
    if (!p || e.pointerId !== p.id) return;
    if (Math.hypot(e.clientX - p.x, e.clientY - p.y) > PICK_SLOP_PX || performance.now() - p.t > PICK_MAX_MS) return;
    // A plain click is not orbiting: undo the "user moved the camera" mark its press set.
    if (startAt >= p.t - 50) userMoved = movedBeforeStart;
    const id = pairAt(e.clientX, e.clientY);
    if (id == null || id === selectedId) return;
    setHover(null);
    for (const fn of [...pickFns]) {
      try { fn(id); } catch (err) { console.error('[twin] onPick handler failed', err); }
    }
  };
  const onPtrCancel = () => { press = null; };
  const onPtrLeave = () => { hoverAt = null; setHover(null); };
  canvasEl.addEventListener('pointerdown', onPtrDown);
  canvasEl.addEventListener('pointermove', onPtrMove);
  canvasEl.addEventListener('pointerup', onPtrUp);
  canvasEl.addEventListener('pointercancel', onPtrCancel);
  canvasEl.addEventListener('pointerleave', onPtrLeave);

  // ---------- render loop ----------
  let raf = 0;
  let disposed = false;
  function frame() {
    if (disposed) return;
    raf = requestAnimationFrame(frame);
    if (document.hidden) return;
    const now = performance.now();
    if (autoOrbitEnabled && !controls.autoRotate && now - lastInteract > IDLE_ORBIT_MS) controls.autoRotate = true;
    if (preview) preview.tick(now);
    if (hlIndex != null) hlMat.emissiveIntensity = 0.15 + 0.75 * (0.5 + 0.5 * Math.sin(now / 160));
    if (leaderDirty && leader && leaderGroup.visible) { applyPose(leader, leaderPose); leaderDirty = false; }
    for (const ex of extras.values()) {
      if (ex.dirty && ex.robot && ex.group.visible) { applyPose(ex.robot, ex.pose); ex.dirty = false; }
    }
    if (hoverAt) { setHover(pairAt(hoverAt.x, hoverAt.y)); hoverAt = null; }
    if (poseDirty && live) {
      applyPose(live, livePose);
      if (!preview) applyPose(ghost, ghostPose);
      mainGroup.updateMatrixWorld(true);
      addTrailPoint();
      poseDirty = false;
    }
    updateTrail(now);
    controls.update();
    renderer.render(scene, camera);
  }
  frame();

  function frameHome() {
    if (!row.multi) {
      const cam = leaderWanted ? PAIR_CAM : HOME_CAM;
      camera.position.copy(cam.pos);
      controls.target.copy(cam.target);
    } else {
      // Several arms: the two-arm view, centred on the row (a little to the right, the way
      // the arms reach) and pulled back until the whole row fits, also on narrow stages.
      const w = row.x1 - row.x0;
      const off = PAIR_CAM.pos.clone().sub(PAIR_CAM.target);
      const fitW = (w / 2 + 0.3) / (Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)) * camera.aspect);
      const dist = Math.min(1.9, Math.max(off.length(), 0.70 + 0.74 * w, fitW));
      controls.target.set((row.x0 + row.x1) / 2 + 0.11, PAIR_CAM.target.y, PAIR_CAM.target.z);
      camera.position.copy(controls.target).add(off.setLength(dist));
    }
    controls.autoRotate = false;
    lastInteract = performance.now();
    userMoved = false;
  }

  // ---------- keyframe preview on the ghost ----------
  // Mirrors the server Player roughly: cosine easing between keyframes, `t` seconds each
  // (played at 1.25x so hover previews feel snappy), short pause, then loops.
  function previewKeyframes(kfs, startPose) {
    if (preview) preview.stop();
    const start = (startPose || livePose).slice(0, 6).map((v, i) => (v == null ? livePose[i] : v));
    const frames = [];
    let prev = start.slice();
    let tAcc = 0;
    for (const kf of kfs || []) {
      const next = prev.slice();
      (kf.pose || []).forEach((v, i) => { if (i < 5 && v != null) next[i] = v; });
      if (kf.grip != null) next[5] = kf.grip;
      const dur = Math.max(0.05, Number(kf.t) || 1) / 1.25;
      frames.push({ from: prev, to: next, t0: tAcc, t1: tAcc + dur });
      tAcc += dur;
      prev = next;
    }
    const total = tAcc + 0.8;
    const t0 = performance.now();
    const pose = start.slice();
    const p = {
      tick(now) {
        if (!ghost || !frames.length) return;
        const t = ((now - t0) / 1000) % total;
        const f = frames.find((fr) => t < fr.t1) || frames[frames.length - 1];
        const u = Math.min(1, Math.max(0, (t - f.t0) / (f.t1 - f.t0)));
        const e = 0.5 - 0.5 * Math.cos(Math.PI * u);
        for (let i = 0; i < 6; i++) pose[i] = f.from[i] + (f.to[i] - f.from[i]) * e;
        applyPose(ghost, pose);
        ghost.visible = true;
      },
      stop() {
        if (preview !== p) return;
        preview = null;
        // Hand the ghost back to whoever was using it before (target display).
        applyPose(ghost, ghostPose);
        if (ghost) ghost.visible = ghostWanted;
      },
    };
    preview = p;
    return () => p.stop();
  }

  return {
    ready,
    setPose(pose, which = 'live') {
      if (!pose) return;
      const dst = which === 'ghost' ? ghostPose : livePose;
      for (let i = 0; i < 6; i++) if (pose[i] != null && !Number.isNaN(pose[i])) dst[i] = Number(pose[i]);
      poseDirty = true;
    },
    showGhost(on) {
      ghostWanted = !!on;
      if (ghost && !preview) ghost.visible = ghostWanted;
    },
    previewKeyframes,
    addTrailPoint,
    clearTrail() { trail.length = 0; },
    setAutoOrbit(on) {
      autoOrbitEnabled = !!on;
      if (!on) controls.autoRotate = false;
      lastInteract = performance.now();
    },
    get autoOrbit() { return autoOrbitEnabled; },
    setLeaderPose(pose) {
      if (!pose) return;
      for (let i = 0; i < 6; i++) if (pose[i] != null && !Number.isNaN(pose[i])) leaderPose[i] = Number(pose[i]);
      leaderDirty = true;
    },
    showLeader(on) {
      on = !!on;
      if (on === leaderWanted) return;
      leaderWanted = on;
      leaderGroup.visible = on;
      leaderDirty = true;
      // Makes room in the row and re-frames so everything fits (only if the user has not
      // been orbiting around just now).
      relayout();
    },
    get leaderVisible() { return leaderWanted; },
    /** Grey, see-through follower (no follower board plugged in). */
    setFollowerDim(on) {
      on = !!on;
      if (on === followerDim) return;
      followerDim = on;
      if (on && ghost) ghost.visible = false;
      dimApply();
      updateLabels();
      poseDirty = true;
    },
    resetView() {
      frameHome();
      controls.autoRotate = false;
      lastInteract = performance.now();
    },
    setTrailColor(hex) { trailColor.set(hex); },
    /** World position of the gripper tip [x,y,z] in metres (three.js Y-up), or null before load. */
    tipWorld() { if (!tipLink) return null; tipLink.getWorldPosition(tmpV); return tmpV.toArray(); },
    retint() {
      if (!live) return;
      const wasDim = followerDim;
      if (wasDim) { followerDim = false; dimApply(); }
      hlRestore(); tint(live); if (hlIndex != null) hlApply();
      if (wasDim) { followerDim = true; dimApply(); }
      for (const ex of extras.values()) if (ex.robot) tintExtra(ex);
    },
    highlightJoint,
    userToUrdf,
    setArms,
    /** fn(pairId) when the user clicks/taps a non-selected arm. Returns an unsubscribe fn. */
    onPick(fn) {
      if (typeof fn !== 'function') return () => {};
      pickFns.add(fn);
      return () => pickFns.delete(fn);
    },
    dispose() {
      disposed = true;
      cancelAnimationFrame(raf);
      ro.disconnect();
      canvasEl.removeEventListener('pointerdown', onPtrDown);
      canvasEl.removeEventListener('pointermove', onPtrMove);
      canvasEl.removeEventListener('pointerup', onPtrUp);
      canvasEl.removeEventListener('pointercancel', onPtrCancel);
      canvasEl.removeEventListener('pointerleave', onPtrLeave);
      pickFns.clear();
      for (const ex of extras.values()) { for (const m of ex.mats) m.dispose(); ex.group.removeFromParent(); }
      extras.clear();
      for (const lb of armLabels.values()) { lb.removeFromParent(); disposeLabel(lb); }
      armLabels.clear();
      disposeLabel(followerLabel);
      disposeLabel(leaderLabel);
      controls.dispose();
      renderer.dispose();
      renderer.domElement.remove();
    },
  };
}

/** No-op twin used when WebGL is unavailable, so the rest of the UI keeps working. */
export function createNullTwin() {
  const noop = () => {};
  return {
    ready: Promise.resolve(false),
    setPose: noop, showGhost: noop, previewKeyframes: () => noop, addTrailPoint: noop, clearTrail: noop,
    setAutoOrbit: noop, resetView: noop, setLeaderPose: noop, showLeader: noop, setFollowerDim: noop, setTrailColor: noop, retint: noop, dispose: noop,
    highlightJoint: noop,
    setArms: noop, onPick: () => noop,
    get autoOrbit() { return false; },
    userToUrdf: (i, v) => (i === 5 ? GRIP_LOWER + (v / 100) * (GRIP_UPPER - GRIP_LOWER) : v * Math.PI / 180),
  };
}
