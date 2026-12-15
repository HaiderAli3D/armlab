// maths-modules.js - the instruments of the Maths console (see maths.js).
//
// Each maker takes m (shared state) and returns { el, render(d) }; d is the numbers of one moment
// (derive() in maths.js). Nodes are built once and only their text and transforms change.
//   strips   six motor channels, added to the joint cards of the inspector (joints.js)
//   gauges   the dials over the 3D view
//   LEFT     Jacobian, freedom, tip and its matrix
//   DECK     master switches, power, pretend load, IK
// "?" on an instrument opens its explanation in one shared sheet over the 3D view (m.explain).

import { h } from './icons.js';
import { G, IK_DEFAULTS, IK_STOPS, MAX_REACH, fk, maxPayload, poseToRad } from './kinematics.js';
import { SERVO, SHORT_SHARE, stallNm, strainWord } from './servo-model.js';
import { ensureArmed } from './tricks.js';

const DEG = Math.PI / 180;
const ARM = [0, 1, 2, 3, 4];          // the motors that move the tip
const ALL = [0, 1, 2, 3, 4, 5];
const NONE = '--';
const NEAR_SINGULAR = 0.025;          // m/rad, as in twin-maths.js

// ---------------------------------------------------------------- small helpers
/** Number with a real minus sign and no "-0.00"; -- when there is none. */
function fmt(v, digits = 2) {
  if (v == null || !Number.isFinite(v)) return NONE;
  const s = Math.abs(v).toFixed(digits);
  return v < 0 && Number(s) !== 0 ? `−${s}` : s;
}
const put = (node, text) => { if (node.textContent !== text) node.textContent = text; };
const clamp01 = (v) => Math.max(0, Math.min(1, v));
const scaleX = (node, v) => { node.style.transform = `scaleX(${clamp01(v).toFixed(4)})`; };
const num = (i) => h('span.m-mth-num', { style: { '--jc': `var(--j${i + 1})` }, 'aria-hidden': 'true' }, i + 1);
const mono = (cls = '') => h(`span.m-mth-v${cls}`, {}, NONE);

/** The "?" that opens an explanation. how = [plain meaning, paragraph | equation, ...] */
const helpButton = (m, title, how) => h('button.m-mth-q', {
  type: 'button', title: how[0], 'aria-label': `Explain "${title}"`, 'aria-expanded': 'false',
  onclick: (e) => m.explain(title, how.map((t) => (t.eq ? h('div.m-mth-eqrow', { html: t.eq }) : h('p', {}, t))), e.currentTarget),
}, '?');
/** One instrument: title, an equation where there is room for it, "?", content. */
function unit(m, cls, title, how, { face = null, head = [] } = {}, ...body) {
  return h(`section.m-mth-mod.${cls}`, { 'aria-label': title },
    h('div.m-mth-head', {}, h('h3', { title: how[0] }, title), face ? h('div.m-mth-eqrow.is-head', { html: face.eq }) : null, ...head, helpButton(m, title, how)),
    h('div.m-mth-body', {}, ...body));
}

const SVG = 'http://www.w3.org/2000/svg';
function svg(tag, attrs = {}) {
  const e = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  return e;
}
const setAttrs = (e, attrs) => { for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v); };
/** A drawing area that knows its size in px and redraws when that changes. */
function plot(label, draw) {
  const s = svg('svg', { role: 'img', 'aria-label': label });
  const box = h('div.m-mth-plot', {}, s);
  const p = { box, svg: s, w: 0, h: 0 };
  new ResizeObserver(() => {
    p.w = box.clientWidth; p.h = box.clientHeight;
    s.setAttribute('viewBox', `0 0 ${p.w || 1} ${p.h || 1}`);
    if (p.w) draw();
  }).observe(box);
  return p;
}

// Equations are native MathML. Vectors and matrices are bold letters.
const eq = (body) => ({ eq: `<math>${body}</math>` });
const mi = (s) => `<mi>${s}</mi>`;
const mo = (s) => `<mo>${s}</mo>`;
const mn = (s) => `<mn>${s}</mn>`;
const mt = (s) => `<mtext>${s}</mtext>`;
const sub = (a, b) => `<msub>${a}${b}</msub>`;
const sup = (a, b) => `<msup>${a}${b}</msup>`;
const under = (a, b) => `<munder>${a}${b}</munder>`;
const row = (...k) => `<mrow>${k.join('')}</mrow>`;
const stack = (a, b) => `<mtable><mtr><mtd>${a}</mtd></mtr><mtr><mtd>${b}</mtd></mtr></mtable>`;
const overDot = (a) => `<mover>${a}<mo mathsize="1.1em">.</mo></mover>`;     // speed of; as an accent the dot sits on the letter
const T = mi('𝖳');                                  // transpose
const zi = sub(mi('𝐳'), mi('i')), oi = sub(mi('𝐨'), mi('i')), Jq = row(mi('𝐉'), mo('('), mi('𝐪'), mo(')'));
const leverZ = (end) => sub(row(mo('['), zi, mo('×'), mo('('), end, mo('−'), oi, mo(')'), mo(']')), mi('z'));
const Tq = (k) => row(sub(mi('𝐓'), mn(k)), mo('('), sub(mi('q'), mn(k)), mo(')'));
const sigmas = row(...[1, 2, 3].map((k) => sub(mi('σ'), mn(k))));
const EQ = {
  torque: eq(row(sub(mi('τ'), mi('i')), mo('='), mi('g'), mo('('), under(mo('∑'), row(mi('k'), mo('≥'), mi('i'))),
    sub(mi('m'), mi('k')), leverZ(sub(mi('𝐜'), mi('k'))), mo('+'), sub(mi('m'), mt('load')), leverZ(mi('𝐩')), mo(')'))),
  measured: eq(row(sub(mi('τ'), mt('measured')), mo('='), sub(mi('K'), mi('t')), mo('|'), mi('I'), mo('|'), mo(','), '<mspace width="0.6em"/>',
    sub(mi('K'), mi('t')), mo('='), mn('1.08'), mt('&#160;N·m/A'))),
  payload: eq(row(sub(mi('m'), mt('max')), mo('='), under(mi('min'), mi('i')),
    `<mfrac>${row(sub(mi('τ'), mt('limit')), mo('∓'), sub(mi('τ'), mi('i')))}${row(mi('g'), mo('|'), leverZ(mi('𝐩')), mo('|'))}</mfrac>`)),
  weight: eq(row(mo('Δ'), sub(mi('τ'), mi('i')), mo('='), sub(mi('m'), mt('load')), mi('g'), leverZ(mi('𝐩')))),
  power: eq(row(mi('P'), mo('='), under(mo('∑'), mi('i')), sub(mi('U'), mi('i')), mo('('), sub(mi('d'), mi('i')), '<mspace width="0.15em"/>', mo('|'), sub(mi('I'), mi('i')), mo('|'), mo('+'), sub(mi('I'), mt('idle')), mo(')'))),
  heat: eq(row(sub(mi('P'), mt('heat')), mo('='), sup(mi('I'), mn(2)), mi('R'))),
  fk: eq(row(mi('𝐓'), mo('='), Tq(1), Tq(2), mo('⋯'), Tq(5), sub(mi('𝐓'), mt('tip')))),
  jac: eq(row(mo('['), stack(mi('𝐯'), mi('𝛚')), mo(']'), mo('='), Jq, overDot(mi('𝐪')))),
  speed: eq(row(overDot(mi('𝐱')), mo('='), Jq, overDot(mi('𝐪')))),
  column: eq(row(sub(mi('𝐉'), mi('i')), mo('='), mo('['), stack(row(zi, mo('×'), mo('('), mi('𝐩'), mo('−'), oi, mo(')')), zi), mo(']'))),
  freedom: eq(row(mi('w'), mo('='), `<msqrt>${row(mi('det'), mo('('), sub(mi('𝐉'), mi('v')), sup(sub(mi('𝐉'), mi('v')), T), mo(')'))}</msqrt>`, mo('='), sigmas)),
  volume: eq(row(mi('w'), mo('='), sigmas)),
  ik: eq(row(mi('Δ'), mi('𝐪'), mo('='), sup(mi('𝐉'), T), sup(row(mo('('), mi('𝐉'), sup(mi('𝐉'), T), mo('+'), sup(mi('λ'), mn(2)), mi('𝐈'), mo(')')), row(mo('−'), mn(1))), mi('𝐞'))),
};

// ---------------------------------------------------------------- motor channels (in the joint cards)
const EFFORT = [
  'How hard each motor works to hold this pose, compared with the most it can give.',
  'Every part of the arm has a weight. The further it sits sideways from a motor’s axis, the harder that motor must push back. “Needed” adds this up for every part beyond the motor, plus the pretend load.',
  EQ.torque,
  '“Measured” is worked out from the motor’s current. It is an estimate, good to about 30 %, because these motors have no torque sensor. Holding still it often reads low: friction in the gears helps to hold, until the stall assist pushes a joint that rests short of its target.',
  EQ.measured,
  'Strain is the larger of the two, as a share of the most the motor can give (stall). The gripper is limited to half of that, and its own protection trips sooner. The line in each bar is the rated torque, which a motor can hold for a long time.',
];
export function strips(m, rail, head) {
  let rows = [];
  head.append(h('div.jc-key', { 'aria-hidden': 'true' }, h('span', {}, h('i.own'), 'needed'), h('span', {}, h('i.load'), 'load'), h('span', {}, h('i.meas'), 'measured')), helpButton(m, 'Motor effort', EFFORT));
  /** joints.js builds its cards again on every hello and arm switch: add the channels again. */
  function attach() {
    rows = ALL.map((i) => {
      const card = rail.querySelector(`.jcard[data-i="${i}"]`);
      const r = { strain: h('span.jc-strain'), own: h('i.own'), load: h('i.load'), meas: h('i.meas'), nm: mono(), w: mono(), ma: mono(), temp: mono(), q: mono(), v: mono() };
      card.querySelector('.jc-main').append(r.strain);
      card.append(h('div.jc-mth', {},
        h(`div.m-mth-track${i === 5 ? '.is-grip' : ''}`, { 'aria-hidden': 'true' }, r.own, r.load, r.meas),
        h('div.jc-nums', {}, h('span', { title: 'Torque needed / measured' }, r.nm), h('span', { title: 'Power' }, r.w), h('span', { title: 'Motor current' }, r.ma), h('span', { title: 'Temperature' }, r.temp)),
        h('div.jc-nums.is-more', {}, h('span', { title: 'Angle' }, r.q), h('span', { title: 'Speed' }, r.v))));
      return r;
    });
  }
  attach();
  return {
    attach,
    render(d) {
      const full = stallNm(0, d.arm?.volt);
      rail.style.setProperty('--rated', `${(100 * SERVO.RATED_NM / full).toFixed(2)}%`);
      rows.forEach((r, i) => {
        const own = Math.abs(d.own[i]), need = Math.abs(d.tau[i]), base = Math.min(own, need), x = d.readings[i];
        scaleX(r.own, base / full);
        r.load.style.transform = `translateX(${(100 * clamp01(base / full)).toFixed(2)}%) scaleX(${clamp01(Math.min(need - base, full - base) / full).toFixed(4)})`;
        scaleX(r.meas, (x?.torque || 0) / full);
        const w = d.on && !x ? { word: 'No signal', level: 'warn', tip: 'This motor is not answering.' } : strainWord(d.share[i]);
        put(r.strain, `${Math.round(Math.min(9.99, d.share[i]) * 100)} % ${d.limp && x ? 'needed' : w.word}`);
        r.strain.dataset.level = w.level;
        r.strain.title = d.limp ? `${w.tip} The motors are off: this is what they would need.` : w.tip;
        put(r.nm, `${fmt(need)} / ${fmt(x?.torque)} N·m`);
        put(r.w, `${fmt(x?.watts)} W`);
        put(r.ma, `${x ? Math.round(x.amps * 1000) : NONE} mA`);
        put(r.temp, `${x?.temp ?? NONE} °C`);
        put(r.q, `${fmt(d.q[i], 3)} rad`);
        put(r.v, `${fmt(d.speeds[i], 1)} ${i === 5 ? '%/s' : '°/s'}`);
      });
    },
  };
}

// ---------------------------------------------------------------- dials
const SWEEP = 240;                    // degrees of a dial
const TOPS = [5, 10, 20, 40, 80, 160, 320];      // W, top of the power dial and of the history chart
const FREEDOM = [[70, 'very free'], [35, 'free'], [10, 'getting stiff'], [-1, 'nearly stuck']];
/** A dial for 0..1, with coloured zones [[from, to, 'warn' | 'crit']] like a pressure gauge. */
function dial(label, unitText, zones = []) {
  const at = (u, r) => { const a = (150 + SWEEP * u) * DEG; return [50 + r * Math.cos(a), 50 + r * Math.sin(a)]; };
  const arc = (a, b, r) => {
    const [x0, y0] = at(a, r), [x1, y1] = at(b, r);
    return `M${x0.toFixed(2)} ${y0.toFixed(2)}A${r} ${r} 0 ${(b - a) * SWEEP > 180 ? 1 : 0} 1 ${x1.toFixed(2)} ${y1.toFixed(2)}`;
  };
  const s = svg('svg', { viewBox: '0 0 100 80', 'aria-hidden': 'true' });
  const fill = svg('path', { class: 'fill', d: arc(0, 1, 37), pathLength: 100 });
  const mark = svg('line', { class: 'mark' });
  s.append(svg('path', { class: 'bed', d: arc(0, 1, 37) }), fill);
  for (const [a, b, k] of zones) s.append(svg('path', { class: `zone ${k}`, d: arc(a, b, 44) }));
  for (let k = 0; k <= 10; k++) {
    const [x1, y1] = at(k / 10, 46), [x2, y2] = at(k / 10, k % 5 ? 48 : 49.5);
    s.append(svg('line', { class: 'tick', x1, y1, x2, y2 }));
  }
  const v = h('b'), under1 = h('small');
  const el = h('div.m-mth-dial', {}, s, h('div.m-mth-dialv', {}, v, h('i', {}, unitText)), h('span.m-mth-dialn', {}, label), under1);
  return {
    el,
    set(u, text, note, level = '') {
      const on = u != null && Number.isFinite(u) && u > 0.004;
      fill.style.strokeDashoffset = String(100 - 100 * clamp01(on ? u : 0));
      fill.style.opacity = on ? 1 : 0;
      put(v, text); put(under1, note);
      el.dataset.level = level;
    },
    setMark(u) {
      if (!(u > 0)) { mark.remove(); return; }
      const [x1, y1] = at(clamp01(u), 31), [x2, y2] = at(clamp01(u), 43);
      setAttrs(mark, { x1, y1, x2, y2 });
      if (!mark.parentNode) s.append(mark);
    },
  };
}
export function gauges(m) {
  const power = dial('Power', 'W'), strain = dial('Hardest motor', '%', [[0.5, SHORT_SHARE, 'warn'], [SHORT_SHARE, 1, 'crit']]);
  const free = dial('Freedom', '%', [[0, 0.1, 'warn']]), reach = dial('Reach', 'mm', [[0.97, 1, 'warn']]);
  const el = h('div.m-mth-hud', { role: 'group', 'aria-label': 'Main readings' }, h('div', {}, power.el, strain.el), h('div', {}, free.el, reach.el));
  return {
    el,
    render(d) {
      const w = d.arm?.watts;
      power.set(w == null ? null : w / m.powerTop, fmt(w, 1), w == null ? 'no readings' : `of ${m.powerTop} W`);
      const k = d.share.reduce((b, v, i) => (v > d.share[b] ? i : b), 0), s = d.share[k];
      strain.set(s, String(Math.round(Math.min(9.99, s) * 100)), d.limp ? 'if it were on' : s < 0.05 ? 'all resting' : m.name(k), strainWord(s).level);
      free.set(d.man.pct / 100, String(Math.round(d.man.pct)), FREEDOM.find(([p]) => d.man.pct >= p)[1], d.man.pct < 10 ? 'warn' : '');
      free.setMark(m.best / 100);
      const p = d.f.tip.p, o = d.f.joints[1].p, r = Math.hypot(p[0] - o[0], p[1] - o[1], p[2] - o[2]);
      reach.set(r / MAX_REACH, String(Math.round(r * 1000)), `of ${Math.round(MAX_REACH * 1000)} mm`, r > 0.97 * MAX_REACH ? 'warn' : '');
    },
  };
}

// ---------------------------------------------------------------- left: Jacobian
const JROWS = [['forwards', 'x'], ['left', 'y'], ['up', 'z'], ['tilt', 'x'], ['tilt', 'y'], ['tilt', 'z']];
const MOVES = [['forwards', 'backwards'], ['left', 'right'], ['up', 'down']];
const TINT = [0.45, 1];               // a cell is fully tinted at this value: m/rad, rad/rad

function jacobian(m) {
  const pick = (i) => m.ctx.keys.select(i);
  const heads = ARM.map((i) => h('th', { scope: 'col' }, h('button.m-mth-col', { type: 'button', onclick: () => pick(i), title: `${m.name(i)} (key ${i + 1})`, 'aria-label': m.name(i) }, num(i), h('span', {}, m.name(i)))));
  const cells = JROWS.map((_, r) => ARM.map((i) => { const v = mono(); return { v, td: h('td', { onclick: () => pick(i), style: { '--jc': `var(--j${i + 1})` } }, v) }; }));
  const say = h('p.m-mth-say');
  const el = unit(m, 'is-jac', 'Jacobian', [
    'How the tip moves when each motor turns. One column per motor.',
    'J turns motor speeds into tip speed. Each column shows what happens when only that motor turns: the top three numbers move the tip (metres per radian), the bottom three tilt it (radians per radian).',
    EQ.jac,
    'A column is the motor’s axis z crossed with the line from that axis to the tip, so a long reach gives big numbers. Click a column, or press 1 to 5, to see that motor’s arrow on the arm.',
    EQ.column,
  ], { face: EQ.speed },
  h('table.m-mth-jac', {},
    h('thead', {}, h('tr', {}, h('td'), ...heads)),
    h('tbody', {}, ...cells.map((r, k) => h(`tr${k === 3 ? '.is-second' : ''}`, {}, h('th', { scope: 'row' }, JROWS[k][0], h('small', {}, JROWS[k][1])), ...r.map((c) => c.td))))),
  say);
  return {
    el,
    render(d) {
      const sel = m.ctx.keys.selected;
      heads.forEach((t, i) => t.firstChild.setAttribute('aria-pressed', String(i === sel)));
      cells.forEach((r, k) => r.forEach((c, i) => {
        const v = d.J[k][i], zero = Math.abs(v) < 0.0005;
        put(c.v, zero ? '0' : fmt(v, 3));
        c.td.style.setProperty('--a', clamp01(Math.abs(v) / TINT[k < 3 ? 0 : 1]).toFixed(2));
        c.td.classList.toggle('is-zero', zero);
        c.td.classList.toggle('is-sel', i === sel);
      }));
      if (sel === 5) { put(say, `${m.name(5)} opens the jaw; the tip stays.`); return; }
      const v = [0, 1, 2].map((r) => d.J[r][sel]), mm = Math.hypot(...v) * DEG * 1000;
      const k = [0, 1, 2].reduce((b, r) => (Math.abs(v[r]) > Math.abs(v[b]) ? r : b), 0);
      put(say, mm < 0.3 ? `1° of ${m.name(sel)} only tilts the tip.` : `1° of ${m.name(sel)}: tip ${fmt(mm, 1)} mm, mostly ${MOVES[k][v[k] < 0 ? 1 : 0]}.`);
    },
  };
}

// ---------------------------------------------------------------- left: freedom
/** Name the ellipsoid's axes by the line from the shoulder to the tip: along it, across it (in the
 *  upright plane the arm works in) and sideways. Up or forwards would not fit an arm reaching diagonally. */
function nameAxes(man, f) {
  const p = f.tip.p, s = f.joints[1].p, a = Math.atan2(p[1] - f.joints[0].p[1], p[0] - f.joints[0].p[0]);
  const c = Math.cos(a), n = Math.sin(a), out1 = (p[0] - s[0]) * c + (p[1] - s[1]) * n, up = p[2] - s[2], len = Math.hypot(out1, up) || 1;
  const x = out1 / len, z = up / len;
  const ref = [['along the arm', [c * x, n * x, z]], ['side to side', [-n, c, 0]], ['across the arm', [-c * z, -n * z, x]]];
  const left = new Set([0, 1, 2]), out = [];
  const pairs = [0, 1, 2].flatMap((k) => ref.map(([name, v], r) => ({ k, r, name, fit: Math.abs(v[0] * man.axes[k][0] + v[1] * man.axes[k][1] + v[2] * man.axes[k][2]) }))).sort((q, w) => w.fit - q.fit);
  for (const q of pairs) if (!out[q.k] && left.delete(q.r)) out[q.k] = q.name;
  return out;
}
function freedom(m) {
  const dirs = [0, 1, 2].map(() => { const r = { name: h('span'), bar: h('i'), v: mono() }; r.el = h('div.m-mth-dir', {}, r.name, h('div.m-mth-bar', { 'aria-hidden': 'true' }, r.bar), r.v); return r; });
  const cond = mono();
  const el = unit(m, 'is-free', 'Freedom to move', [
    'How easily the tip can move each way from here, for the same motor speed (metres per radian).',
    'Try every mix of motor speeds of the same total size, and the tip speeds form an egg shape: the ellipsoid on the arm. The bars are its three half-lengths, called singular values.',
    EQ.freedom,
    'Multiplied together they give the manipulability w. The Freedom dial compares it with the best this arm can do anywhere; its mark is your best so far. The condition number is longest ÷ shortest; 1 would be a perfect ball. Near a stretched-out (singular) pose one bar shrinks to nothing: the tip is stuck that way.',
  ], { face: EQ.volume }, ...dirs.map((r) => r.el), h('dl.m-mth-dl', {}, h('dt', {}, 'Condition number'), h('dd', {}, cond)));
  return {
    el,
    render(d) {
      const { sv, cond: c } = d.man, names = nameAxes(d.man, d.f);
      dirs.forEach((r, k) => { put(r.name, names[k]); scaleX(r.bar, sv[k] / 0.53); put(r.v, fmt(sv[k])); });
      put(cond, c > 1000 ? 'over 1000' : fmt(c, 1));
      el.title = `Condition number ${cond.textContent}`;
      el.classList.toggle('is-tight', sv[2] < NEAR_SINGULAR);
    },
  };
}

// ---------------------------------------------------------------- left: tip
function compass(o) {                 // where the gripper points, in words
  const el = o.elevation / DEG, hd = o.heading / DEG;
  const v = el > 70 ? 'straight up' : el < -70 ? 'straight down' : el > 10 ? 'up' : el < -10 ? 'down' : 'level';
  if (Math.abs(el) > 70) return `Pointing ${v}`;
  const a = Math.abs(hd), side = hd > 0 ? 'left' : 'right';
  const hz = a < 20 ? 'forwards' : a < 70 ? `forwards and ${side}` : a < 110 ? side : a < 160 ? `backwards and ${side}` : 'backwards';
  return `Pointing ${hz}, ${v}`;
}
function tip(m) {
  const xyz = [['x', 'forwards'], ['y', 'left'], ['z', 'up']].map(([a, w]) => { const v = mono('.m-mth-mid'); return { v, el: h('div.m-mth-xyz', { title: w }, h('b', {}, a), v) }; });
  const speed = mono(), points = h('span');
  const el = unit(m, 'is-tip', 'Tip position, mm', [
    'Where the gripper tip is, in millimetres from the base: x forwards, y left, z up.',
    'Start at the base and follow the arm: turn by the first joint, go along the first part, turn by the second, and so on. This is called forward kinematics.',
    EQ.fk,
    'Zero is a fixed point on the table under the base, 39 mm behind the first motor’s axis. The Reach dial is measured from the shoulder joint. The tip’s speed is the Jacobian times the motor speeds.',
  ], {}, h('div.m-mth-trio', {}, ...xyz.map((r) => r.el)), h('div.m-mth-foot', {}, points, speed));
  return {
    el,
    render(d) {
      xyz.forEach((r, k) => put(r.v, fmt(d.f.tip.p[k] * 1000, 1)));
      put(points, compass(d.point));
      points.title = `Heading ${fmt(d.point.heading / DEG, 1)}°, elevation ${fmt(d.point.elevation / DEG, 1)}°, twist ${fmt(d.point.twist / DEG, 1)}°`;
      put(speed, `${d.tipSpeed == null ? NONE : Math.round(d.tipSpeed * 1000)} mm/s`);
    },
  };
}
function matrix(m) {
  const cells = Array.from({ length: 3 }, () => Array.from({ length: 4 }, () => mono()));
  const ang = [mono(), mono(), mono()];
  const el = unit(m, 'is-mat', 'Tip matrix', [
    'Which way the gripper points, and where it is.',
    'The first three columns are the directions of the gripper’s own x, y and z arrows. The last column is its position in metres. The bottom row lets turns and moves be multiplied together, one matrix per joint.',
    EQ.fk,
    'Heading is the compass direction of the gripper, elevation its slope, and twist how far it is rolled over. Roll, pitch and yaw would jump around here, because the gripper is level so often (gimbal lock).',
  ], { face: EQ.fk },
  h('table.m-mth-mat', {}, h('tbody', {}, ...cells.map((r) => h('tr', {}, ...r.map((c) => h('td', {}, c)))), h('tr.is-fixed', {}, ...['0', '0', '0', '1'].map((t) => h('td', {}, h('span.m-mth-v', {}, t)))))),
  h('div.m-mth-trio.is-angles', {}, ...['heading', 'elevation', 'twist'].map((t, k) => h('div', {}, h('span', {}, t), ang[k]))));
  return {
    el,
    render(d) {
      const { p, R } = d.f.tip, o = d.point;
      cells.forEach((r, i) => r.forEach((c, j) => put(c, fmt(j < 3 ? R[3 * i + j] : p[i], 3))));
      [o.heading, o.elevation, o.twist].forEach((v, k) => put(ang[k], `${fmt(v / DEG, 1)}°`));
    },
  };
}

// ---------------------------------------------------------------- deck: master switches
const POSES = [['home', 'Home', 'Every joint to the middle of its range.'], ['ready', 'Ready', 'A comfortable starting pose.'], ['rest', 'Rest', 'Fold the arm up.']];
const LAYERS = [
  ['axes', 'Axes', 'The line each motor turns around, and the arrow of the selected one'],
  ['ellipsoid', 'Ellipsoid', 'How easily the tip can move each way'],
  ['strain', 'Strain glow', 'Motors glow as they work harder'],
  ['mass', 'Weights', 'Where the weight sits'],
];
function master(m) {
  const { ctx } = m;
  const poses = POSES.map(([name, label, what]) => h('button.m-btn', {
    type: 'button', title: `${what} The arm moves.`,
    onclick: async () => {
      m.clearIk();
      if (await ensureArmed(ctx, `go to the ${label} pose`)) ctx.ws.send({ cmd: 'pose', name });
    },
  }, label));
  const switches = LAYERS.map(([id, label, what]) => [id, h('button.m-mth-sw', { type: 'button', title: what, onclick: () => m.toggleLayer(id) }, h('i'), label)]);
  const word = h('span'), pill = h('div.m-mth-pill', {}, h('i'), word);
  const el = h('section.m-mth-mod.is-master', { 'aria-label': 'Master switches' },
    h('div.m-mth-head', {}, pill, h('button.m-mth-textbtn', { type: 'button', title: 'Control loop, motor and arm data', 'aria-expanded': 'false', onclick: (e) => m.explain('Specs', specs(m), e.currentTarget, true) }, 'Specs')),
    h('div.m-mth-body', {},
      h('div.m-mth-poses', { role: 'group', 'aria-label': 'Move the arm to' }, ...poses),
      m.has3d ? h('div.m-mth-sws', { role: 'group', 'aria-label': 'Show on the arm' }, ...switches.map(([, b]) => b)) : h('p', {}, '3D view unavailable')));
  return {
    el,
    render(d) {
      const [w, t] = m.STATUS[d.kind];
      if (pill.dataset.kind !== d.kind) { pill.dataset.kind = d.kind; put(word, w); pill.title = t; }
      for (const [id, b] of switches) b.setAttribute('aria-pressed', String(m.layers.has(id)));
      for (const b of poses) b.disabled = !d.on || !!d.st.cal || d.st.state === 'TELEOP' || d.st.state === 'ABSENT';
    },
  };
}

// ---------------------------------------------------------------- deck: power
const SPAN_MS = 60000;
function power(m) {
  const volt = mono(), amps = mono(), energy = mono();
  const line = svg('path', { class: 'ln' }), area = svg('path', { class: 'ar' }), dot = svg('circle', { class: 'dot', r: 4 });
  const cross = svg('line', { class: 'cross' });
  const grid = [0, 0.5, 1].map(() => svg('line', { class: 'gr' }));
  const tops = [h('span'), h('span'), h('span', {}, '0')];
  const bubble = h('div.m-mth-tip', { hidden: true });
  let small = 0, hover = null;
  const p = plot('Power over the last 60 seconds', draw);
  p.svg.append(...grid, area, line, cross, dot);
  p.box.append(bubble);
  p.box.addEventListener('pointermove', (e) => { hover = e.clientX - p.box.getBoundingClientRect().left; draw(); });
  p.box.addEventListener('pointerleave', () => { hover = null; draw(); });

  function draw() {
    const now = performance.now(), H = p.h - 1;
    const pts = m.history.filter((s) => now - s.at <= SPAN_MS);
    const max = pts.reduce((a, s) => Math.max(a, s.w || 0), 0);
    const want = TOPS.find((t) => max <= t * 0.95) || TOPS[TOPS.length - 1];
    // the scale (the dial uses it too) grows at once and shrinks only after a while
    if (want >= m.powerTop) { m.powerTop = want; small = 0; } else if (!small) small = now; else if (now - small > 10000) { m.powerTop = want; small = 0; }
    if (!p.w || !p.h) return;
    const top = m.powerTop;
    put(tops[0], `${top} W`); put(tops[1], String(top / 2));
    const x = (s) => p.w - (now - s.at) / SPAN_MS * p.w;
    const y = (w) => 5 + (H - 5) * (1 - w / top);
    grid.forEach((g, k) => setAttrs(g, { x1: 0, x2: p.w, y1: y(top * k / 2), y2: y(top * k / 2) }));
    let d = '', fill = '', run = [];
    const flush = () => {
      if (run.length > 1) {
        const s = run.map((r) => `${x(r).toFixed(1)} ${y(r.w).toFixed(1)}`).join('L');
        d += `M${s}`;
        fill += `M${x(run[0]).toFixed(1)} ${H}L${s}L${x(run[run.length - 1]).toFixed(1)} ${H}Z`;
      }
      run = [];
    };
    for (const s of pts) if (s.w == null) flush(); else run.push(s);
    flush();
    line.setAttribute('d', d); area.setAttribute('d', fill);
    const last = pts[pts.length - 1], ok = last && last.w != null;
    dot.style.display = ok ? '' : 'none';
    if (ok) setAttrs(dot, { cx: Math.min(p.w - 5, x(last)), cy: y(last.w) });
    const near = hover == null ? null : pts.filter((s) => s.w != null).reduce((b, s) => (!b || Math.abs(x(s) - hover) < Math.abs(x(b) - hover) ? s : b), null);
    cross.style.display = near ? '' : 'none';
    bubble.hidden = !near;
    if (near) {
      const cx = x(near), ago = Math.round((now - near.at) / 1000);
      setAttrs(cross, { x1: cx, x2: cx, y1: 0, y2: H });
      put(bubble, `${fmt(near.w, 1)} W, ${ago ? `${ago} s ago` : 'now'}`);
      bubble.style.left = `${Math.max(48, Math.min(p.w - 48, cx))}px`;
    }
  }

  const stat = (v, label, title) => h('div.m-mth-stat', { title }, v, h('span', {}, label));
  const el = unit(m, 'is-power', 'Power, last minute', [
    'How much electricity the motors use now, and over the last minute.',
    'Each motor reports its voltage U, its current I and how hard it is driven (its duty d). Power is voltage × duty × current, plus about 0.03 A for each motor’s electronics.',
    EQ.power,
    'Adding power up over time gives energy: 1 Wh is one watt for an hour. This is an estimate, not a meter on the cable, and it leaves out the controller board and the losses in the power supply.',
    'Holding still takes current even though nothing moves, and all of that power becomes heat in the winding. It grows with the current squared, so twice the torque makes four times the heat.',
    EQ.heat,
  ], {}, h('div.m-mth-stats', {}, stat(volt, 'supply', 'Voltage at the motors'), stat(amps, 'drawn', 'Current from the supply'), stat(energy, 'used', 'Since this arm was selected')),
  h('div.m-mth-chart', {}, h('div.m-mth-ylab', { 'aria-hidden': 'true' }, ...tops), p.box));
  return {
    el,
    render(d) {
      put(volt, `${fmt(d.arm?.volt, 1)} V`);
      put(amps, `${fmt(d.arm?.amps)} A`);
      put(energy, m.energyJ < 360 ? `${Math.round(m.energyJ)} J` : `${fmt(m.energyJ / 3600)} Wh`);
      draw();
    },
  };
}

// ---------------------------------------------------------------- deck: pretend load
const PRESETS = [['None', 0], ['Egg', 60], ['Phone', 180], ['Can', 350]];
const LOAD_MAX = 500;                 // g, the slider
const JOINT_WORDS = ['base', 'shoulder', 'elbow', 'wrist', 'wrist'];
const grams = (kg) => (kg >= 1 ? 'over 1 kg' : kg * 1000 < 10 ? 'almost nothing' : `about ${Math.round(kg * 100) * 10} g`);
function load(m) {
  const value = h('span'), big = h('output.m-mth-big', {}, value, h('small', {}, 'g'));
  const slider = h('input', { type: 'range', min: 0, max: LOAD_MAX, step: 10, value: 0, 'aria-label': 'Pretend load in grams' });
  const notch = h('i.m-mth-notch', { title: 'The most it can hold for a long time in this pose' });
  const steady = mono(), short = mono(), verdict = h('p.m-mth-verdict');
  let tween = 0;
  function setLoad(g) { m.load = g / 1000; m.syncOverlay(); m.paint(); }
  /** Presets glide there, so you see every bar answer. */
  function glide(to) {
    cancelAnimationFrame(tween);
    const from = m.load * 1000, t0 = performance.now();
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) { setLoad(to); return; }
    const step = (now) => {
      const u = Math.min(1, (now - t0) / 480);
      setLoad(from + (to - from) * (u >= 1 ? 1 : 1 - (1 + 7 * u) * Math.exp(-7 * u)));
      if (u < 1) tween = requestAnimationFrame(step);
    };
    tween = requestAnimationFrame(step);
  }
  slider.addEventListener('input', () => { cancelAnimationFrame(tween); setLoad(Number(slider.value)); });
  slider.addEventListener('pointerup', () => slider.blur());     // arrow keys and gamepad go back to the arm
  const presets = PRESETS.map(([name, g]) => h('button.m-mth-chip', { type: 'button', title: `${g} g`, onclick: () => glide(g) }, name));
  const el = unit(m, 'is-load', 'Pretend load', [
    'Pretend the gripper holds something. Only the sums change, not the arm: watch the blue part of the motor bars.',
    'The load’s weight times its sideways distance from a motor is the extra torque.',
    EQ.weight,
    'ArmLab adds load until the first motor reaches a limit. A steady hold stops at the rated torque. A short lift stops at 80 % of stall, where the motors’ overload protection normally starts. Grip strength and speeding the load up are not included.',
    EQ.payload,
  ], {},
  h('div.m-mth-loadrow', {}, big, h('div.m-mth-presets', { role: 'group', 'aria-label': 'Example loads' }, ...presets)),
  h('div.m-mth-slide', {}, slider, notch),
  h('dl.m-mth-dl', {}, h('dt', {}, 'Steady hold'), h('dd', {}, steady), h('dt', {}, 'Short lift'), h('dd', {}, short)), verdict);
  return {
    el,
    render(d) {
      const full = stallNm(0, d.arm?.volt), g = Math.round(m.load * 1000);
      put(value, String(g));
      if (Number(slider.value) !== g) slider.value = String(g);
      slider.style.setProperty('--fill', `${(g / LOAD_MAX) * 100}%`);
      presets.forEach((b, k) => b.setAttribute('aria-pressed', String(PRESETS[k][1] === g)));
      const a = maxPayload(d.f, SERVO.RATED_NM), b = maxPayload(d.f, SHORT_SHARE * full);
      put(steady, grams(a.kg)); put(short, grams(b.kg));
      notch.hidden = a.kg * 1000 > LOAD_MAX;
      notch.style.left = `calc(8px + (100% - 16px) * ${Math.min(1, a.kg * 1000 / LOAD_MAX).toFixed(3)})`;
      const level = !g || m.load <= a.kg ? '' : m.load <= b.kg ? 'warn' : 'crit';
      put(verdict, !g ? 'Slide to see what a load would do.' : !level ? 'Fine for a long time.'
        : level === 'warn' ? `Not for long: the ${JOINT_WORDS[a.joint]} motor would run hot.` : `Too much here: the ${JOINT_WORDS[b.joint]} motor would give way.`);
      verdict.dataset.level = level;
    },
  };
}

// ---------------------------------------------------------------- deck: IK
const IK_ROWS = [
  ['lambda', 'Damping', 'λ', (v) => String(v)],
  ['maxIter', 'Steps allowed', '', (v) => String(v)],
  ['maxStepDeg', 'Biggest turn', '', (v) => `${v}°`],
  ['tolMm', 'Close enough', '', (v) => `${v} mm`],
];
const DECADES = [0.1, 1, 10, 100, 1000];      // mm, the error axis
function ik(m) {
  const { twin, ui } = m.ctx;
  const rows = IK_ROWS.map(([key, name, sym, show]) => {
    const stops = IK_STOPS[key], end = stops.length - 1;
    const r = { key, stops, show, v: mono(), def: stops.indexOf(IK_DEFAULTS[key]) };
    r.input = h('input', { type: 'range', min: 0, max: end, step: 1, 'aria-label': name });
    r.el = h('div.m-mth-set', {}, h('label', {}, name, sym ? h('i', {}, sym) : null), r.v,
      h('div.m-mth-slide', { style: { '--def': r.def / end } }, h('i.m-mth-def', { title: 'Default' }), r.input));
    r.input.addEventListener('input', () => { twin.setIkParams({ [key]: stops[Number(r.input.value)] }); again('hold'); });
    r.input.addEventListener('pointerup', () => r.input.blur());
    return r;
  });
  function again(mode) { if (m.ik) m.solve(m.ik.target, m.ik.seed, mode); else m.paint(); }
  const reset = h('button.m-mth-textbtn', { type: 'button', onclick: () => { twin.setIkParams(IK_DEFAULTS); again('hold'); } }, 'Reset');

  function go(target) {
    if (m.ctx.store.state?.cal) { ui.toast('Finish the calibration first', 'warn'); return; }
    m.solve(target, twin.pose, 'replay');
    if (!m.ik) ui.toast('The 3D model is still loading', 'warn');
  }
  /** A place the tip can reach: turn each joint a little from here and see where the tip ends up. */
  function testTarget() {
    const pose = twin.pose, lim = twin.limits;
    let p = null;
    for (let n = 0; n < 40; n++) {
      const u = pose.map((v, i) => (i < 4 ? Math.max(lim[i][0], Math.min(lim[i][1], v + (2 * Math.random() - 1) * 40)) : v));
      p = fk(m.model, poseToRad(m.model, u)).tip.p;
      if (p[2] > 0.02) break;
    }
    go(p);
  }
  function farTarget() {
    const f = fk(m.model, poseToRad(m.model, twin.pose)), s = f.joints[1].p, t = f.tip.p;
    const a = Math.atan2(t[1] - f.joints[0].p[1], t[0] - f.joints[0].p[0]), e = 25 * DEG;
    go([s[0] + 0.5 * Math.cos(a) * Math.cos(e), s[1] + 0.5 * Math.sin(a) * Math.cos(e), s[2] + 0.5 * Math.sin(e)]);
  }
  const only = 'Only the see-through arm moves';
  const near = h('button.m-btn', { type: 'button', onclick: testTarget, title: only }, 'Test target');
  const far = h('button.m-btn', { type: 'button', onclick: farTarget, title: only }, 'Too far');
  const clear = h('button.m-btn.m-btn-ghost', { type: 'button', onclick: () => m.clearIk(), title: 'Put the see-through arm away' }, 'Clear');

  const gr = DECADES.map(() => svg('line', { class: 'gr' })), tol = svg('line', { class: 'tol' });
  const base = svg('path', { class: 'base' }), line = svg('path', { class: 'ln' }), dots = svg('g', { class: 'dots' });
  const ylab = DECADES.slice().reverse().map((v) => h('span', {}, v === 1000 ? '1 m' : `${v} mm`));
  const baseLab = h('span.m-mth-tag', {}, 'default'), xEnd = h('span');
  const empty = h('p.m-mth-empty', {}, 'Drag the blue handle on the arm, or try a test target.');
  const result = h('p.m-mth-line');
  const p = plot('Distance to the target after each step', draw);
  p.svg.append(...gr, tol, base, line, dots);
  p.box.append(baseLab, empty);
  function draw() {
    if (!p.w || !p.h) return;
    const y = (mm) => { const u = (Math.log10(Math.max(0.1, Math.min(1000, mm))) + 1) / 4; return 5 + (p.h - 10) * (1 - u); };
    const hline = (e, v) => setAttrs(e, { x1: 0, x2: p.w, y1: v, y2: v });
    gr.forEach((g, k) => hline(g, y(DECADES[k])));
    hline(tol, y(twin.ikParams.tolMm));
    const s = m.ik;
    empty.hidden = !!s;
    const trace = s?.result.trace || [], def = s?.base?.trace || [];
    const n = Math.max(10, trace.length - 1, def.length - 1);
    const x = (k) => 6 + (p.w - 12) * k / n;
    const pts = (t) => t.map((q, k) => [x(k), y(q.err * 1000)]);
    const path = (a) => (a.length > 1 ? `M${a.map((q) => q.map((v) => v.toFixed(1)).join(' ')).join('L')}` : '');
    const a = pts(trace), b = pts(def);
    line.setAttribute('d', path(a)); base.setAttribute('d', path(b));
    const show = a.length <= 14 ? a : a.slice(-1);
    while (dots.children.length < show.length) dots.append(svg('circle', { r: 3.5 }));
    while (dots.children.length > show.length) dots.lastChild.remove();
    show.forEach(([cx, cy], k) => setAttrs(dots.children[k], { cx, cy }));
    baseLab.hidden = !b.length;
    if (b.length) { const q = b[Math.floor((b.length - 1) * 0.75)]; baseLab.style.left = `${Math.min(p.w - 44, q[0] + 6)}px`; baseLab.style.top = `${Math.max(2, q[1] - 12)}px`; }
    put(xEnd, `${n} steps`);
  }
  const el = unit(m, 'is-ik', 'IK solver', [
    'How the blue handle finds the joint angles. The chart shows the distance left after each step; a steep line is a quick search.',
    'Going from a tip position back to joint angles is called inverse kinematics (IK). Each step uses the Jacobian to find small turns that shrink the distance e to the target. Near a stretched-out arm those turns get huge, so damping λ holds them back: low is quick but jumpy, high is calm but slow.',
    EQ.ik,
    'Motors 1 to 4 are solved for position only, always inside their limits. The settings change the real blue handle until you press Reset or reload the page.',
    'Each line up the chart is ten times further away (a log scale), and the green line is “close enough”. A flat curve means the target is out of reach or a joint is at its limit. A zig-zag means the steps are too big. The dots on the arm are where the tip was after each step, and the ring is the target.',
  ], { face: EQ.ik, head: [reset] },
  h('div.m-mth-iksets', {}, ...rows.map((r) => r.el), h('div.m-mth-btns', {}, near, far, clear)),
  h('div.m-mth-ikplot', {}, h('div.m-mth-chart', {}, h('div.m-mth-ylab.is-log', { 'aria-hidden': 'true' }, ...ylab), p.box), h('div.m-mth-xlab', {}, result, xEnd)));
  return {
    el,
    render(d) {
      const pr = twin.ikParams;
      rows.forEach((r) => {
        const k = r.stops.indexOf(pr[r.key]), text = r.show(pr[r.key]);
        if (Number(r.input.value) !== k) r.input.value = String(k);
        r.input.style.setProperty('--fill', `${k / (r.stops.length - 1) * 100}%`);
        put(r.v, text);
        r.input.setAttribute('aria-valuetext', text);
        r.el.classList.toggle('is-changed', k !== r.def);
      });
      reset.disabled = !m.ikTuned();
      near.disabled = far.disabled = !!d.st?.cal || !twin.limits;
      const s = m.ik;
      clear.disabled = !s;
      xEnd.hidden = !!s;                  // the sentence needs the room, and names the steps
      if (!s) put(result, '');
      else {
        const { trace, err } = s.result, n = trace.length - 1;
        const sh = d.f.joints[1].p, away = Math.hypot(...s.target.map((v, k) => v - sh[k]));
        const best = Math.min(...trace.map((t) => t.err)) * 1000;
        const ok = err * 1000 < pr.tolMm;
        let t = ok ? `Found in ${n} step${n === 1 ? '' : 's'}.` : away > MAX_REACH ? `Out of reach, ${Math.round(best)} mm short.` : `Ran out of steps, ${fmt(err * 1000, 1)} mm away.`;
        if (s.base) t += s.base.err * 1000 < IK_DEFAULTS.tolMm ? ` Default: ${s.base.trace.length - 1}.` : ok ? ' Default fails.' : ' Default fails too.';
        put(result, t);
      }
      draw();
    },
  };
}

// ---------------------------------------------------------------- specs (in the sheet)
function specs(m) {
  const c = m.ctx.config, servo = m.ctx.store.hello?.servo || {}, e = servo.eeprom || {}, g = servo.gripper || {};
  const links = m.model.links, zero = fk(m.model, poseToRad(m.model, [0, 0, 0, 0, 0, 30], [0, 0, 0, 0, 0, 0])), j = zero.joints;
  const mm = (a, b) => `${Math.round(Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]) * 1000)} mm`;
  const kg = (n) => `${Math.round(links[n].mass * 1000)} g`;
  const val = (v, unitText = '') => (v == null ? NONE : `${v}${unitText}`);
  const part = (title, note, rows) => h('section', {}, h('h4', {}, title),
    h('dl.m-mth-dl', {}, ...rows.flatMap(([k, v]) => [h('dt', {}, k), h('dd', {}, h('span.m-mth-v', {}, v))])), h('p', {}, note));
  return [h('div.m-mth-spec3', {},
    part('Control loop', 'From ArmLab’s settings file (config.json).', [
      ['Control loop', val(c.loop_hz, ' Hz')], ['Screen updates', val(c.broadcast_hz, ' Hz')], ['Leader arm read', val(c.leader?.loop_hz, ' Hz')],
      ['Top joint speed', val(c.max_joint_speed_dps, ' °/s')], ['Top gripper speed', val(c.max_gripper_speed_pps, ' %/s')],
      ['Acceleration', servo.accel ? `${Math.round(servo.accel * 100 * 360 / SERVO.TICKS)} °/s²` : NONE],
      ['Stall assist', servo.assist ? (servo.assist.on ? `up to ${fmt(servo.assist.max_deg, 1)}°, closes in at ${fmt(servo.assist.rate_dps, 0)} °/s` : 'off') : NONE],
      ['Soft limit margin', val(c.soft_margin_frac == null ? null : Math.round(c.soft_margin_frac * 100), ' %')],
      ['Jog stops after silence', val(c.heartbeat_timeout_s, ' s')], ['Motor bus', c.baud ? `${c.baud / 1e6} Mbit/s` : NONE],
    ]),
    part('Motor: STS3215, 12 V', 'Torque, current and resistance from the maker’s data sheet; gains and gripper limits as ArmLab sets them.', [
      ['Stall torque at 12 V', `${fmt(SERVO.STALL_NM)} N·m`], ['Rated torque', `${fmt(SERVO.RATED_NM)} N·m`], ['Torque per amp', `${fmt(SERVO.KT)} N·m/A`],
      ['Winding', `about ${fmt(SERVO.R_OHM, 1)} Ω`], ['Idle current', `${SERVO.IDLE_A} A`], ['Sensor', `${SERVO.TICKS} steps, ${(360 / SERVO.TICKS).toFixed(3)}°`],
      ['Position gains', `P ${val(e.P_Coefficient)}  I ${val(e.I_Coefficient)}  D ${val(e.D_Coefficient)}`],
      ['Gripper power limit', val(g.Max_Torque_Limit == null ? null : g.Max_Torque_Limit / 10, ' %')], ['Gripper overload trip', val(g.Overload_Torque, ' %')], ['Load warning', val(c.load_warn_pct, ' %')],
    ]),
    part('Arm model', 'From the arm’s CAD model (URDF). Cables, screws and the controller board are left out, so a real arm is a little heavier.', [
      ['Base', kg('base_link')], ['Shoulder', kg('shoulder_link')], ['Upper arm', `${kg('upper_arm_link')}, ${mm(j[1].p, j[2].p)}`], ['Lower arm', `${kg('lower_arm_link')}, ${mm(j[2].p, j[3].p)}`],
      ['Wrist', `${kg('wrist_link')}, ${mm(j[3].p, j[4].p)}`], ['Gripper', `${kg('gripper_link')}, ${mm(j[4].p, zero.tip.p)}`], ['Moving jaw', kg('moving_jaw_so101_v1_link')],
      ['Whole arm', `${Math.round(zero.com.reduce((s, k) => s + k.mass, 0) * 1000)} g`], ['Furthest reach', `${Math.round(MAX_REACH * 1000)} mm`], ['Gravity', `${fmt(G)} m/s²`],
    ]))];
}

export const LEFT = [jacobian, freedom, tip, matrix];
export const DECK = [master, power, load, ik];
