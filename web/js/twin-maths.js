// twin-maths.js - what the Maths tab draws on the 3D arm: motor axes, the freedom ellipsoid, centres
// of mass, the what-if load, glowing motors and the steps of the IK solver.
//
// createMathsOverlay() -> an overlay for twin.addOverlay() plus set({...}) to choose what it shows.
// Everything is in the arm's base frame (metres, Z up) and recomputed from the pose the robot is
// drawn in, in the same frame, so the drawing never lags behind the arm. Lines, dots and badges are
// sized in screen pixels: the 3D view can be under 300 px tall.

import * as THREE from 'three';
import { fk, jacobian, manipulability, poseToRad } from './kinematics.js';

const ELLIPSOID_M = 0.18;     // half-length (m) per singular value (m/rad)
const ARROW_RAD = 0.25;       // the tip arrow shows this much turning of the selected motor
const NEAR_SINGULAR = 0.025;  // m/rad, same as the warning in the panel
const AMBER = new THREE.Color('#d9a03f');
const RED = new THREE.Color('#e5534b');
const BLUE = '#3d82ec';
const Y = new THREE.Vector3(0, 1, 0);

/** Share of a motor's strength -> [colour, 0..1 brightness], like metal getting hot. */
export function heat(share) {
  if (!(share >= 0.05)) return ['#000000', 0];
  const c = AMBER.clone().lerp(RED, Math.max(0, Math.min(1, (share - 0.5) / 0.3)));
  return [`#${c.getHexString()}`, Math.min(1, 0.15 + 0.6 * Math.min(1, (share - 0.05) / 0.45) + 0.25 * Math.max(0, Math.min(1, (share - 0.5) / 0.3)))];
}

function canvasTexture(w, hgt, draw) {
  const cv = document.createElement('canvas');
  cv.width = w; cv.height = hgt;
  draw(cv.getContext('2d'), w, hgt);
  const t = new THREE.CanvasTexture(cv);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
}
const FONT = '"Segoe UI", system-ui, sans-serif';
const badgeTexture = (n, color) => canvasTexture(64, 64, (g) => {
  g.beginPath(); g.arc(32, 32, 27, 0, 7); g.fillStyle = 'rgba(16,17,20,.88)'; g.fill();
  g.lineWidth = 5; g.strokeStyle = color; g.stroke();
  g.fillStyle = '#fff'; g.font = `700 34px ${FONT}`; g.textAlign = 'center'; g.textBaseline = 'middle';
  g.fillText(String(n), 32, 34);
});
/** The engineers' centre of mass sign: a disc in black and white quarters. */
const massTexture = () => canvasTexture(64, 64, (g) => {
  for (let k = 0; k < 4; k++) {
    g.beginPath(); g.moveTo(32, 32); g.arc(32, 32, 27, k * Math.PI / 2, (k + 1) * Math.PI / 2); g.closePath();
    g.fillStyle = k % 2 ? '#f3f3f5' : '#101114'; g.fill();
  }
  g.beginPath(); g.arc(32, 32, 27, 0, 7); g.lineWidth = 5; g.strokeStyle = '#f3f3f5'; g.stroke();
});
const glowTexture = () => canvasTexture(64, 64, (g) => {
  const r = g.createRadialGradient(32, 32, 0, 32, 32, 32);
  r.addColorStop(0, 'rgba(255,255,255,1)'); r.addColorStop(0.35, 'rgba(255,255,255,.55)'); r.addColorStop(1, 'rgba(255,255,255,0)');
  g.fillStyle = r; g.fillRect(0, 0, 64, 64);
});
const dotTexture = () => canvasTexture(32, 32, (g) => { g.beginPath(); g.arc(16, 16, 14, 0, 7); g.fillStyle = '#fff'; g.fill(); });

export function createMathsOverlay() {
  const group = new THREE.Group();
  group.visible = false;
  const show = { model: null, colors: [], layers: new Set(), selected: 0, tip: false, load: 0, strain: null, ik: null };

  // ---------- parts ----------
  const geo = {
    rod: new THREE.CylinderGeometry(1, 1, 1, 10),
    cone: new THREE.ConeGeometry(1, 1, 16),
    ball: new THREE.SphereGeometry(1, 40, 24),
    turn: new THREE.TorusGeometry(1, 0.085, 8, 40, Math.PI * 1.5),
  };
  const tex = { mass: massTexture(), glow: glowTexture(), dot: dotTexture() };
  const basic = (opacity, depthTest) => new THREE.MeshBasicMaterial({ transparent: true, opacity, depthTest, depthWrite: false, toneMapped: false });
  /** A solid that also shines faintly through the parts in front of it. */
  function solid(geometry, opacity = 1) {
    const o = new THREE.Group();
    o.front = new THREE.Mesh(geometry, basic(opacity, true));
    o.back = new THREE.Mesh(geometry, basic(opacity * 0.3, false));
    o.front.renderOrder = 12; o.back.renderOrder = 11;
    o.add(o.front, o.back);
    o.paint = (color, k = 1) => {
      for (const m of [o.front, o.back]) m.material.color.set(color);
      o.front.material.opacity = opacity * k; o.back.material.opacity = opacity * k * 0.3;
    };
    return o;
  }
  function sprite(map, opts = {}) {
    const s = new THREE.Sprite(new THREE.SpriteMaterial({ map, transparent: true, depthTest: false, depthWrite: false, toneMapped: false, ...opts }));
    s.renderOrder = 14;
    return s;
  }
  const va = new THREE.Vector3(), vb = new THREE.Vector3(), vd = new THREE.Vector3();
  const v3 = (p, out) => out.set(p[0], p[1], p[2]);
  /** Stretch a rod (or cone) from a to b. */
  function span(o, a, b, radius) {
    v3(a, va); v3(b, vb);
    vd.subVectors(vb, va);
    const len = vd.length();
    o.visible = len > 1e-5;
    if (!o.visible) return;
    o.position.addVectors(va, vb).multiplyScalar(0.5);
    o.quaternion.setFromUnitVectors(Y, vd.divideScalar(len));
    o.scale.set(radius, len, radius);
  }
  const along = (p, d, s) => [p[0] + d[0] * s, p[1] + d[1] * s, p[2] + d[2] * s];
  const layer = () => { const g = new THREE.Group(); g.visible = false; group.add(g); return g; };

  const axes = layer();
  const axis = Array.from({ length: 6 }, () => { const a = { rod: solid(geo.rod), badge: sprite(null) }; axes.add(a.rod, a.badge); return a; });
  const turn = solid(geo.turn), turnHead = solid(geo.cone);
  axes.add(turn, turnHead);

  const ell = layer();
  const ellBody = new THREE.Group();
  ellBody.matrixAutoUpdate = false;
  const ellFill = new THREE.Mesh(geo.ball, basic(0.07, false));
  ellFill.renderOrder = 11;
  const ringMat = new THREE.LineBasicMaterial({ transparent: true, opacity: 0.75, depthTest: false, depthWrite: false, toneMapped: false });
  const ringGeo = new THREE.BufferGeometry().setFromPoints(Array.from({ length: 72 }, (_, k) => new THREE.Vector3(Math.cos(k / 36 * Math.PI), Math.sin(k / 36 * Math.PI), 0)));
  for (const r of [[0, 0], [Math.PI / 2, 0], [0, Math.PI / 2]]) {
    const ring = new THREE.LineLoop(ringGeo, ringMat);
    ring.rotation.set(r[0], r[1], 0);
    ring.renderOrder = 12;
    ellBody.add(ring);
  }
  ellBody.add(ellFill);
  ell.add(ellBody);

  const mass = layer();
  const masses = Array.from({ length: 7 }, () => { const s = sprite(tex.mass); mass.add(s); return s; });
  const whole = sprite(tex.mass), plumb = solid(geo.rod, 0.8);
  mass.add(whole, plumb);

  const strain = layer();
  const glows = Array.from({ length: 6 }, () => {
    const s = sprite(tex.glow, { blending: THREE.AdditiveBlending });
    s.renderOrder = 11;
    strain.add(s);
    return s;
  });

  const tip = layer();
  const tipRod = solid(geo.rod), tipHead = solid(geo.cone), lever = solid(geo.rod, 0.5);
  tip.add(tipRod, tipHead, lever);

  const load = layer();
  const ball = new THREE.Mesh(geo.ball, basic(0.3, false));
  ball.material.color.set(BLUE);
  ball.renderOrder = 11;
  const pull = solid(geo.rod), pullHead = solid(geo.cone);
  const label = sprite(null);
  let labelText = '';
  load.add(ball, pull, pullHead, label);

  const ik = layer();
  const MAX_DOTS = 102;
  const dots = new THREE.BufferGeometry();
  dots.setAttribute('position', new THREE.BufferAttribute(new Float32Array(MAX_DOTS * 3), 3));
  dots.setAttribute('color', new THREE.BufferAttribute(new Float32Array(MAX_DOTS * 3), 3));
  const points = new THREE.Points(dots, new THREE.PointsMaterial({ map: tex.dot, size: 7 * Math.min(window.devicePixelRatio || 1, 2), sizeAttenuation: false, vertexColors: true, transparent: true, depthTest: false, depthWrite: false, toneMapped: false }));
  const path = new THREE.Line(dots, new THREE.LineBasicMaterial({ vertexColors: true, transparent: true, opacity: 0.8, depthTest: false, depthWrite: false, toneMapped: false }));
  points.frustumCulled = path.frustumCulled = false;
  points.renderOrder = 14; path.renderOrder = 13;
  const goal = sprite(canvasTexture(64, 64, (g) => { g.beginPath(); g.arc(32, 32, 24, 0, 7); g.lineWidth = 7; g.strokeStyle = '#fff'; g.stroke(); }));
  ik.add(points, path, goal);

  // ---------- what to show ----------
  function set(next) {
    const recolor = next.colors && next.colors.join() !== show.colors.join();
    Object.assign(show, next);
    if (recolor) {
      axis.forEach((a, i) => {
        a.badge.material.map?.dispose();
        a.badge.material.map = badgeTexture(i + 1, show.colors[i]);
        a.badge.material.needsUpdate = true;
      });
    }
    if ('ik' in next && show.ik) {
      const tr = show.ik.trace.slice(0, MAX_DOTS), from = new THREE.Color('#a0a4ac'), to = new THREE.Color(BLUE), c = new THREE.Color();
      tr.forEach((s, k) => {
        dots.attributes.position.setXYZ(k, ...s.p);
        c.copy(from).lerp(to, tr.length > 1 ? k / (tr.length - 1) : 1);
        dots.attributes.color.setXYZ(k, c.r, c.g, c.b);
      });
      dots.setDrawRange(0, tr.length);
      dots.attributes.position.needsUpdate = dots.attributes.color.needsUpdate = true;
      goal.position.set(...show.ik.target);
    }
    const has = (k) => show.layers.has(k);
    axes.visible = has('axes'); ell.visible = has('ellipsoid'); mass.visible = has('mass');
    strain.visible = has('strain') && !!show.strain;
    tip.visible = show.tip && show.selected < 5;
    load.visible = show.load > 0;
    ik.visible = !!show.ik;
  }

  // ---------- every frame ----------
  const basis = [new THREE.Vector3(), new THREE.Vector3(), new THREE.Vector3()];
  const tmp = new THREE.Vector3(), eye = new THREE.Vector3();
  /** Which end of an axis carries its number and arrow: the one nearer the camera (upright: the top). */
  const side = (p, z) => ((Math.abs(z[2]) > 0.9 ? z[2] : (eye.x - p[0]) * z[0] + (eye.y - p[1]) * z[1] + (eye.z - p[2]) * z[2]) < 0 ? -1 : 1);
  function update(pose, view) {
    if (!show.model) return;
    group.worldToLocal(eye.copy(view.eye));
    const f = fk(show.model, poseToRad(show.model, pose));
    const J = jacobian(f);
    const at = f.tip.p;
    const px = (p) => view.mPerPx(group.localToWorld(v3(p, tmp)));   // m per screen pixel there
    const color = (i) => show.colors[i] || '#ffffff';

    if (axes.visible) {
      f.joints.forEach(({ p, z }, i) => {
        const on = i === show.selected, half = on ? 0.06 : 0.042, u = px(p), a = axis[i], s = side(p, z);
        span(a.rod, along(p, z, -half), along(p, z, half), (on ? 1.5 : 1) * u);
        a.rod.paint(color(i), on ? 1 : 0.6);
        a.badge.position.set(...along(p, z, s * (half + 9 * u)));
        a.badge.scale.setScalar((on ? 20 : 15) * u);
        a.badge.material.opacity = on ? 1 : 0.75;
      });
      // the selected motor's positive direction: an arrow around its axis
      const { p, z } = f.joints[show.selected], c = along(p, z, side(p, z) * 0.045), r = 0.02;
      turn.position.set(...c);
      turn.quaternion.setFromUnitVectors(tmp.set(0, 0, 1), v3(z, vd));
      turn.scale.setScalar(r);
      turn.paint(color(show.selected));
      vb.set(0, -r, 0).applyQuaternion(turn.quaternion);          // the torus ends at 270 degrees,
      va.set(1, 0, 0).applyQuaternion(turn.quaternion);           // running toward local +x there
      const e = [c[0] + vb.x, c[1] + vb.y, c[2] + vb.z], dir = [va.x, va.y, va.z];
      span(turnHead, e, along(e, dir, 0.012), 0.0055);
      turnHead.paint(color(show.selected));
    }

    if (ell.visible) {
      const { sv, axes: ax } = manipulability(J);
      basis.forEach((b, k) => v3(ax[k], b).multiplyScalar(Math.max(0.002, sv[k] * ELLIPSOID_M)));
      ellBody.matrix.makeBasis(...basis).setPosition(...at);
      ellBody.matrixWorldNeedsUpdate = true;
      const c = sv[2] < NEAR_SINGULAR ? AMBER : '#ffffff';
      ringMat.color.set(c); ellFill.material.color.set(c);
    }

    if (mass.visible) {
      let m = 0; const c = [0, 0, 0];
      f.com.forEach((k, i) => {
        masses[i].position.set(...k.p);
        masses[i].scale.setScalar(11 * px(k.p));
        m += k.mass; for (let a = 0; a < 3; a++) c[a] += k.mass * k.p[a];
      });
      if (show.load > 0) { m += show.load; for (let a = 0; a < 3; a++) c[a] += show.load * at[a]; }
      for (let a = 0; a < 3; a++) c[a] /= m;
      whole.position.set(...c);
      whole.scale.setScalar(21 * px(c));
      span(plumb, c, [c[0], c[1], 0.001], px(c));
      plumb.paint('#f3f3f5');
    }

    if (strain.visible) {
      f.joints.forEach(({ p }, i) => {
        const [c, k] = heat(show.strain[i]);
        glows[i].visible = k > 0;
        glows[i].position.set(...p);
        glows[i].scale.setScalar(0.05 + 0.05 * k);
        glows[i].material.color.set(c);
        glows[i].material.opacity = 0.65 * k;
      });
    }

    if (tip.visible) {
      const i = show.selected, v = [J[0][i], J[1][i], J[2][i]], n = Math.hypot(...v), u = px(at);
      span(lever, f.joints[i].p, at, 0.6 * u);
      lever.paint(color(i));
      const len = n * ARROW_RAD, big = len > 0.006;
      tipRod.visible = tipHead.visible = big;
      if (big) {
        const d = v.map((x) => x / n), a = along(at, d, 0.016), b = along(a, d, len), head = Math.min(0.014, 9 * u);
        span(tipRod, a, b, 1.6 * u); span(tipHead, b, along(b, d, head), head * 0.42);
        tipRod.paint(color(i)); tipHead.paint(color(i));
      }
    }

    if (load.visible) {
      const r = 0.028 * Math.cbrt(show.load / 0.25), u = px(at), low = at[2] - r, end = Math.max(0.002, low - 0.02 - 0.06 * show.load);
      ball.position.set(...at);
      ball.scale.setScalar(r);
      const down = low - end > 0.012;
      pull.visible = pullHead.visible = down;
      if (down) {
        span(pull, [at[0], at[1], low], [at[0], at[1], end + 0.01], 1.4 * u);
        span(pullHead, [at[0], at[1], end + 0.01], [at[0], at[1], end], 0.004);
        pull.paint(BLUE); pullHead.paint(BLUE);
      }
      const text = `${Math.round(show.load * 1000)} g`;
      if (text !== labelText) {
        labelText = text;
        label.material.map?.dispose();
        label.material.map = canvasTexture(192, 64, (g) => {
          g.font = `650 40px ${FONT}`; g.textAlign = 'center'; g.textBaseline = 'middle';
          g.lineWidth = 8; g.lineJoin = 'round'; g.strokeStyle = 'rgba(12,13,15,.85)'; g.strokeText(text, 96, 34);
          g.fillStyle = '#fff'; g.fillText(text, 96, 34);
        });
        label.material.needsUpdate = true;
      }
      label.position.set(at[0], at[1], at[2] + r + 10 * u);
      label.scale.set(60 * u, 20 * u, 1);
    }

    if (ik.visible) goal.scale.setScalar(18 * px(show.ik.target));
  }

  function dispose() {
    group.traverse((o) => { if (o.material) { o.material.map?.dispose(); o.material.dispose(); } });
    for (const g of [...Object.values(geo), ringGeo, dots]) g.dispose();
    for (const t of Object.values(tex)) t.dispose();
  }

  return { group, set, update, dispose };
}
