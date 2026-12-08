// Tests of the Maths tab's pure modules (web/js/kinematics.js, web/js/servo-model.js).
// Run by test_maths_js.py, or: node --test server/tests/kinematics.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const root = new URL('../../', import.meta.url);
const read = (p) => readFileSync(new URL(p, root), 'utf8');
// Imported as data: URLs so that any node version treats the .js files as ES modules.
const load = (p) => import(`data:text/javascript;base64,${Buffer.from(read(p)).toString('base64')}`);
const K = await load('web/js/kinematics.js');
const S = await load('web/js/servo-model.js');
const URDF = read('web/vendor/so101/so101_new_calib.urdf');
const model = K.parseUrdf(URDF);

const near = (a, b, tol, msg) => {
  assert.equal(a.length, b.length, msg);
  a.forEach((v, i) => assert.ok(Math.abs(v - b[i]) <= tol, `${msg || ''}[${i}] ${v} != ${b[i]}`));
};
const at = (user, m = model) => K.fk(m, K.poseToRad(m, user));
const POSES = {
  zero: [0, 0, 0, 0, 0, 30], ready: [0, -15, 15, 0, 0, 30], rest: [4, -70, 88, 36, 0, 5], mixed: [30, 20, -40, 25, -60, 60],
};
// repeatable "random" poses inside the arm's ranges
let seed = 7;
const rnd = () => { seed = (seed * 1103515245 + 12345) % 2147483648; return seed / 2147483648; };
const RANGE = [117, 76, 95, 64, 170];
const randomPose = () => [...RANGE.map((r) => (2 * rnd() - 1) * r), 100 * rnd()];

test('the URDF gives six motors in order, the tip and the whole mass', () => {
  assert.deepEqual(model.joints.map((j) => j.name), ['shoulder_pan', 'shoulder_lift', 'elbow_flex', 'wrist_flex', 'wrist_roll', 'gripper']);
  const kg = Object.values(model.links).reduce((s, l) => s + l.mass, 0);
  near([kg], [0.632], 1e-3, 'mass');
  assert.throws(() => K.parseUrdf('<robot/>'), /URDF/);
});

test('tip position at known poses', () => {
  near(at(POSES.zero).tip.p, [0.391361, -0.000009, 0.226470], 2e-6, 'zero');
  near(at(POSES.ready).tip.p, [0.361272, -0.000009, 0.229881], 2e-6, 'ready');
  near(at(POSES.rest).tip.p, [0.189765, -0.010564, 0.011210], 2e-6, 'rest');
  near(at(POSES.mixed).tip.p, [0.369990, -0.183398, 0.246161], 2e-6, 'mixed');
});

test('the Jacobian is the derivative of the pose (position and rotation)', () => {
  const h = 1e-6;
  for (let n = 0; n < 40; n++) {
    const q = K.poseToRad(model, randomPose());
    const J = K.jacobian(K.fk(model, q));
    assert.equal(J.length, 6); assert.equal(J[0].length, 5);
    for (let i = 0; i < 5; i++) {
      const a = q.slice(), b = q.slice(); a[i] += h; b[i] -= h;
      const A = K.fk(model, a).tip, B = K.fk(model, b).tip, M = K.fk(model, q).tip.R;
      near([0, 1, 2].map((r) => J[r][i]), A.p.map((v, r) => (v - B.p[r]) / (2 * h)), 1e-8, 'Jv');
      const D = A.R.map((v, k) => (v - B.R[k]) / (2 * h));              // dR/dq = [w]x R
      const W = (r, c) => D[3 * r] * M[3 * c] + D[3 * r + 1] * M[3 * c + 1] + D[3 * r + 2] * M[3 * c + 2];
      near([3, 4, 5].map((r) => J[r][i]), [W(2, 1), W(0, 2), W(1, 0)], 1e-8, 'Jw');
    }
  }
});

test('holding torque is the gradient of the potential energy, with and without a load', () => {
  const U = (q, kg) => { const f = K.fk(model, q); return K.G * (f.com.reduce((s, c) => s + c.mass * c.p[2], 0) + kg * f.tip.p[2]); };
  for (let n = 0; n < 40; n++) {
    const q = K.poseToRad(model, randomPose()), kg = n % 2 ? 0.3 : 0, h = 1e-5;
    const want = q.map((_, i) => { const a = q.slice(), b = q.slice(); a[i] += h; b[i] -= h; return (U(a, kg) - U(b, kg)) / (2 * h); });
    near(K.gravityTorque(K.fk(model, q), kg), want, 1e-7, 'tau');
  }
});

// The same table as HOLD in test_telemetry.py: the simulator's holding load follows this model.
test('holding torque at the poses the simulator is checked against', () => {
  const tau = (p) => K.gravityTorque(at(p)).slice(1, 4);
  near(tau([0, 0, 0, 0, 0, 30]), [-0.5382, -0.4523, -0.1168], 6e-5);
  near(tau([0, -15, 15, 0, 0, 30]), [-0.4312, -0.4523, -0.1168], 6e-5);
  near(tau([0, 70, -70, -5, 0, 30]), [-0.8587, -0.4515, -0.1160], 6e-5);
  near(tau([0, 76.03, -73.83, -5.05, 0, 30]), [-0.8631, -0.4522, -0.1165], 6e-5);   // full reach
});

test('a joint with dir -1 is described in the direction the user sees', () => {
  const flipped = K.parseUrdf(URDF, [1, -1, 1, 1, 1, -1]);
  const p = POSES.mixed, m = [p[0], -p[1], p[2], p[3], p[4], 100 - p[5]];
  const a = at(p), b = at(m, flipped);
  near(a.tip.p, b.tip.p, 1e-12, 'tip');
  near(a.com.flatMap((c) => c.p), b.com.flatMap((c) => c.p), 1e-12, 'com');
  const sign = [1, -1, 1, 1, 1, -1];
  near(K.gravityTorque(b), K.gravityTorque(a).map((v, i) => v * sign[i]), 1e-12, 'tau');
  for (const i of [1, 5]) near(b.joints[i].z, a.joints[i].z.map((v) => -v), 1e-12, `axis ${i}`);
  near(K.jacobian(b)[2], K.jacobian(a)[2].map((v, i) => v * sign[i]), 1e-12, 'J');
});

test('largest load: at the limit exactly one motor is at its limit, also when the load first helps', () => {
  for (let n = 0; n < 200; n++) {
    const f = at(randomPose());
    for (const limit of [0.981, 2.3536]) {
      const { kg, joint } = K.maxPayload(f, limit);
      if (kg === 0 || kg === Infinity) continue;
      const t = K.gravityTorque(f, kg).slice(0, 5).map(Math.abs);
      near([Math.max(...t)], [limit], 1e-9, 'limit');
      near([t[joint]], [limit], 1e-9, 'joint');
    }
  }
  near([K.maxPayload(at(POSES.ready), 0.981).kg, K.maxPayload(at(POSES.ready), 2.3536).kg], [0.183295, 0.659165], 2e-6);
  assert.equal(K.maxPayload(at(POSES.zero), 0.1).kg, 0);      // the arm alone is too heavy for that
});

test('eigenvalues and axes of a symmetric matrix', () => {
  const A = [4, 1, -2, 1, 3, 0.5, -2, 0.5, 5];
  const { values, vectors } = K.eigSym3(A);
  assert.ok(values[0] >= values[1] && values[1] >= values[2]);
  vectors.forEach((v, k) => near([0, 1, 2].map((r) => A[3 * r] * v[0] + A[3 * r + 1] * v[1] + A[3 * r + 2] * v[2]), v.map((x) => x * values[k]), 1e-12));
  assert.deepEqual(K.eigSym3([0, 0, 0, 0, 0, 0, 0, 0, 0]).values, [0, 0, 0]);
});

test('freedom to move', () => {
  const m = (p) => K.manipulability(K.jacobian(at(p)));
  near([m(POSES.zero).w, m(POSES.ready).w, m(POSES.rest).w], [0.013685986, 0.012823782, 0.002411249], 1e-8);
  near(m(POSES.ready).sv, [0.449706, 0.322534, 0.088412], 2e-6);
  assert.ok(m([0, 76.03, -73.83, -5.05, 0, 30]).pct < 0.1);    // stretched out: singular
  near([m([0, 36.4, -50.3, 61, -178.8, 30]).w], [K.W_BEST], 2e-6, 'best');
  const ax = m(POSES.mixed).axes;                              // right-handed, so the 3D mesh is not inside out
  const c = [ax[0][1] * ax[1][2] - ax[0][2] * ax[1][1], ax[0][2] * ax[1][0] - ax[0][0] * ax[1][2], ax[0][0] * ax[1][1] - ax[0][1] * ax[1][0]];
  near(c, ax[2], 1e-12);
  let best = 0, reach = 0;
  for (let n = 0; n < 20000; n++) {
    const f = at(randomPose());
    best = Math.max(best, K.manipulability(K.jacobian(f)).w);
    reach = Math.max(reach, Math.hypot(...f.tip.p.map((v, i) => v - f.joints[1].p[i])));
  }
  assert.ok(best <= K.W_BEST * 1.0001 && best > K.W_BEST * 0.95, `best ${best}`);
  assert.ok(reach <= K.MAX_REACH + 2e-4 && reach > K.MAX_REACH * 0.98, `reach ${reach}`);
});

test('where the gripper points', () => {
  const deg = (p) => { const o = K.pointing(at(p).tip.R); return [o.heading, o.elevation, o.twist].map((v) => v * 180 / Math.PI); };
  near(deg(POSES.ready), [0.001, 0.001, 2.789], 2e-3);
  near(deg(POSES.mixed), [-30, -5, 62.789], 2e-3);
  assert.ok(deg([0, 0, 0, 90, 0, 30]).every(Number.isFinite));      // straight down
});

test('IK settings are kept inside safe bounds and the step count stays even', () => {
  assert.deepEqual(K.cleanIkParams(), { ...K.IK_DEFAULTS });
  assert.deepEqual(K.cleanIkParams({ lambda: 'x', maxIter: null, tolMm: NaN }), { ...K.IK_DEFAULTS });
  assert.deepEqual(K.cleanIkParams({ lambda: 0, maxIter: 0, tolMm: 0, maxStepDeg: 0 }), { lambda: 0.02, maxIter: 2, tolMm: 0.1, maxStepDeg: 1 });
  assert.deepEqual(K.cleanIkParams({ lambda: 9, maxIter: 9999, tolMm: 99, maxStepDeg: 99 }), { lambda: 0.5, maxIter: 100, tolMm: 10, maxStepDeg: 20 });
  for (let i = 1; i < 120; i++) assert.equal(K.cleanIkParams({ maxIter: i }).maxIter % 2, 0);
  for (const [k, stops] of Object.entries(K.IK_STOPS)) assert.ok(stops.includes(K.IK_DEFAULTS[k]), k);
});

test('servo readings: torque, power and missing data', () => {
  const j = { raw: 2048, warn: null, current_ma: -500, load: -18.5, volt: 12, temp: 31 };
  const r = S.readJoint(j);
  near([r.torque, r.amps, r.watts], [0.5395, 0.5, 12 * (0.185 * 0.5 + 0.03)], 1e-9);
  for (const bad of [null, { ...j, raw: null }, { ...j, warn: 'comm' }, { ...j, current_ma: null }, { ...j, volt: 0 }]) assert.equal(S.readJoint(bad), null);
  const arm = S.readArm(Array(6).fill(r));
  near([arm.watts, arm.volt, arm.amps], [6 * r.watts, 12, 6 * r.watts / 12], 1e-9);
  assert.equal(S.readArm([r, r, r, r, r, null]), null);       // no total with a motor missing
});

test('strain words and limits', () => {
  assert.deepEqual([0, 0.1, 0.4, 0.6, 0.8, 2, Infinity].map((v) => S.strainWord(v).word), ['Resting', 'Easy', 'Working', 'Hard', 'Too much', 'Too much', 'Too much']);
  near([S.stallNm(0, 12), S.stallNm(0, 0), S.stallNm(5, 12), S.stallNm(1, 6)], [2.942, 2.942, 1.471, 1.471], 1e-9);
  assert.deepEqual(['HOLDING', 'RELAXED', 'FAULT', 'ABSENT', 'NEEDS_SETUP'].map((state) => S.isLive({ state })), [true, true, false, false, false]);
  assert.equal(S.isLive(null), false);
  assert.equal(S.isLive({ state: 'ABSENT', program: { driving: true } }), true);
  assert.equal(S.isLive({ state: 'ABSENT', program: { driving: false } }), false);
});
