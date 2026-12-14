// kinematics.js - the maths of the SO-101 arm, for the Maths tab. Pure functions, no three.js and no
// DOM, so node can test them (server/tests/kinematics.test.mjs). Masses and geometry come from the URDF.
// Frame: base_link, Z up, X forward. Metres, radians, kg, N.m. Vectors are [x, y, z], rotations
// are row-major arrays of 9, a transform is { R, p }.
export const G = 9.80665;
export const W_BEST = 0.017567;       // best sqrt(det(Jv Jv^T)) this arm can reach, m^3/rad^3
export const MAX_REACH = 0.4111;      // furthest the tip gets from the shoulder lift axis, m
const JOINTS = ['shoulder_pan', 'shoulder_lift', 'elbow_flex', 'wrist_flex', 'wrist_roll', 'gripper'];
const TIP_JOINT = 'gripper_frame_joint';
const ROOT = 'base_link';

const add = (a, b) => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const mulV = (R, v) => [dot(R, v), R[3] * v[0] + R[4] * v[1] + R[5] * v[2], R[6] * v[0] + R[7] * v[1] + R[8] * v[2]];
function mulR(A, B) {
  const C = new Array(9);
  for (let r = 0; r < 3; r++) for (let c = 0; c < 3; c++) C[3 * r + c] = A[3 * r] * B[c] + A[3 * r + 1] * B[3 + c] + A[3 * r + 2] * B[6 + c];
  return C;
}
const compose = (T, U) => ({ R: mulR(T.R, U.R), p: add(T.p, mulV(T.R, U.p)) });
/** URDF rpy = fixed-axis roll, pitch, yaw: R = Rz(yaw) Ry(pitch) Rx(roll) (three.js order 'ZYX'). */
function rpyToR([r, p, y]) {
  const cr = Math.cos(r), sr = Math.sin(r), cp = Math.cos(p), sp = Math.sin(p), cy = Math.cos(y), sy = Math.sin(y);
  return [cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr,
    sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr,
    -sp, cp * sr, cp * cr];
}
function axisAngle([x, y, z], q) {
  const c = Math.cos(q), s = Math.sin(q), t = 1 - c;
  return [t * x * x + c, t * x * y - s * z, t * x * z + s * y,
    t * x * y + s * z, t * y * y + c, t * y * z - s * x,
    t * x * z - s * y, t * y * z + s * x, t * z * z + c];
}

/** Attributes of the first <tag ...> in xml ({} when there is none). */
function attrs(xml, tag) {
  const out = {};
  const m = new RegExp('<' + tag + '(?=[ />])[^>]*').exec(xml);
  if (m) for (const a of m[0].matchAll(/([a-z_]+)="([^"]*)"/g)) out[a[1]] = a[2];
  return out;
}
const vec = (s) => (s ? s.trim().split(/\s+/).map(Number) : [0, 0, 0]);

/** URDF text -> { links: {name: {name, mass, com}}, joints: [6, motor order], tip: fixed joint }.
 *  dirs = config.joints[i].dir: a joint with -1 gets its axis flipped, so every angle, speed and
 *  torque here is in the direction the user sees. */
export function parseUrdf(text, dirs = []) {
  // <transmission> blocks hold a second <joint name> without a type: drop them first.
  const xml = text.replace(/<!--[\s\S]*?-->/g, '').replace(/<transmission\b[\s\S]*?<\/transmission>/g, '');
  const links = {}, byName = {};
  for (const [, name, body] of xml.matchAll(/<link\s+name="([^"]+)"\s*>([\s\S]*?)<\/link>/g)) {
    // Only look inside <inertial>: <visual>, and gripper_frame_link itself, have an <origin> too.
    const inertial = /<inertial>([\s\S]*?)<\/inertial>/.exec(body)?.[1] || '';
    links[name] = { name, mass: Number(attrs(inertial, 'mass').value || 0), com: vec(attrs(inertial, 'origin').xyz) };
  }
  for (const [, head, body] of xml.matchAll(/<joint\s([^>]*)>([\s\S]*?)<\/joint>/g)) {
    const a = attrs('<joint ' + head + '>', 'joint'), o = attrs(body, 'origin'), l = attrs(body, 'limit');
    if (!a.type) continue;
    byName[a.name] = {
      name: a.name, type: a.type, parent: attrs(body, 'parent').link, child: attrs(body, 'child').link,
      T: { R: rpyToR(vec(o.rpy)), p: vec(o.xyz) }, axis: vec(attrs(body, 'axis').xyz),
      lower: Number(l.lower ?? 0), upper: Number(l.upper ?? 0),
    };
  }
  const joints = JOINTS.map((n) => byName[n]);       // the file lists them tip first
  const tip = byName[TIP_JOINT];
  if (joints.some((j) => !j) || !tip || !links[ROOT]) throw new Error('URDF: joint or link missing');
  joints.forEach((j, i) => {
    if (dirs[i] !== -1) return;
    j.axis = j.axis.map((v) => -v);
    [j.lower, j.upper] = [-j.upper, -j.lower];
  });
  return { links, joints, tip };
}

/** Degrees added to user units to get the model angle (calibrated middle pose = URDF zero);
 *  twin.js keeps it in step with the selected follower's calibration. */
export const zeroShift = [0, 0, 0, 0, 0, 0];

/** User pose (5 x degrees + gripper % open) -> 6 joint angles in radians. */
export function poseToRad(model, user, shift = zeroShift) {
  return model.joints.map((j, i) => {
    const v = Number(user[i]) || 0;
    if (i < 5) return (v + (shift[i] || 0)) * Math.PI / 180;
    return j.lower + v / 100 * (j.upper - j.lower);
  });
}

/** Forward kinematics. joints[i] = motor i+1: a point on its axis (p) and the axis direction (z).
 *  com[k] = centre of mass of link k; com[i + 1] is the first link that joint i carries. */
export function fk(model, q) {
  const T = { [ROOT]: { R: [1, 0, 0, 0, 1, 0, 0, 0, 1], p: [0, 0, 0] } };
  const L0 = model.links[ROOT];
  const joints = [], com = [{ link: ROOT, mass: L0.mass, p: L0.com.slice() }];
  model.joints.forEach((j, i) => {
    const A = compose(T[j.parent], j.T);
    const B = { R: mulR(A.R, axisAngle(j.axis, q[i] || 0)), p: A.p };
    const L = model.links[j.child];
    T[j.child] = B;
    joints.push({ p: A.p, z: mulV(A.R, j.axis) });
    com.push({ link: L.name, mass: L.mass, p: add(B.p, mulV(B.R, L.com)) });
  });
  return { joints, com, tip: compose(T[model.tip.parent], model.tip.T) };
}

/** Geometric Jacobian, 6 rows (vx vy vz wx wy wz) x 5 columns (motors 1-5): m/rad and rad/rad.
 *  The gripper motor is left out: it moves the jaw, not the tip frame. */
export function jacobian(f) {
  const J = [[], [], [], [], [], []];
  for (let i = 0; i < 5; i++) {
    const { p, z } = f.joints[i], v = cross(z, sub(f.tip.p, p));
    for (let r = 0; r < 3; r++) { J[r][i] = v[r]; J[r + 3][i] = z[r]; }
  }
  return J;
}

/** N.m per kg held at the tip, per motor: the z row of J times g. */
export const payloadArm = (f) => f.joints.map(({ p, z }, i) => (i < 5 ? G * cross(z, sub(f.tip.p, p))[2] : 0));

/** Torque (N.m) each of the 6 motors needs to hold this pose: dU/dq. Negative = pushes toward -q. */
export function gravityTorque(f, payloadKg = 0) {
  const arm = payloadArm(f);
  return f.joints.map(({ p, z }, i) => {
    let t = payloadKg * arm[i];
    for (let k = i + 1; k < f.com.length; k++) t += f.com[k].mass * G * cross(z, sub(f.com[k].p, p))[2];
    return t;
  });
}

/** Largest mass at the tip with |torque| <= limitNm on motors 1-5. { kg, joint }: joint limits it.
 *  kg is 0 when the arm alone is over the limit, Infinity when the tip is straight above every axis. */
export function maxPayload(f, limitNm) {
  const own = gravityTorque(f), arm = payloadArm(f);
  let kg = Infinity, joint = -1;
  for (let i = 0; i < 5; i++) {
    if (Math.abs(own[i]) > limitNm) return { kg: 0, joint: i };
    if (Math.abs(arm[i]) < 1e-9) continue;
    const m = (limitNm - own[i] * Math.sign(arm[i])) / Math.abs(arm[i]);   // also right when it first unloads
    if (m < kg) { kg = m; joint = i; }
  }
  return { kg, joint };
}

/** Eigenvalues (largest first) and unit eigenvectors of a symmetric 3x3 (9-array), cyclic Jacobi. */
export function eigSym3(S) {
  const a = S.slice(), V = [1, 0, 0, 0, 1, 0, 0, 0, 1];
  for (let sweep = 0; sweep < 12; sweep++) {
    const off = a[1] * a[1] + a[2] * a[2] + a[5] * a[5];
    if (off <= 1e-30 * (a[0] * a[0] + a[4] * a[4] + a[8] * a[8])) break;
    for (const [p, q] of [[0, 1], [0, 2], [1, 2]]) {
      const g = a[3 * p + q];
      if (g === 0) continue;
      const th = (a[4 * q] - a[4 * p]) / (2 * g);
      const t = (th < 0 ? -1 : 1) / (Math.abs(th) + Math.sqrt(th * th + 1));
      const c = 1 / Math.sqrt(t * t + 1), s = t * c;
      const turn = (m, i, j) => { const x = m[i], y = m[j]; m[i] = c * x - s * y; m[j] = s * x + c * y; };
      for (let k = 0; k < 3; k++) turn(a, 3 * k + p, 3 * k + q);
      for (let k = 0; k < 3; k++) turn(a, 3 * p + k, 3 * q + k);
      for (let k = 0; k < 3; k++) turn(V, 3 * k + p, 3 * k + q);
    }
  }
  const order = [0, 1, 2].sort((i, j) => a[4 * j] - a[4 * i]);
  return { values: order.map((i) => a[4 * i]), vectors: order.map((i) => [V[i], V[3 + i], V[6 + i]]) };
}

/** Position-only manipulability from the top 3 rows of J (m/rad).
 *  sv = singular values, axes = matching directions as a right-handed frame (the ellipsoid). */
export function manipulability(J) {
  const S = new Array(9).fill(0);
  for (let r = 0; r < 3; r++) for (let c = 0; c < 3; c++) for (let k = 0; k < 5; k++) S[3 * r + c] += J[r][k] * J[c][k];
  const { values, vectors: axes } = eigSym3(S);
  const sv = values.map((v) => Math.sqrt(Math.max(0, v)));        // rounding can give -1e-18
  if (dot(cross(axes[0], axes[1]), axes[2]) < 0) axes[2] = axes[2].map((v) => -v);
  const w = sv[0] * sv[1] * sv[2];
  return { sv, axes, w, pct: Math.min(100, 100 * w / W_BEST), cond: sv[2] > 1e-9 ? sv[0] / sv[2] : Infinity };
}

/** Where the gripper points: heading and elevation of its approach axis (tip z), twist about it. Radians.
 *  Not the rpy of the tip frame: that one is in gimbal lock whenever the gripper is level. */
export function pointing(R) {
  const z = [R[2], R[5], R[8]], el = Math.asin(Math.max(-1, Math.min(1, z[2])));
  if (Math.hypot(z[0], z[1]) < 1e-3) return { heading: Math.atan2(-R[1], R[4]), elevation: el, twist: 0 };
  return { heading: Math.atan2(z[1], z[0]), elevation: el, twist: Math.atan2(R[7], -R[6]) };
}

// ---------------- settings of the IK solver in twin.js ----------------
export const IK_DEFAULTS = Object.freeze({ lambda: 0.05, maxIter: 40, tolMm: 0.5, maxStepDeg: 8 });
export const IK_STOPS = {              // slider stops (the slider value is the index)
  lambda: [0.02, 0.03, 0.05, 0.07, 0.1, 0.15, 0.2, 0.3, 0.5],
  maxIter: [2, 4, 6, 10, 16, 24, 40, 60, 100],
  tolMm: [0.1, 0.2, 0.5, 1, 2, 5, 10],
  maxStepDeg: [1, 2, 3, 4, 6, 8, 10, 12, 15, 20],
};
/** Safe bounds. maxIter stays EVEN: out of reach the solver bounces between two poses maxStepDeg
 *  apart, and an odd count would send the other one on every pointer event (the arm shakes). */
export function cleanIkParams(p = {}) {
  const out = {};
  for (const k of Object.keys(IK_DEFAULTS)) {
    const s = IK_STOPS[k], v = p[k] == null ? NaN : Number(p[k]);
    out[k] = Number.isFinite(v) ? Math.max(s[0], Math.min(s[s.length - 1], v)) : IK_DEFAULTS[k];
  }
  out.maxIter = 2 * Math.round(out.maxIter / 2);
  return out;
}
