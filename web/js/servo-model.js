// servo-model.js - what the STS3215 readings mean: torque, strain and power. Pure functions (tested in
// server/tests/kinematics.test.mjs). Every result is an estimate: the servo has no torque sensor.
//
// Numbers are the maker's data sheet for the 12 V motor (STS3215-C018 / C047).
export const SERVO = Object.freeze({
  KT: 1.079,          // N.m at the output per amp of motor current, gear losses included
  STALL_NM: 2.942,    // most it can give at 12 V; grows and falls with the voltage
  RATED_NM: 0.981,    // can be held for a long time
  STALL_V: 12,
  R_OHM: 4.44,        // 12 V / 2.7 A
  IDLE_A: 0.03,       // the electronics of one motor
  TICKS: 4096,        // sensor steps per turn
  GRIP_SHARE: 0.5,    // ArmLab caps the gripper at half power (GRIPPER_EEPROM_CONFIG)
});
/** Above this share of stall the servo's own overload protection may cut in. */
export const SHORT_SHARE = 0.8;

const GRIPPER = 5;
// States in which the readings in the state frame are fresh. In the others (FAULT, DISCONNECTED,
// ABSENT, NEEDS_SETUP, MOTOR_SETUP) the server keeps sending the last ones it had.
const LIVE_STATES = new Set(['RELAXED', 'HOLDING', 'MOVING', 'PLAYING', 'TELEOP', 'TEACH', 'CALIBRATING']);
// A program has the virtual follower: ABSENT for the controls, but its readings are fresh.
export const isLive = (st) => !!st && (LIVE_STATES.has(st.state) || !!st.program?.driving);

/** Most torque motor i can give at this voltage, N.m. */
export const stallNm = (i, volt) => SERVO.STALL_NM * ((volt > 0 ? volt : SERVO.STALL_V) / SERVO.STALL_V)
  * (i === GRIPPER ? SERVO.GRIP_SHARE : 1);

/** One joint of the state frame -> { torque N.m, amps, watts, volt, temp }, or null without a fresh
 *  reading. Present_Current is the current in the motor winding; the supply only delivers it for the
 *  part of the time the driver is on (the duty = load %), so power is volt x duty x current. */
export function readJoint(j) {
  if (!j || j.raw == null || j.warn === 'comm' || j.current_ma == null || !(j.volt > 0)) return null;
  const amps = Math.abs(j.current_ma) / 1000;
  const duty = Math.min(1, Math.abs(j.load || 0) / 100);
  return { torque: SERVO.KT * amps, amps, watts: j.volt * (duty * amps + SERVO.IDLE_A), volt: j.volt, temp: j.temp };
}

/** The whole arm: { watts, amps (from the supply), volt }, or null when any motor has no reading. */
export function readArm(readings) {
  if (readings.length !== 6 || readings.some((r) => !r)) return null;
  const watts = readings.reduce((s, r) => s + r.watts, 0);
  const volt = readings.reduce((s, r) => s + r.volt, 0) / 6;
  return { watts, volt, amps: watts / volt };
}

/** Share of the most a motor can give -> word, level ('' | 'warn' | 'crit') and what it means. */
const STRAIN = [
  [0.05, 'Resting', '', 'Almost nothing to hold.'],
  [0.33, 'Easy', '', 'Fine for a long time.'],
  [0.5, 'Working', '', 'Fine for a while.'],
  [SHORT_SHARE, 'Hard', 'warn', 'It will heat up.'],
  [Infinity, 'Too much', 'crit', 'The motor\'s overload protection may cut in.'],
];
export function strainWord(share) {
  const [, word, level, tip] = STRAIN.find(([top]) => share < top) || STRAIN[STRAIN.length - 1];
  return { word, level, tip };
}
