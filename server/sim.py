"""Simulated SO-101 bus: 6 STS3215 servos behind the exact FeetechBus interface.

Model (good enough for UI work and tests, not a physics engine):
  * Each servo has a 256-byte register file; EEPROM is seeded with the real arm's values.
  * Present_Position is in the homed frame: present = (encoder - Homing_Offset) mod 4096,
    so calibration code that rewrites Homing_Offset sees the reading shift like on hardware.
  * Torque_Enable=1: position tracks Goal_Position (clamped to Min/Max_Position_Limit like the
    firmware) at Goal_Speed steps/s (0 = "max", ~3000 steps/s). Torque 0 or 2: stays put,
    and `push(id, raw)` simulates moving the joint by hand.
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
Time advances with the wall clock (realtime=True) or only via step(dt) (realtime=False).
"""
from __future__ import annotations

import math
import time

from .feetech import (BAUD_CODES, BROADCAST_ID, CODE_BAUDS, REG, check_write,
                      checksum, decode_sm, encode_sm, to_le)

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
EEPROM_END = 40
DRIFT_PERIODS = {1: 9.0, 2: 7.0, 3: 6.0, 4: 8.0, 5: 11.0, 6: 10.0}   # s, per servo
DRIFT_AMP_FRAC = 0.25            # of the calibrated span, each side of the middle
DRIFT_MAX_STEPS_PER_S = 1500.0   # drift never moves faster than this (smooth resume after push)
DRIFT_PAUSE_S = 3.0              # push() pauses the drift on that servo this long
WIGGLE_PERIOD_S = 0.8            # sim_wiggle(): one back-and-forth
# Torque (N.m) that holds each link up = kc*cos(a) + ks*sin(a), a = its angle (the sum of the joint
# angles from joint 2 on). From the URDF masses, wrist roll 0 and gripper 30 % open; a joint also
# carries the links after it. test_telemetry.py checks this against the model in kinematics.js.
GRAVITY = {2: (-0.0859, -0.4022), 3: (-0.3356, -0.0124), 4: (-0.1168, -0.0039)}
STALL_NM = 2.942                 # STS3215 at 12 V: load 100 %
CURRENT_PER_LOAD = 4.2           # Present_Current units (6.5 mA) per % load: torque / 1.079 N.m/A
LOAD_MAX = 45.0                  # %, below load_warn_pct: the sim never warns by itself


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
        self._last = time.monotonic()
        self.mem: dict[int, bytearray] = {}
        self._enc: dict[int, float] = {}      # absolute encoder angle in steps (float)
        self._vel: dict[int, float] = {}      # steps/s of the last step
        # test / demo knobs
        self.load_override: dict[int, float] = {}   # id -> load % (signed)
        self._hold: dict[int, float] = {}           # id -> load % against gravity, set by step()
        self.temp_override: dict[int, int] = {}     # id -> deg C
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
            self._set(sid, "Lock", 1)
            self._set(sid, "Present_Voltage", self.volt_raw)
            self._set(sid, "Present_Temperature", 30)
            self._enc[sid] = float((pos + decode_sm(off, 11)) % 4096)
            self._vel[sid] = 0.0
            self._set(sid, "Goal_Position", pos)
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
        angle, part = 0.0, {}
        for s, (kc, ks) in GRAVITY.items():
            mn, mx = self._limits(s)
            if mx <= mn:
                mn, mx = 0, 4095
            angle += (self._present(s) - (mn + mx) / 2.0) * 2 * math.pi / 4096
            part[s] = kc * math.cos(angle) + ks * math.sin(angle)
        tau = 0.0
        for s in (4, 3, 2):
            tau += part[s]
            if s in on:
                self._hold[s] = tau / STALL_NM * 100.0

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

    def step(self, dt: float) -> None:
        if dt > 0:
            self._t += dt
        if self.drift and dt > 0 and not self.drift_hold:
            self._drift_t += dt
        for sid in self.mem:
            torque = self._get(sid, "Torque_Enable")
            v = 0.0
            if torque == 1 and dt > 0:
                goal = decode_sm(self._get(sid, "Goal_Position"), 15)
                mn, mx = self._limits(sid)
                if mx > mn:                        # firmware clamps the goal to the limits
                    goal = min(max(goal, mn), mx)
                spd = abs(decode_sm(self._get(sid, "Goal_Speed"), 15)) or FAST_STEPS_PER_S
                cur = self._present(sid)
                d = goal - cur
                stepmax = spd * dt
                move = max(-stepmax, min(stepmax, d))
                self._enc[sid] = (self._enc[sid] + move) % 4096
                v = move / dt
            elif (self.drift and not self.drift_hold and dt > 0
                  and self._drift_t >= self._drift_pause.get(sid, -1.0)):
                v = self._drift_step(sid, dt)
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
            self._vel[sid] = v
        self._update_hold()
        for sid in self.mem:
            self._refresh(sid)

    def _advance(self):
        if self.fail:
            raise OSError("simulated serial failure")
        if not self._open:
            raise OSError("sim bus not open")
        now = time.monotonic()
        dt, self._last = now - self._last, now
        if self.realtime:
            self.step(min(dt, 0.2))

    def push(self, sid: int, raw: int) -> None:
        """Test/demo hook: move a joint by hand to homed position `raw`."""
        self._enc[sid] = float((raw + self._offset(sid)) % 4096)
        self._drift_pause[sid] = self._drift_t + DRIFT_PAUSE_S
        self._refresh(sid)

    # -- bus interface ------------------------------------------------------------------------
    def open(self) -> None:
        if self.fail:
            raise OSError("simulated serial failure")
        self._open = True
        self._last = time.monotonic()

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

    def _store(self, sid, addr, value, size):
        self.write_log.append((sid, addr, int(value), size))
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
