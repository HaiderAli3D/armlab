"""Leader arm: a READ-ONLY SO-101 moved by hand (PROTOCOL.md "Leader arm", invariants L1-L2).

A loop thread at config.leader.loop_hz (default 100) is the only user of the leader bus. Each
cycle it sync-reads the same 15-byte status block as the follower and converts positions to the
same user units (degrees from the calibrated middle, gripper % open) with the leader's own
limits. The follower's controller reads the result through the lock-only ``frame()``.

L1 is enforced in code: every bus access goes through ``LeaderBusGuard``, which only lets
Torque_Enable=0 through, plus the calibration EEPROM registers (Lock, Homing_Offset,
Min/Max_Position_Limit) and only inside ``run_exclusive`` (the calibration wizard / revert).
Goals, speeds, accelerations, torque limits, PID and any Torque_Enable other than 0 raise
``LeaderWriteRefused`` before anything reaches the wire. Motor setup (PROTOCOL.md "Motor setup",
L1 amendment) additionally opens Lock, ID and Baud_Rate, only inside
``run_exclusive(fn, motor_setup=True)`` while the leader is in MOTOR_SETUP.
"""
from __future__ import annotations

import queue
import threading
import time
from collections import deque
from concurrent.futures import Future
from typing import Callable

from .arm import (BLOCK_ADDR, BLOCK_LEN, GRIPPER, N, NO_REPLY_FAULT_CYCLES, NUMBER_FIRST,
                  SERVO_STALE_CYCLES, SETUP_STATES, STEPS_PER_DEG, ArmError)
from .feetech import REG, decode_sm

RETRY_S = 2.0
FULL_CHECK_S = 10.0            # the FAULT retry re-runs the full bus check at least this often
_CAL_REGS = ("Lock", "Homing_Offset", "Min_Position_Limit", "Max_Position_Limit")
_SETUP_REGS = ("Lock", "ID", "Baud_Rate")
_TORQUE = REG["Torque_Enable"]


class LeaderWriteRefused(ValueError):
    """A write the leader must never receive (invariant L1)."""


class LeaderBusGuard:
    """Wraps the leader bus. Reads pass through; writes are filtered (invariant L1)."""

    def __init__(self, bus):
        self._bus = bus
        self.calibration_ok = False     # True only inside Leader.run_exclusive
        self.setup_ok = False           # True only inside run_exclusive(motor_setup=True)

    def __getattr__(self, name):
        return getattr(self._bus, name)

    @property
    def raw_bus(self):
        return self._bus

    def write(self, sid, addr, value, size):
        if (addr, size) == _TORQUE:
            if int(value) != 0:
                raise LeaderWriteRefused(f"refusing Torque_Enable={int(value)} on the leader")
        elif not ((self.calibration_ok and any((addr, size) == REG[n] for n in _CAL_REGS))
                  or (self.setup_ok and any((addr, size) == REG[n] for n in _SETUP_REGS))):
            raise LeaderWriteRefused(f"refusing write to register {addr} on the leader")
        return self._bus.write(sid, addr, value, size)

    def sync_write(self, addr, size, values):
        raise LeaderWriteRefused("the leader never gets sync writes (goals/speeds)")


def _default_map() -> dict:
    return {"scale": 1.0, "offset": 0.0}


def leader_map(cfg: dict) -> list[dict]:
    """config leader_map, with missing/short/non-finite entries -> scale 1, offset 0."""
    import math
    raw = cfg.get("leader_map")
    out = []
    for k in range(N):
        e = raw[k] if isinstance(raw, list) and k < len(raw) and isinstance(raw[k], dict) else {}
        try:
            sc, of = float(e.get("scale", 1)), float(e.get("offset", 0))
        except (TypeError, ValueError):
            sc, of = 1.0, 0.0
        if not (math.isfinite(sc) and math.isfinite(of)):
            sc, of = 1.0, 0.0
        out.append({"scale": sc, "offset": of})
    return out


class Leader:
    def __init__(self, bus, config: dict, clock: Callable[[], float] = time.monotonic):
        self.bus = bus
        self._g = LeaderBusGuard(bus)
        self.cfg = config
        self.clock = clock
        lc = config.get("leader") if isinstance(config.get("leader"), dict) else {}
        self.loop_hz = float(lc.get("loop_hz", 100) or 100)
        self.ids = [int(j["id"]) for j in config["joints"]]
        self._lock = threading.RLock()
        self._q: queue.Queue = queue.Queue()
        self._jobs = 0                  # commands queued or running (see busy)
        self._thread: threading.Thread | None = None
        self._running = False
        self.lim = [(0, 4095)] * N
        self.offset = [0] * N
        self._limits_loaded = False
        self.raw: list[int | None] = [None] * N
        self.volt = [0.0] * N
        self.temp = [0] * N
        self._miss = [0] * N
        self.state = "DISCONNECTED"
        self.fault_msg: str | None = None
        self.setup_summary: dict | None = None   # ScanResult while NEEDS_SETUP
        self._setup_retry = False      # NEEDS_SETUP only because motors are missing: keep pinging
        self._last_missing: list[int] | None = None   # retry: skip the bus scan if unchanged
        self._last_scan: float | None = None           # ...but only for FULL_CHECK_S
        self.expect_role: str | None = None   # "leader": check the motor voltage before writing
        self.wrong_role: str | None = None    # the voltage check found the follower's board
        self.board_volt: float | None = None
        self._retrying = False
        self._last_read: float | None = None
        self._last_try: float | None = None
        self.released = False          # swap_arms: bus handed over, don't retry
        self._events: deque = deque(maxlen=100)
        self.on_event: Callable[[dict], None] | None = None

    # ------------------------------------------------------------------ lifecycle
    @property
    def port(self):
        return getattr(self.bus, "port", None)

    @property
    def is_sim(self) -> bool:
        return bool(getattr(self.bus, "is_sim", False))

    def start(self) -> None:
        if self._thread is not None:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="leader-loop", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop the thread and close the bus (no register writes)."""
        self._running = False
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=10.0 if self.busy else 2.0)   # let a motor write finish
        self._thread = None
        try:
            self.bus.close()
        except Exception:
            pass

    def mark_absent(self) -> None:
        """The board left (after stop()): frame() is None from now on, so a follower in
        TELEOP holds instead of following the last reading."""
        with self._lock:
            self.state = "ABSENT"
            self.raw = [None] * N
            self._last_read = None

    def _loop(self) -> None:
        self._run_cmd(self._do_connect, None)
        period = 1.0 / self.loop_hz
        nxt = time.perf_counter()
        while self._running:
            self.tick()
            nxt += period
            delay = nxt - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            elif delay < -period:
                nxt = time.perf_counter()

    # ------------------------------------------------------------------ commands
    def _submit(self, fn: Callable, timeout: float | None = 5.0, keep: bool = False):
        """As Arm._submit: timed out and not started = dropped, unless ``keep``."""
        if self._thread is None or threading.current_thread() is self._thread:
            fut: Future = Future()
            self._run_cmd(fn, fut)
            return fut.result()
        fut = Future()
        if keep:
            fut.set_running_or_notify_cancel()
        with self._lock:
            self._jobs += 1
        self._q.put((fn, fut))
        try:
            return fut.result(timeout=timeout)
        except TimeoutError:
            fut.cancel()          # no effect once it runs (or with keep): `busy` tells
            raise

    @property
    def busy(self) -> bool:
        """A command is queued or running on the controller thread (also one whose caller gave
        up waiting): closing the port now could cut a motor write in half."""
        with self._lock:
            return self._jobs > 0

    def _run_queued(self) -> None:
        while True:
            try:
                fn, fut = self._q.get_nowait()
            except queue.Empty:
                return
            try:
                if fut is None or fut.running() or fut.set_running_or_notify_cancel():
                    self._run_cmd(fn, fut)
            finally:
                if fut is not None:
                    with self._lock:
                        self._jobs -= 1

    def _run_cmd(self, fn, fut: Future | None) -> None:
        try:
            res = fn()
        except OSError as e:
            if self.state not in SETUP_STATES:   # motor setup: report it, don't fault
                self._fault(e)
            if fut:
                fut.set_exception(ArmError(f"leader serial error: {e}"))
            return
        except BaseException as e:
            if fut:
                fut.set_exception(e)
            return
        if fut:
            fut.set_result(res)

    def connect(self) -> None:
        self._submit(self._do_connect)

    def reconnect(self) -> None:
        def go():
            self.released = False
            self._last_missing = None        # a manual reconnect always runs the full check
            try:
                self.bus.close()
            except Exception:
                pass
            self._do_connect()
        self._submit(go)

    def release(self) -> None:
        """Close the bus and stop retrying (swap_arms hands this port to the follower)."""
        def go():
            self.released = True
            try:
                self.bus.close()
            except Exception:
                pass
            self._set_state("DISCONNECTED", None)
        self._submit(go, keep=True)

    def switch_bus(self, new_bus) -> None:
        """Close the old bus, adopt new_bus and connect (torque 0 only)."""
        def go():
            try:
                self.bus.close()
            except Exception:
                pass
            with self._lock:
                self.bus = new_bus
                self._g = LeaderBusGuard(new_bus)
                self.raw = [None] * N
                self._last_read = None
                self._limits_loaded = False
            self.released = False
            self._do_connect()
        self._submit(go, keep=True)

    def run_exclusive(self, fn: Callable, timeout: float | None = 60.0, motor_setup: bool = False):
        """Run fn(bus) in the leader thread between cycles (calibration), then re-read limits.
        Only here may the calibration EEPROM registers be written (L1). With motor_setup=True
        (only in MOTOR_SETUP) Lock / ID / Baud_Rate writes are let through too."""
        def go():
            if motor_setup and self.state != "MOTOR_SETUP":
                raise ArmError("Start motor setup first")
            self._g.calibration_ok = not motor_setup
            self._g.setup_ok = bool(motor_setup)
            try:
                return fn(self._g)
            finally:
                self._g.calibration_ok = False
                self._g.setup_ok = False
                if self.state not in SETUP_STATES:
                    try:
                        self._load_limits()
                    except OSError:
                        pass
        return self._submit(go, timeout=timeout)

    # ---- motor setup (PROTOCOL.md "Motor setup")
    def enter_motor_setup(self) -> None:
        """Torque 0 everywhere (it already is), periodic reads paused, drift held (sim)."""
        def go():
            if self.state == "CALIBRATING":
                raise ArmError("Finish or cancel calibration first")
            self.released = False
            try:
                if not getattr(self._g, "is_open", True):
                    self._g.open()
            except OSError as e:
                raise ArmError(f"Can't open the leader board: {e}") from None
            from .motor_setup import relax_all
            try:
                relax_all(self._g)
                for sid in self.ids:
                    self._g.write(sid, _TORQUE[0], 0, _TORQUE[1])
            except OSError:
                pass
            hold = getattr(self.bus, "set_drift_hold", None)
            if hold:
                hold(True)
            with self._lock:
                self.raw = [None] * N
                self._last_read = None
                self.setup_summary = None
            self._set_state("MOTOR_SETUP", None)
        self._submit(go, timeout=10.0)

    def exit_motor_setup(self, missing_ok: bool = False) -> None:
        """Back to normal: reconnect (-> LIVE / NEEDS_SETUP / FAULT with its retry).
        missing_ok (loose motors finished / setup paused, arm not plugged together yet): if only
        some motors answer, go to a quiet NEEDS_SETUP with the scan as summary (no FAULT alarm);
        tick() then pings ids 1..6 every 2 s and connects by itself once all of them answer."""
        def go():
            hold = getattr(self.bus, "set_drift_hold", None)
            if hold:
                hold(False)
            if self.state == "MOTOR_SETUP":
                self._set_state("DISCONNECTED", None)
            try:
                self.bus.close()
            except Exception:
                pass
            try:
                self._do_connect()
            except OSError:
                if not missing_ok or not getattr(self._g, "ping_raw", None):
                    raise
                from .motor_setup import connect_check
                scan = connect_check(self._g, tuple(self.ids))   # OSError here -> FAULT
                if not scan["motors"] and not scan["duplicates"]:
                    raise
                with self._lock:
                    self.raw = [None] * N
                    self._last_read = None
                    self.setup_summary = scan
                self._setup_retry = True
                self._set_state("NEEDS_SETUP", None,
                                msg="Leader motors are numbered: build the arm and plug everything in")
        self._submit(go, timeout=10.0, keep=True)

    def set_setup_summary(self, res: dict | None) -> None:
        with self._lock:
            if self.state == "NEEDS_SETUP":
                self.setup_summary = res

    def set_calibrating(self, on: bool) -> None:
        def go():
            if on:
                if self.state in SETUP_STATES:
                    raise ArmError(NUMBER_FIRST)
                if self.state != "LIVE":
                    raise ArmError("No leader arm connected")
                self._set_state("CALIBRATING", None)
            else:
                self._load_limits()
                if self.state == "CALIBRATING":
                    self._set_state("LIVE", None)
        self._submit(go, keep=not on)

    def move_virtual(self, pose) -> None:
        """Move a VIRTUAL leader as a hand would (user units, None = leave that joint). Nothing is
        written to a register, and a real leader has no such thing (L1)."""
        def go():
            if not self.is_sim:
                raise ArmError("Only a virtual leader can be moved from here")
            if self.state != "LIVE":
                raise ArmError("The virtual leader is not ready")
            for k, u in enumerate(pose):
                if u is None:
                    continue
                mn, mx = self.lim[k]
                raw = (mn + u / 100.0 * (mx - mn) if k == GRIPPER
                       else (mn + mx) / 2.0 + u * STEPS_PER_DEG)
                self.bus.move_by_hand(self.ids[k], raw)
        self._submit(go)

    def drain_events(self) -> list[dict]:
        out = []
        with self._lock:
            while self._events:
                out.append(self._events.popleft())
        return out

    # ------------------------------------------------------------------ units
    def to_user(self, k: int, raw: float) -> float:
        mn, mx = self.lim[k]
        if k == GRIPPER:
            return (raw - mn) / (mx - mn) * 100.0 if mx > mn else 0.0
        return (raw - (mn + mx) / 2.0) / STEPS_PER_DEG

    def pose(self) -> list[float | None]:
        with self._lock:
            return [None if self.raw[k] is None else round(self.to_user(k, self.raw[k]), 2)
                    for k in range(N)]

    def frame(self):
        """(pose6 in leader user units, age_s) or None when not LIVE. Lock only, no bus."""
        with self._lock:
            if self.state != "LIVE" or self._last_read is None:
                return None
            pose = [None if self.raw[k] is None else self.to_user(k, self.raw[k]) for k in range(N)]
            return pose, max(0.0, self.clock() - self._last_read)

    @property
    def uncalibrated(self) -> bool:
        with self._lock:
            if not self._limits_loaded:
                return False
            return all(self.lim[k] == (0, 4095) and self.offset[k] == 0 for k in range(4))

    def snapshot(self) -> dict:
        lmap = leader_map(self.cfg)
        with self._lock:
            joints = []
            for k, sid in enumerate(self.ids):
                r = self.raw[k]
                pos = None if r is None else round(self.to_user(k, r), 2)
                mapped = None if pos is None else round(pos * lmap[k]["scale"] + lmap[k]["offset"], 2)
                joints.append({
                    "id": sid, "raw": r, "pos": pos, "mapped": mapped,
                    "min": self.lim[k][0], "max": self.lim[k][1], "offset": self.offset[k],
                    "volt": self.volt[k], "temp": self.temp[k],
                    "warn": "comm" if (self.state in ("LIVE", "CALIBRATING")
                                       and self._miss[k] >= SERVO_STALE_CYCLES) else None,
                })
            age = None if self._last_read is None else int(round((self.clock() - self._last_read) * 1000))
            lc = self.cfg.get("leader") if isinstance(self.cfg.get("leader"), dict) else {}
            return {
                "state": self.state,
                "connected": self.state in ("LIVE", "CALIBRATING"),
                "port": self.port,
                "usb_serial": None if self.is_sim else lc.get("usb_serial"),
                "sim": self.is_sim,
                "fault": self.fault_msg if self.state == "FAULT" else None,
                "setup_summary": (dict(self.setup_summary)
                                  if self.state == "NEEDS_SETUP" and self.setup_summary else None),
                "age_ms": age,
                "uncalibrated": self.uncalibrated,
                "joints": joints,
            }

    # ------------------------------------------------------------------ internals
    def _emit(self, msg: str, data: dict) -> None:
        ev = {"type": "event", "kind": "leader", "msg": msg, "data": data}
        with self._lock:
            self._events.append(ev)
        if self.on_event:
            try:
                self.on_event(ev)
            except Exception:
                pass

    def _set_state(self, new: str, err, msg: str | None = None) -> None:
        old = self.state
        with self._lock:
            self.state = new
            self.fault_msg = str(err) if (new == "FAULT" and err is not None) else None
        if new != "NEEDS_SETUP":
            self._setup_retry = False
        if new == "LIVE" and old not in ("LIVE", "CALIBRATING"):
            self._emit(f"Leader connected on {self.port}",
                       {"connected": True, "port": self.port, "error": None})
        elif new == "FAULT" and old != "FAULT":
            self._emit(f"Lost contact with the leader: {err}",
                       {"connected": False, "port": self.port, "error": str(err)})
        elif new == "NEEDS_SETUP" and old != "NEEDS_SETUP":
            self._emit(msg or "Leader motors need numbering (Motors tab)",
                       {"connected": False, "port": self.port, "error": None, "setup": True})

    def _fault(self, err) -> None:
        try:                             # serial trouble: never reuse this handle
            self.bus.close()
        except Exception:
            pass
        if self.wrong_role:              # not our board: the app re-assigns it, no alarm
            with self._lock:
                self.state = "FAULT"
                self.fault_msg = str(err)
            return
        self._set_state("FAULT", err)

    def _r(self, sid: int, name: str):
        addr, size = REG[name]
        return self._g.read(sid, addr, size)

    def _load_limits(self) -> None:
        lim, off = [], []
        for sid in self.ids:
            mn, mx = self._r(sid, "Min_Position_Limit"), self._r(sid, "Max_Position_Limit")
            o = self._r(sid, "Homing_Offset")
            if mn is None or mx is None:
                raise OSError(f"cannot read limits of leader servo {sid}")
            if mx <= mn:
                mn, mx = 0, 4095
            lim.append((mn, mx))
            off.append(decode_sm(o or 0, 11))
        with self._lock:
            self.lim, self.offset = lim, off
            self._limits_loaded = True

    def _do_connect(self) -> None:
        self._last_try = self.clock()
        with self._lock:
            self._miss = [0] * N
            self.setup_summary = None
        self._g.open()
        missing = [sid for sid in self.ids if not self._g.ping(sid)]
        if missing:
            # The 2 s FAULT retry scans the whole bus (~2 s on hardware) when the set of silent
            # motors changed, and at least every FULL_CHECK_S anyway (a first check can be
            # spoiled by a USB glitch); in between it fails fast with the same message.
            now = self.clock()
            if (self._retrying and missing == self._last_missing and self._last_scan is not None
                    and now - self._last_scan < FULL_CHECK_S):
                if len(missing) == N:
                    raise OSError("no leader servo is answering (power off or cable unplugged?)")
                raise OSError(f"leader servo(s) {missing} not answering")
            self._last_missing = missing
            self._last_scan = now
            self._connect_check(missing)
            return
        self._last_missing = None
        self._check_board_volt()
        self._load_limits()
        for sid in self.ids:                         # L1: the only routine write
            self._g.write(sid, _TORQUE[0], 0, _TORQUE[1])
        self._read_state()
        self._set_state("LIVE", None)

    def _check_board_volt(self) -> None:
        """expect_role set (board given the leader role without proof): before the torque-0
        write, make sure this is not the follower's ~12 V board (it would drop)."""
        if not self.expect_role:
            return
        from .ports import role_from_volts
        volts = []
        for sid in self.ids:
            v = self._r(sid, "Present_Voltage")
            if v:
                volts.append(v / 10.0)
        role, med = role_from_volts(volts)
        self.board_volt = med
        if role is not None and role != self.expect_role:
            self.wrong_role = role
            raise OSError(f"this board looks like the {role} arm ({med} V)")

    def _connect_check(self, missing: list[int]) -> None:
        """Ids 1..6 don't all answer: scan. Shared numbers / odd ids -> NEEDS_SETUP (no writes,
        no retry); nothing at all or only missing motors -> OSError (FAULT + 2 s retry)."""
        from .motor_setup import connect_check
        scan = getattr(self._g, "ping_raw", None) and connect_check(self._g, tuple(self.ids))
        if not scan or (not scan["motors"] and not scan["duplicates"]):
            if len(missing) == N:
                raise OSError("no leader servo is answering (power off or cable unplugged?)")
            raise OSError(f"leader servo(s) {missing} not answering")
        if not scan["duplicates"] and not scan["unexpected_ids"]:
            raise OSError(f"leader servo(s) {missing} not answering")
        with self._lock:
            self.raw = [None] * N
            self._last_read = None
            self.setup_summary = scan
        self._set_state("NEEDS_SETUP", None)

    def _read_state(self) -> None:
        data = self._g.sync_read_bytes(self.ids, BLOCK_ADDR, BLOCK_LEN) or {}
        with self._lock:
            for k, sid in enumerate(self.ids):
                b = data.get(sid)
                if b is None:
                    self._miss[k] += 1
                    if self._miss[k] >= SERVO_STALE_CYCLES:
                        self.raw[k] = None
                    continue
                self._miss[k] = 0
                self.raw[k] = max(0, min(4095, decode_sm(b[0] | (b[1] << 8), 15)))
                self.volt[k] = b[6] / 10.0
                self.temp[k] = b[7]
            self._last_read = self.clock()
        silent = [sid for k, sid in enumerate(self.ids) if self._miss[k] >= NO_REPLY_FAULT_CYCLES]
        if len(silent) == N:
            raise OSError("no leader servo is answering (power off or cable unplugged?)")
        if silent:
            raise OSError(f"leader servo(s) {silent} stopped answering (loose cable?)")

    def tick(self) -> None:
        """One cycle: queued commands, then a status read (or a connect retry every 2 s)."""
        self._run_queued()
        if self.state == "NEEDS_SETUP" and self._setup_retry and not self.released:
            # Numbered but not all plugged in yet: a cheap ping of ids 1..6 every 2 s.
            now = self.clock()
            if self._last_try is None or now - self._last_try >= RETRY_S:
                self._last_try = now
                try:
                    if all(self._g.ping(sid) for sid in self.ids):
                        self._run_cmd(self._do_connect, None)
                except OSError:
                    pass
            return
        if self.state in SETUP_STATES:      # motor setup: queued commands only, no retry
            return
        if self.state == "ABSENT":
            return
        if self.state in ("FAULT", "DISCONNECTED"):
            if self.released or self.wrong_role:
                return
            now = self.clock()
            if self._last_try is None or now - self._last_try >= RETRY_S:
                try:
                    self.bus.close()
                except Exception:
                    pass
                self._retrying = True
                try:
                    self._run_cmd(self._do_connect, None)
                finally:
                    self._retrying = False
            return
        try:
            self._read_state()
        except OSError as e:
            self._fault(e)
