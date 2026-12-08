// maths-topics.js - the six topics of the Maths tab (see maths.js).
//
// Each topic is { id, name, layers (drawn on the 3D arm by default), view(m) -> { el, render(d) } }.
// m is the tab's shared state, d the numbers of one moment (derive() in maths.js). Nodes are built
// once and only their text and transforms change. Every card has a one-line meaning, and "How?" swaps
// its content for the explanation: there is no height for an accordion, and a popover would cover the arm.

import { h } from './icons.js';
import { G, IK_DEFAULTS, IK_STOPS, MAX_REACH, fk, maxPayload, poseToRad } from './kinematics.js';
import { SERVO, SHORT_SHARE, stallNm, strainWord } from './servo-model.js';

const DEG = Math.PI / 180;
const ARM = [0, 1, 2, 3, 4];          // the motors that move the tip
const ALL = [0, 1, 2, 3, 4, 5];
const NONE = '--';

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
/** A big number with a small unit, like the joint cards: set(text). */
function bigNumber(unit, tag = 'span') {
  const v = h('span'), el = h(`${tag}.m-mth-big`, {}, v, h('small', {}, unit));
  return { el, set: (t) => put(v, t) };
}

let cardId = 0;
/** A card. how = [paragraph | {eq}], head = extra nodes before the How button. */
function card(title, meaning, how, { cls = '', head = [] } = {}, ...body) {
  const id = `mth-how-${++cardId}`;
  const mean = h('p.m-mth-mean', {}, meaning);
  const sheet = h('div.m-mth-how', { id, hidden: true }, ...how.map((t) => (t.eq ? h('div.m-mth-eqrow', { html: t.eq }) : h('p', {}, t))));
  const content = h('div.m-mth-body', {}, ...body);
  const btn = h('button.m-mth-howbtn', {
    type: 'button', title: 'How is this worked out?', 'aria-label': `How is "${title}" worked out?`, 'aria-expanded': 'false', 'aria-controls': id,
  }, 'How?');
  const el = h(`section.m-mth-card${cls}`, { 'aria-label': title }, h('div.m-mth-head', {}, h('h3', {}, title), ...head, btn), mean, content, sheet);
  function toggle(on) {
    sheet.hidden = !on;
    mean.hidden = content.hidden = on;
    el.classList.toggle('is-how', on);
    btn.textContent = on ? 'Back' : 'How?';
    btn.setAttribute('aria-expanded', String(on));
    btn.setAttribute('aria-label', on ? `Back to "${title}"` : `How is "${title}" worked out?`);
    btn.title = on ? 'Back to the numbers' : 'How is this worked out?';
  }
  btn.addEventListener('click', () => {
    const on = sheet.hidden;
    el.parentElement?.querySelectorAll('.m-mth-card.is-how').forEach((c) => { if (c !== el) c.close(); });
    toggle(on);
  });
  el.close = () => toggle(false);
  el.say = (text) => put(mean, text);
  return el;
}
/** One topic's cards side by side; leaving the topic closes the explanations. */
function topicView(cls, cards, render) {
  const el = h(`div.m-mth-cards.${cls}`, {}, ...cards);
  return { el, render, hide: () => cards.forEach((c) => c.close()) };
}

const SVG = 'http://www.w3.org/2000/svg';
function svg(tag, attrs = {}) {
  const e = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  return e;
}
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
const sub = (a, b) => `<msub>${a}${b}</msub>`;
const sup = (a, b) => `<msup>${a}${b}</msup>`;
const row = (...k) => `<mrow>${k.join('')}</mrow>`;
const overDot = (a) => `<mover>${a}<mo mathsize="1.1em">.</mo></mover>`;     // speed of; as an accent the dot sits on the letter
const T = mi('𝖳');                                  // transpose
const leverZ = (end) => sub(row(mo('['), sub(mi('𝐳'), mi('i')), mo('×'), mo('('), end, mo('−'), sub(mi('𝐨'), mi('i')), mo(')'), mo(']')), mi('z'));
const EQ = {
  torque: eq(row(sub(mi('τ'), mi('i')), mo('='), mi('g'), mo('('), `<munder>${mo('∑')}${row(mi('k'), mo('≥'), mi('i'))}</munder>`,
    sub(mi('m'), mi('k')), leverZ(sub(mi('𝐜'), mi('k'))), mo('+'), sub(mi('m'), '<mtext>load</mtext>'), leverZ(mi('𝐩')), mo(')'))),
  measured: eq(row(sub(mi('τ'), '<mtext>measured</mtext>'), mo('='), sub(mi('K'), mi('t')), mo('|'), mi('I'), mo('|'), mo(','), '<mspace width="0.6em"/>',
    sub(mi('K'), mi('t')), mo('='), '<mn>1.08</mn>', '<mtext>&#160;N·m/A</mtext>')),
  payload: eq(row(sub(mi('m'), '<mtext>max</mtext>'), mo('='), `<munder>${mi('min')}${mi('i')}</munder>`,
    `<mfrac>${row(sub(mi('τ'), '<mtext>limit</mtext>'), mo('∓'), sub(mi('τ'), mi('i')))}${row(mi('g'), mo('|'), leverZ(mi('𝐩')), mo('|'))}</mfrac>`)),
  power: eq(row(mi('P'), mo('='), `<munder>${mo('∑')}${mi('i')}</munder>`, sub(mi('U'), mi('i')), mo('('), sub(mi('d'), mi('i')), '<mspace width="0.15em"/>', mo('|'), sub(mi('I'), mi('i')), mo('|'), mo('+'), sub(mi('I'), '<mtext>idle</mtext>'), mo(')'))),
  heat: eq(row(sub(mi('P'), '<mtext>heat</mtext>'), mo('='), sup(mi('I'), '<mn>2</mn>'), mi('R'))),
  fk: eq(row(mi('𝐓'), mo('='), sub(mi('𝐓'), '<mn>1</mn>'), mo('('), sub(mi('q'), '<mn>1</mn>'), mo(')'), sub(mi('𝐓'), '<mn>2</mn>'), mo('('), sub(mi('q'), '<mn>2</mn>'), mo(')'), mo('⋯'),
    sub(mi('𝐓'), '<mn>5</mn>'), mo('('), sub(mi('q'), '<mn>5</mn>'), mo(')'), sub(mi('𝐓'), '<mtext>tip</mtext>'))),
  chain: eq(row(mi('𝐓'), mo('='), ...[1, 2, 3, 4, 5].map((k) => sub(mi('𝐓'), `<mn>${k}</mn>`)), sub(mi('𝐓'), '<mtext>tip</mtext>'))),
  rad: eq(row(sub(mi('q'), '<mtext>rad</mtext>'), mo('='), `<mfrac>${mi('π')}<mn>180</mn></mfrac>`, sub(mi('q'), '<mtext>deg</mtext>'))),
  jac: eq(row(mo('['), `<mtable><mtr><mtd>${mi('𝐯')}</mtd></mtr><mtr><mtd>${mi('𝛚')}</mtd></mtr></mtable>`, mo(']'), mo('='), row(mi('𝐉'), mo('('), mi('𝐪'), mo(')')), overDot(mi('𝐪')))),
  speed: eq(row(overDot(mi('𝐱')), mo('='), mi('𝐉'), mo('('), mi('𝐪'), mo(')'), overDot(mi('𝐪')))),
  column: eq(row(sub(mi('𝐉'), mi('i')), mo('='), mo('['), `<mtable><mtr><mtd>${row(sub(mi('𝐳'), mi('i')), mo('×'), mo('('), mi('𝐩'), mo('−'), sub(mi('𝐨'), mi('i')), mo(')'))}</mtd></mtr><mtr><mtd>${sub(mi('𝐳'), mi('i'))}</mtd></mtr></mtable>`, mo(']'))),
  freedom: eq(row(mi('w'), mo('='), `<msqrt>${row(mi('det'), mo('('), sub(mi('𝐉'), mi('v')), sup(sub(mi('𝐉'), mi('v')), T), mo(')'))}</msqrt>`, mo('='), sub(mi('σ'), '<mn>1</mn>'), sub(mi('σ'), '<mn>2</mn>'), sub(mi('σ'), '<mn>3</mn>'))),
  volume: eq(row(mi('w'), mo('='), ...[1, 2, 3].map((k) => sub(mi('σ'), `<mn>${k}</mn>`)))),
  weight: eq(row(mo('Δ'), sub(mi('τ'), mi('i')), mo('='), sub(mi('m'), '<mtext>load</mtext>'), mi('g'), leverZ(mi('𝐩')))),
  ik: eq(row(mi('Δ'), mi('𝐪'), mo('='), sup(mi('𝐉'), T), sup(row(mo('('), mi('𝐉'), sup(mi('𝐉'), T), mo('+'), sup(mi('λ'), '<mn>2</mn>'), mi('𝐈'), mo(')')), row(mo('−'), '<mn>1</mn>')), mi('𝐞'))),
};

/** An equation on the face of a card: in its head line, or (tall) under the content when there is room. */
const face = (e, tall = false) => h(`div.m-mth-eqrow.${tall ? 'is-tall' : 'is-head'}`, { html: e.eq });

// ---------------------------------------------------------------- Torque
const PRESETS = [['Nothing', 0], ['Egg', 60], ['Phone', 180], ['Full can', 350]];
const LOAD_MAX = 500;                 // g, the slider
const JOINT_WORDS = ['base', 'shoulder', 'elbow', 'wrist', 'wrist'];
const grams = (kg) => (kg >= 1 ? 'over 1 kg' : kg * 1000 < 10 ? 'almost nothing' : `about ${Math.round(kg * 100) * 10} g`);

function torqueView(m) {
  const rows = ALL.map((i) => {
    const r = { own: h('i.own'), load: h('i.load'), meas: h('i.meas'), need: mono(), measV: mono(), strain: mono(), word: h('span.m-mth-word') };
    r.tr = h('tr', { title: i === 0 ? 'Turns around the vertical, so gravity gives it nothing to hold.' : null },
      h('th', { scope: 'row' }, num(i), h('span.m-mth-name', {}, m.name(i))),
      h('td.m-mth-tcell', {}, h(`div.m-mth-track${i === 5 ? '.is-grip' : ''}`, { 'aria-hidden': 'true', style: { '--jc': `var(--j${i + 1})` } }, r.own, r.load, r.meas)),
      h('td', {}, r.need), h('td', {}, r.measV), h('td', {}, r.strain), h('td.m-mth-wcell', {}, r.word));
    return r;
  });
  const ratedLab = h('span', {}, `rated ${fmt(SERVO.RATED_NM)}`), stallLab = h('span');
  const effort = card('Motor effort', '', [
    'Every part of the arm has a weight. The further it sits sideways from a motor’s axis, the harder that motor must push back. “Needed” adds this up for every part beyond the motor, plus the load.',
    EQ.torque,
    '“Measured” is worked out from the motor’s current. It is an estimate, good to about 30 %, because these motors have no torque sensor. Holding still it often reads low: friction in the gears helps to hold.',
    EQ.measured,
    'Strain is the larger of the two, as a share of the most the motor can give (stall). The gripper is limited to half of that, and its own protection trips sooner.',
  ], { head: [h('div.m-mth-key', { 'aria-hidden': 'true' }, h('span', {}, h('i.own'), 'Needed for the arm'), h('span', {}, h('i.load'), 'Added by the load'), h('span', {}, h('i.meas'), 'Measured'))] },
  h('table.m-mth-table.m-mth-effort', {},
    h('thead', {}, h('tr', {}, h('th', { scope: 'col' }, h('span.sr', {}, 'Motor')), h('td'), h('th', { scope: 'col' }, 'needed'), h('th', { scope: 'col' }, 'measured'), h('th', { scope: 'col' }, 'strain'), h('td'))),
    h('tbody', {}, ...rows.map((r) => r.tr)),
    h('tfoot', { 'aria-hidden': 'true' }, h('tr', {}, h('td'), h('td', {}, h('div.m-mth-axis', {}, h('span', {}, '0'), ratedLab, stallLab)), h('td', { colspan: 4 }, 'N·m')))),
  face(EQ.torque, true));

  const value = bigNumber('g', 'output');
  const slider = h('input', { type: 'range', min: 0, max: LOAD_MAX, step: 10, value: 0, 'aria-label': 'Pretend load in grams' });
  const notch = h('i.m-mth-notch', { title: 'The most it can hold for a long time in this pose' });
  const steady = mono(), short = mono(), verdict = h('p.m-mth-verdict');
  let tween = 0;
  function setLoad(g) {
    m.load = g / 1000;
    m.syncOverlay();
    m.paint();
  }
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
  const what = card('If it held something', 'A pretend load. Only the sums change, not the arm.', [
    'The load’s weight times its sideways distance from a motor is the extra torque. ArmLab adds load until the first motor reaches a limit.',
    EQ.payload,
    'A steady hold stops at the rated torque. A short lift stops at 80 % of stall, where the motors’ overload protection normally starts. Grip strength and speeding the load up are not included.',
  ], {},
  h('div.m-mth-loadrow', {}, value.el, h('div.m-mth-presets', { role: 'group', 'aria-label': 'Example loads' }, ...presets)),
  h('div.m-mth-slide', {}, slider, notch, h('div.m-mth-scale', { 'aria-hidden': 'true' }, ...[0, 100, 200, 300, 400, 500].map((g) => h('span', {}, g)))),
  h('dl.m-mth-dl', {}, h('dt', {}, 'Steady hold here'), h('dd', {}, steady), h('dt', {}, 'Short lift here'), h('dd', {}, short)),
  verdict, face(EQ.weight, true));

  return topicView('is-torque', [effort, what], (d) => {
    const full = stallNm(0, d.arm?.volt);
    effort.say(d.limp ? 'The motors are off. This is what they would need to hold this pose.'
      : 'How hard each motor works to hold this pose, compared with the most it can give.');
    put(stallLab, `stall ${fmt(full)}`);
    effort.style.setProperty('--rated', `${(100 * SERVO.RATED_NM / full).toFixed(2)}%`);
    rows.forEach((r, i) => {
      const own = Math.abs(d.own[i]), need = Math.abs(d.tau[i]), base = Math.min(own, need), meas = d.readings[i]?.torque;
      scaleX(r.own, base / full);
      r.load.style.transform = `translateX(${(100 * clamp01(base / full)).toFixed(2)}%) scaleX(${clamp01(Math.min(need - base, full - base) / full).toFixed(4)})`;
      scaleX(r.meas, (meas || 0) / full);
      put(r.need, fmt(need));
      put(r.measV, fmt(meas));
      put(r.strain, `${Math.round(Math.min(9.99, d.share[i]) * 100)} %`);
      const silent = d.on && !d.readings[i];
      const w = silent ? { word: 'No signal', level: 'warn', tip: 'This motor is not answering.' } : strainWord(d.share[i]);
      put(r.word, w.word);
      r.word.dataset.level = w.level;
      r.word.title = w.tip;
    });
    const g = Math.round(m.load * 1000);
    value.set(String(g));
    if (Number(slider.value) !== g) slider.value = String(g);
    slider.style.setProperty('--fill', `${(g / LOAD_MAX) * 100}%`);
    presets.forEach((b, k) => b.setAttribute('aria-pressed', String(PRESETS[k][1] === g)));
    const a = maxPayload(d.f, SERVO.RATED_NM), b = maxPayload(d.f, SHORT_SHARE * full);
    put(steady, grams(a.kg)); put(short, grams(b.kg));
    notch.hidden = a.kg * 1000 > LOAD_MAX;
    notch.style.left = `${Math.min(1, a.kg * 1000 / LOAD_MAX) * 100}%`;
    const level = !g ? '' : m.load <= a.kg ? '' : m.load <= b.kg ? 'warn' : 'crit';
    put(verdict, !g ? 'Nothing added. Slide to see what a load would do.'
      : m.load <= a.kg ? `${g} g is fine. It could hold this for a long time.`
        : m.load <= b.kg ? `${g} g is more than it can hold for long here. The ${JOINT_WORDS[a.joint]} motor would run hot.`
          : `${g} g is too much in this pose. The ${JOINT_WORDS[b.joint]} motor would give way.`);
    verdict.dataset.level = level;
  });
}

// ---------------------------------------------------------------- Power
const LIKE = [[3, 'a night light'], [6, 'a small LED bulb'], [12, 'a normal LED bulb'], [25, 'a phone charging fast'], [Infinity, 'a laptop charging']];
const TOPS = [5, 10, 20, 40, 80, 160, 320];      // W, top of the history chart
const SPAN_MS = 60000;

function powerView(m) {
  const watts = bigNumber('W'), likeHead = h('span'), like = h('span'), volt = mono(), amps = mono(), energy = mono();
  const line = svg('path', { class: 'ln' }), area = svg('path', { class: 'ar' }), dot = svg('circle', { class: 'dot', r: 4 });
  const cross = svg('line', { class: 'cross' });
  const grid = [0, 0.5, 1].map(() => svg('line', { class: 'gr' }));
  const tops = [h('span'), h('span'), h('span', {}, '0')];
  const tip = h('div.m-mth-tip', { hidden: true });
  let top = TOPS[0], small = 0, hover = null;
  const p = plot('Power over the last 60 seconds', draw);
  p.svg.append(...grid, area, line, cross, dot);
  p.box.append(tip);
  p.box.addEventListener('pointermove', (e) => { hover = e.clientX - p.box.getBoundingClientRect().left; draw(); });
  p.box.addEventListener('pointerleave', () => { hover = null; draw(); });

  function draw() {
    if (!p.w || !p.h) return;
    const now = performance.now(), H = p.h - 1;
    const pts = m.history.filter((s) => now - s.at <= SPAN_MS);
    const max = pts.reduce((a, s) => Math.max(a, s.w || 0), 0);
    const want = TOPS.find((t) => max <= t * 0.95) || TOPS[TOPS.length - 1];
    if (want >= top) { top = want; small = 0; } else if (!small) small = now; else if (now - small > 10000) { top = want; small = 0; }
    put(tops[0], `${top} W`); put(tops[1], String(top / 2));
    const x = (s) => p.w - (now - s.at) / SPAN_MS * p.w;
    const y = (w) => 5 + (H - 5) * (1 - w / top);
    grid.forEach((g, k) => { for (const [a, v] of [['x1', 0], ['x2', p.w], ['y1', y(top * k / 2)], ['y2', y(top * k / 2)]]) g.setAttribute(a, v); });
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
    const last = pts[pts.length - 1];
    const ok = last && last.w != null;
    dot.style.display = ok ? '' : 'none';
    if (ok) { dot.setAttribute('cx', Math.min(p.w - 5, x(last))); dot.setAttribute('cy', y(last.w)); }
    const near = hover == null ? null : pts.filter((s) => s.w != null).reduce((b, s) => (!b || Math.abs(x(s) - hover) < Math.abs(x(b) - hover) ? s : b), null);
    cross.style.display = near ? '' : 'none';
    tip.hidden = !near;
    if (near) {
      const cx = x(near);
      for (const [a, v] of [['x1', cx], ['x2', cx], ['y1', 0], ['y2', H]]) cross.setAttribute(a, v);
      const ago = Math.round((now - near.at) / 1000);
      put(tip, `${fmt(near.w, 1)} W, ${ago ? `${ago} s ago` : 'now'}`);
      tip.style.left = `${Math.max(48, Math.min(p.w - 48, cx))}px`;
    }
  }

  const stat = (v, label, title = null) => h('div.m-mth-stat', { title }, v, h('span', {}, label));
  const draw1 = card('Power draw', 'How much electricity the motors use now, and over the last minute.', [
    'Each motor reports its voltage U, its current I and how hard it is driven (its duty d). Power is voltage × duty × current, plus about 0.03 A for each motor’s electronics.',
    EQ.power,
    'Adding power up over time gives energy: 1 Wh is one watt for an hour. This is an estimate, not a meter on the cable, and it leaves out the controller board and the losses in the power supply.',
  ], { head: [face(EQ.power)] },
  h('div.m-mth-stats', {}, h('div.m-mth-hero', {}, watts.el, h('span', {}, likeHead, h('br'), like)), stat(volt, 'supply'), stat(amps, 'drawn'), stat(energy, 'used so far', 'Since this arm was selected')),
  h('div.m-mth-chart', {}, h('div.m-mth-ylab', { 'aria-hidden': 'true' }, ...tops), p.box),
  h('div.m-mth-xlab', { 'aria-hidden': 'true' }, h('span', {}, '60 s ago'), h('span', {}, '30 s'), h('span', {}, 'now')));

  const rows = ALL.map((i) => {
    const r = { bar: h('i'), w: mono(), ma: mono(), temp: mono() };
    r.tr = h('tr', {}, h('th', { scope: 'row' }, num(i), h('span.m-mth-name', {}, m.name(i))),
      h('td.m-mth-tcell', {}, h('div.m-mth-bar', { 'aria-hidden': 'true', style: { '--jc': `var(--j${i + 1})` } }, r.bar)), h('td', {}, r.w), h('td', {}, r.ma), h('td', {}, r.temp));
    return r;
  });
  const total = mono();
  const each = card('Each motor', 'Which motor uses the most, and how warm each one is.', [
    'Holding still takes current even though nothing moves, and all of that power becomes heat in the winding (about 4.4 Ω).',
    EQ.heat,
    'The heat grows with the current squared, so twice the torque makes four times the heat. The motors switch themselves off at about 70 °C.',
  ], { head: [face(EQ.heat)] }, h('table.m-mth-table', {},
    h('thead', {}, h('tr', {}, h('th', { scope: 'col' }, h('span.sr', {}, 'Motor')), h('td'), h('th', { scope: 'col' }, 'W'), h('th', { scope: 'col' }, 'mA'), h('th', { scope: 'col' }, '°C'))),
    h('tbody', {}, ...rows.map((r) => r.tr)),
    h('tfoot', {}, h('tr', {}, h('th', { scope: 'row', colspan: 2 }, 'All six'), h('td', {}, total), h('td'), h('td')))));

  let calm = null;                    // 10 s average, so the comparison does not flicker
  return topicView('is-power', [draw1, each], (d) => {
    const w = d.arm?.watts;
    calm = w == null ? null : calm == null ? w : calm + (w - calm) * 0.01;
    watts.set(fmt(w, 1));
    put(likeHead, calm == null ? 'No readings' : 'About as much as');
    put(like, calm == null ? 'from the motors' : LIKE.find(([t]) => calm < t)[1]);
    put(volt, d.arm ? `${fmt(d.arm.volt, 1)} V` : NONE);
    put(amps, d.arm ? `${fmt(d.arm.amps)} A` : NONE);
    put(energy, m.energyJ < 360 ? `${Math.round(m.energyJ)} J` : `${fmt(m.energyJ / 3600)} Wh`);
    const scale = Math.max(1, ...d.readings.map((r) => r?.watts || 0));
    rows.forEach((r, i) => {
      const x = d.readings[i];
      scaleX(r.bar, (x?.watts || 0) / scale);
      put(r.w, fmt(x?.watts)); put(r.ma, x ? String(Math.round(x.amps * 1000)) : NONE); put(r.temp, x?.temp == null ? NONE : String(x.temp));
    });
    put(total, fmt(w));
    draw();
  });
}

// ---------------------------------------------------------------- Pose
function compass(o) {                 // where the gripper points, in words
  const el = o.elevation / DEG, hd = o.heading / DEG;
  const v = el > 70 ? 'straight up' : el < -70 ? 'straight down' : el > 10 ? 'up' : el < -10 ? 'down' : 'level';
  if (Math.abs(el) > 70) return `Pointing ${v}`;
  const a = Math.abs(hd), side = hd > 0 ? 'left' : 'right';
  const hz = a < 20 ? 'forwards' : a < 70 ? `forwards and ${side}` : a < 110 ? side : a < 160 ? `backwards and ${side}` : 'backwards';
  return `Pointing ${hz}, ${v}`;
}
function poseView(m) {
  const xyz = [['x', 'forwards'], ['y', 'left'], ['z', 'up']].map(([a, w]) => { const v = mono('.m-mth-mid'); return { v, el: h('div.m-mth-xyz', {}, h('b', {}, a), h('span', {}, w), v, h('small', {}, 'mm')) }; });
  const reach = mono(), speed = mono();
  const where = card('Tip position', 'The gripper tip, measured from the base.', [
    'Start at the base and follow the arm: turn by the first joint, go along the first part, turn by the second, and so on. This is called forward kinematics.',
    'Zero is a fixed point on the table under the base, 39 mm behind the first motor’s axis. Reach is measured from the shoulder joint.',
  ], {}, ...xyz.map((r) => r.el),
  h('dl.m-mth-dl', {}, h('dt', {}, 'Reach'), h('dd', {}, reach), h('dt', {}, 'Tip speed'), h('dd', {}, speed)));

  const cells = Array.from({ length: 3 }, () => Array.from({ length: 4 }, () => mono()));
  const points = h('p.m-mth-line'), head = mono(), elev = mono(), twist = mono();
  const matrix = card('Tip as a matrix', 'Which way the gripper points, and where it is.', [
    'The first three columns are the directions of the gripper’s own x, y and z arrows. The last column is its position in metres. The bottom row lets turns and moves be multiplied together, one matrix per joint.',
    EQ.fk,
    'Heading is the compass direction of the gripper, elevation its slope, and twist how far it is rolled over. Roll, pitch and yaw would jump around here, because the gripper is level so often (gimbal lock).',
  ], { head: [face(EQ.chain)] },
  h('table.m-mth-mat', {},
    h('thead', {}, h('tr', {}, h('th', { scope: 'colgroup', colspan: 3 }, 'which way it points'), h('th', { scope: 'col' }, 'place, m'))),
    h('tbody', {}, ...cells.map((r) => h('tr', {}, ...r.map((c) => h('td', {}, c)))), h('tr.is-fixed', {}, ...['0', '0', '0', '1'].map((t) => h('td', {}, h('span.m-mth-v', {}, t)))))),
  points,
  h('div.m-mth-trio', {}, ...[['Heading', head], ['Elevation', elev], ['Twist', twist]].map(([t, v]) => h('div', {}, h('span', {}, t), v))));

  const rows = ALL.map((i) => { const r = { q: mono(), v: mono() }; r.tr = h('tr', {}, h('th', { scope: 'row' }, num(i), h('span.m-mth-name', {}, m.name(i))), h('td', {}, r.q), h('td', {}, r.v)); return r; });
  const joints = card('Joint angles', 'Each motor’s angle and how fast it turns.', [
    'A sensor in each motor splits a full turn into 4096 steps. ArmLab counts from the middle of the joint’s calibrated range.',
    EQ.rad,
    'One radian is 57.3°, the angle where the arc is as long as the radius. The gripper’s speed is in % of its opening per second.',
  ], {}, h('table.m-mth-table', {},
    h('thead', {}, h('tr', {}, h('th', { scope: 'col' }, h('span.sr', {}, 'Motor')), h('th', { scope: 'col' }, 'rad'), h('th', { scope: 'col' }, '°/s'))),
    h('tbody', {}, ...rows.map((r) => r.tr))));

  return topicView('is-pose', [where, matrix, joints], (d) => {
    const { p, R } = d.f.tip;
    xyz.forEach((r, k) => put(r.v, fmt(p[k] * 1000, 1)));
    const s = d.f.joints[1].p;
    put(reach, `${Math.round(Math.hypot(p[0] - s[0], p[1] - s[1], p[2] - s[2]) * 1000)} of ${Math.round(MAX_REACH * 1000)} mm`);
    put(speed, d.tipSpeed == null ? NONE : `${Math.round(d.tipSpeed * 1000)} mm/s`);
    cells.forEach((r, i) => r.forEach((c, j) => put(c, fmt(j < 3 ? R[3 * i + j] : p[i], 3))));
    const o = d.point;
    put(points, compass(o));
    put(head, `${fmt(o.heading / DEG, 1)}°`); put(elev, `${fmt(o.elevation / DEG, 1)}°`); put(twist, `${fmt(o.twist / DEG, 1)}°`);
    rows.forEach((r, i) => { put(r.q, fmt(d.q[i], 3)); put(r.v, fmt(d.speeds[i], 1)); });
  });
}

// ---------------------------------------------------------------- Jacobian
const JROWS = [['forwards', 'x'], ['left', 'y'], ['up', 'z'], ['tilt', 'x'], ['tilt', 'y'], ['tilt', 'z']];
const MOVES = [['forwards', 'backwards'], ['left', 'right'], ['up', 'down']];
const TINT = [0.45, 1];               // a cell is fully tinted at this value: m/rad, rad/rad
const FREEDOM = [[70, 'Very free'], [35, 'Free'], [10, 'Getting stiff'], [-1, 'Nearly stuck']];
const NEAR_SINGULAR = 0.025;          // m/rad, as in twin-maths.js

/** Name the ellipsoid's axes by the line from the shoulder to the tip: along it, across it (in the
 *  upright plane the arm works in) and sideways. Up or forwards would not fit an arm reaching diagonally. */
function nameAxes(man, f) {
  const p = f.tip.p, s = f.joints[1].p, a = Math.atan2(p[1] - f.joints[0].p[1], p[0] - f.joints[0].p[0]);
  const c = Math.cos(a), n = Math.sin(a), out1 = (p[0] - s[0]) * c + (p[1] - s[1]) * n, up = p[2] - s[2], len = Math.hypot(out1, up) || 1;
  const x = out1 / len, z = up / len;
  const ref = [['along the arm', [c * x, n * x, z]], ['side to side', [-n, c, 0]], ['across the arm', [-c * z, -n * z, x]]];
  const left = new Set([0, 1, 2]), out = [];
  const pairs = [0, 1, 2].flatMap((k) => ref.map(([name, v], r) => ({ k, r, name, fit: Math.abs(v[0] * man.axes[k][0] + v[1] * man.axes[k][1] + v[2] * man.axes[k][2]) }))).sort((x, y) => y.fit - x.fit);
  for (const c of pairs) if (!out[c.k] && left.delete(c.r)) out[c.k] = c.name;
  return out;
}
function jacobianView(m) {
  const pick = (i) => m.ctx.keys.select(i);
  const heads = ARM.map((i) => h('th', { scope: 'col' }, h('button.m-mth-col', { type: 'button', onclick: () => pick(i), title: `Select ${m.name(i)} (key ${i + 1})` }, num(i), h('span', {}, m.name(i)))));
  const cells = JROWS.map((_, r) => ARM.map((i) => { const v = mono(); return { v, td: h('td', { onclick: () => pick(i), style: { '--jc': `var(--j${i + 1})` } }, v) }; }));
  const say = h('p.m-mth-line.m-mth-say');
  const big = card('Jacobian', 'How the tip moves when each motor turns. One column per motor.', [
    'J turns motor speeds into tip speed. Each column shows what happens when only that motor turns: the top three numbers move the tip, the bottom three tilt it.',
    EQ.jac,
    'A column is the motor’s axis z crossed with the line from that axis to the tip, so a long reach gives big numbers.',
    EQ.column,
  ], { head: [face(EQ.speed)] },
  h('table.m-mth-jac', {},
    h('thead', {}, h('tr', {}, h('td'), ...heads, h('td'))),
    h('tbody', {}, ...cells.map((r, k) => h(`tr${k === 3 ? '.is-second' : ''}`, {}, h('th', { scope: 'row' }, JROWS[k][0], h('small', {}, JROWS[k][1])), ...r.map((c) => c.td),
      k % 3 === 0 ? h('td.m-mth-unit', { rowspan: 3 }, k ? 'rad/rad' : 'm/rad') : null)))),
  say);

  const pct = bigNumber('%'), word = h('span.m-mth-free'), gauge = h('i.fill'), best = h('i.best');
  const dirs = [0, 1, 2].map(() => { const r = { name: h('span'), bar: h('i'), v: mono() }; r.el = h('div.m-mth-dir', {}, r.name, h('div.m-mth-bar', { 'aria-hidden': 'true' }, r.bar), r.v); return r; });
  const cond = mono(), warn = h('p.m-mth-line.m-mth-warn');
  const free = card('Freedom to move', 'How easily the tip can move each way from here.', [
    'Try every mix of motor speeds of the same total size, and the tip speeds form an egg shape: the ellipsoid on the arm. The bars are its three half-lengths, called singular values.',
    EQ.freedom,
    'Multiplied together they give the manipulability w, compared here with the best this arm can do anywhere. The condition number is longest ÷ shortest; 1 would be a perfect ball.',
  ], { head: [face(EQ.volume)] },
  h('div.m-mth-hero', {}, pct.el, h('span', {}, 'of this arm’s best', h('br'), word)),
  h('div.m-mth-gauge', { 'aria-hidden': 'true' }, gauge, best),
  h('p.m-mth-cap', {}, 'Tip speed for the same motor speed, m/rad'),
  ...dirs.map((r) => r.el),
  h('dl.m-mth-dl', {}, h('dt', {}, 'Condition number'), h('dd', {}, cond)), warn);

  return topicView('is-jac', [big, free], (d) => {
    const sel = m.ctx.keys.selected;
    heads.forEach((t, i) => t.firstChild.setAttribute('aria-pressed', String(i === sel)));
    cells.forEach((r, k) => r.forEach((c, i) => {
      const v = d.J[k][i], zero = Math.abs(v) < 0.0005;
      put(c.v, zero ? '0' : fmt(v, 3));
      c.td.style.setProperty('--a', clamp01(Math.abs(v) / TINT[k < 3 ? 0 : 1]).toFixed(2));
      c.td.classList.toggle('is-zero', zero);
      c.td.classList.toggle('is-sel', i === sel);
    }));
    if (sel < 5) {
      const v = [0, 1, 2].map((r) => d.J[r][sel]), mm = Math.hypot(...v) * DEG * 1000;
      const k = [0, 1, 2].reduce((b, r) => (Math.abs(v[r]) > Math.abs(v[b]) ? r : b), 0);
      put(say, mm < 0.3 ? `Turn ${m.name(sel)} by 1° and the tip hardly moves: it only tilts.`
        : `Turn ${m.name(sel)} by 1° and the tip moves ${fmt(mm, 1)} mm, mostly ${MOVES[k][v[k] < 0 ? 1 : 0]}.`);
    } else put(say, `${m.name(5)} opens the jaw. It does not move the tip, so it has no column.`);

    const { sv, cond: c } = d.man, tight = sv[2] < NEAR_SINGULAR;
    pct.set(String(Math.round(d.man.pct)));
    put(word, FREEDOM.find(([p]) => d.man.pct >= p)[1]);
    scaleX(gauge, d.man.pct / 100);
    best.hidden = !m.best;
    best.style.left = `${m.best}%`;
    best.title = `Best so far: ${Math.round(m.best)} %`;
    const names = nameAxes(d.man, d.f);
    dirs.forEach((r, k) => { put(r.name, names[k]); scaleX(r.bar, sv[k] / 0.53); put(r.v, fmt(sv[k])); });
    put(cond, c > 1000 ? 'over 1000' : fmt(c, 1));
    free.classList.toggle('is-tight', tight);
    put(warn, tight ? `It can hardly move ${names[2]} from here: close to a singular pose.` : '');
  });
}

// ---------------------------------------------------------------- IK
const IK_ROWS = [
  ['lambda', 'Damping', 'λ', (v) => String(v)],
  ['maxIter', 'Steps allowed', '', (v) => String(v)],
  ['maxStepDeg', 'Biggest turn per step', '', (v) => `${v}°`],
  ['tolMm', 'Close enough', '', (v) => `${v} mm`],
];
const DECADES = [0.1, 1, 10, 100, 1000];      // mm, the error axis

function ikView(m) {
  const { twin, ui } = m.ctx;
  const rows = IK_ROWS.map(([key, name, sym, show]) => {
    const stops = IK_STOPS[key], end = stops.length - 1;
    const r = { key, stops, show, v: mono(), def: stops.indexOf(IK_DEFAULTS[key]) };
    r.input = h('input', { type: 'range', min: 0, max: end, step: 1, 'aria-label': name });
    r.el = h('div.m-mth-set', {}, h('label', {}, name, sym ? h('i', {}, sym) : null), r.v,
      h('div.m-mth-slide', { style: { '--def': r.def / end } }, h('i.m-mth-def', { title: 'Default' }), r.input));
    r.input.addEventListener('input', () => {
      twin.setIkParams({ [key]: stops[Number(r.input.value)] });
      again('hold');
    });
    r.input.addEventListener('pointerup', () => r.input.blur());
    return r;
  });
  function again(mode) { if (m.ik) m.solve(m.ik.target, m.ik.seed, mode); else m.paint(); }
  const reset = h('button.m-mth-howbtn', { type: 'button', onclick: () => { twin.setIkParams(IK_DEFAULTS); again('hold'); } }, 'Reset');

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
  const near = h('button.m-btn', { type: 'button', onclick: testTarget, title: 'Only the see-through arm moves' }, 'Try a test target');
  const far = h('button.m-btn.m-btn-ghost', { type: 'button', onclick: farTarget, title: 'Only the see-through arm moves' }, 'One out of reach');
  const settings = card('Search settings', 'How the blue handle finds the joint angles.', [
    'Going from a tip position back to joint angles is called inverse kinematics (IK). Each step uses the Jacobian to find small turns that shrink the distance e to the target. Near a stretched-out arm those turns get huge, so damping λ holds them back: low is quick but jumpy, high is calm but slow.',
    EQ.ik,
    'Motors 1 to 4 are solved for position only, always inside their limits. The settings change the real blue handle until you press Reset or reload the page.',
  ], { head: [reset] }, ...rows.map((r) => r.el), h('div.m-mth-btns', {}, near, far));

  const gr = DECADES.map(() => svg('line', { class: 'gr' })), tol = svg('line', { class: 'tol' });
  const base = svg('path', { class: 'base' }), line = svg('path', { class: 'ln' }), dots = svg('g', { class: 'dots' });
  const ylab = DECADES.slice().reverse().map((v) => h('span', {}, v === 1000 ? '1 m' : `${v} mm`));
  const tolLab = h('span.m-mth-tag'), baseLab = h('span.m-mth-tag', {}, 'default settings'), xEnd = h('span');
  const empty = h('p.m-mth-empty', {}, 'Drag the blue handle on the arm, or try a test target.');
  const result = h('p.m-mth-line');
  const p = plot('Distance to the target after each step', draw);
  p.svg.append(...gr, tol, base, line, dots);
  p.box.append(tolLab, baseLab, empty);
  function draw() {
    if (!p.w || !p.h) return;
    const y = (mm) => { const u = (Math.log10(Math.max(0.1, Math.min(1000, mm))) + 1) / 4; return 5 + (p.h - 10) * (1 - u); };
    const hline = (e, v) => { for (const [a, n] of [['x1', 0], ['x2', p.w], ['y1', v], ['y2', v]]) e.setAttribute(a, n); };
    gr.forEach((g, k) => hline(g, y(DECADES[k])));
    const tolMm = twin.ikParams.tolMm;
    hline(tol, y(tolMm));
    put(tolLab, `close enough, ${tolMm} mm`);
    tolLab.style.top = `${y(tolMm)}px`;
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
    while (dots.children.length < show.length) dots.append(svg('circle', { r: 4 }));
    while (dots.children.length > show.length) dots.lastChild.remove();
    show.forEach(([cx, cy], k) => { dots.children[k].setAttribute('cx', cx); dots.children[k].setAttribute('cy', cy); });
    baseLab.hidden = !b.length;
    if (b.length) { const q = b[Math.floor((b.length - 1) * 0.75)]; baseLab.style.left = `${Math.min(p.w - 100, q[0] + 6)}px`; baseLab.style.top = `${Math.max(9, q[1] - 10)}px`; }
    put(xEnd, `${n} steps`);
  }
  const went = card('How the search went', 'Distance left to the target after each step. A steep line is a quick search.', [
    'Each line up the chart is ten times further away (a log scale). The search stops when it is close enough or out of steps.',
    'A flat line means the target is out of reach or a joint is at its limit. A zig-zag means the steps are too big.',
    'The dots on the arm are where the tip was after each step, and the ring is the target. A few far targets fail at any setting: the search can get stuck against a joint limit.',
  ], { head: [face(EQ.ik)] },
  h('div.m-mth-chart', {}, h('div.m-mth-ylab.is-log', { 'aria-hidden': 'true' }, ...ylab), p.box),
  h('div.m-mth-xlab', { 'aria-hidden': 'true' }, h('span', {}, 'start'), xEnd), result);

  return topicView('is-ik', [settings, went], (d) => {
    const pr = twin.ikParams;
    rows.forEach((r) => {
      const k = r.stops.indexOf(pr[r.key]);
      if (Number(r.input.value) !== k) r.input.value = String(k);
      r.input.style.setProperty('--fill', `${k / (r.stops.length - 1) * 100}%`);
      const text = r.show(pr[r.key]);
      put(r.v, text);
      r.input.setAttribute('aria-valuetext', text);
      r.el.classList.toggle('is-changed', k !== r.def);
    });
    reset.disabled = !m.ikTuned();
    near.disabled = far.disabled = !!d.st?.cal || !twin.limits;
    const s = m.ik;
    if (!s) put(result, '');
    else {
      const { trace, err } = s.result, n = trace.length - 1, steps = (k) => `${k} step${k === 1 ? '' : 's'}`;
      const sh = d.f.joints[1].p, away = Math.hypot(...s.target.map((v, k) => v - sh[k]));
      const best = Math.min(...trace.map((t) => t.err)) * 1000;
      let t = err * 1000 < pr.tolMm ? `Found it in ${steps(n)}, ${fmt(err * 1000, 1)} mm away.`
        : away > MAX_REACH ? `Out of reach: ${Math.round(best)} mm is the closest it got.`
          : `Ran out of steps, still ${fmt(err * 1000, 1)} mm away.`;
      if (s.base) t += s.base.err * 1000 < IK_DEFAULTS.tolMm ? ` Default settings: ${steps(s.base.trace.length - 1)}.` : ` Default settings: ${fmt(s.base.err * 1000, 1)} mm away.`;
      put(result, t);
    }
    draw();
  });
}

// ---------------------------------------------------------------- Specs
function specsView(m) {
  const c = m.ctx.config, servo = m.ctx.store.hello?.servo || {}, e = servo.eeprom || {}, g = servo.gripper || {};
  const links = m.model.links, zero = fk(m.model, poseToRad(m.model, [0, 0, 0, 0, 0, 30]));
  const mm = (a, b) => `${Math.round(Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]) * 1000)} mm`;
  const kg = (n) => `${Math.round(links[n].mass * 1000)} g`;
  const j = zero.joints, val = (v, unit = '', dflt = NONE) => (v == null ? dflt : `${v}${unit}`);
  const speed = mono();
  const list = (rows) => h('dl.m-mth-dl.m-mth-specs', {}, ...rows.flatMap(([k, v]) => [h('dt', {}, k), h('dd', {}, v instanceof Node ? v : h('span.m-mth-v', {}, v))]));
  const loop = card('Control loop', 'How ArmLab talks to the motors.', ['What ArmLab uses right now, from its settings file (config.json). The motors ramp up and down by themselves at the acceleration shown.'], {}, list([
    ['Control loop', val(c.loop_hz, ' Hz')], ['Screen updates', val(c.broadcast_hz, ' Hz')], ['Leader arm read', val(c.leader?.loop_hz, ' Hz')],
    ['Speed now', speed], ['Top joint speed', val(c.max_joint_speed_dps, ' °/s')], ['Top gripper speed', val(c.max_gripper_speed_pps, ' %/s')],
    ['Acceleration', servo.accel ? `${Math.round(servo.accel * 100 * 360 / SERVO.TICKS)} °/s²` : NONE],
    ['Soft limit margin', val(c.soft_margin_frac == null ? null : Math.round(c.soft_margin_frac * 100), ' %')],
    ['Jog stops if the page is silent', val(c.heartbeat_timeout_s, ' s')], ['Motor bus', c.baud ? `${c.baud / 1e6} Mbit/s` : NONE],
  ]));
  const motor = card('Motor: STS3215, 12 V', 'The same motor sits in all six joints.', ['Torque, current and resistance are from the maker’s data sheet. The gains and the gripper limits are what ArmLab writes to the motors when it connects.'], {}, list([
    ['Stall torque at 12 V', `${fmt(SERVO.STALL_NM)} N·m`], ['Rated torque', `${fmt(SERVO.RATED_NM)} N·m`], ['Torque per amp', `${fmt(SERVO.KT)} N·m/A`],
    ['Winding', `about ${fmt(SERVO.R_OHM, 1)} Ω`], ['Idle current', `${SERVO.IDLE_A} A`], ['Sensor', `${SERVO.TICKS} steps, ${(360 / SERVO.TICKS).toFixed(3)}°`],
    ['Position gains', `P ${val(e.P_Coefficient)}  I ${val(e.I_Coefficient)}  D ${val(e.D_Coefficient)}`],
    ['Gripper power limit', val(g.Max_Torque_Limit == null ? null : g.Max_Torque_Limit / 10, ' %')], ['Gripper overload trip', val(g.Overload_Torque, ' %')], ['Load warning', val(c.load_warn_pct, ' %')],
  ]));
  const arm = card('Arm model', 'The weights and lengths behind the sums.', ['From the arm’s CAD model (the URDF file that also draws the 3D arm). Each weight includes the motor in that part. Cables, screws and the controller board are left out, so a real arm is a little heavier.'], {}, list([
    ['Base', kg('base_link')], ['Shoulder', kg('shoulder_link')], ['Upper arm', `${kg('upper_arm_link')}, ${mm(j[1].p, j[2].p)}`], ['Lower arm', `${kg('lower_arm_link')}, ${mm(j[2].p, j[3].p)}`],
    ['Wrist', `${kg('wrist_link')}, ${mm(j[3].p, j[4].p)}`], ['Gripper', `${kg('gripper_link')}, ${mm(j[4].p, zero.tip.p)}`], ['Moving jaw', kg('moving_jaw_so101_v1_link')],
    ['Whole arm', `${Math.round(zero.com.reduce((s, k) => s + k.mass, 0) * 1000)} g`], ['Furthest reach', `${Math.round(MAX_REACH * 1000)} mm`], ['Gravity', `${fmt(G)} m/s²`],
  ]));
  return topicView('is-specs', [loop, motor, arm], (d) => {
    const pc = d.st?.speed_pct;
    put(speed, pc == null || !c.max_joint_speed_dps ? NONE : `${pc} %, ${Math.round(c.max_joint_speed_dps * pc / 100)} °/s`);
  });
}

export const TOPICS = [
  { id: 'torque', name: 'Torque', layers: ['strain'], view: torqueView },
  { id: 'power', name: 'Power', layers: ['strain'], view: powerView },
  { id: 'pose', name: 'Pose', layers: ['axes'], view: poseView },
  { id: 'jacobian', name: 'Jacobian', layers: ['axes', 'ellipsoid'], view: jacobianView },
  { id: 'ik', name: 'IK', layers: [], view: ikView },
  { id: 'specs', name: 'Specs', layers: ['mass'], view: specsView },
];
