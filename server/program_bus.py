"""The virtual follower as somebody else's program sees it: six STS3215 motors behind a serial port.

ProgramBus is a SimBus with a second way in. ArmLab uses the normal bus methods; a program connected
to the virtual port (virtual_port.py) sends the bytes it would send to a real arm, and wire_packet()
answers them. Only one of the two has the arm at a time (begin_program / end_program).

`session` is the only gate: wire_packet() checks it under the lock for every packet, so once it is
None (or another session) nothing more of that program arrives, whatever it had already sent.

Rules for the lock (it is also taken by ArmLab's threads): it covers register access only. Never hold
it while sending, sleeping, waiting for an Arm command or taking Arm._lock.

Some things only a program may do, as on a real arm: Torque_Enable 128 (here becomes 2048), goals
outside ArmLab's soft range, EEPROM values while Lock is 1. They exist only in wire_packet(). There is
no such way into a real arm: FeetechBus and SimBus do not have it.
"""
from __future__ import annotations

import functools
import math
import threading
import time
from collections import deque

from .feetech import (BROADCAST_ID, INST_PING, INST_READ, INST_SYNC_READ, INST_SYNC_WRITE,
                      INST_WRITE, REG, TORQUE_ENABLE_ADDR, checksum, decode_sm, encode_sm)
from .gravity import GRAVITY
from .sim import FACTORY_MAX_ACCEL, FAST_STEPS_PER_S, MOTION_REGS, SEED, SimBus

INST_REG_WRITE = 0x04
INST_ACTION = 0x05
FIRMWARE = (3, 10)                 # registers 0 and 1, as on the arm ArmLab was measured with
READ_ONLY = (*range(0, 5), *range(56, 80))
ACCEL_UNIT = 100.0                 # steps/s^2 per unit of Acceleration
GRIPPER_STEPS_PER_S = 1600.0       # measured: ~107 % of its travel per second
SINK_ACCEL, SINK_SPEED = 6000.0, 1500.0      # a limp joint on its way down (steps/s^2, steps/s)
MAX_STEP_S = 0.005                 # longer steps would make the acceleration wrong
MIN_STEP_S = 0.001                 # shorter ones only cost time (a flood of packets)
PACKET_PAUSE_S = 0.05              # the rest of a packet comes sooner than this, or never
LOG_LEN = 5000
# A gripped gripper (PROTOCOL.md "Grip") keeps these as ArmLab left them while a program drives:
# ID 5 is not in it (a program may renumber), everything that powers, moves or re-homes it is.
HELD = frozenset((*range(9, 13), *range(31, 34), *range(40, 50)))


class Session:
    """One open port: the program's baud rate and the bytes of a packet that is not complete yet."""

    def __init__(self, baud: int = 1_000_000, clock=time.monotonic):
        self.baud = int(baud)
        self._clock = clock
        self._buf = bytearray()
        self._last = -1e9

    def packets(self, data: bytes):
        """The complete, valid packets (without FF FF and checksum) that `data` finishes."""
        now = self._clock()
        if now - self._last > PACKET_PAUSE_S:
            self._buf.clear()
        self._last = now
        buf = self._buf
        buf += data
        while True:
            i = buf.find(b"\xff\xff")
            if i < 0:
                del buf[:len(buf) - (1 if buf[-1:] == b"\xff" else 0)]
                return
            del buf[:i]
            if len(buf) < 4:
                return
            if buf[2] == 0xFF or buf[3] < 2:
                del buf[0]
                continue
            end = 4 + buf[3]
            if len(buf) < end:
                return
            body = bytes(buf[2:end - 1])
            if checksum(body) != buf[end - 1]:
                del buf[0]
                continue
            del buf[:end]
            yield body


def usable(cal: dict) -> bool:
    """A calibration ArmLab can work with: every joint has a real range (wrist roll: full turn)."""
    return all(100 <= mx - mn and mx <= 4095 and (sid == 5 or mx - mn < 4000)
               for sid, (mn, mx, _off) in cal.items())


def seed_from(cal: dict) -> dict:
    """SimBus seed with this calibration ({id: (min, max, raw offset)}) and the usual rest pose."""
    out = {}
    for sid, (mn, mx, off) in cal.items():
        pos0, mn0, mx0, _ = SEED[sid]
        if sid == 6:
            pos = mn + (pos0 - mn0) * (mx - mn) / (mx0 - mn0)
        else:
            pos = pos0 + ((mn + mx) - (mn0 + mx0)) / 2
        out[sid] = (int(max(0, min(4095, round(pos)))), mn, mx, off)
    return out


class ProgramBus(SimBus):
    def __init__(self, *args, **kw):
        self.lock = threading.RLock()
        self.session: Session | None = None
        self.program = False               # a program has the arm (also just after it closed)
        self.opened = 0                    # counts begin_program()
        self._pending: dict[int, tuple[int, bytes]] = {}        # REG_WRITE waiting for ACTION
        self._limp_goal: set[int] = set()  # motors that got a goal while their torque was off
        self.held: int | None = None       # motor (slot) a grip holds: a program can't touch it
        super().__init__(*args, **kw)
        self.write_log = deque(maxlen=LOG_LEN)
        self.eeprom_violations = deque(maxlen=LOG_LEN)
        for m in self.mem.values():
            m[0:2] = bytes(FIRMWARE)
        self._good = self.calibration()

    # -- hand-over ----------------------------------------------------------------------------
    def begin_program(self, session: Session) -> None:
        """`session` has the arm from now on. Coming from ArmLab, the motors are as after power-up
        (speed, acceleration, torque limit), but keep their pose and their torque."""
        with self.lock:
            if not self.program:
                self.program = True
                self._last = time.perf_counter()
                self.speed_override[6] = GRIPPER_STEPS_PER_S
                for s in self.mem:
                    if s != self.held:
                        self._power_up(s)
            self.session = session
            self.opened += 1

    def hold(self, slot: int | None) -> None:
        """Before begin_program: ``slot`` is gripped (None: nothing is). Its torque, goal,
        torque limit, limits and offset stay as they are until release_held or end_program."""
        with self.lock:
            self.held = slot

    def release_held(self, slot: int) -> None:
        """Ungrip while a program drives: hold where it is now at the normal torque limit."""
        with self.lock:
            if self.held != slot or slot not in self.mem:
                return
            self.held = None
            pos = round(self._present(slot)) % 4096
            self._set(slot, "Goal_Position", pos)
            self._use[slot]["goal"] = pos
            self._set(slot, "Torque_Limit", self._get(slot, "Max_Torque_Limit"))

    def end_program(self) -> None:
        """ArmLab has the arm again: undo what would keep it from working, keep the pose."""
        with self.lock:
            self.session = None
            held, self.held = self.held, None
            if not self.program:
                return
            self.program = False
            self.speed_override.pop(6, None)
            cal = self.calibration()
            if usable(cal):
                self._good = cal
            powered = any(m[TORQUE_ENABLE_ADDR] == 1 for s, m in self.mem.items() if s != held)
            for s in self.mem:
                mn, mx, off = self._good[s]
                if s == held:                # gripped: only what a program may have changed
                    for name, value in (("ID", s), ("Baud_Rate", 0), ("Response_Status_Level", 1),
                                        ("Lock", 1)):
                        self._set(s, name, value)
                    continue
                for name, value in (("ID", s), ("Baud_Rate", 0), ("Response_Status_Level", 1),
                                    ("Operating_Mode", 0), ("Min_Position_Limit", mn),
                                    ("Max_Position_Limit", mx), ("Homing_Offset", off), ("Lock", 1),
                                    ("Torque_Enable", 1 if powered else 0)):
                    self._set(s, name, value)
                self._power_up(s)
                self._vel[s] = 0.0
                self._refresh(s)

    def _power_up(self, s: int) -> None:
        pos = round(self._present(s)) % 4096
        for name, value in (("Goal_Position", pos), ("Goal_Time", 0), ("Goal_Speed", 0),
                            ("Acceleration", 0), ("Maximum_Acceleration", FACTORY_MAX_ACCEL),
                            ("Torque_Limit", self._get(s, "Max_Torque_Limit"))):
            self._set(s, name, value)
        self._written[s] = set()
        self._pending.pop(s, None)
        self._limp_goal.discard(s)
        self._use[s] = {"accel": FACTORY_MAX_ACCEL, "goal": None, "speed": 0}

    def calibration(self) -> dict:
        """{motor: (min, max, raw homing offset)}, whatever the motors' IDs are now."""
        with self.lock:
            return {s: (*self._limits(s), self._get(s, "Homing_Offset")) for s in self.mem}

    def observe(self) -> list[dict]:
        """What the motors are doing, by joint, whatever their IDs, baud rates and limits."""
        out = []
        with self.lock:
            for s in self.mem:
                self._refresh(s)
                mn, mx = self._limits(s)
                goal = self._use[s]["goal"]
                raw = self._get(s, "Present_Position")
                out.append({"slot": s, "raw": raw, "min": mn, "max": mx, "offset": self._offset(s),
                            "torque": self.mem[s][TORQUE_ENABLE_ADDR],
                            "goal": raw if goal is None else round(goal),
                            "vel": decode_sm(self._get(s, "Present_Velocity"), 15),
                            "load": decode_sm(self._get(s, "Present_Load"), 10) / 10.0,
                            "volt": self._get(s, "Present_Voltage") / 10.0,
                            "temp": self._get(s, "Present_Temperature"),
                            "current_ma": decode_sm(self._get(s, "Present_Current"), 15) * 6.5,
                            "moving": bool(self._get(s, "Moving"))})
        return out

    # -- motion under a program ---------------------------------------------------------------
    def catch_up(self) -> None:
        """Let the arm move up to now. The virtual port calls this all the time, so the arm also
        moves while the program does something else."""
        with self.lock:
            now = time.perf_counter()
            dt = min(now - self._last, 0.5)
            if dt < MIN_STEP_S:
                return
            self._last = now
            if not self.realtime:
                return
            n = math.ceil(dt / MAX_STEP_S)
            for _ in range(n):
                self.step(dt / n)

    def _track(self, sid: int, dt: float) -> float:
        if not self.program:
            return super()._track(sid, dt)
        if self._get(sid, "Operating_Mode") != 0:         # wheel, PWM, step: not simulated
            return 0.0
        use, cur, v = self._use[sid], self._present(sid), self._vel[sid]
        if use["goal"] is None:
            use["goal"] = cur
        d = max(0.0, min(4095.0, use["goal"])) - cur
        acc = max(1, use["accel"] or 254) * ACCEL_UNIT
        top = min(use["speed"] or FAST_STEPS_PER_S, self.speed_override.get(sid, FAST_STEPS_PER_S))
        half = acc * dt / 2                # the fastest from which steps of dt still stop at the goal
        want = math.copysign(min(top, math.sqrt(half * half + 2 * acc * abs(d)) - half), d)
        v += max(-acc * dt, min(acc * dt, want - v))
        move = v * dt
        if abs(v) <= 2 * acc * dt and abs(move) >= abs(d) - 0.01:     # there, and slow enough to stop
            move, v = d, 0.0
        new = max(0.0, min(4095.0, cur + move))                       # never over the 4095 -> 0 step
        self._enc[sid] = (self._enc[sid] + new - cur) % 4096
        return v if new == cur + move else 0.0

    def _limp(self, sid: int, dt: float) -> float:
        """Nothing holds joints 2-4 of a limp arm up: they sink to the rest pose."""
        if not self.program or sid not in GRAVITY or self.mem[sid][TORQUE_ENABLE_ADDR] != 0:
            return 0.0
        mn, mx = self._limits(sid)
        pos0, mn0, mx0, _ = SEED[sid]
        cur = self._present(sid)
        d = max(0.0, min(4095.0, pos0 + ((mn + mx) - (mn0 + mx0)) / 2)) - cur
        v = min(abs(self._vel[sid]) + SINK_ACCEL * dt, SINK_SPEED)
        move = math.copysign(min(v * dt, abs(d)), d)
        self._enc[sid] = (self._enc[sid] + move) % 4096
        return move / dt

    # -- the program's packets ----------------------------------------------------------------
    def wire_packet(self, session: Session, body: bytes) -> bytes | None:
        """Carry out one packet (ID, LEN, INSTR, params) and return the motors' reply, b"" when
        they give none. None: this session does not have the arm (any more)."""
        with self.lock:
            if session is None or self.session is not session:
                return None
            self.catch_up()
            sid, instr, params = body[0], body[2], body[3:]
            if instr == INST_SYNC_READ:
                return self._wire_sync_read(session, params)
            if instr == INST_SYNC_WRITE:
                self._wire_sync_write(session, params)
                return b""
            slots = self._on_wire(session, sid)
            if instr == INST_PING:
                if sid == BROADCAST_ID:
                    ids = sorted({self._slot_id(s) for s in slots})
                    return b"".join(self._reply(session, i, lambda s: b"") for i in ids)
                return self._reply(session, sid, lambda s: b"")
            if sid == BROADCAST_ID and instr == INST_READ:
                return b""
            if instr == INST_READ:
                if len(params) != 2:
                    return b""
                return self._reply(session, sid, lambda s: self._bytes(s, *params))
            if instr not in (INST_WRITE, INST_REG_WRITE, INST_ACTION):
                return b""
            if instr != INST_ACTION and len(params) < 2:
                return b""
            # Made before the write: a new ID or baud rate counts from the next packet on.
            answer = b"" if sid == BROADCAST_ID else self._reply(
                session, sid, lambda s: b"", write=True)
            for s in slots:
                if instr == INST_REG_WRITE:
                    self._pending[s] = (params[0], params[1:])
                    continue
                if instr == INST_WRITE:
                    self._wire_store(s, params[0], params[1:])
                elif s in self._pending:
                    self._wire_store(s, *self._pending.pop(s))
                if sid != BROADCAST_ID:
                    # Over USB an acknowledged write takes about a millisecond, so the motor has
                    # acted on it before the next one comes. Here that must not depend on luck.
                    self._control_tick(s)
            return answer

    def _on_wire(self, session: Session, sid: int) -> list[int]:
        """The motors that hear a packet for `sid` at the program's baud rate."""
        return [s for s in self.mem if s not in self.offline and self._slot_baud(s) == session.baud
                and (sid == BROADCAST_ID or self._slot_id(s) == sid)]

    def _bytes(self, s: int, addr: int, size: int) -> bytes:
        self._refresh(s)
        return bytes(self.mem[s][addr:addr + size]).ljust(size, b"\0")

    def _reply(self, session: Session, sid: int, params, write: bool = False) -> bytes:
        slots = [s for s in self._on_wire(session, sid)
                 if not write or self._get(s, "Response_Status_Level") != 0]
        packets = [self._status(sid, params(s)) for s in slots]
        if len(packets) > 1:
            return self._garble(packets)
        return packets[0] if packets else b""

    def _wire_sync_read(self, session: Session, params: bytes) -> bytes:
        if len(params) < 3:
            return b""
        addr, size = params[0], params[1]
        return b"".join(self._reply(session, i, lambda s: self._bytes(s, addr, size))
                        for i in params[2:] if i != BROADCAST_ID)

    def _wire_sync_write(self, session: Session, params: bytes) -> None:
        if len(params) < 3 or params[1] == 0:
            return
        addr, size = params[0], params[1]
        for i in range(2, len(params) - size, size + 1):
            for s in self._on_wire(session, params[i]):
                self._wire_store(s, addr, params[i + 1:i + 1 + size])

    def _wire_store(self, s: int, addr: int, data: bytes) -> None:
        data = data[:256 - addr]
        self._log(s, addr, int.from_bytes(data, "little"), len(data))
        if s == self.held:
            # gripped: the program's packet goes to the other registers only (a motor that
            # ignores it, as far as the program can tell)
            motion = set()
        else:
            motion = {n for n in MOTION_REGS if addr <= REG[n][0] < addr + len(data)}
        if motion:               # only another motion packet replaces one that is not used yet
            self._written[s] = motion
        for a, value in enumerate(data, addr):
            if a in READ_ONLY or (s == self.held and a in HELD):
                continue
            if a == TORQUE_ENABLE_ADDR and value not in (0, 1, 2):
                if value == 128:
                    self._here_is_the_middle(s)
                continue
            self.mem[s][a] = value
        if "Goal_Position" in motion:
            on = self.mem[s][TORQUE_ENABLE_ADDR] == 1
            (self._limp_goal.discard if on else self._limp_goal.add)(s)

    def _control_tick(self, sid: int) -> None:
        """A goal written while the torque was off counts as soon as it is on, however long that takes.
        (Not measured on a real motor; ArmLab itself always writes the present position first.)"""
        if sid in self._limp_goal and self.mem[sid][TORQUE_ENABLE_ADDR] == 1:
            self._limp_goal.discard(sid)
            self._written[sid] = self._written[sid] | {"Goal_Position"}
        super()._control_tick(sid)

    def _here_is_the_middle(self, s: int) -> None:
        off = int(round(self._enc[s])) % 4096 - 2048
        self._enc[s] = float(round(self._enc[s]) % 4096)
        self._set(s, "Homing_Offset", encode_sm(max(-2047, off), 11))
        self._use[s]["goal"] = None
        self._limp_goal.discard(s)
        self._written[s] = self._written[s] - {"Goal_Position"}
        self._vel[s] = 0.0


def _locked(name: str):
    plain = getattr(SimBus, name)

    @functools.wraps(plain)
    def call(self, *args, **kw):
        with self.lock:
            return plain(self, *args, **kw)
    return call


# ArmLab's way in: the methods of SimBus, one thread at a time.
for _name in ("open", "close", "set_baud", "ping", "read_bytes", "read", "ping_raw", "read_raw", "write",
              "sync_read_bytes", "sync_read", "sync_write", "step", "push", "move_by_hand"):
    setattr(ProgramBus, _name, _locked(_name))
