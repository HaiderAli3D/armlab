"""Simulated SO-101 bus: 6 STS3215 servos behind the exact FeetechBus interface.

Model (good enough for UI work and tests, not a physics engine):
  * Each servo has a 256-byte register file; EEPROM is seeded with the real arm's values.
  * Present_Position is in the homed frame: present = (encoder - Homing_Offset) mod 4096,
    so calibration code that rewrites Homing_Offset sees the reading shift like on hardware.
  * Torque_Enable=1: position tracks Goal_Position (clamped to Min/Max_Position_Limit like the
    firmware) at Goal_Speed steps/s (0 = "max", ~3000 steps/s). Torque 0 or 2: stays put,
    and `push(id, raw)` simulates moving the joint by hand.
  * Acceleration, Goal_Position and Goal_Speed are STORED at once but only ACTED ON at the next
    control tick (1 ms or more after the last one), and only those of the last packet: see
    _control_tick. Packets less than 1 ms apart always share a tick here (on the arm: usually).
    in_use(id) tells what the motor acts on. Acceleration does not shape the simulated motion.
  * Temperature ~30 C, voltage 12.2 V (volt=5.0 for the simulated leader). Load = speed part +
    what it takes to hold the arm up against gravity (joints 2-4, torque on; see GRAVITY), and the
    current that goes with it. Both can be overridden for tests.
  * EEPROM (addr < 40) writes are ignored while Lock != 0 and recorded in eeprom_violations.
  * drift=True (the simulated LEADER arm): every servo whose torque is not 1 wanders along a
    slow sinusoid around its range middle (25 % of the span, 6-11 s periods), as if someone
    were moving the leader by hand. push(id, raw) pauses that servo's drift for 3 s.
  * Motor setup (PROTOCOL.md "Motor setup"): motors are physical SLOTS 1..6 (slot = joint =
    position in the daisy chain `chain`). Packets are addressed by each slot's ID register, so
    several slots can share an ID (fresh=True: all six on ID 1, like new STS3215s): they then
    collide (ping False, reads None, raw calls "garbled", writes reach all of them). Each slot
    has its own Baud_Rate; only slots at the bus baud and wired (chain[:connected_upto], or the
    single `plugged` slot in loose mode) answer.
  * move_by_hand(id, raw): a limp joint goes there at HAND_STEPS_PER_S, as if someone moved it (the
    virtual leader of the Arms menu, which has no drift).
  * servo_model (tests only, empty by default): {id: {...}} makes that powered joint a real, loaded
    one: P-only position loop, motor lag, acceleration ramp, gravity and friction, with the values
    measured on a real arm (SERVO_MODEL; the dict overrides them, "load": 2 = twice the weight).
    Without it a joint goes exactly where it is told (`ideal`).
Time advances with the wall clock (realtime=True) or only via step(dt) (realtime=False).
"""
from __future__ import annotations

import math
import time

from .feetech import (BAUD_CODES, BROADCAST_ID, CODE_BAUDS, REG, TORQUE_ENABLE_ADDR as TORQUE_ADDR,
                      check_write, checksum, decode_sm, encode_sm, to_le)
from .gravity import GRAVITY, hold_torques

# id: (present_pos, min, max, homing_offset_raw)  -- measured on the workshop arm
SEED = {
    1: (1963, 569, 3253, 3853),
    2: (843, 1374, 3118, 2763),
    3: (3066, 874, 3051, 1302),
    4: (2894, 1745, 3211, 1528),
    5: (1119, 0, 4095, 194),
    6: (1578, 1532, 3022, 4094),
}

# The leader: same calibration (limits + homing offsets) as the follower, posed mid-range
# (gripper at 30 % open).
LEADER_SEED = {
    sid: ((int(mn + 0.3 * (mx - mn)) if sid == 6 else (mn + mx) // 2), mn, mx, off)
    for sid, (_pos, mn, mx, off) in SEED.items()
}

FAST_STEPS_PER_S = 3000.0   # what Goal_Speed=0 means in the sim
CONTROL_TICK_S = 0.001
MOTION_REGS = ("Acceleration", "Goal_Position", "Goal_Speed")
FACTORY_MAX_ACCEL = 50
EEPROM_END = 40
DRIFT_PERIODS = {1: 9.0, 2: 7.0, 3: 6.0, 4: 8.0, 5: 11.0, 6: 10.0}   # s, per servo
DRIFT_AMP_FRAC = 0.25            # of the calibrated span, each side of the middle
DRIFT_MAX_STEPS_PER_S = 1500.0   # drift never moves faster than this (smooth resume after push)
DRIFT_PAUSE_S = 3.0              # push() pauses the drift on that servo this long
HAND_STEPS_PER_S = 1024.0        # move_by_hand(): 90 deg/s
WIGGLE_PERIOD_S = 0.8            # sim_wiggle(): one back-and-forth
STALL_NM = 2.942                 # STS3215 at 12 V: load 100 %
CURRENT_PER_LOAD = 4.2           # Present_Current units (6.5 mA) per % load: torque / 1.079 N.m/A
# A loaded STS3215 (P 16), fitted to 36 steps and ramps of a real SO-101's shoulder and elbow
# (2026-12-15). Ticks: the position error that gives that torque.
SERVO_MODEL = {
    "duty": 0.00445,             # motor duty per tick of error
    "per_nm": 38.5,              # ticks that hold 1 N.m of gravity
    "f0": 0.3, "mu": 0.63,       # friction while moving: f0 + mu * (ticks of gravity)
    "stick": 1.46,               # friction at rest, times that
    "load": 1.0,                 # weight, times the bare arm's
    "delay": 0.018,              # s from a goal on the wire to the motor acting on it
    "v0": 4465.0, "tau": 0.0475, # no-load speed (ticks/s), motor time constant (s)
    "kd": 0.045,                 # D term: ticks of error per tick/s off the motor's own ramp
}
LOAD_MAX = 45.0                  # %, below load_warn_pct: the sim never warns by itself
SQUEEZE_PER_TICK = 0.5           # load % per tick a powered joint is held short of its goal by an
                                 # obstacle (P-only loop), up to its Torque_Limit


def _a(name):
    return REG[name][0]


class SimBus:
    is_sim = True

    def __init__(self, port: str = "SIM", baud: int = 1_000_000, timeout: float = 0.02,
                 realtime: bool = True, seed: dict | None = None, drift: bool = False,
                 fresh: bool = False, ids: dict | None = None, bauds: dict | None = None,
                 chain: list | None = None, volt: float = 12.2):
        self.port = port
        self.volt_raw = int(round(float(volt) * 10))   # Present_Voltage (0.1 V units)
        self.drift = bool(drift)
        self._drift_t = 0.0                   # sim time seen by the drift (s)
        self._drift_pause: dict[int, float] = {}   # id -> drift time when drift resumes
        self.baud = baud
        self.timeout = timeout
        self.realtime = realtime
        self._open = False
        self._last = time.perf_counter()
        self.mem: dict[int, bytearray] = {}
        self._enc: dict[int, float] = {}      # absolute encoder angle in steps (float)
        self._vel: dict[int, float] = {}      # steps/s of the last step
        self._written: dict[int, set[str]] = {}   # motion registers in the last packet, not used yet
        self._use: dict[int, dict] = {}       # what the motor acts on (see in_use)
        self._since_tick = 0.0
        # test / demo knobs
        self.load_override: dict[int, float] = {}   # id -> load % (signed)
        self._hold: dict[int, float] = {}           # id -> load % against gravity, set by step()
        self.temp_override: dict[int, int] = {}     # id -> deg C
        self.speed_override: dict[int, float] = {}  # id -> steps/s: a motor that can't go faster
        self.servo_model: dict[int, dict] = {}      # id -> SERVO_MODEL overrides (see the top)
        # id -> homed position it can't go below (something in the gripper): a powered joint
        # pushing on it reads a load that grows with how far its goal is past it, up to its
        # Torque_Limit (PROTOCOL.md "Grip")
        self.obstacle: dict[int, float] = {}
        self._squeeze: dict[int, float] = {}
        self._loaded: dict[int, dict] = {}          # its state: speed, ramp, goals on their way
        self.offline: set[int] = set()              # ids that do not answer
        self.fail = False                           # True -> every call raises OSError
        self.damping_supported = True               # False -> Torque_Enable=2 reads back 0
        self.write_log: list[tuple[int, int, int, int]] = []   # (id, addr, value, size)
        self.eeprom_violations: list[tuple[int, int, int]] = []
        # wiring (motor setup)
        self.chain: list[int] = [int(c) for c in (chain or sorted((seed or SEED).keys()))]
        self.connected_upto = len(self.chain)
        self.loose = False
        self.plugged: int | None = None
        self.drift_hold = False
        self._wiggle: dict[int, tuple[float, float, float, float]] = {}  # slot -> (t0, base, amp, secs)
        self._hand: dict[int, float] = {}     # slot -> homed position move_by_hand() goes to
        self._t = 0.0                         # sim time (s), advanced by step()
        for sid, (pos, mn, mx, off) in (seed or SEED).items():
            if fresh:
                mn, mx, pos, off = 0, 4095, (pos + decode_sm(off, 11)) % 4096, 0
            m = bytearray(256)
            self.mem[sid] = m
            self._set(sid, "Model_Number", 777)
            self._set(sid, "ID", sid)
            self._set(sid, "Return_Delay_Time", 250)   # factory default; Arm sets 0
            self._set(sid, "Response_Status_Level", 1)
            self._set(sid, "Min_Position_Limit", mn)
            self._set(sid, "Max_Position_Limit", mx)
            self._set(sid, "Max_Torque_Limit", 1000)
            self._set(sid, "P_Coefficient", 32)
            self._set(sid, "D_Coefficient", 32)
            self._set(sid, "Protection_Current", 500)
            self._set(sid, "Homing_Offset", off)
            self._set(sid, "Overload_Torque", 80)
            self._set(sid, "Torque_Limit", 1000)
            self._set(sid, "Maximum_Acceleration", FACTORY_MAX_ACCEL)
            self._set(sid, "Lock", 1)
            self._set(sid, "Present_Voltage", self.volt_raw)
            self._set(sid, "Present_Temperature", 30)
            self._enc[sid] = float((pos + decode_sm(off, 11)) % 4096)
            self._vel[sid] = 0.0
            self._set(sid, "Goal_Position", pos)
            self._written[sid] = set()
            self._use[sid] = {"accel": FACTORY_MAX_ACCEL, "goal": pos, "speed": 0}
            if fresh:
                self._set(sid, "ID", 1)
            if ids and sid in ids:
                self._set(sid, "ID", int(ids[sid]))
            if bauds and sid in bauds:
                self._set(sid, "Baud_Rate", BAUD_CODES[int(bauds[sid])])
            self._refresh(sid)

    # -- register helpers ----------------------------------------------------------------------
    def _set(self, sid, name, value):
        addr, size = REG[name]
        self.mem[sid][addr:addr + size] = to_le(value, size)

    def _get(self, sid, name) -> int:
        addr, size = REG[name]
        return int.from_bytes(self.mem[sid][addr:addr + size], "little")

    def _offset(self, sid) -> int:
        return decode_sm(self._get(sid, "Homing_Offset"), 11)

    def _present(self, sid) -> float:
        return (self._enc[sid] - self._offset(sid)) % 4096

    def _limits(self, sid):
        return self._get(sid, "Min_Position_Limit"), self._get(sid, "Max_Position_Limit")

    def _refresh(self, sid):
        """Recompute the Present_* registers from the internal state."""
        pos = int(round(self._present(sid))) % 4096
        self._set(sid, "Present_Position", pos)
        v = int(round(self._vel[sid]))
        self._set(sid, "Present_Velocity", encode_sm(max(-32767, min(32767, v)), 15))
        if sid in self.load_override:
            load = self.load_override[sid]
        elif sid in self._squeeze:
            load = -self._squeeze[sid]
        else:
            load = self._vel[sid] / FAST_STEPS_PER_S * 40.0 + self._hold.get(sid, 0.0)
            load = max(-LOAD_MAX, min(LOAD_MAX, load))
        self._set(sid, "Present_Load", encode_sm(int(round(max(-100, min(100, load)) * 10)), 10))
        self._set(sid, "Present_Temperature", self.temp_override.get(sid, 30))
        self._set(sid, "Present_Voltage", self.volt_raw)
        self._set(sid, "Moving", 1 if abs(self._vel[sid]) > 1 else 0)
        self._set(sid, "Present_Current", int(round(abs(load) * CURRENT_PER_LOAD)))

    def _update_hold(self):
        """Load of the joints that hold the arm up. Nothing while limp (and never on a leader)."""
        self._hold.clear()
        on = [s for s in GRAVITY if s in self.mem and self._get(s, "Torque_Enable") == 1]
        if not on:
            return
        for s, tau in self._gravity().items():
            if s in on:
                self._hold[s] = tau / STALL_NM * 100.0

    def _gravity(self) -> dict[int, float]:
        """N.m that holds up joints 2-4 where they are now."""
        angles = {}
        for s in GRAVITY:
            mn, mx = self._limits(s)
            if mx <= mn:
                mn, mx = 0, 4095
            angles[s] = (self._present(s) - (mn + mx) / 2.0) * 2 * math.pi / 4096
        return hold_torques(angles)

    # -- physics ------------------------------------------------------------------------------
    def _drift_step(self, sid: int, dt: float) -> float:
        """Hand-like motion of a limp leader servo; returns its velocity (steps/s)."""
        mn, mx = self._limits(sid)
        if mx <= mn:
            mn, mx = 0, 4095
        mid, amp = (mn + mx) / 2.0, DRIFT_AMP_FRAC * (mx - mn)
        per = DRIFT_PERIODS.get(sid, 8.0)
        tgt = mid + amp * math.sin(2 * math.pi * self._drift_t / per)
        d = tgt - self._present(sid)
        stepmax = DRIFT_MAX_STEPS_PER_S * dt
        move = max(-stepmax, min(stepmax, d))
        self._enc[sid] = (self._enc[sid] + move) % 4096
        return move / dt

    def _control_tick(self, sid: int) -> None:
        """What the firmware does about once a millisecond: act on the motion registers of the
        last packet. An earlier packet in the same tick stays stored but is never acted on
        (measured on a real arm; so is the cap written back into Acceleration)."""
        new, use = self._written[sid], self._use[sid]
        if self.mem[sid][TORQUE_ADDR] != 1:
            use["goal"] = None                     # switched on without a new goal: stays put
        if not new:
            return
        self._written[sid] = set()
        if "Acceleration" in new:
            acc, cap = self._get(sid, "Acceleration"), self._get(sid, "Maximum_Acceleration")
            if cap and acc > cap:
                acc = cap
                self._set(sid, "Acceleration", acc)
            use["accel"] = acc or cap
        if "Goal_Speed" in new:
            use["speed"] = abs(decode_sm(self._get(sid, "Goal_Speed"), 15))
        if "Goal_Position" in new:
            goal = decode_sm(self._get(sid, "Goal_Position"), 15)
            mn, mx = self._limits(sid)
            use["goal"] = min(max(goal, mn), mx) if mx > mn else goal   # like the firmware

    def in_use(self, sid: int) -> dict:
        """What the motor acts on: {"accel", "goal", "speed"} (the registers only show what was
        stored). goal None: wherever it is."""
        return dict(self._use[sid])

    def _track(self, sid: int, dt: float) -> float:
        """Move a powered joint towards its goal; returns its velocity (steps/s)."""
        use = self._use[sid]
        spd = min(use["speed"] or FAST_STEPS_PER_S,
                  self.speed_override.get(sid, FAST_STEPS_PER_S))
        cur = self._present(sid)
        if use["goal"] is None:
            use["goal"] = cur
        model = self.servo_model.get(sid)
        if model is not None:
            return self._track_loaded(sid, cur, use["goal"], spd, dt, model)
        d = use["goal"] - cur
        stepmax = spd * dt
        move = max(-stepmax, min(stepmax, d))
        self._enc[sid] = (self._enc[sid] + move) % 4096
        return move / dt

    def ideal(self, sid: int) -> bool:
        """This joint needs no help against gravity and friction (no servo_model)."""
        return sid not in self.servo_model

    def _track_loaded(self, sid: int, cur: float, goal: float, spd: float, dt: float,
                      model: dict) -> float:
        """_track with servo_model: one step of the motor, 1 ms at a time."""
        m = {**SERVO_MODEL, **model}
        st = self._loaded.setdefault(sid, {"v": 0.0, "at": goal, "ramp": 0.0, "q": [], "goal": goal})
        acc = max(1, self._use[sid]["accel"]) * 100.0
        pull = self._gravity().get(sid, 0.0) * m["load"] * m["per_nm"]
        fric = m["f0"] + m["mu"] * abs(pull)
        st["q"].append((self._t + m["delay"], goal))
        x, v, t = cur, st["v"], self._t - dt
        n = max(1, int(round(dt / 0.001)))
        h = dt / n
        for _ in range(n):
            t += h
            while st["q"] and st["q"][0][0] <= t + dt:
                st["goal"] = st["q"].pop(0)[1]
            d = st["goal"] - st["at"]                          # the firmware's own ramp
            want = math.copysign(min(spd, math.sqrt(2 * acc * abs(d))), d)
            st["ramp"] += max(-acc * h, min(acc * h, want - st["ramp"]))
            if abs(d) < 1.5 and abs(st["ramp"]) < 250:
                st["at"], st["ramp"] = st["goal"], 0.0
            else:
                st["at"] += st["ramp"] * h
            net = max(-1 / m["duty"], min(1 / m["duty"], st["at"] - round(x)
                                             + m["kd"] * (st["ramp"] - v))) - pull
            if abs(v) < 4 and abs(net) <= fric * m["stick"]:
                v = 0.0
                continue
            way = math.copysign(1.0, v if abs(v) >= 4 else net)
            f = fric * (1 + (m["stick"] - 1) * math.exp(-abs(v) / 40.0))
            nv = v + m["v0"] / m["tau"] * ((net - way * f) * m["duty"] - v / m["v0"]) * h
            v = 0.0 if v * nv < 0 else nv
            x += v * h
        st["v"] = v
        self._enc[sid] = (self._enc[sid] + x - cur) % 4096
        return v

    def _limp(self, sid: int, dt: float) -> float:
        """A joint without power stays where it is (ProgramBus lets it sink); returns its velocity."""
        return 0.0

    def step(self, dt: float) -> None:
        if dt > 0:
            self._t += dt
        self._since_tick += dt
        tick = self._since_tick >= CONTROL_TICK_S
        if tick:
            self._since_tick = 0.0
        if self.drift and dt > 0 and not self.drift_hold:
            self._drift_t += dt
        for sid in self.mem:
            if tick:
                self._control_tick(sid)
            torque = self.mem[sid][TORQUE_ADDR]
            v = 0.0
            if torque == 1 and dt > 0:
                v = self._track(sid, dt)
            elif torque != 1 and dt > 0 and sid in self._hand:
                d = self._hand[sid] - self._present(sid)    # inside 0..4095: never over the wrap
                stepmax = HAND_STEPS_PER_S * dt
                move = max(-stepmax, min(stepmax, d))
                self._enc[sid] = (self._enc[sid] + move) % 4096
                v = move / dt
                if abs(d) <= stepmax:
                    del self._hand[sid]
            elif (self.drift and not self.drift_hold and dt > 0
                  and self._drift_t >= self._drift_pause.get(sid, -1.0)):
                v = self._drift_step(sid, dt)
            elif torque != 1 and dt > 0:
                v = self._limp(sid, dt)
            w = self._wiggle.get(sid)
            if w is not None and dt > 0:
                t0, base, amp, secs = w
                el = self._t - t0
                if el >= secs:
                    del self._wiggle[sid]
                else:
                    old = self._enc[sid]
                    self._enc[sid] = (base + amp * math.sin(2 * math.pi * el / WIGGLE_PERIOD_S)) % 4096
                    v = (self._enc[sid] - old) / dt
            ob = self.obstacle.get(sid)
            self._squeeze.pop(sid, None)
            if ob is not None:
                cur = self._present(sid)
                if cur < ob:
                    self._enc[sid] = (self._enc[sid] + ob - cur) % 4096
                    v = 0.0
                goal = self._use[sid]["goal"]
                if torque == 1 and goal is not None and goal < ob:
                    cap = self._get(sid, "Torque_Limit") / 10.0
                    self._squeeze[sid] = min(cap, (ob - goal) * SQUEEZE_PER_TICK)
            self._vel[sid] = v
        self._update_hold()
        for sid in self.mem:
            self._refresh(sid)

    def _advance(self):
        if self.fail:
            raise OSError("simulated serial failure")
        if not self._open:
            raise OSError("sim bus not open")
        now = time.perf_counter()
        dt, self._last = now - self._last, now
        if self.realtime:
            self.step(min(dt, 0.2))

    def push(self, sid: int, raw: int) -> None:
        """Test/demo hook: move a joint by hand to homed position `raw`."""
        self._enc[sid] = float((raw + self._offset(sid)) % 4096)
        self._hand.pop(sid, None)
        self._drift_pause[sid] = self._drift_t + DRIFT_PAUSE_S
        self._refresh(sid)

    def move_by_hand(self, sid: int, raw: float) -> None:
        """Like push(), but at the speed of a hand and never past the joint's limits."""
        mn, mx = self._limits(sid)
        if mx <= mn:
            mn, mx = 0, 4095
        self._hand[sid] = float(max(mn, min(mx, raw)))

    # -- bus interface ------------------------------------------------------------------------
    def open(self) -> None:
        if self.fail:
            raise OSError("simulated serial failure")
        self._open = True
        self._last = time.perf_counter()

    def close(self) -> None:
        self._open = False

    @property
    def is_open(self) -> bool:
        return self._open

    # -- wiring / addressing ------------------------------------------------------------------
    def _slot_id(self, slot: int) -> int:
        return self.mem[slot][_a("ID")]

    def _slot_baud(self, slot: int) -> int:
        return CODE_BAUDS.get(self.mem[slot][_a("Baud_Rate")], -1)

    def _wired(self, slot: int) -> bool:
        if self.loose:
            return slot == self.plugged
        return slot in self.chain[:self.connected_upto]

    def _reachable(self, slot: int) -> bool:
        return (slot in self.mem and slot not in self.offline and self._wired(slot)
                and self._slot_baud(slot) == self.baud)

    def _targets(self, sid: int) -> list[int]:
        """Reachable slots answering to packet id `sid` (BROADCAST_ID: all reachable)."""
        return [s for s in self.mem if self._reachable(s)
                and (sid == BROADCAST_ID or self._slot_id(s) == sid)]

    def _alive(self, sid) -> bool:
        """Exactly one motor answers on `sid` (normal behaviour)."""
        return len(self._targets(sid)) == 1

    def set_wiring(self, connected_upto: int | None = None, loose: bool | None = None,
                   plugged="keep") -> dict:
        if connected_upto is not None:
            self.connected_upto = max(0, min(len(self.chain), int(connected_upto)))
        if loose is not None:
            self.loose = bool(loose)
        if plugged != "keep":
            self.plugged = None if plugged is None else int(plugged)
        return self.wiring()

    def wiring(self) -> dict:
        return {"connected_upto": self.connected_upto, "loose": self.loose,
                "plugged": self.plugged, "chain": list(self.chain)}

    def sim_wiggle(self, slot: int, amp: float = 250.0, secs: float = 2.0) -> None:
        """Move that motor's encoder back and forth (as if a hand wiggled the joint)."""
        slot = int(slot)
        if slot in self.mem:
            self._wiggle[slot] = (self._t, self._enc[slot], float(amp), float(secs))
            self._drift_pause[slot] = self._drift_t + secs + DRIFT_PAUSE_S

    def set_drift_hold(self, on: bool) -> None:
        self.drift_hold = bool(on)

    def set_baud(self, baud: int) -> None:
        self.baud = int(baud)

    # -- bus interface ------------------------------------------------------------------------
    def ping(self, sid: int) -> bool:
        self._advance()
        return self._alive(sid)

    def read_bytes(self, sid: int, addr: int, size: int) -> bytes | None:
        self._advance()
        t = self._targets(sid)
        if len(t) != 1:
            return None
        self._refresh(t[0])
        return bytes(self.mem[t[0]][addr:addr + size])

    def read(self, sid: int, addr: int, size: int) -> int | None:
        b = self.read_bytes(sid, addr, size)
        return None if b is None else int.from_bytes(b, "little")

    @staticmethod
    def _status(sid: int, params: bytes = b"") -> bytes:
        body = bytes([sid & 0xFF, len(params) + 2, 0]) + bytes(params)
        return b"\xff\xff" + body + bytes([checksum(body)])

    def _garble(self, packets: list[bytes]) -> bytes:
        """Several replies on the wire at once: bitwise AND (open-drain-ish) + a stray tail."""
        n = max(len(p) for p in packets)
        out = bytearray(b"\xff" * n)
        for p in packets:
            for i, b in enumerate(p):
                out[i] &= b
        return bytes(out) + bytes([0xFF, packets[0][2] if len(packets[0]) > 2 else 0])

    def ping_raw(self, sid: int, window=None) -> tuple[str, bytes]:
        self._advance()
        t = self._targets(sid)
        if not t:
            return "none", b""
        if len(t) > 1:
            return "garbled", self._garble([self._status(sid) for _ in t])
        return "ok", self._status(sid)

    def read_raw(self, sid: int, addr: int, size: int, window=None) -> tuple[str, bytes, int | None]:
        self._advance()
        t = self._targets(sid)
        if not t:
            return "none", b"", None
        pk = []
        for s in t:
            self._refresh(s)
            pk.append(self._status(sid, bytes(self.mem[s][addr:addr + size])))
        if len(t) > 1:
            return "garbled", self._garble(pk), None
        return "ok", pk[0], int.from_bytes(pk[0][5:-1], "little")

    def _log(self, sid, addr, value, size):
        """One write_log entry per packet, or per register for a block of several registers."""
        regs = sorted(r for r in REG.values() if addr <= r[0] and r[0] + r[1] <= addr + size)
        if len(regs) < 2:
            regs = [(addr, size)]
        for a, n in regs:
            part = (int(value) >> (8 * (a - addr))) & ((1 << (8 * n)) - 1)
            self.write_log.append((sid, a, part, n))

    def _store(self, sid, addr, value, size):
        self._log(sid, addr, value, size)
        self._written[sid] = {n for n in MOTION_REGS if addr <= _a(n) < addr + size}
        m = self.mem[sid]
        if addr < EEPROM_END and m[REG["Lock"][0]] != 0:
            self.eeprom_violations.append((sid, addr, int(value)))
            return
        data = bytearray(to_le(value, size))
        ta = _a("Torque_Enable")
        if addr <= ta < addr + size and data[ta - addr] == 2 and not self.damping_supported:
            data[ta - addr] = 0
        m[addr:addr + size] = data

    def write(self, sid: int, addr: int, value: int, size: int) -> bool:
        check_write(addr, size, value)
        self._advance()
        targets = self._targets(sid)
        for t in targets:          # like hardware: every motor on that id executes it
            self._store(t, addr, value, size)
        return True if sid == BROADCAST_ID else len(targets) == 1

    def sync_read_bytes(self, ids, addr: int, size: int) -> dict[int, bytes]:
        self._advance()
        out = {}
        for sid in ids:
            t = self._targets(sid)
            if len(t) == 1:
                self._refresh(t[0])
                out[sid] = bytes(self.mem[t[0]][addr:addr + size])
        return out

    def sync_read(self, ids, addr: int, size: int) -> dict[int, int]:
        return {i: int.from_bytes(b, "little")
                for i, b in self.sync_read_bytes(ids, addr, size).items()}

    def sync_write(self, addr: int, size: int, values: dict[int, int]) -> None:
        for v in values.values():
            check_write(addr, size, v)
        self._advance()
        for sid, v in values.items():
            for t in self._targets(sid):
                self._store(t, addr, v, size)
