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
//   userToUrdf(i, value) -> radians, urdfToUser(i, rad) -> user units
//   onDrag(fn) -> off()                        fn({pose, final}) while a joint of the selected arm or
//                                              the IK handle (sphere at the tip) is dragged in 3D
//   cancelDrag(), setLimits([[lo,hi]x6]), setIkHandle(bool)
//   setGripped(bool)                           gripper gripping: accent tint on the moving jaw, no jaw drag
//   Hooks for the Maths tab (maths.js, twin-maths.js):
//   pose, limits                               what the live robot shows / may reach, user units
//   addOverlay(ov) -> off()                    ov = {group, update(pose6, view), dispose()}, drawn on
//                                              the selected arm in its base frame (metres, Z up);
//                                              view = {eye, mPerPx(worldPos)}
//   setServoGlow([[hex, 0..1] x6] | null)      light up the motor of each joint
//   ikParams, setIkParams(p)                   settings of the IK handle (kept in safe bounds)
//   onIk(fn) -> off()                          fn(result) after every solve while the handle is dragged
//   ikSolve(target, seed, params) -> result    solve only (target in the base frame), moves nothing
//   resetView(), retint(), ready (Promise), dispose()

import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { STLLoader } from 'three/addons/loaders/STLLoader.js';
import URDFLoader from 'urdf-loader';
import { IK_DEFAULTS, cleanIkParams, zeroShift as kinShift } from './kinematics.js';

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
const GRIP_GLOW = '#2f74e0';   // --accent: the gripped jaw's tint
const TRAIL_SECS = 3;
const TRAIL_MAX = 240;
const IDLE_ORBIT_MS = 20000;
const DEFAULT_POSE = [0, 0, 0, 0, 0, 30];
// Half-width (m) one arm needs across the view. Open areas wider than about 1.9:1 (every dock tab) keep the
// HOME_CAM distance; narrower ones (the Maths console) pull the camera back.
const HOME_FIT_HALF = 0.425;
const HOME_CAM = { pos: new THREE.Vector3(0.36, 0.3, 0.56), target: new THREE.Vector3(0.1, 0.11, 0) };

// Leader arm: drawn beside the follower in one neutral blue-grey, with a floating label.
const LEADER_OFFSET = new THREE.Vector3(0.38, 0, 0);   // to the right, seen from the home view
const LEADER_COLOR = '#7c8aa3';
const PAIR_CAM = { pos: new THREE.Vector3(0.5, 0.42, 0.72), target: new THREE.Vector3(0.19, 0.1, -0.06) };
// Half-width (m) the follower + leader pair needs across the view: half the follower-to-leader
// distance plus the leader's reach, which from PAIR_CAM's side reads wider (it stands nearer the
// camera). Tuned so a ~2.9:1 open area (1366x768) keeps the PAIR_CAM distance; relatively
// taller open areas (1920x1080 is ~2.2:1) pull the camera back until the pair fits the width.
const PAIR_FIT_HALF = LEADER_OFFSET.x / 2 + 0.7;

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
      uColor: { value: new THREE.Color('#6b7584') },
      uMinor: { value: 0.025 },
      uMajor: { value: 0.1 },
      uFade: { value: 0.95 },   // reaches on under the floating glass panels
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
  scene.add(new THREE.HemisphereLight(0xe6eaf2, 0x0c0d0f, 1.1));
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
  const fill = new THREE.DirectionalLight(0xc6d4ec, 0.7);
  fill.position.set(-0.8, 0.5, 0.3);
  scene.add(fill);
  const rim = new THREE.DirectionalLight(0xe4e8ef, 1.2);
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
  // The selected arm's motors have a material each, so setServoGlow only changes colours and never
  // swaps materials (dimApply and hlApply do that). The motor of joint i sits in the link before it.
  const servoMats = Array.from({ length: 6 }, () => servoMat.clone());
  const ghostMat = new THREE.MeshStandardMaterial({
    color: 0xd2e3ff, emissive: 0x3d8bfd, emissiveIntensity: 0.55,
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

  // Gripped: the live arm's moving jaw glows faintly in the accent colour. Only the emissive of
  // its own printed material changes, so dimApply / hlApply (which swap materials) keep it.
  let jawMat = null;
  let gripOn = false;
  function paintGrip() {
    if (!jawMat) return;
    jawMat.emissive.set(gripOn ? GRIP_GLOW : '#000000');
    jawMat.emissiveIntensity = gripOn ? 0.35 : 1;
  }

  // Paint each link's meshes (not descending into child links, which are painted separately).
  // `look` (optional) = { color(c) -> c, roughness, servo, made: [] } paints a variant with its
  // own materials (collected in `made`); the default is the main robot's look.
  function tint(robot, look = null) {
    const joints = config.joints || [];
    for (const [linkName, ji] of Object.entries(LINK_JOINT)) {
      const link = robot.links[linkName];
      if (!link) continue;
      const servo = look?.servo || servoMats[ji + 1] || servoMat;
      const color = ji < 0 ? new THREE.Color(BASE_COLOR) : filament(joints[ji]?.color || '#888888');
      const printed = new THREE.MeshStandardMaterial({
        color: look ? look.color(color) : color,
        roughness: look?.roughness ?? 0.62, metalness: 0.0,
      });
      look?.made.push(printed);
      if (!look && ji === 5) { jawMat = printed; paintGrip(); }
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
  const followerLabel = makeLabel('FOLLOWER', '#8fb8fe');
  followerLabel.position.set(0, 0.006, 0.12);
  followerLabel.visible = false;
  scene.add(followerLabel);
  const leaderLabel = makeLabel('LEADER', '#8ea6d8');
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
  // Calibration puts the hand-held middle pose at raw 2047 (the URDF zero), but user degrees
  // count from the middle of the swept range. zeroShift[i] = (mid - 2047) in degrees moves the
  // model back onto the real arm; set from each arm's calibrated min/max (setCalibration).
  const followerShift = [0, 0, 0, 0, 0, 0];
  const leaderShift = [0, 0, 0, 0, 0, 0];
  const shiftFrom = (joints, dst) => {
    let changed = false;
    for (let i = 0; i < 5; i++) {
      const j = joints?.[i];
      const v = j && Number.isFinite(j.min) && Number.isFinite(j.max) && j.max > j.min
        ? ((j.min + j.max) / 2 - 2047) * 360 / 4096 : 0;
      if (Math.abs(v - dst[i]) > 1e-6) { dst[i] = v; changed = true; }
    }
    return changed;
  };

  function userToUrdf(i, value, shift = followerShift) {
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
    return dir * ((Number(value) || 0) + (shift[i] || 0)) * Math.PI / 180;
  }

  function applyPose(robot, pose, shift = followerShift) {
    if (!robot) return;
    for (let i = 0; i < 6; i++) {
      const v = pose[i];
      if (v == null || Number.isNaN(v)) continue;
      robot.joints[URDF_JOINTS[i]]?.setJointValue(userToUrdf(i, v, shift));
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
      applyPose(leader, leaderPose, leaderShift);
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
    const c = filament((config.joints || [])[hlIndex]?.color || '#d4a54e');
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
  let autoOrbitEnabled = false;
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
  // The canvas fills the whole window while the controls float over it as glass panels. An
  // optional sibling `.twin-focus` element marks the open area between the panels: the camera
  // is framed for that rectangle (fov/aspect as if the stage were that size) and the rendered
  // view extends past it on every side, so the arm sits in the open area and the scene still
  // runs on under the glass. Without the element the whole canvas is the frame, as before.
  const focusEl = container.parentElement?.querySelector(':scope > .twin-focus') || null;
  let viewH = 1;   // px height the camera's fov covers
  function resize() {
    const w = container.clientWidth || 1;
    const h = container.clientHeight || 1;
    renderer.setSize(w, h, false);
    let fx = 0, fy = 0, fw = w, fh = h;
    if (focusEl) {
      // layout offsets (not client rects), so a CSS scale on the page never skews the frame
      const fW = focusEl.offsetWidth, fH = focusEl.offsetHeight;
      if (fW > 40 && fH > 40) {
        fx = focusEl.offsetLeft - container.offsetLeft; fy = focusEl.offsetTop - container.offsetTop;
        fw = fW; fh = fH;
      }
    }
    viewH = fh;
    camera.aspect = fw / fh;
    // Keep the arm comfortably framed on narrow stages by widening the FOV a little.
    camera.fov = fw / fh < 1.2 ? 46 : 38;
    if (fx || fy || fw !== w || fh !== h) camera.setViewOffset(fw, fh, -fx, -fy, w, h);
    else camera.clearViewOffset();
    camera.updateProjectionMatrix();
  }
  // Dragging the dock, show layout or a window resize change the open area: re-fit the home
  // view unless the user has moved the camera. While the idle orbit runs only the distance changes:
  // the view keeps its angle and goes on turning.
  const ro = new ResizeObserver(() => {
    resize();
    if (userMoved) return;
    const orbit = controls.autoRotate, was = camera.position.clone().sub(controls.target);
    frameHome();
    if (!orbit) return;
    const off = camera.position.clone().sub(controls.target);
    off.applyAxisAngle(camera.up, Math.atan2(was.x, was.z) - Math.atan2(off.x, off.z));
    camera.position.copy(controls.target).add(off);
    controls.autoRotate = true;
  });
  ro.observe(container);
  if (focusEl) ro.observe(focusEl);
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
  const LABEL_SELECTED = () => getComputedStyle(container).getPropertyValue('--accent').trim() || '#3d8bfd';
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
    leaderLabel.userData.setText(multi ? `LEADER ${selectedId}` : 'LEADER', '#8ea6d8');
    for (const lb of armLabels.values()) lb.visible = false;
    if (!multi) return;
    for (const id of drawnIds) {
      let lb = armLabels.get(id);
      if (!lb) {
        lb = makeLabel(`ARM ${id}`, '#8a8e96');
        lb.userData.pairId = id;
        scene.add(lb);
        armLabels.set(id, lb);
      }
      const sel = id === selectedId;
      lb.userData.setText(`ARM ${id}`, sel ? LABEL_SELECTED() : id === hoverId ? '#ececee' : '#8a8e96');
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

  // ---------- direct manipulation: drag a joint, or drag the IK handle at the tip ----------
  // Grabbing a printed part of the selected arm rotates the joint that moves it; the sphere
  // at the gripper tip is an IK target (joints 1-4 solved, Shift = vertical only). Both only
  // preview on the ghost and report through onDrag(fn) -> fn({pose: user6 with nulls, final});
  // main.js turns that into set_target, exactly like dragging a range bar.
  const dragFns = new Set();
  let limits = null;           // [[lo, hi] x6] in user units, from the server's soft limits
  let ikOn = true;
  let ikParams = { ...IK_DEFAULTS };
  const ikFns = new Set();
  let drag = null;             // active drag state, see startJointDrag / startIkDrag
  const dragPose = DEFAULT_POSE.slice();
  const ikHandle = new THREE.Mesh(
    new THREE.SphereGeometry(0.012, 24, 16),
    new THREE.MeshBasicMaterial({ color: 0x3d8bfd, transparent: true, opacity: 0.55, depthTest: false, toneMapped: false }),
  );
  ikHandle.renderOrder = 20;
  ikHandle.visible = false;
  scene.add(ikHandle);
  // X / Y / Z arrows on the IK handle (robot base frame: X forward, Y left, Z up). Dragging one
  // moves the handle along that axis only.
  const ikAxes = new THREE.Group();
  ikAxes.visible = false;
  scene.add(ikAxes);
  // Invisible grab sphere for the ball: about twice its size, checked before the arrows and the arm.
  const BALL_PICK_R = 0.024;
  const ikPick = new THREE.Mesh(new THREE.SphereGeometry(BALL_PICK_R, 16, 12), new THREE.MeshBasicMaterial({ visible: false }));
  ikAxes.add(ikPick);
  const IK_AXES = [
    { name: 'x', dir: new THREE.Vector3(1, 0, 0), color: 0xe5534b },
    { name: 'y', dir: new THREE.Vector3(0, 0, -1), color: 0x3fb950 },
    { name: 'z', dir: new THREE.Vector3(0, 1, 0), color: 0x3d8bfd },
  ];
  const AX_LEN = 0.07;           // arrows start outside the ball's grab sphere
  const axisPicks = [];
  const axisArms = [];
  let axesOn = localStorage.getItem('armlab.ikAxes') !== '0';
  for (const a of IK_AXES) {
    const mat = new THREE.MeshBasicMaterial({ color: a.color, transparent: true, opacity: 0.85, depthTest: false, toneMapped: false });
    const arm = new THREE.Group();
    const shaft = new THREE.Mesh(new THREE.CylinderGeometry(0.0018, 0.0018, AX_LEN - 0.014, 8), mat);
    shaft.position.y = 0.014 + (AX_LEN - 0.014) / 2;
    const tip = new THREE.Mesh(new THREE.ConeGeometry(0.0055, 0.014, 14), mat);
    tip.position.y = AX_LEN + 0.007;
    const pickLen = AX_LEN + 0.016 - BALL_PICK_R;
    const pick = new THREE.Mesh(new THREE.CylinderGeometry(0.008, 0.008, pickLen, 8),
      new THREE.MeshBasicMaterial({ visible: false }));
    pick.position.y = BALL_PICK_R + pickLen / 2;
    pick.userData.axis = a;
    for (const m of [shaft, tip]) m.renderOrder = 21;
    arm.add(shaft, tip, pick);
    arm.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), a.dir);
    ikAxes.add(arm);
    axisArms.push(arm);
    axisPicks.push(pick);
  }
  const IK_OK = new THREE.Color('#3d8bfd');
  const IK_BAD = new THREE.Color('#e5534b');
  // A script's ik_target (PROTOCOL.md): the same sphere, at its target, fading out when it stops.
  const scriptIk = new THREE.Mesh(ikHandle.geometry, ikHandle.material.clone());
  scriptIk.renderOrder = 20;
  scriptIk.visible = false;
  scene.add(scriptIk);
  let scriptIkAt = 0;

  function urdfToUser(i, rad) {
    const j = (config.joints || [])[i] || {};
    const dir = j.dir === -1 ? -1 : 1;
    if (i === 5) {
      const jt = live?.joints?.gripper;
      const lo = jt?.limit?.lower ?? GRIP_LOWER;
      const hi = jt?.limit?.upper ?? GRIP_UPPER;
      const pct = ((rad - lo) / (hi - lo)) * 100;
      return dir === -1 ? 100 - pct : pct;
    }
    return dir * rad * 180 / Math.PI - (followerShift[i] || 0);
  }
  function limitOf(i) {
    const l = limits?.[i];
    if (l && Number.isFinite(l[0]) && Number.isFinite(l[1])) return [Math.min(l[0], l[1]), Math.max(l[0], l[1])];
    if (i === 5) return [0, 100];
    const jt = live?.joints?.[URDF_JOINTS[i]];
    if (jt?.limit && jt.limit.lower !== jt.limit.upper) {
      const a = urdfToUser(i, jt.limit.lower), b = urdfToUser(i, jt.limit.upper);
      return [Math.min(a, b), Math.max(a, b)];
    }
    return [-180, 180];
  }
  const clampJ = (i, v) => { const [lo, hi] = limitOf(i); return Math.max(lo, Math.min(hi, v)); };

  function emitDrag(pose, final) {
    for (const fn of [...dragFns]) {
      try { fn({ pose: pose.slice(), final }); } catch (err) { console.error('[twin] onDrag handler failed', err); }
    }
  }

  // Hidden robot used only by the IK solver (never added to the scene).
  let solver = null;
  let solverTip = null;
  const solverGroup = new THREE.Group();
  ready.then(() => loadRobot(false)).then((r) => {
    if (disposed) return;
    solver = r;
    solverGroup.add(r);
    solverTip = r.links.gripper_frame_link || r.links.gripper_link;
  }).catch((err) => console.warn('[twin] IK solver model failed', err));

  const _p = new THREE.Vector3();
  function solverTipAt(q, base) {
    for (let i = 0; i < 4; i++) base[i] = q[i];
    applyPose(solver, base);
    solverGroup.updateMatrixWorld(true);
    return solverTip.getWorldPosition(_p).clone();
  }
  // Between the arm's base frame (Z up) and the scene (Y up, the arm standing at mainGroup).
  const toBase = (v) => [v.x - mainGroup.position.x, -v.z, v.y];
  const toWorld = ([x, y, z]) => new THREE.Vector3(x + mainGroup.position.x, z, -y);
  /** Damped least squares on joints 0-3 (user degrees) toward a world target. `trace` (an array)
   *  collects { err (m), p (tip, base frame), q (4 angles) } at the start and after every step. */
  let lockedJ = [];          // joints locked on the arm (state frame "locked")
  function solveIK(target, seed, params = ikParams, trace = null) {
    if (!solver || !solverTip) return null;
    solverGroup.position.copy(mainGroup.position);
    const base = seed.slice();
    const q = seed.slice(0, 4).map((v, i) => (lockedJ[i] ? livePose[i] ?? v : clampJ(i, v)));
    const D = 0.06;          // finite-difference step, degrees
    const LAMBDA2 = params.lambda * params.lambda;
    const TOL = params.tolMm / 1000;
    const MAX_STEP = params.maxStepDeg;
    let err = Infinity;
    const toRad = Math.PI / 180;
    for (let it = 0; it < params.maxIter; it++) {
      const p = solverTipAt(q, base);
      const e = target.clone().sub(p);
      err = e.length();
      trace?.push({ err, p: toBase(p), q: q.slice() });
      if (err < TOL) break;
      // Jacobian columns in m/rad
      const J = [];
      for (let k = 0; k < 4; k++) {
        const qq = q.slice(); qq[k] += D;
        if (lockedJ[k]) { J.push(new THREE.Vector3()); continue; }   // locked: solve without it
        J.push(solverTipAt(qq, base).sub(p).divideScalar(D * toRad));
      }
      // A = J J^T + lambda^2 I (3x3)
      const a = [0, 0, 0, 0, 0, 0, 0, 0, 0];
      for (const c of J) {
        const v = [c.x, c.y, c.z];
        for (let r = 0; r < 3; r++) for (let s = 0; s < 3; s++) a[r * 3 + s] += v[r] * v[s];
      }
      a[0] += LAMBDA2; a[4] += LAMBDA2; a[8] += LAMBDA2;
      const m = new THREE.Matrix3().set(...a);
      if (Math.abs(m.determinant()) < 1e-12) break;
      const y = e.clone().applyMatrix3(m.invert());
      let maxStep = 0;
      const dq = J.map((c) => c.dot(y) / toRad);   // degrees
      for (const d of dq) maxStep = Math.max(maxStep, Math.abs(d));
      const s = maxStep > MAX_STEP ? MAX_STEP / maxStep : 1;
      for (let k = 0; k < 4; k++) if (!lockedJ[k]) q[k] = clampJ(k, q[k] + dq[k] * s);
      if (trace && it === params.maxIter - 1) {      // out of steps: where the last one ended
        const end = solverTipAt(q, base);
        trace.push({ err: target.distanceTo(end), p: toBase(end), q: q.slice() });
      }
    }
    err = target.distanceTo(solverTipAt(q, base));
    return { q, err };
  }

  function canDrag() { return !!live && !followerDim && !disposed; }

  function setNdc(clientX, clientY) {
    const r = canvasEl.getBoundingClientRect();
    if (!r.width || !r.height) return false;
    ndc.set(((clientX - r.left) / r.width) * 2 - 1, -((clientY - r.top) / r.height) * 2 + 1);
    raycaster.setFromCamera(ndc, camera);
    return true;
  }
  /** What a pointer at (x, y) would grab: {kind:'ik'} | {kind:'joint', ji} | null. */
  function grabAt(clientX, clientY) {
    if (!canDrag() || !setNdc(clientX, clientY)) return null;
    if (ikHandle.visible && (raycaster.intersectObject(ikPick, false).length
        || raycaster.intersectObject(ikHandle, false).length)) return { kind: 'ik' };
    if (ikAxes.visible && axesOn) {
      const ah = raycaster.intersectObjects(axisPicks, false)[0];
      if (ah) return { kind: 'ik', axis: ah.object.userData.axis };
    }
    const hit = raycaster.intersectObject(live, true)[0];
    for (let o = hit?.object; o && o !== live; o = o.parent) {
      if (o.isURDFLink && o.name in LINK_JOINT) {
        const ji = LINK_JOINT[o.name];
        if (ji === 5 && gripOn) return null;   // the grip holds the jaw
        return ji >= 0 ? { kind: 'joint', ji, point: hit.point } : null;
      }
    }
    return null;
  }

  const plane = new THREE.Plane();
  const hitV = new THREE.Vector3();
  function rayOnPlane() { return raycaster.ray.intersectPlane(plane, hitV) ? hitV.clone() : null; }

  function beginDrag(e, d) {
    drag = { ...d, pointerId: e.pointerId, x0: e.clientX, y0: e.clientY };
    for (let i = 0; i < 6; i++) dragPose[i] = livePose[i];
    controls.enabled = false;
    controls.autoRotate = false;
    lastInteract = performance.now();
    canvasEl.setPointerCapture?.(e.pointerId);
    canvasEl.style.cursor = 'grabbing';
    if (ghost) {
      if (preview) applyPose(ghost, dragPose);   // a drag takes the ghost over from a preview
      ghost.visible = true;
    }
  }

  function startJointDrag(e, g) {
    const jt = live.joints[URDF_JOINTS[g.ji]];
    if (!jt) return false;
    live.updateMatrixWorld(true);
    const origin = jt.getWorldPosition(new THREE.Vector3());
    const axis = jt.axis.clone().transformDirection(jt.matrixWorld).normalize();
    plane.setFromNormalAndCoplanarPoint(axis, origin);
    beginDrag(e, {
      kind: 'joint', ji: g.ji, origin, axis,
      startUser: livePose[g.ji],
      startRad: userToUrdf(g.ji, livePose[g.ji]),
      edgeOn: Math.abs(raycaster.ray.direction.dot(axis)) < 0.2,
      last: rayOnPlane(), acc: 0,
    });
    return true;
  }
  function moveJointDrag(e) {
    const d = drag;
    let rad;
    if (d.edgeOn || !d.last) {
      rad = d.startRad + ((e.clientX - d.x0) - (e.clientY - d.y0)) * 0.01;
    } else {
      setNdc(e.clientX, e.clientY);
      const p = rayOnPlane();
      if (!p) return;
      const v0 = d.last.clone().sub(d.origin), v1 = p.clone().sub(d.origin);
      if (v0.lengthSq() > 1e-8 && v1.lengthSq() > 1e-8) {
        d.acc += Math.atan2(d.axis.dot(v0.clone().cross(v1)), v0.dot(v1));
      }
      d.last = p;
      rad = d.startRad + d.acc;
    }
    const v = clampJ(d.ji, urdfToUser(d.ji, rad));
    dragPose[d.ji] = v;
    applyPose(ghost, dragPose);
    const pose = [null, null, null, null, null, null];
    pose[d.ji] = v;
    d.pose = pose;
    emitDrag(pose, false);
  }

  function startIkDrag(e, axis = null) {
    const camDir = camera.getWorldDirection(new THREE.Vector3());
    const start = ikHandle.position.clone();
    if (axis) {
      // a plane through the axis, facing the camera as much as it can
      const n = camDir.clone().sub(axis.dir.clone().multiplyScalar(camDir.dot(axis.dir)));
      if (n.lengthSq() < 1e-6) n.set(axis.dir.y, axis.dir.z, axis.dir.x);
      plane.setFromNormalAndCoplanarPoint(n.normalize(), start);
      const hit = rayOnPlane();
      beginDrag(e, { kind: 'ik', axis, start, hit0: hit ? hit.clone() : start.clone(), offset: new THREE.Vector3(), seed: livePose.slice() });
      return true;
    }
    const vertical = e.shiftKey;
    const n = vertical ? new THREE.Vector3(camDir.x, 0, camDir.z) : camDir;
    if (n.lengthSq() < 1e-6) n.set(0, 0, 1);
    plane.setFromNormalAndCoplanarPoint(n.normalize(), start);
    const hit = rayOnPlane();
    beginDrag(e, { kind: 'ik', vertical, start, offset: hit ? start.clone().sub(hit) : new THREE.Vector3(), seed: livePose.slice() });
    return true;
  }
  function moveIkDrag(e) {
    const d = drag;
    setNdc(e.clientX, e.clientY);
    const p = rayOnPlane();
    if (!p) return;
    let target = p.add(d.offset);
    if (d.axis) target = d.start.clone().addScaledVector(d.axis.dir, p.sub(d.hit0).dot(d.axis.dir));
    if (d.vertical) { target.x = d.start.x; target.z = d.start.z; }
    target.y = Math.max(0.005, target.y);   // never under the floor
    ikHandle.position.copy(target);
    const trace = ikFns.size ? [] : null;
    const sol = solveIK(target, d.seed, ikParams, trace);
    if (!sol) return;
    for (let i = 0; i < 4; i++) { dragPose[i] = sol.q[i]; d.seed[i] = sol.q[i]; }
    applyPose(ghost, dragPose);
    ikHandle.material.color.copy(sol.err > Math.max(0.005, ikParams.tolMm / 1000) ? IK_BAD : IK_OK);
    const pose = [...sol.q.map((v) => Math.round(v * 10) / 10), null, null];
    d.pose = pose;
    emitDrag(pose, false);
    for (const fn of [...ikFns]) {
      try { fn({ ...sol, trace, target: toBase(target) }); } catch (err) { console.error('[twin] onIk handler failed', err); }
    }
  }

  function endDrag(final) {
    const d = drag;
    if (!d) return;
    drag = null;
    controls.enabled = true;
    canvasEl.style.cursor = '';
    try { canvasEl.releasePointerCapture?.(d.pointerId); } catch { /* already released */ }
    ikHandle.material.color.copy(IK_OK);
    if (ghost && !preview) { applyPose(ghost, ghostPose); ghost.visible = ghostWanted; }
    lastInteract = performance.now();
    if (final && d.pose) emitDrag(d.pose, true);
  }

  // Capture phase on the container: runs before OrbitControls / pick handlers on the canvas,
  // so a grab never also starts an orbit.
  const onGrabDown = (e) => {
    if (e.target !== canvasEl || drag || !e.isPrimary) return;
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    const g = grabAt(e.clientX, e.clientY);
    if (!g) return;
    const ok = g.kind === 'ik' ? startIkDrag(e, g.axis) : startJointDrag(e, g);
    if (!ok) return;
    e.stopPropagation();
    e.preventDefault();
    // preventDefault keeps the focus where it was: in a text field, Space would type, not FREEZE.
    document.activeElement?.blur?.();
  };
  const onGrabMove = (e) => {
    if (!drag || e.pointerId !== drag.pointerId) return;
    e.stopPropagation();
    if (drag.kind === 'ik') moveIkDrag(e); else moveJointDrag(e);
    lastInteract = performance.now();
  };
  const onGrabUp = (e) => {
    if (!drag || e.pointerId !== drag.pointerId) return;
    e.stopPropagation();
    endDrag(e.type === 'pointerup');
  };
  container.addEventListener('pointerdown', onGrabDown, { capture: true });
  container.addEventListener('pointermove', onGrabMove, { capture: true });
  container.addEventListener('pointerup', onGrabUp, { capture: true });
  container.addEventListener('pointercancel', onGrabUp, { capture: true });

  function updateIkHandle() {
    if (scriptIk.visible && performance.now() - scriptIkAt > 1500) scriptIk.visible = false;
    const show = ikOn && canDrag() && !!tipLink;
    if (!drag || drag.kind !== 'ik') {
      ikHandle.visible = show;
      if (show) tipLink.getWorldPosition(ikHandle.position);
    }
    ikAxes.visible = ikHandle.visible;
    for (const a of axisArms) a.visible = axesOn;
    ikAxes.position.copy(ikHandle.position);
    // Zoomed out, the ball is small on screen: grow its grab sphere and the arrows with distance.
    ikAxes.scale.setScalar(Math.max(1, camera.position.distanceTo(ikHandle.position) / 0.6));
    ikAxes.updateMatrixWorld(true);
  }

  // ---------- overlays (Maths tab) ----------
  // Children of mainGroup, never of the robot: picking, dimming and tinting do not see them.
  const overlays = new Set();
  function addOverlay(ov) {
    ov.group.rotation.x = -Math.PI / 2;   // like the robot: URDF is Z-up
    mainGroup.add(ov.group);
    overlays.add(ov);
    return () => { overlays.delete(ov); ov.group.removeFromParent(); ov.dispose?.(); };
  }
  const view = {
    eye: camera.position,
    /** Size of one screen pixel (m) at a scene position. The fov spans the open area's height. */
    mPerPx: (v) => 2 * v.distanceTo(camera.position) * Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)) / viewH,
  };
  function updateOverlays() {
    for (const ov of overlays) {
      if (!ov.group.visible) continue;
      try { ov.update(livePose, view); } catch (err) {
        overlays.delete(ov);              // one broken overlay must not stop the 3D view
        ov.group.visible = false;
        console.error('[twin] overlay failed', err);
      }
    }
  }

  // ---------- render loop ----------
  let raf = 0;
  let disposed = false;
  function frame() {
    if (disposed) return;
    raf = requestAnimationFrame(frame);
    if (document.hidden) return;
    const now = performance.now();
    if (autoOrbitEnabled && !controls.autoRotate && now - lastInteract > IDLE_ORBIT_MS) controls.autoRotate = true;
    if (preview && !drag) preview.tick(now);
    if (hlIndex != null) hlMat.emissiveIntensity = 0.15 + 0.75 * (0.5 + 0.5 * Math.sin(now / 160));
    if (leaderDirty && leader && leaderGroup.visible) { applyPose(leader, leaderPose, leaderShift); leaderDirty = false; }
    for (const ex of extras.values()) {
      if (ex.dirty && ex.robot && ex.group.visible) { applyPose(ex.robot, ex.pose); ex.dirty = false; }
    }
    if (hoverAt && !drag) {
      setHover(pairAt(hoverAt.x, hoverAt.y));
      if (!hoverId) canvasEl.style.cursor = grabAt(hoverAt.x, hoverAt.y) ? 'grab' : '';
      hoverAt = null;
    }
    if (poseDirty && live) {
      applyPose(live, livePose);
      if (!preview && !drag) applyPose(ghost, ghostPose);
      mainGroup.updateMatrixWorld(true);
      addTrailPoint();
      poseDirty = false;
    }
    updateTrail(now);
    updateIkHandle();
    controls.update();
    updateOverlays();
    renderer.render(scene, camera);
  }
  frame();

  function frameHome() {
    if (!row.multi && !leaderWanted) {
      const off = HOME_CAM.pos.clone().sub(HOME_CAM.target);
      const fitW = HOME_FIT_HALF / (Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)) * camera.aspect);
      controls.target.copy(HOME_CAM.target);
      camera.position.copy(controls.target).add(off.setLength(Math.min(1.9, Math.max(off.length(), fitW))));
    } else if (!row.multi) {
      // Follower + leader: the pair view, pulled back when the open area is too narrow for it.
      const off = PAIR_CAM.pos.clone().sub(PAIR_CAM.target);
      const fitW = PAIR_FIT_HALF / (Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)) * camera.aspect);
      const dist = Math.min(1.9, Math.max(off.length(), fitW));
      controls.target.copy(PAIR_CAM.target);
      camera.position.copy(controls.target).add(off.setLength(dist));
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
  // opts.loop (idle animations): the keyframes are a cycle; after one unhurried move to the first
  // it runs on without a pause, last pose straight to first. opts.interp: 'cosine' | 'linear'.
  // opts.exact (recorded movements): straight lines between the points, in real time.
  function previewKeyframes(kfs, startPose, { loop = false, interp = 'cosine', exact = false } = {}) {
    if (preview) preview.stop();
    const start = (startPose || livePose).slice(0, 6).map((v, i) => (v == null ? livePose[i] : v));
    const frames = [];
    let prev = start.slice();
    let tAcc = 0;
    for (const kf of kfs || []) {
      const next = prev.slice();
      (kf.pose || []).forEach((v, i) => { if (i < 5 && v != null) next[i] = v; });
      if (kf.grip != null) next[5] = kf.grip;
      let dur = exact ? Math.max(0.001, Number(kf.t) || 0) : Math.max(0.05, Number(kf.t) || 1) / 1.25;
      if (loop && !frames.length) {
        const far = Math.max(...next.slice(0, 5).map((v, i) => Math.abs(v - prev[i])));
        dur = Math.max(dur, 1, far / 45);
      }
      const linear = exact || (loop && interp === 'linear' && frames.length > 0 && !kf.ease);
      frames.push({ from: prev, to: next, t0: tAcc, t1: tAcc + dur, linear });
      tAcc += dur;
      prev = next;
    }
    const lead = loop && frames.length ? frames[0].t1 : 0;
    if (lead) {
      const dur = Math.max(0.05, Number(kfs[0].t) || 1) / 1.25;
      frames.push({ from: prev, to: frames[0].to, t0: tAcc, t1: tAcc + dur, linear: interp === 'linear' && !kfs[0].ease });
      tAcc += dur;
    }
    const total = loop ? tAcc : tAcc + 0.8;
    const t0 = performance.now();
    const pose = start.slice();
    const p = {
      tick(now) {
        if (!ghost || !frames.length) return;
        let t = Math.max(0, (now - t0) / 1000);
        if (t >= lead) t = lead + ((t - lead) % (total - lead));
        const f = frames.find((fr) => t < fr.t1) || frames[frames.length - 1];
        const u = Math.min(1, Math.max(0, (t - f.t0) / (f.t1 - f.t0)));
        const e = f.linear ? u : 0.5 - 0.5 * Math.cos(Math.PI * u);
        for (let i = 0; i < 6; i++) pose[i] = f.from[i] + (f.to[i] - f.from[i]) * e;
        applyPose(ghost, pose);
        ghost.visible = true;
      },
      stop() {
        if (preview !== p) return;
        preview = null;
        if (drag) return;   // the drag has the ghost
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
    setLocked(flags) { lockedJ = Array.isArray(flags) ? flags.map(Boolean) : []; },
    /** The gripper is gripping: tint the moving jaw and do not drag it. */
    setGripped(on) {
      on = !!on;
      if (on === gripOn) return;
      gripOn = on;
      paintGrip();
    },
    setPose(pose, which = 'live') {
      if (!pose) return;
      const dst = which === 'ghost' ? ghostPose : livePose;
      for (let i = 0; i < 6; i++) if (pose[i] != null && !Number.isNaN(pose[i])) dst[i] = Number(pose[i]);
      poseDirty = true;
    },
    showGhost(on) {
      ghostWanted = !!on;
      if (ghost && !preview && !drag) ghost.visible = ghostWanted;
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
    /** Calibrated ranges ({min,max} raw per joint) of the follower / leader, from state frames. */
    setCalibration(followerJoints, leaderJoints) {
      if (followerJoints && shiftFrom(followerJoints, followerShift)) {
        poseDirty = true;
        for (let i = 0; i < 6; i++) kinShift[i] = followerShift[i];
      }
      if (leaderJoints && shiftFrom(leaderJoints, leaderShift)) leaderDirty = true;
    },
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
    urdfToUser,
    /** fn({pose: user6 with nulls, final}) while the user drags a joint or the IK handle. */
    onDrag(fn) {
      if (typeof fn !== 'function') return () => {};
      dragFns.add(fn);
      return () => dragFns.delete(fn);
    },
    /** Abort a drag without a final report (e.g. the selected arm changed). */
    cancelDrag() { endDrag(false); },
    get dragging() { return !!drag; },
    /** [[lo, hi] x6] user-unit limits the drags are clamped to (null = URDF limits). */
    setLimits(l) { limits = Array.isArray(l) ? l : null; },
    setIkHandle(on) { ikOn = !!on; },
    /** X/Y/Z arrows on the IK handle on/off (remembered). */
    setIkAxes(on) { axesOn = !!on; try { localStorage.setItem('armlab.ikAxes', axesOn ? '1' : '0'); } catch { /* private mode */ } },
    get ikAxes() { return axesOn; },
    /** Show a script's IK target: xyz in the arm's base frame (m), red when it is out of reach. */
    showIkTarget(xyz, ok = true) {
      if (!Array.isArray(xyz) || xyz.length !== 3 || !xyz.every(Number.isFinite)) return;
      scriptIk.position.copy(toWorld(xyz));
      scriptIk.material.color.copy(ok ? IK_OK : IK_BAD);
      scriptIk.visible = true;
      scriptIkAt = performance.now();
    },
    get ikHandle() { return ikOn; },
    get pose() { return livePose.slice(); },
    get limits() { return livePose.map((_, i) => limitOf(i)); },
    addOverlay,
    setServoGlow(list) {
      servoMats.forEach((m, i) => {
        const [color, k] = list?.[i] || ['#000000', 0];
        m.emissive.set(color);
        m.emissiveIntensity = k;
      });
    },
    get ikParams() { return { ...ikParams }; },
    setIkParams(p) { ikParams = cleanIkParams({ ...ikParams, ...p }); },
    onIk(fn) {
      if (typeof fn !== 'function') return () => {};
      ikFns.add(fn);
      return () => ikFns.delete(fn);
    },
    /** Solve for a tip position (base frame, m) from a pose, without moving or showing anything. */
    ikSolve(target, seed, params = {}) {
      const trace = [];
      const sol = solveIK(toWorld(target), seed, cleanIkParams({ ...ikParams, ...params }), trace);
      return sol && { ...sol, trace, target };
    },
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
      container.removeEventListener('pointerdown', onGrabDown, { capture: true });
      container.removeEventListener('pointermove', onGrabMove, { capture: true });
      container.removeEventListener('pointerup', onGrabUp, { capture: true });
      container.removeEventListener('pointercancel', onGrabUp, { capture: true });
      dragFns.clear();
      pickFns.clear();
      ikFns.clear();
      for (const ov of overlays) ov.dispose?.();
      overlays.clear();
      for (const m of servoMats) m.dispose();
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
  const pose = DEFAULT_POSE.slice();
  return {
    ready: Promise.resolve(false),
    setLocked: noop, setGripped: noop,
    setPose(p, which = 'live') { if (p && which === 'live') p.forEach((v, i) => { if (v != null) pose[i] = Number(v); }); },
    get pose() { return pose.slice(); },
    limits: null, addOverlay: () => null, setServoGlow: noop,
    get ikParams() { return { ...IK_DEFAULTS }; },
    setIkParams: noop, onIk: () => noop, ikSolve: () => null,
    showGhost: noop, previewKeyframes: () => noop, addTrailPoint: noop, clearTrail: noop,
    setAutoOrbit: noop, resetView: noop, setLeaderPose: noop, showLeader: noop, setFollowerDim: noop, setTrailColor: noop, retint: noop, dispose: noop,
    highlightJoint: noop,
    setArms: noop, onPick: () => noop,
    onDrag: () => noop, cancelDrag: noop, setLimits: noop, setIkHandle: noop, setIkAxes: noop, showIkTarget: noop,
    get dragging() { return false; },
    get ikHandle() { return false; },
    urdfToUser: (i, r) => (i === 5 ? ((r - GRIP_LOWER) / (GRIP_UPPER - GRIP_LOWER)) * 100 : r * 180 / Math.PI),
    get autoOrbit() { return false; },
    userToUrdf: (i, v) => (i === 5 ? GRIP_LOWER + (v / 100) * (GRIP_UPPER - GRIP_LOWER) : v * Math.PI / 180),
  };
}
