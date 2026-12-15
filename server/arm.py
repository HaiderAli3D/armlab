"""Arm controller: the ONLY user of the servo bus (PROTOCOL.md invariant 6).

A loop thread runs at config.loop_hz. Each cycle it
  1. runs queued commands (anything that touches the bus or changes motion state),
  2. sync-reads Present_Position..Present_Current (one 15-byte block per servo),
  3. applies the safety watchdogs (jog watchdog, optional load auto-freeze; no temperature
     handling: the servo firmware has its own over-temperature cutoff),
  4. integrates the commanded target (jog / set_target / trick playback) with speed limits,
  5. clamps every goal to the soft range in raw ticks and sends it with its acceleration and
     speed in one sync-write (see _send_goals).

Public methods are thread-safe; methods that need the bus are executed inside the loop thread
(via a queue) and block the caller until done. Units follow PROTOCOL.md: joints 0..4 in degrees
from the calibrated middle, gripper (index 5) in % open.
"""
from __future__ import annotations

import copy
import math
import queue
import sys
import threading
import time
from collections import deque
from concurrent.futures import Future
from typing import Callable, Protocol

from .feetech import REG, decode_sm, encode_sm
from .gravity import hold_torques
from .recorder import Recorder
from .stall_assist import SPEED_MAX, TICKS_PER_NM, JointAssist

STEPS_PER_DEG = 4096.0 / 360.0
GRIPPER = 5
N = 6

# Re-arm: Acceleration register units are ~8.7 deg/s^2, 10 -> ~87 deg/s^2 (gentle).
REARM_ACCEL = 10
NORMAL_ACCEL = 120             # default of config "servo_accel": ~1050 deg/s^2, full speed in ~0.25 s
NORMAL_GOAL_SPEED = 0          # 0 = servo max; the controller itself rate-limits the targets
REARM_SETTLE_TICKS = 40        # a joint this close to its soft range is back in it (joints rest
                               # up to ~30 ticks off their goal under their own weight)
EASE_LEAD_TICKS = 150          # the command of a joint being eased in never runs further ahead than
                               # this (13 deg: enough to pull a sagging joint into its range)
PLAY_WAIT_S = 3.0              # a trick lets joints come back into range first, this long after
                               # arming at most (a blocked joint must not make it start by surprise)
SERVO_MAX_ACCEL = 254          # Maximum_Acceleration: the factory value (50) caps servo_accel
JOG_LEAD_S = 0.3               # a jog target never runs further than this ahead of the joint
# Playback rate net: the Player already stretches segments so the eased peak velocity stays
# within max speed x speed_pct; this small factor only absorbs rounding.
PLAY_SPEED_CAP = 1.1
# Idle animations start from wherever the arm is (shuffle: the end of the previous one): the
# move to their first pose is unhurried.
IDLE_LEAD_IN_DPS = 45.0
IDLE_LEAD_IN_MIN_S = 1.0
# Gripper sync: grippers differ a lot between arms (measured 51 vs 107 %/s on two SO-101s, and
# slower still when holding something), so a trick slows its own clock while the gripper is
# still travelling to where it was sent. Every gripper move then completes on every arm.
GRIP_SYNC_LAG_PCT = 4.0        # behind by more than this (% of the gripper's travel): slow down
GRIP_SYNC_RANGE_PCT = 12.0     # ...reaching the slowest rate this much further behind
GRIP_SYNC_MIN = 0.12           # slowest trick clock (fraction of real time)
GRIP_SYNC_MOVING_PPS = 8.0     # the gripper counts as travelling above this speed (%/s)
GRIP_SYNC_STALL_S = 0.6        # behind but not moving this long: it is blocked (holding
                               # something) or done; stop waiting for it
GRIP_SYNC_SMOOTH_S = 0.08      # the clock rate changes smoothly (no jerk on the other joints)
SERVO_STALE_CYCLES = 3         # a servo silent this many cycles: its reading is marked unknown
NO_REPLY_FAULT_CYCLES = 15     # ~0.3 s with a servo (or all of them) not answering -> FAULT
# Stall assist (stall_assist.py, PROTOCOL.md "Speed").
ASSIST_JOINTS = (0, 1, 2, 3, 4)   # never the gripper: it holds things by stalling on purpose
ASSIST_SETTLE_BAND = 3         # ticks: a command within this of where it was counts as still
ASSIST_SETTLE_S = 0.06         # every joint's command still this long: the assist closes the gap
ASSIST_MAX_DEG = 7.0           # default of config "stall_assist_max_deg" (0..8, 0 = off)
EEPROM_CONFIG = {              # applied to every servo on connect (only if different)
    "Return_Delay_Time": 0,
    "P_Coefficient": 16,
    "I_Coefficient": 0,
    "D_Coefficient": 32,
}
GRIPPER_EEPROM_CONFIG = {      # LeRobot-style gripper protection
    "Max_Torque_Limit": 500,
    "Protection_Current": 250,
    "Overload_Torque": 25,
}
# Grip (PROTOCOL.md "Grip"): the gripper closes on whatever is in it and keeps squeezing at a fixed
# effort (RAM Torque_Limit, 0.1 % units) until Ungrip; nothing else moves or relaxes it meanwhile.
GRIP_EFFORT_PCT = 20           # default of config "grip_effort_pct"
GRIP_EFFORT_RANGE = (5, 24)    # stays under Overload_Torque (25 %): the servo never cuts out
GRIP_CHECK_S = 1.0             # while gripped: read the gripper's torque and limit back this often

# The 15-byte status block starting at Present_Position (56).
BLOCK_ADDR, BLOCK_LEN = REG["Present_Position"][0], 15
# The 7-byte motion block: Acceleration, Goal_Position, Goal_Time, Goal_Speed (41..47).
MOTION_ADDR, MOTION_LEN = REG["Acceleration"][0], 7


class PlayerLike(Protocol):
    """What Arm needs from tricks.Player (see PROTOCOL.md).

    Constructed as Player(keyframes, start_pose, speed_pct, grip_floor) with start_pose the
    current pose in user units (6 values). sample(dt) is called once per control cycle with the
    seconds elapsed since the previous call and returns (pose6 | None, progress 0..1);
    pose None means the trick is finished. Entries of pose6 may be None (= keep).
    """

    def sample(self, dt: float) -> tuple[list[float | None] | None, float]: ...


class Take:
    """A finished recording that is not saved yet. ``frames``: see Recorder."""

    def __init__(self, frames, reason: str, cal: list):
        self.frames, self.reason, self.cal = frames, reason, cal

    def rows(self) -> list[tuple]:
        """[(seconds from the start, 5 joint degrees, grip %), ...]"""
        t0 = self.frames[0][0]
        return [(round(t - t0, 5), *pose) for t, pose in self.frames]


class ArmError(Exception):
    """A command was refused (wrong state, invalid input). Message is UI-friendly."""


# Motor setup (PROTOCOL.md "Motor setup"): the arm is connected but its servo IDs need work.
SETUP_STATES = ("NEEDS_SETUP", "MOTOR_SETUP")
NUMBER_FIRST = "Number the motors first (Motors tab)"
# Hot-plug (PROTOCOL.md "Board detection & hot-plug"): no follower board plugged in.
PLUG_FOLLOWER = "Plug in the follower arm"
RETRY_S = 2.0                  # FAULT auto-retry period (when auto_retry is on)
FULL_CHECK_S = 10.0            # a retry re-runs the full bus check at least this often


def awake_clock() -> float:
    """Seconds including the time the computer slept (time.monotonic stops in sleep on a Mac and
    on Linux). Only for noticing a gap: never mix it with time.monotonic values."""
    if sys.platform == "darwin":
        return time.clock_gettime(time.CLOCK_MONOTONIC)
    if hasattr(time, "CLOCK_BOOTTIME"):
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    return time.monotonic()


SLEEP_GAP_S = 1.0    # a control cycle this late while moving: stop instead of carrying on


class Arm:
    def __init__(self, bus, config: dict, clock: Callable[[], float] = time.perf_counter,
                 player_factory: Callable[..., PlayerLike] | None = None):
        self.bus = bus
        self.cfg = config
        # perf_counter: time.monotonic moves in ~15.6 ms steps on Windows before Python 3.13, far
        # too coarse for 20 ms cycles. Compare these times only with each other.
        self.clock = clock
        self._gap_clock = awake_clock if clock is time.perf_counter else clock
        self._last_awake: float | None = None
        self._player_factory = player_factory
        joints = config["joints"]
        self.ids = [int(j["id"]) for j in joints]
        self.names = [j.get("nick") or j.get("name") or f"joint {k + 1}" for k, j in enumerate(joints)]
        self.loop_hz = float(config.get("loop_hz", 50))
        self.margin = float(config.get("soft_margin_frac", 0.03))

        self._lock = threading.RLock()
        self._q: queue.Queue = queue.Queue()
        self._jobs = 0                   # commands queued or running (see busy)
        self._thread: threading.Thread | None = None
        self._running = False

        # calibration (raw ticks, read from the servos on connect)
        self.lim = [(0, 4095)] * N
        self.offset = [0] * N
        # live readings
        self.raw: list[int | None] = [None] * N
        self.vel = [0] * N
        self.load = [0.0] * N
        self.volt = [0.0] * N
        self.temp = [0] * N
        self.current_ma = [0.0] * N
        self.moving = [False] * N
        self.torque = [0] * N            # last value written / read back per servo
        # The motors may still hold the arm up, as far as we know: stays True through a fault or
        # an unplugged USB cable (torque outlives both), until a relax or a fresh read says no.
        self.maybe_powered = False
        self.arm_block: str | None = None  # why torque-on is refused (app.py: limits not restored)
        # Why nothing may move or power the arm yet (app.py: it replaced a virtual arm). Unlike
        # arm_block it also holds for an arm that is already powered. Set it with block_motion().
        self.motion_block: str | None = None
        self.absent_why = PLUG_FOLLOWER    # the refusal while ABSENT (app.py: a program has the arm)
        # control state
        self.state = "DISCONNECTED"
        self.cmd: list[float] = [2048.0] * N       # commanded target (raw, float)
        self.goal: list[float | None] = [None] * N  # set_target destination (raw)
        self.goal_dps: list[float | None] = [None] * N  # its speed cap (set_target "dps"), joints 0..4
        self.goal_sent: list[int | None] = [None] * N   # the commanded goals (what recordings keep)
        self.goal_wire: list[int | None] = [None] * N   # what Goal_Position got: + the stall assist
        self.jog_vel = [0.0] * N
        self.locked: list[float | None] = [None] * N   # raw hold goal of a locked joint
        self.grip = False                 # the gripper is gripped (see set_grip)
        self._grip_cmd: float | None = None   # its command, ramping to the closed end
        self._grip_checked = 0.0
        self._relax_silent = False        # the last relax could not confirm every motor
        self.speed_pct = float(config.get("speed_default_pct", 100))
        self.player: PlayerLike | None = None
        self.play_name: str | None = None
        self.play_progress = 0.0
        self._play_loop = False                    # the trick is a cycle that never ends
        self._play_speed = 100.0                   # speed_pct the player was made for
        self._grip_prev: float | None = None      # gripper sync state (see GRIP_SYNC_*)
        self._grip_wait = 0.0
        self.play_rate = 1.0
        self.last_hb = clock()
        self.alerts: list[str] = []
        self.rearm_preview: list[dict] | None = None
        self.fault_msg: str | None = None
        self.setup_summary: dict | None = None   # ScanResult while NEEDS_SETUP
        self._easing = [False] * N        # joints being eased back into range after arming
        self._assist = [JointAssist() for _ in range(N)]
        self._as_anchor: list[float | None] = [None] * N   # where each command was last still
        self._as_settled_at = 0.0
        self._as_holdoff = False          # after a freeze: no push until the next move command
        self._easing_since = 0.0
        self._config_pending = False
        self._load_since: list[float | None] = [None] * N
        self._at_limit = [False] * N
        self._miss = [0] * N              # consecutive sync-read misses per servo
        self.full_turn = [bool(j.get("full_turn", False)) for j in joints]
        self.last_jog = clock()           # last jog message: the jog watchdog's own heartbeat
        self._last_cycle: float | None = None
        self._job_s = 0.0
        self._t0 = clock()
        self._events: deque = deque(maxlen=200)
        self.on_event: Callable[[dict], None] | None = None   # called from the loop thread
        # recording a movement (PROTOCOL.md "Recorded movements")
        self.rec: Recorder | None = None
        self._rec_cal: list = []
        self._takes: list[Take] = []      # finished, waiting for the app to save them
        self._hand: list[float] | None = None   # by hand: positions followed across the 4095->0 seam
        # teleop (leader drives)
        self.leader = None                # Leader object while in TELEOP (read via frame() only)
        self.tele_phase = "catchup"
        self.tele_stale = False
        self.tele_err: float | None = None
        self._tele_stale_since: float | None = None
        # hot-plug (set by app.py; tests leave them off)
        self.auto_retry = False           # FAULT: reconnect by itself every RETRY_S
        self.expect_role: str | None = None   # "follower": check motor voltage before writing
        self.wrong_role: str | None = None    # the voltage check found another arm's board
        self.board_volt: float | None = None  # median motor voltage seen on connect
        self._last_try: float | None = None
        self._last_missing: list[int] | None = None
        self._last_scan: float | None = None
        self._retrying = False
        if getattr(type(bus), "absent", False):
            self.state = "ABSENT"
        self._snap: dict = {}
        self._publish()

    # ============================================================================ lifecycle
    def start(self) -> None:
        """Spawn the loop thread; it connects first (initial state RELAXED, torque untouched
        unless it was already on, see _do_connect)."""
        if self._thread is not None:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="arm-loop", daemon=True)
        self._thread.start()

    def stop(self, relax: bool = False) -> None:
        """Stop the loop. Freezes (holds) or relaxes first, then closes the bus."""
        try:
            self._submit(self._do_relax if relax else (lambda: self._do_freeze(None, quiet=True)),
                         timeout=2.0, keep=not relax)
        except Exception:
            pass
        self._running = False
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=10.0 if self.busy else 2.0)   # let a motor write finish
        self._thread = None
        try:
            self.bus.close()
        except Exception:
            pass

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
            elif delay < -period:      # fell behind (e.g. long run_exclusive): don't burst
                nxt = time.perf_counter()

    # ============================================================================ commands
    def _submit(self, fn: Callable, timeout: float | None = 2.0, keep: bool = False):
        """Run fn inside the controller thread and return its result (re-raising errors).
        On timeout a command that has not started is dropped, so a relax / arm / move reported as
        failed never happens later. ``keep``: stops and clean-ups, which must still run.
        With no loop thread (tests, or before start()) the caller acts as the controller."""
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
        except OSError as e:          # serial trouble -> FAULT, and tell the caller
            if self.state in SETUP_STATES:   # motor setup: report it, don't fault
                if fut:
                    fut.set_exception(ArmError(f"serial error: {e}"))
                self._publish()
                return
            self._fault(e)
            if fut:
                fut.set_exception(ArmError(f"serial error: {e}"))
            return
        except BaseException as e:
            if fut:
                fut.set_exception(e)
            return
        finally:
            self._publish()   # state frames reflect the command immediately
        if fut:
            fut.set_result(res)

    def connect(self) -> None:
        self._submit(self._do_connect, timeout=5.0)

    def reconnect(self) -> None:
        self._submit(self._do_reconnect, timeout=5.0)

    def jog(self, vel) -> None:
        """6 values in -1..1 (fraction of max speed). Stays active until changed or until the
        jog messages stop (jog watchdog). Also counts as a heartbeat. Does not arm by itself:
        callers that want "jog while relaxed arms first" call ensure_armed() (see app.py)."""
        v = []
        for k in range(N):
            x = float(vel[k]) if k < len(vel) and vel[k] is not None else 0.0
            v.append(0.0 if not math.isfinite(x) else max(-1.0, min(1.0, x)))
        with self._lock:
            if self.grip:
                v[GRIPPER] = 0.0          # the grip holds the gripper
            self.jog_vel = [0.0] * N if self.motion_block else v
            now = self.clock()
            self.last_hb = now
            # Invariant 4 for jogs keys off jog messages only: the client that started a jog
            # re-sends it with every heartbeat, so another tab's plain {"cmd":"hb"} can never
            # keep a stalled tab's jog alive.
            self.last_jog = now

    def heartbeat(self) -> None:
        with self._lock:
            self.last_hb = self.clock()

    def set_speed(self, pct) -> float:
        hi = float(self.cfg.get("speed_max_pct", 100))
        with self._lock:
            self.speed_pct = max(10.0, min(hi, float(pct)))
            return self.speed_pct

    def set_target(self, pose, dps: float | None = None, guard=None) -> None:
        """pose: 6 values in user units, None = keep. Cancels jog / playback. ``dps``: the joints
        given go there at most this fast (deg/s; the gripper keeps its own speed). ``guard``:
        checked on the controller thread right before (it raises, or returns False -> nothing
        moves), so a stop that came first always wins (app.py: scripts, see "Scripts")."""
        def go():
            if guard is not None and not guard():
                raise ArmError("cancelled")
            self._do_set_target(pose, dps)
        self._submit(go)

    def set_lock(self, k: int, on: bool) -> bool:
        """Lock joint k where it is now: nothing moves it until it is unlocked."""
        if k == -1:                           # every joint
            for j in range(N):
                self.set_lock(j, on)
            return on
        if not 0 <= k < N:
            raise ValueError("joint must be 0-5, or \"all\"")
        with self._lock:
            if on:
                here = self.cmd[k] if self.torque_on else self.raw[k]
                self.locked[k] = float(here if here is not None else self.cmd[k])
            else:
                self.locked[k] = None
        return on

    def ik_frame(self) -> tuple[list[float], list[tuple[float, float]]]:
        """For ik_target: where the arm is headed (each joint's goal, else its command, else its
        reading; user units) and the soft limits in user units. A locked joint: where it is locked."""
        with self._lock:
            seed, lims = [], []
            for k in range(N):
                r = self.locked[k] if self.locked[k] is not None else (
                    self.goal[k] if self.goal[k] is not None else (
                    self.cmd[k] if self.torque_on and self.cmd[k] is not None else self.raw[k]))
                seed.append(0.0 if r is None else self.to_user(k, r))
                lo, hi = (self.to_user(k, v) for v in self.soft_range(k))
                lims.append((min(lo, hi), max(lo, hi)))
            return seed, lims

    def locked_joints(self) -> list[int]:
        return [k for k in range(N) if self.locked[k] is not None]

    # ---- grip (PROTOCOL.md "Grip")
    def grip_effort(self) -> int:
        """Config "grip_effort_pct" (% of the motor's full torque), kept in GRIP_EFFORT_RANGE."""
        try:
            pct = float(self.cfg.get("grip_effort_pct", GRIP_EFFORT_PCT))
        except (TypeError, ValueError):
            pct = GRIP_EFFORT_PCT
        if not math.isfinite(pct):
            pct = GRIP_EFFORT_PCT
        lo, hi = GRIP_EFFORT_RANGE
        return int(round(min(hi, max(lo, pct))))

    def set_grip(self, on: bool) -> bool:
        """Grip: close the gripper and keep squeezing at grip_effort() until Ungrip. Ungrip: hold
        where the jaws are now at normal strength (on a relaxed arm the gripper relaxes too)."""
        return self._submit(lambda: self._do_grip(bool(on)), keep=not on)

    def forget_grip(self) -> None:
        """A program let go of a gripped virtual arm's gripper itself (app.py): no motor is touched."""
        with self._lock:
            self.grip, self._grip_cmd = False, None

    def _do_grip(self, on: bool) -> bool:
        k, sid = GRIPPER, self.ids[GRIPPER]
        if on:
            if self.grip:
                return True
            if self.state == "ABSENT":
                raise ArmError(self.absent_why)
            if self.state in SETUP_STATES:
                raise ArmError(NUMBER_FIRST)
            if self.state in ("FAULT", "DISCONNECTED", "CALIBRATING"):
                raise ArmError(f"Can't grip while {self.state.lower()}")
            self._check_block()
            if self.torque[k] != 1 and self.arm_block:
                raise ArmError(self.arm_block)
            r = self.raw[k]
            if r is None:
                raise ArmError(f"No position for the {self.names[k]}")
            lim = self.grip_effort() * 10
            for _ in range(2):            # a lost ack doesn't mean the write failed: read it back
                self._w(sid, "Torque_Limit", lim)
                if self._r(sid, "Torque_Limit") == lim:
                    break
            else:
                self._w(sid, "Torque_Limit", GRIPPER_EEPROM_CONFIG["Max_Torque_Limit"])
                raise ArmError(f"The {self.names[k]} did not take the grip strength")
            # where it is, within the grip's range (no jump open first)
            start = self.cmd[k] if self.torque[k] == 1 else float(
                min(max(r, self.lim[k][0]), self.soft_range(k)[1]))
            if self.torque[k] != 1:
                # a relaxed arm: only the gripper is powered, where it is (invariant 2)
                self._easing[k] = False
                self._send_one(k, int(round(start)))
                self.maybe_powered = True
                if (self._w(sid, "Torque_Enable", 1) or self._w(sid, "Torque_Enable", 1)
                        or self._r(sid, "Torque_Enable") == 1):
                    self.torque[k] = 1
                else:
                    self._relax_one(k)
                    self._w(sid, "Torque_Limit", GRIPPER_EEPROM_CONFIG["Max_Torque_Limit"])
                    raise ArmError(f"The {self.names[k]} did not accept torque-on")
            self._easing[k] = False
            self.goal[k] = self.goal_dps[k] = None
            self.grip, self._grip_cmd = True, float(start)
            self._grip_checked = self.clock()
            self._emit("grip", f"Gripping at {self.grip_effort()} %", {"on": True})
            return True
        if not self.grip:
            return False
        if self.state in ("FAULT", "DISCONNECTED") + SETUP_STATES:
            raise ArmError("Reconnect the arm first")
        r = self.raw[k]
        if r is None:                     # invariant 8: never hold at an unknown position
            raise ArmError(f"No position for the {self.names[k]}")
        self.grip = False                 # (the normal soft range from here on)
        try:
            here = self.clamp_raw(k, r)
            if self.torque[k] == 1:
                self._send_one(k, int(round(here)))  # stop squeezing BEFORE the normal limit
            self._w(sid, "Torque_Limit", GRIPPER_EEPROM_CONFIG["Max_Torque_Limit"])
        except BaseException:
            self.grip = True              # nothing changed on the motor: still gripped
            raise
        self._grip_cmd = None
        self.cmd[k] = here
        self.goal[k] = self.goal_dps[k] = None
        if self.locked[k] is not None:
            self.locked[k] = here
        if not self.torque_on and self.torque[k] == 1:
            ok = self._relax_one(k)                  # the rest of the arm is limp: so is it now
            self.maybe_powered = self._relax_silent or not ok
        self._emit("grip", "Let go", {"on": False})
        return False

    def _end_grip(self, why: str) -> None:
        """The grip ended without Ungrip (the gripper lost power, the board went): no write."""
        if not self.grip:
            return
        self.grip, self._grip_cmd = False, None
        self._alert(why)
        self._emit("grip", why, {"on": False, "lost": True})

    def _grip_step(self, dt: float) -> None:
        """The gripped gripper's command ramps to the closed end at the gripper's speed; the object
        stops the jaws and the 20 % limit sets how hard they squeeze."""
        tgt = float(self.lim[GRIPPER][0])
        cur = self._grip_cmd if self._grip_cmd is not None else tgt
        step = self.max_rate(GRIPPER) * max(0.1, self.speed_pct / 100.0) * dt
        self._grip_cmd = tgt if abs(tgt - cur) <= step else cur + math.copysign(step, tgt - cur)
        self.cmd[GRIPPER] = self._grip_cmd
        self.goal[GRIPPER] = self.goal_dps[GRIPPER] = None

    def _grip_watch(self, now: float) -> None:
        """While gripped, about once a second: the gripper still has torque (else the servo cut
        out: overheating, overload, power) and still has the grip's limit."""
        if not self.grip or now - self._grip_checked < GRIP_CHECK_S:
            return
        self._grip_checked = now
        sid = self.ids[GRIPPER]
        te = self._r(sid, "Torque_Enable")
        if te is not None and te != 1:
            self.torque[GRIPPER] = te
            self._w(sid, "Torque_Limit", GRIPPER_EEPROM_CONFIG["Max_Torque_Limit"])   # (it is off)
            self._end_grip(f"Grip lost: the {self.names[GRIPPER]} switched itself off")
            return
        lim = self.grip_effort() * 10
        tl = self._r(sid, "Torque_Limit")
        if tl is not None and tl != lim:
            self._w(sid, "Torque_Limit", lim)

    def _send_one(self, k: int, goal: int) -> None:
        """Acceleration, goal and speed of one motor (the gripped gripper of a limp arm)."""
        self.bus.sync_write(MOTION_ADDR, MOTION_LEN, {
            self.ids[k]: self._accel() | encode_sm(goal, 15) << 8 | encode_sm(NORMAL_GOAL_SPEED, 15) << 40})
        self.goal_sent[k] = self.goal_wire[k] = goal

    def _relax_one(self, k: int) -> bool:
        """Damping (2) for one motor, else torque off. False: it may still be on."""
        sid = self.ids[k]
        self._w(sid, "Torque_Enable", 2)
        if self._r(sid, "Torque_Enable") == 2:
            self.torque[k] = 2
            return True
        self.torque[k] = 0
        return bool(self._w(sid, "Torque_Enable", 0) or self._r(sid, "Torque_Enable") in (0, 2))

    def freeze(self) -> None:
        try:
            self._submit(lambda: self._do_freeze("Frozen"), keep=True)
        except TimeoutError:
            pass

    def relax(self) -> None:
        self._submit(self._do_relax)

    def relax_confirmed(self, timeout: float = 6.0) -> None:
        """Relax and read it back from all six motors. ArmError names every joint that did not
        confirm it (no answer counts as still powered)."""
        def go():
            if self.grip and self.raw[GRIPPER] is not None:
                self._do_grip(False)             # everything: the grip lets go too
            self.grip, self._grip_cmd = False, None
            self._do_relax()
            self.maybe_powered = True            # until every motor has said otherwise
            bad = []
            for k, sid in enumerate(self.ids):
                for _ in range(3):
                    if self._r(sid, "Torque_Enable") in (0, 2):
                        break
                    self._w(sid, "Torque_Enable", 0)
                else:
                    bad.append(self.names[k])
            self.maybe_powered = bool(bad)
            if bad:
                raise ArmError(f"Still powered or not answering: {', '.join(bad)}")
        self._submit(go, timeout=timeout)

    def arm(self, confirm: bool = True, unlock: bool = False, guard=None) -> dict:
        """Torque on. ``confirm`` is accepted for compatibility and ignored: arming never asks
        any more (out-of-range joints are eased back in at rearm_speed_dps). ``unlock``: the user
        clicked ARM knowing about motion_block, which ends it (only if arming works). ``guard``:
        as in set_target."""
        def go():
            if guard is not None and not guard():
                raise ArmError("cancelled")
            why = self.motion_block
            if unlock:
                self.block_motion(None)
            try:
                return self._do_arm()
            except BaseException:
                self.block_motion(why)
                raise
        return self._submit(go)

    def block_motion(self, why: str | None) -> None:
        with self._lock:                 # jog() comes from other threads
            self.motion_block = why
            if why:
                self.jog_vel = [0.0] * N

    def _check_block(self) -> None:
        if self.motion_block and self.state != "ABSENT":
            raise ArmError(self.motion_block)

    def ensure_armed(self, guard=None) -> bool:
        """Arm if relaxed/teaching (no-op when already holding). Returns True if it armed.
        ``guard``: as in set_target."""
        def go():
            if guard is not None and not guard():
                raise ArmError("cancelled")
            return self._auto_arm()
        return self._submit(go)

    def play(self, keyframes, name: str = "trick", interp: str = "cosine", loop: bool = False,
             guard=None, gentle: bool = False) -> None:
        """loop=True: the keyframes are a cycle (the last goes straight to the first) that runs
        until something else stops it; no trick_done event. ``gentle`` (idle animations): an
        unhurried move to the first pose, and a soft end. ``guard``: checked on
        the controller thread right before the trick starts (False -> ArmError, nothing moves)."""
        def go():
            if guard is not None and not guard():
                raise ArmError("cancelled")
            self._do_play(keyframes, name, interp, loop, gentle)
        self._submit(go)

    def play_recording(self, rows, name: str, loop: bool = False, guard=None) -> None:
        """Repeat a recorded movement exactly (tricks.TrackPlayer): in its own time, whatever
        speed_pct says. Only the move to its start follows speed_pct. loop: until stopped.
        ``guard``: as in set_target."""
        def go():
            if guard is not None and not guard():
                raise ArmError("cancelled")
            self._start_play(lambda: self._make_track(rows, loop), name, loop)
        self._submit(go)

    def stop_play(self) -> None:
        self._submit(lambda: self._do_freeze(None, quiet=True, tele_reason="stop", keep_take=True),
                     keep=True)

    # ---- teleop (PROTOCOL.md "Leader arm")
    def teleop_start(self, leader) -> dict:
        """Leader drives: auto-arm, catch up to the leader slowly, then follow it."""
        return self._submit(lambda: self._do_teleop_start(leader))

    def teleop_stop(self, reason: str = "stop") -> dict:
        def go():
            if self.state == "TELEOP":
                self._end_teleop(reason)
                self.cmd = [self.clamp_raw(k, c) for k, c in enumerate(self.cmd)]
            return {}
        return self._submit(go, keep=True)

    # ---- recording (PROTOCOL.md "Recorded movements")
    def rec_start(self) -> dict:
        """Record whatever moves the arm, from its first movement on. Powers nothing. Pressed
        again: no restart."""
        def go():
            if self.rec is None:
                if self.state == "ABSENT":
                    raise ArmError(self.absent_why)
                if self.state in SETUP_STATES:
                    raise ArmError(NUMBER_FIRST)
                if self.state in ("CALIBRATING", "FAULT", "DISCONNECTED"):
                    raise ArmError(f"Can't record while {self.state.lower()}")
                self._check_block()
                if self.state == "PLAYING":
                    raise ArmError("Stop the movement first")
                self.rec = Recorder()
                self._hand = None
            return {"phase": self.rec.phase}
        return self._submit(go)

    def rec_stop(self, only_waiting: bool = False) -> dict:
        """End the take (it goes to takes()), or cancel one that has not started moving yet."""
        def go():
            if self.rec is None or (only_waiting and self.rec.phase != "waiting"):
                return {"saving": False}
            return {"saving": self._rec_end("user")}
        return self._submit(go, keep=True)

    def takes(self) -> list[Take]:
        with self._lock:
            return list(self._takes)

    def take_done(self, take: Take) -> None:
        with self._lock:
            self._takes.remove(take)

    def _rec_end(self, reason: str) -> bool:
        r, self.rec = self.rec, None
        self._hand = None
        if r is None or r.phase != "recording":
            return False
        with self._lock:
            self._takes.append(Take(r.frames, reason, self._rec_cal))
        return True

    def _rec_step(self, now: float) -> None:
        """Once per cycle, after the goals were sent."""
        r = self.rec
        if r is None:
            return
        if self.state in ("FAULT", "DISCONNECTED", "ABSENT", "CALIBRATING") + SETUP_STATES:
            self._rec_end("lost")
            return
        was_hand = self._hand is not None
        if self.torque_on:
            goals = self.goal_sent
            if self.grip and self.raw[GRIPPER] is not None:
                # where the jaws are, not the grip's goal: replayed without the grip's 20 % limit,
                # that goal would squeeze at full strength
                goals = list(goals)
                goals[GRIPPER] = int(round(self.clamp_raw(GRIPPER, self.raw[GRIPPER])))
            self._hand = None
        elif all(v is not None for v in self.raw):     # limp: where arming would hold it
            goals = [int(round(self.clamp_raw(k, v))) for k, v in enumerate(self._follow_hand())]
        else:
            return
        # User units now: the limits they depend on are gone once the board is unplugged.
        pose = [round(self.to_user(k, g), 2) for k, g in enumerate(goals)]
        if r.phase == "waiting" and not self.torque_on and (self.state != "TEACH" or not was_hand):
            # (just let go: what the motors were told and where the arm is differ by however far a
            # loaded joint lagged; that is no movement, so the hand rule starts afresh)
            r.rest(now, goals, self.raw, pose)
        elif r.phase == "waiting" and (self.state == "PLAYING" or (
                self.state == "TELEOP" and self.tele_phase != "follow")):
            r.hold(now, goals, self.raw, pose)
        else:
            was = r.phase
            r.step(now, goals, self.raw, pose, self._easing, hand=self.state == "TEACH")
            if r.phase != was:
                self._rec_cal = [[*self.lim[k], self.offset[k]] for k in range(N)]
            if r.full:
                self._rec_end("full")

    def _follow_hand(self) -> list[float]:
        """Positions of a limp arm, for recording. A full-turn joint (wrist roll) turned by hand past
        its end reads 4095 -> 0 at the seam: it is followed across, so that the clamp keeps it at the
        end it went past instead of making it jump to the other one."""
        if self._hand is None:
            self._hand = [float(v) for v in self.raw]
            return list(self._hand)
        for k, v in enumerate(self.raw):
            if self.full_turn[k]:
                d = (v - self._hand[k] + 2048) % 4096 - 2048
                self._hand[k] += d
            else:
                self._hand[k] = float(v)
        return list(self._hand)

    def switch_bus(self, bus, powered: bool = False, keep_grip: bool = False) -> None:
        """swap_arms: let go of the current board (relax) and connect to another one.
        ``powered``: that board was last seen holding (until its motors say otherwise).
        ``keep_grip``: the same board comes back (a program had the virtual arm): a grip that
        is still on there goes on."""
        def go():
            if not keep_grip:
                self._end_grip("Grip ended: another board")
            if self.state == "TELEOP":
                self._end_teleop("stop")
            if self.torque_on or self.state == "TEACH":
                try:
                    self._do_relax()
                except (ArmError, OSError):
                    pass
            self._cancel_motion()
            try:
                self.bus.close()
            except Exception:
                pass
            self.bus = bus
            self.maybe_powered = powered
            self._do_connect()
        self._submit(go, timeout=10.0, keep=True)

    def attach(self, bus, powered: bool = False, keep_grip: bool = False) -> None:
        """A follower board was plugged in: adopt this (freshly made) bus and connect."""
        self.switch_bus(bus, powered, keep_grip)

    def detach(self, relax: bool = False, only_if_limp: bool = False,
               keep_grip: bool = False) -> None:
        """The follower board left (or was given another role): end teleop / tricks / teach,
        close the bus (relax first only when ``relax`` and the board is still there), state
        ABSENT. Never raises for a dead port. ``only_if_limp``: ArmError, and nothing is changed,
        while the motors are on (checked here, where nothing can arm it in between)."""
        def go():
            from .ports import AbsentBus
            if only_if_limp and self.grip:
                raise ArmError("Ungrip first")
            if only_if_limp and self.torque_on:
                raise ArmError("Relax the follower first (support it by hand)")
            if not keep_grip:
                self._end_grip("Grip ended: the follower left")
            hold = getattr(self.bus, "hold", None)
            if keep_grip and hold is not None:
                # a program takes the virtual arm: the gripper goes on gripping (fully closed
                # goal now, the loop stops) and the program can't touch it (ProgramBus.hold)
                if self.grip and self.torque[GRIPPER] == 1:
                    self._grip_cmd = float(self.lim[GRIPPER][0])
                    self._send_one(GRIPPER, int(self._grip_cmd))
                hold(self.ids[GRIPPER] if self.grip else None)
            elif keep_grip:
                self._end_grip("Grip ended: the follower left")
            self._end_teleop("unplugged")
            if relax and (self.torque_on or self.state == "TEACH"):
                try:
                    self._do_relax()
                except (ArmError, OSError):
                    pass
            self._cancel_motion()
            self.rearm_preview = None
            self._easing = [False] * N
            self._assist_reset()
            try:
                self.bus.close()
            except Exception:
                pass
            self.bus = AbsentBus(sim=bool(getattr(self.bus, "is_sim", False)))
            with self._lock:
                self.raw = [None] * N
                # nothing of the old board may be shown for an arm that is not plugged in
                self.vel = [0] * N
                self.load = [0.0] * N
                self.volt = [0.0] * N
                self.temp = [0] * N
                self.current_ma = [0.0] * N
                self.moving = [False] * N
            self.lim = [(0, 4095)] * N
            self.offset = [0] * N
            self.torque = [0] * N
            self.fault_msg = None
            self.setup_summary = None
            self.wrong_role = None
            self.board_volt = None
            self.expect_role = None
            self._last_missing = None
            self._last_scan = None
            self.state = "ABSENT"
        self._submit(go, timeout=10.0, keep=not only_if_limp)

    def teach_start(self) -> None:
        """Relax and enter TEACH (move the arm by hand, read poses with pose())."""
        def go():
            self._check_block()
            self._do_relax(state="TEACH")
        self._submit(go)

    def set_calibrating(self, on: bool) -> None:
        """Enter (relaxed, no goal writes, arm() refused) or leave CALIBRATING."""
        def go():
            if on:
                if self.state == "ABSENT":
                    raise ArmError(self.absent_why)
                if self.state in SETUP_STATES:
                    raise ArmError(NUMBER_FIRST)
                self._do_relax(state="CALIBRATING")
            else:
                self._load_limits()
                if self.state == "CALIBRATING":
                    self.state = "RELAXED"
        self._submit(go, keep=not on)

    def run_exclusive(self, fn: Callable, timeout: float | None = 60.0):
        """Run fn(bus) inside the loop thread between cycles (for calibration) and return its
        result. Limits/offsets are re-read afterwards since fn may have changed EEPROM."""
        def go():
            if self.state == "ABSENT":
                raise ArmError(self.absent_why)
            try:
                return fn(self.bus)
            finally:
                if self.state not in SETUP_STATES:   # ids may be anything during motor setup
                    try:
                        self._load_limits()
                    except OSError:
                        pass
        return self._submit(go, timeout=timeout)

    # ---- motor setup (PROTOCOL.md "Motor setup")
    def enter_motor_setup(self) -> None:
        """Torque 0 on every motor (the arm DROPS: rest it on the table), normal loop paused."""
        def go():
            if self.state == "CALIBRATING":
                raise ArmError("Finish or cancel calibration first")
            if self.state == "ABSENT":
                raise ArmError(self.absent_why)
            if self.grip and self.state in ("FAULT", "DISCONNECTED") + SETUP_STATES:
                self._end_grip("Grip ended: motor setup")   # out of reach: no Ungrip possible
            elif self.grip:
                raise ArmError("Ungrip first: motor setup switches every motor off")
            self._end_teleop("setup")
            self._cancel_motion()
            self.rearm_preview = None
            self._easing = [False] * N
            self._assist_reset()
            try:
                if not getattr(self.bus, "is_open", True):
                    self.bus.open()
            except OSError as e:
                raise ArmError(f"Can't open the board: {e}") from None
            from .motor_setup import relax_all
            try:
                relax_all(self.bus)
                if all([self._w(sid, "Torque_Enable", 0) for sid in self.ids]):
                    self.maybe_powered = False
            except OSError:
                pass
            self.torque = [0] * N
            hold = getattr(self.bus, "set_drift_hold", None)
            if hold:
                hold(True)
            with self._lock:
                self.raw = [None] * N
            self.setup_summary = None
            self.fault_msg = None
            self.state = "MOTOR_SETUP"
        self._submit(go, timeout=10.0)

    def exit_motor_setup(self, missing_ok: bool = False) -> None:
        """Back to normal: reconnect (-> RELAXED / HOLDING / NEEDS_SETUP / FAULT).
        missing_ok (end of the "loose motors" method, arm not built yet): if only some motors
        answer, go to NEEDS_SETUP with the scan as summary instead of FAULT (no alarm)."""
        def go():
            hold = getattr(self.bus, "set_drift_hold", None)
            if hold:
                hold(False)
            if self.state == "MOTOR_SETUP":
                self.state = "DISCONNECTED"
            try:
                self._do_reconnect()
            except OSError:
                if not missing_ok or not getattr(self.bus, "ping_raw", None):
                    raise
                from .motor_setup import connect_check
                scan = connect_check(self.bus, tuple(self.ids))   # OSError here -> FAULT
                if not scan["motors"]:
                    raise
                with self._lock:
                    self.raw = [None] * N
                self.torque = [0] * N
                self.fault_msg = None
                self.setup_summary = scan
                self.state = "NEEDS_SETUP"
                self._emit("fault", "Arm motors are numbered: build the arm and plug everything in",
                           {"setup": True, "error": None})
        self._submit(go, timeout=10.0, keep=True)

    def set_setup_summary(self, res: dict | None) -> None:
        """Store a fresh scan result while NEEDS_SETUP (lock only)."""
        with self._lock:
            if self.state == "NEEDS_SETUP":
                self.setup_summary = res
        self._publish()

    def pose(self) -> list[float | None]:
        """Current measured pose in user units."""
        with self._lock:
            return [None if self.raw[k] is None else round(self.to_user(k, self.raw[k]), 2)
                    for k in range(N)]

    def snapshot(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._snap)

    def drain_events(self) -> list[dict]:
        out = []
        with self._lock:
            while self._events:
                out.append(self._events.popleft())
        return out

    # ============================================================================ units
    def soft_range(self, k: int) -> tuple[int, int]:
        mn, mx = self.lim[k]
        m = self.margin * (mx - mn)
        if k == GRIPPER and self.grip:   # the grip closes to the calibrated closed end (20 % cap)
            return int(mn), int(mx - m)
        return int(mn + m), int(mx - m)

    def range_ok(self, k: int, raw: float) -> bool:
        """For the OUT OF RANGE badge only: calibrated limits plus slack (a joint resting at its
        end stop, or a calibration a few ticks short, is normal). Wrist roll is full-turn."""
        if self.full_turn[k]:
            return True
        mn, mx = self.lim[k]
        slack = max(float(self.cfg.get("range_slack_ticks", 50)),
                    float(self.cfg.get("range_slack_frac", 0.05)) * (mx - mn))
        return mn - slack <= raw <= mx + slack

    def clamp_raw(self, k: int, raw: float) -> float:
        lo, hi = self.soft_range(k)
        return min(max(raw, lo), hi)

    def to_user(self, k: int, raw: float) -> float:
        mn, mx = self.lim[k]
        if k == GRIPPER:
            return (raw - mn) / (mx - mn) * 100.0 if mx > mn else 0.0
        return (raw - (mn + mx) / 2.0) / STEPS_PER_DEG

    def model_shift(self) -> list[float]:
        """Degrees to add to user units to get the arm model's (URDF) angle, per joint.
        Calibration puts the middle pose at raw 2047 (URDF zero) while user degrees count from
        the middle of the swept range; the gap is (mid - 2047). 0 for the gripper."""
        out = []
        for k in range(N):
            mn, mx = self.lim[k]
            out.append(0.0 if k == GRIPPER or not mx > mn else ((mn + mx) / 2.0 - 2047) / STEPS_PER_DEG)
        return out

    def to_raw(self, k: int, user: float) -> float:
        mn, mx = self.lim[k]
        if k == GRIPPER:
            return mn + float(user) / 100.0 * (mx - mn)
        return float(user) * STEPS_PER_DEG + (mn + mx) / 2.0

    def _grip_sync(self, dt: float) -> float:
        """Rate of the trick clock this cycle (1 = real time). Below 1 while the gripper is
        behind its commanded position and still getting there (or has not started yet), so a
        quick open / close is never cut short by the next keyframe. A gripper that does not
        move for GRIP_SYNC_STALL_S is left alone: it is holding something, or blocked."""
        want = 1.0
        r = self.raw[GRIPPER]
        mn, mx = self.lim[GRIPPER]
        on = bool(self.cfg.get("gripper_sync", True))
        if r is None or not on or dt <= 0 or mx <= mn or self.grip:   # a grip never waits
            self._grip_prev, self._grip_wait = None, 0.0
        else:
            span = float(mx - mn)
            err = (self.cmd[GRIPPER] - r) / span * 100.0       # % still to go (signed)
            prev, self._grip_prev = self._grip_prev, float(r)
            vel = 0.0 if prev is None else (r - prev) / span * 100.0 / dt
            if abs(err) <= GRIP_SYNC_LAG_PCT:
                self._grip_wait = 0.0
            else:
                travelling = vel * err > 0 and abs(vel) >= GRIP_SYNC_MOVING_PPS
                self._grip_wait = 0.0 if travelling else self._grip_wait + dt
                if self._grip_wait < GRIP_SYNC_STALL_S:
                    want = max(GRIP_SYNC_MIN,
                               1.0 - (abs(err) - GRIP_SYNC_LAG_PCT) / GRIP_SYNC_RANGE_PCT)
        a = min(1.0, dt / GRIP_SYNC_SMOOTH_S) if dt > 0 else 1.0
        self.play_rate += (want - self.play_rate) * a
        return self.play_rate

    def _accel(self) -> int:
        """Acceleration register for normal motion (config "servo_accel", 1..254; one unit is
        ~8.8 deg/s^2). The motor ramps to speed at this rate, so it sets how snappy short moves
        feel; the controller's own speed limits still apply on top."""
        try:
            a = int(self.cfg.get("servo_accel", NORMAL_ACCEL))
        except (TypeError, ValueError):
            a = NORMAL_ACCEL
        return min(254, max(1, a))

    def servo_info(self) -> dict:
        """The servo settings ArmLab writes on connect (shown in the Maths tab, sent in hello)."""
        on, cap = self._assist_cfg()
        return {"eeprom": dict(EEPROM_CONFIG), "gripper": dict(GRIPPER_EEPROM_CONFIG),
                "accel": self._accel(), "rearm_accel": REARM_ACCEL,
                "grip_effort_pct": self.grip_effort(),
                "assist": {"on": on, "max_deg": round(cap / STEPS_PER_DEG, 2),
                           "rate_dps": round(SPEED_MAX / STEPS_PER_DEG, 1)}}

    def _assist_cfg(self) -> tuple[bool, float]:
        """Config "stall_assist" (default on) and "stall_assist_max_deg" (0..8): (on, cap in ticks)."""
        try:
            deg = float(self.cfg.get("stall_assist_max_deg", ASSIST_MAX_DEG))
        except (TypeError, ValueError):
            deg = ASSIST_MAX_DEG
        if not math.isfinite(deg):
            deg = ASSIST_MAX_DEG
        cap = round(min(8.0, max(0.0, deg)) * STEPS_PER_DEG)
        on = self.cfg.get("stall_assist", True) is not False and cap > 0
        return on, (cap if on else 0)

    def max_rate(self, k: int) -> float:
        """Max speed at 100 % in raw ticks/s."""
        if k == GRIPPER:
            mn, mx = self.lim[k]
            return float(self.cfg.get("max_gripper_speed_pps", 300)) / 100.0 * (mx - mn)
        return float(self.cfg.get("max_joint_speed_dps", 240)) * STEPS_PER_DEG

    @property
    def torque_on(self) -> bool:
        return self.state in ("HOLDING", "MOVING", "PLAYING", "TELEOP")

    def _leader_cfg(self) -> dict:
        lc = self.cfg.get("leader")
        return lc if isinstance(lc, dict) else {}

    # ============================================================================ events
    def _emit(self, kind: str, msg: str, data: dict | None = None) -> None:
        ev = {"type": "event", "kind": kind, "msg": msg, "data": data or {}}
        with self._lock:
            self._events.append(ev)
        if self.on_event:
            try:
                self.on_event(ev)
            except Exception:
                pass

    def _alert(self, msg: str) -> None:
        if not self.alerts or self.alerts[-1] != msg:
            self.alerts = (self.alerts + [msg])[-5:]

    def _fault(self, err) -> None:
        self._end_teleop("fault")
        self._assist_reset()
        if self.state == "ABSENT":
            return
        self._close_quietly()            # serial trouble: never reuse this handle
        if self.wrong_role:              # not our board: the app re-assigns it, no alarm
            self.state = "FAULT"
            self.fault_msg = str(err)
            return
        self.state = "FAULT"
        self.fault_msg = str(err)
        with self._lock:
            self.jog_vel = [0.0] * N
        self.player = None
        self.goal = [None] * N
        self._emit("fault", f"Lost contact with the arm: {err}", {"error": str(err)})

    # ============================================================================ bus helpers
    def _w(self, sid: int, name: str, value: int) -> bool:
        addr, size = REG[name]
        return self.bus.write(sid, addr, int(value), size)

    def _r(self, sid: int, name: str) -> int | None:
        addr, size = REG[name]
        return self.bus.read(sid, addr, size)

    def _send_goals(self, goals: list[int], wire: list[int] | None = None) -> None:
        """Acceleration, goal and speed of every joint in ONE packet, sent every cycle.
        ``goals``: the commanded goals (goal_sent); ``wire``: what Goal_Position gets instead, the
        goals plus the stall assist (already clamped; None: the goals themselves).

        Never split this up: a servo acts only on the last packet it got within its ~1 ms control
        tick. With separate packets it stored an acceleration but kept moving with the old one
        about 3 times in 4, and the register even read back right. Sync writes have no reply, so
        repeating them is also what repairs a lost one."""
        slow = int(round(float(self.cfg.get("rearm_speed_dps", 60)) * STEPS_PER_DEG))
        wire = list(goals) if wire is None else list(wire)
        block = {}
        for k, sid in enumerate(self.ids):
            acc, speed = (REARM_ACCEL, slow) if self._easing[k] else (self._accel(), NORMAL_GOAL_SPEED)
            block[sid] = acc | encode_sm(wire[k], 15) << 8 | encode_sm(speed, 15) << 40   # time 0
        self.bus.sync_write(MOTION_ADDR, MOTION_LEN, block)
        self.goal_sent = list(goals)
        self.goal_wire = wire

    def _raise_accel_cap(self) -> None:
        """Let the motors use servo_accel. Lock stays 1, so this lasts until they lose power and
        never touches the EEPROM; it counts from the next Acceleration write. A motor that does
        not take it just accelerates less."""
        for sid in self.ids:
            if self._r(sid, "Maximum_Acceleration") != SERVO_MAX_ACCEL:
                self._w(sid, "Maximum_Acceleration", SERVO_MAX_ACCEL)

    def _set_torque(self, value: int) -> None:
        assert value in (0, 1, 2)
        for k, sid in enumerate(self.ids):
            self._w(sid, "Torque_Enable", value)
            self.torque[k] = value

    def _load_limits(self) -> None:
        for k, sid in enumerate(self.ids):
            mn, mx = self._r(sid, "Min_Position_Limit"), self._r(sid, "Max_Position_Limit")
            off = self._r(sid, "Homing_Offset")
            if mn is None or mx is None:
                raise OSError(f"cannot read limits of servo {sid}")
            if mx <= mn:          # uncalibrated / multi-turn servo: use the full circle
                mn, mx = 0, 4095
            self.lim[k] = (mn, mx)
            self.offset[k] = decode_sm(off or 0, 11)

    def _apply_config(self) -> None:
        """PID / return delay / gripper protection (EEPROM, only written when different, with
        torque off and Lock=0 ... Lock=1)."""
        pending = False
        for k, sid in enumerate(self.ids):
            want = dict(EEPROM_CONFIG)
            if k == GRIPPER:
                want.update(GRIPPER_EEPROM_CONFIG)
            diff = {n: v for n, v in want.items() if self._r(sid, n) != v}
            if k == GRIPPER and self.grip:
                # gripping: its torque and limit stay as they are (the EEPROM waits for Ungrip)
                pending = pending or bool(diff)
                continue
            if diff:
                self._w(sid, "Torque_Enable", 0)
                self.torque[k] = 0
                self._w(sid, "Lock", 0)
                for n, v in diff.items():
                    self._w(sid, n, v)
                self._w(sid, "Lock", 1)
            if k == GRIPPER:   # RAM copy of the torque cap only reloads at power-up
                self._w(sid, "Torque_Limit", GRIPPER_EEPROM_CONFIG["Max_Torque_Limit"])
        self._config_pending = pending

    def _read_state(self) -> None:
        data = self.bus.sync_read_bytes(self.ids, BLOCK_ADDR, BLOCK_LEN) or {}
        with self._lock:
            for k, sid in enumerate(self.ids):
                b = data.get(sid)
                if b is None:
                    # Per-servo bookkeeping: a single servo (or a cable tail) can go silent
                    # while the others answer. Its last reading must not pass for live data.
                    self._miss[k] += 1
                    if self._miss[k] == SERVO_STALE_CYCLES:
                        self.raw[k] = None
                        self.moving[k] = False
                    continue
                self._miss[k] = 0
                le = lambda o: b[o] | (b[o + 1] << 8)  # noqa: E731
                self.raw[k] = max(0, min(4095, decode_sm(le(0), 15)))
                self.vel[k] = decode_sm(le(2), 15)
                self.load[k] = decode_sm(le(4), 10) / 10.0
                self.volt[k] = b[6] / 10.0
                self.temp[k] = b[7]
                self.moving[k] = bool(b[10])
                self.current_ma[k] = decode_sm(le(13), 15) * 6.5
        silent = [sid for k, sid in enumerate(self.ids) if self._miss[k] >= NO_REPLY_FAULT_CYCLES]
        if len(silent) == N:
            raise OSError("no servo is answering (power off or cable unplugged?)")
        if silent:
            raise OSError(f"servo(s) {silent} stopped answering (loose cable?)")

    # ============================================================================ command bodies
    def _do_connect(self) -> None:
        self._last_try = self.clock()
        self._rec_end("lost")
        with self._lock:
            self.jog_vel = [0.0] * N
        if getattr(type(self.bus), "absent", False):
            self.state = "ABSENT"
            self.fault_msg = None
            self.setup_summary = None
            return
        self.state = "DISCONNECTED"
        self.fault_msg = None
        self.setup_summary = None
        self._miss = [0] * N
        try:
            self.bus.open()
            missing = [sid for sid in self.ids if not self.bus.ping(sid)]
        except OSError:
            self._close_quietly()            # a stale handle is never reused
            raise
        if missing:
            if (self._retrying and missing == self._last_missing and self._last_scan is not None
                    and self.clock() - self._last_scan < FULL_CHECK_S):
                # quick retry: same silent motors as the last full check a moment ago
                if len(missing) == N:
                    raise OSError("no servo is answering (power off or cable unplugged?)")
                raise OSError(f"servo(s) {missing} not answering")
            self._last_missing = missing
            self._last_scan = self.clock()
            self._connect_check(missing)      # raises (FAULT) or sets NEEDS_SETUP
            return
        self._last_missing = None
        self._check_board_volt()
        self._load_limits()
        self._read_state()
        if any(r is None for r in self.raw):
            raise OSError("could not read positions")
        torques = [self._r(sid, "Torque_Enable") for sid in self.ids]
        self.torque = [t or 0 for t in torques]
        self.maybe_powered = any(t not in (0, 2) for t in torques)
        if self.grip and torques[GRIPPER] is None:
            # unknown: it may still be squeezing at the grip's limit. Try again later.
            raise OSError(f"no torque reading from the {self.names[GRIPPER]}")
        if self.grip and torques[GRIPPER] != 1:
            # a reconnect within this session: the gripper lost power. Never close it again.
            self._end_grip(f"Grip lost: the {self.names[GRIPPER]} lost power")
        gs = self.ids[GRIPPER]
        if any(t == 1 for k, t in enumerate(torques) if not (k == GRIPPER and self.grip)):
            # Torque was already on (app restarted while holding): do NOT drop the arm.
            # Hold in place safely (re-arm style) and defer the EEPROM config to the next arm().
            self._config_pending = True
            self._raise_accel_cap()
            self._hold_here_slowly()
            # HOLDING means every motor holds: one found limp (only the gripper was on, after a
            # restart while gripping) is powered where it is, its goal written just above.
            for k, sid in enumerate(self.ids):
                if self.torque[k] != 1 and (self._w(sid, "Torque_Enable", 1)
                                            or self._r(sid, "Torque_Enable") == 1):
                    self.torque[k] = 1
            if not self.grip:   # a restart ends a grip: it holds there at normal strength now
                self._w(gs, "Torque_Limit", GRIPPER_EEPROM_CONFIG["Max_Torque_Limit"])
            self.state = "HOLDING"
            self._emit("armed", "Arm was already powered: holding position", {})
        else:
            self._apply_config()
            self.state = "RELAXED"
        self.cmd = [float(r) for r in self.raw]
        if self.state == "HOLDING":
            self.cmd = [self.clamp_raw(k, r) for k, r in enumerate(self.raw)]
        if self.grip:                       # still gripping (a cable glitch, a program's turn)
            if self._grip_cmd is None:
                self._grip_cmd = self.clamp_raw(GRIPPER, self.raw[GRIPPER])
            self.cmd[GRIPPER] = self._grip_cmd
            self._w(gs, "Torque_Limit", self.grip_effort() * 10)
            self._grip_checked = self.clock()

    def _close_quietly(self) -> None:
        try:
            self.bus.close()
        except Exception:
            pass

    def _check_board_volt(self) -> None:
        """expect_role set (board given the follower role without proof): read the motor
        voltage BEFORE any write; a ~5 V board is a leader and must not be configured/driven."""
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

    def _retry_connect(self) -> None:
        """FAULT auto-retry (auto_retry on): reconnect quietly; still failing -> FAULT with the
        new message but no new event."""
        self._close_quietly()
        self._retrying = True
        try:
            self._do_connect()
        except OSError as e:
            self._close_quietly()
            if self.state not in SETUP_STATES:
                self.state = "FAULT"
                self.fault_msg = str(e)
        finally:
            self._retrying = False

    def _connect_check(self, missing: list[int]) -> None:
        """Some of ids 1..6 don't answer: scan the bus. Shared numbers or odd ids -> NEEDS_SETUP
        (nothing written, no retry); nothing at all or just missing motors -> OSError (FAULT)."""
        from .motor_setup import connect_check
        scan = getattr(self.bus, "ping_raw", None) and connect_check(self.bus, tuple(self.ids))
        if not scan or (not scan["motors"] and not scan["duplicates"]):
            if len(missing) == N:
                raise OSError("no servo is answering (power off or cable unplugged?)")
            raise OSError(f"servo(s) {missing} not answering")
        if not scan["duplicates"] and not scan["unexpected_ids"]:
            raise OSError(f"servo(s) {missing} not answering")
        with self._lock:
            self.raw = [None] * N
        self.torque = [0] * N
        self.setup_summary = scan
        self._end_grip("Grip ended: the motors need numbering")
        self.state = "NEEDS_SETUP"
        self._emit("fault", "Arm motors need numbering (Motors tab)", {"setup": True, "error": None})

    def _do_reconnect(self) -> None:
        with self._lock:
            self.jog_vel = [0.0] * N
        self.player = None
        self._last_missing = None           # a manual reconnect always runs the full check
        self._close_quietly()
        self._do_connect()

    def _hold_here_slowly(self) -> list[int]:
        """Invariant 2: slow speed/accel, Goal_Position = present clamped to the soft range."""
        if any(r is None for r in self.raw):     # never hold at a stale/unknown position
            raise OSError("lost the position of a servo")
        goals = [int(round(self.clamp_raw(k, self.raw[k]))) for k in range(N)]
        self._assist_reset()
        self._easing = [True] * N
        if self.grip and self._grip_cmd is not None:   # it is on already: it keeps squeezing
            goals[GRIPPER] = int(round(self._grip_cmd))
            self._easing[GRIPPER] = False
        self._easing_since = self.clock()
        self._send_goals(goals)
        return goals

    def _auto_arm(self) -> bool:
        """Motion commands arm a relaxed arm on their own (no "press ARM first")."""
        if self.torque_on:
            return False
        if self.state == "ABSENT":
            raise ArmError(self.absent_why)
        if self.state in SETUP_STATES:
            raise ArmError(NUMBER_FIRST)
        if self.state not in ("RELAXED", "TEACH"):
            raise ArmError(f"Can't move while {self.state.lower()}")
        self._do_arm()
        return True

    def _require_torque(self, what: str) -> None:
        if not self.torque_on:
            self._auto_arm()

    def _cancel_motion(self) -> None:
        with self._lock:
            self.jog_vel = [0.0] * N
        self.goal = [None] * N
        self.goal_dps = [None] * N
        self.player = None
        self.play_name = None
        self._play_loop = False

    def _do_teleop_start(self, leader) -> dict:
        if self.state == "ABSENT":
            raise ArmError(self.absent_why)
        if self.state in SETUP_STATES:
            raise ArmError(NUMBER_FIRST)
        if self.state in ("CALIBRATING", "FAULT", "DISCONNECTED"):
            raise ArmError(f"Can't start teleop while {self.state.lower()}")
        self._check_block()
        if leader is None or getattr(leader, "state", None) != "LIVE":
            raise ArmError("No leader arm connected")
        if self.state == "TELEOP":
            self.leader = leader
            return {"phase": self.tele_phase, "armed": False}
        armed = self._auto_arm()
        self._cancel_motion()
        self.leader = leader
        self.tele_phase = "catchup"
        self.tele_stale = False
        self.tele_err = None
        self._tele_stale_since = None
        self._as_holdoff = False
        self.state = "TELEOP"
        self._emit("teleop", "Leader drives", {"active": True, "reason": None})
        return {"phase": "catchup", "armed": armed}

    def _end_teleop(self, reason: str) -> None:
        """Leave TELEOP (no-op otherwise)."""
        if self.state != "TELEOP":
            return
        self.leader = None
        self.tele_err = None
        self.tele_stale = False
        self._tele_stale_since = None
        self.state = "HOLDING"
        self._drop_lead()
        self._emit("teleop", "Leader released", {"active": False, "reason": reason})

    def _do_set_target(self, pose, dps: float | None = None) -> None:
        if self.grip and len(pose) > GRIPPER and pose[GRIPPER] is not None:
            pose = list(pose)
            pose[GRIPPER] = None          # the grip holds the gripper
            if all(p is None for p in pose):
                return                    # nothing else to move: no side effects either
        self._check_block()
        self._end_teleop("move")
        self._require_torque("move")
        self._as_holdoff = False
        if self.state == "PLAYING":
            self._cancel_motion()
        with self._lock:
            self.jog_vel = [0.0] * N
        for k in range(N):
            if k < len(pose) and pose[k] is not None:
                u = float(pose[k])
                if math.isfinite(u):
                    self.goal[k] = self.clamp_raw(k, self.to_raw(k, u))
                    self.goal_dps[k] = dps if k != GRIPPER else None
        if any(g is not None for g in self.goal):
            self.state = "MOVING"

    def _do_freeze(self, reason: str | None, quiet: bool = False, tele_reason: str = "freeze",
                   keep_take: bool = False) -> None:
        if not keep_take:
            self._rec_end("freeze")      # before the goals jump to where the arm is
        self._end_teleop(tele_reason)
        was_playing = self.player is not None
        self._cancel_motion()
        # A stop stops pushing too: the goal written is where the arm is, and no stall assist
        # grows again until the next move command (a jog, a move, a trick, the leader).
        self._assist_reset()
        self._as_holdoff = True
        if self.state == "ABSENT":          # nothing plugged in: a quiet no-op
            return
        if self.torque_on and self.state not in ("FAULT", "DISCONNECTED"):
            self.cmd = [self.clamp_raw(k, self.raw[k] if self.raw[k] is not None else self.cmd[k])
                        for k in range(N)]
            if self.grip and self._grip_cmd is not None:
                self.cmd[GRIPPER] = self._grip_cmd     # a stop never loosens the grip
            self._write_goals()
            self.state = "HOLDING"
        if reason and reason != "Frozen":
            self._alert(reason)
        if not quiet:
            self._emit("freeze", reason or "Frozen", {"was_playing": was_playing})

    def _do_relax(self, state: str = "RELAXED") -> None:
        if self.state == "ABSENT":
            if state == "RELAXED":
                return
            raise ArmError(self.absent_why)
        if self.state in SETUP_STATES:      # torque is already 0 everywhere
            if state == "RELAXED":
                return
            raise ArmError(NUMBER_FIRST)
        # Teach (moving it by hand) goes on recording. Waiting goes on too: pose it first.
        if self.rec is not None and self.rec.phase == "recording" and state != "TEACH":
            self._rec_end("relax")
        self._end_teleop("calibrate" if state == "CALIBRATING" else "relax")
        self._cancel_motion()
        self.rearm_preview = None
        self._easing = [False] * N
        self._assist_reset()
        if self.state in ("FAULT", "DISCONNECTED"):
            raise ArmError("Not connected")
        # Prefer damping (2: joints move by hand but don't drop). Verify by read-back; any
        # servo that didn't take it falls back to plain torque-off.
        damping = True
        self.maybe_powered, silent = True, False
        for k, sid in enumerate(self.ids):
            if k == GRIPPER and self.grip:
                continue                  # the grip holds on (PROTOCOL.md "Grip")
            self._w(sid, "Torque_Enable", 2)
            if self._r(sid, "Torque_Enable") == 2:
                self.torque[k] = 2
            else:
                damping = False
                if not (self._w(sid, "Torque_Enable", 0)
                        or self._r(sid, "Torque_Enable") in (0, 2)):
                    silent = True            # this motor may still be on
                self.torque[k] = 0
        self._relax_silent = silent
        self.maybe_powered = silent or self.grip
        self.alerts = []   # deliberate relax/teach/calibrate: old auto-freeze reasons are stale
        self.state = state
        self._emit("relax", "Relaxed (damping)" if damping else "Relaxed", {"damping": damping})

    def _do_arm(self, confirm: bool = True) -> dict:
        if self.state == "ABSENT":
            raise ArmError(self.absent_why)
        if self.state in SETUP_STATES:
            raise ArmError(NUMBER_FIRST)
        if self.state in ("FAULT", "DISCONNECTED", "CALIBRATING"):
            raise ArmError(f"Can't arm while {self.state.lower()}")
        self._check_block()
        if self.torque_on:
            return {"needs_confirm": False, "moves": []}
        if self.arm_block:
            raise ArmError(self.arm_block)
        self._raise_accel_cap()
        self._read_state()   # fresh positions
        moves = []
        for k in range(N):
            r = self.raw[k]
            if r is None:
                raise ArmError(f"No position for {self.names[k]}")
            c = self.clamp_raw(k, r)
            if c != r:
                moves.append({"joint": k, "from": round(self.to_user(k, r), 1),
                              "to": round(self.to_user(k, c), 1)})
        if self._config_pending:
            self._apply_config()
        goals = self._hold_here_slowly()        # Goal_Position BEFORE torque (invariant 2)
        if not self.grip:   # a grip that ended by itself (or a lost Ungrip write) left 20 %
            self._w(self.ids[GRIPPER], "Torque_Limit", GRIPPER_EEPROM_CONFIG["Max_Torque_Limit"])
        failed = []
        self.maybe_powered = True
        for k, sid in enumerate(self.ids):
            # A lost ack doesn't mean the write failed: retry once, then trust a read-back.
            if (self._w(sid, "Torque_Enable", 1) or self._w(sid, "Torque_Enable", 1)
                    or self._r(sid, "Torque_Enable") == 1):
                self.torque[k] = 1
            else:
                failed.append(sid)
        if failed:
            # Back to the relax path (damping where supported, per-servo fallback to 0) rather
            # than a blanket torque 0, which would drop an arm that was resting on damping.
            self._do_relax(state=self.state if self.state in ("RELAXED", "TEACH") else "RELAXED")
            raise ArmError(f"Servo(s) {failed} did not accept torque-on; arm left relaxed")
        self.cmd = [float(g) for g in goals]
        if self.rec is not None and self.rec.phase == "waiting":
            self.rec.armed(goals, self.raw, [round(self.to_user(k, g), 2) for k, g in enumerate(goals)])
        self.goal = [None] * N
        self.rearm_preview = None
        self.alerts = []
        with self._lock:
            self.jog_vel = [0.0] * N
        self.state = "HOLDING"
        self._emit("armed", "Armed" + (" - moving joints back into range" if moves else ""),
                   {"moves": moves})
        return {"needs_confirm": False, "moves": moves}

    def _do_play(self, keyframes, name: str, interp: str = "cosine", loop: bool = False,
                 gentle: bool = False) -> None:
        if not keyframes:
            raise ArmError("Trick has no keyframes")
        if interp not in ("cosine", "linear"):
            raise ValueError(f"unknown interp {interp!r}")
        self._start_play(lambda: self._make_player(keyframes, interp, loop, gentle), name, loop)

    def _start_play(self, make: Callable, name: str, loop: bool) -> None:
        self._check_block()
        self._end_teleop("move")
        self._require_torque("play")
        self._drop_lead()              # the trick starts from where the joints really are
        player = make()
        self._cancel_motion()
        self.player = player
        self.play_name = name
        self.play_progress = 0.0
        self._play_loop = bool(loop)
        self._as_holdoff = False
        self._grip_prev, self._grip_wait, self.play_rate = None, 0.0, 1.0
        with self._lock:
            self.last_hb = self.clock()    # don't trip the watchdog on the first cycle
        self.alerts = []               # the user has moved on: drop stale auto-freeze reasons
        self.state = "PLAYING"

    def _make_player(self, keyframes, interp: str, loop: bool = False, gentle: bool = False):
        factory = self._player_factory
        if factory is None:
            from .tricks import Player as factory  # lazy: tricks.py is another module's job
        start = [round(self.to_user(k, self.cmd[k]), 3) for k in range(N)]
        lead_in = float(self.cfg.get("lead_in_dps", 150))
        extra = {"loop": True} if loop else {}
        if gentle:
            lead_in = min(lead_in, IDLE_LEAD_IN_DPS)
            extra.update(lead_in_min_s=IDLE_LEAD_IN_MIN_S, ease_out=True)
        speed = self.speed_pct
        self._play_speed = min(100.0, speed)      # the Player's own cap
        player = factory(keyframes, start, speed,
                         float(self.cfg.get("gripper_min_pct_tricks", 15)),
                         max_dps=float(self.cfg.get("max_joint_speed_dps", 240)),
                         max_grip_pps=float(self.cfg.get("max_gripper_speed_pps", 300)),
                         interp=interp, lead_in_dps=lead_in, **extra)
        return player

    def _make_track(self, rows, loop: bool):
        from .tricks import TrackPlayer
        start = [round(self.to_user(k, self.cmd[k]), 3) for k in range(N)]
        self._play_speed = min(100.0, self.speed_pct)
        return TrackPlayer(rows, start, self.speed_pct, loop=loop,
                           max_dps=float(self.cfg.get("max_joint_speed_dps", 240)),
                           max_grip_pps=float(self.cfg.get("max_gripper_speed_pps", 300)),
                           lead_in_dps=float(self.cfg.get("lead_in_dps", 150)))

    # ============================================================================ the cycle
    def tick(self) -> None:
        """One control cycle (the loop thread calls this; tests may call it directly)."""
        now = self.clock()
        gap = 0.0 if self._last_cycle is None else now - self._last_cycle
        dt = max(0.0, min(0.1, gap))
        awake = self._gap_clock()
        slept = (self._last_awake is not None
                 and awake - self._last_awake - self._job_s > SLEEP_GAP_S)
        self._last_awake = awake
        self._last_cycle = now
        if slept:
            self._rec_end("sleep")
        if slept and self.state in ("MOVING", "PLAYING", "TELEOP"):
            # The laptop slept (or the program hung): never carry on moving by surprise.
            self._run_cmd(self._freeze_after_gap, None)
        t = self._gap_clock()
        self._run_queued()
        self._job_s = self._gap_clock() - t       # time spent in commands is not a gap (see `slept`)
        if (self.state == "FAULT" and self.auto_retry and not self.wrong_role
                and (self._last_try is None or now - self._last_try >= RETRY_S)):
            self._retry_connect()
        if self.state not in ("FAULT", "DISCONNECTED", "ABSENT") + SETUP_STATES:
            try:
                self._read_state()
                self._safety(now)
                self._rearm_progress()
                self._integrate(dt)
                if self.torque_on:
                    self._assist_step(now, dt)
                    self._write_goals()
                elif self.grip and self.torque[GRIPPER] == 1:
                    # relaxed / teaching / calibrating: only the gripped gripper gets a goal
                    self._grip_step(dt)
                    self._send_one(GRIPPER, int(round(self.clamp_raw(GRIPPER, self.cmd[GRIPPER]))))
                self._grip_watch(now)
            except OSError as e:
                self._fault(e)
        self._rec_step(now)
        self._publish()

    def _freeze_after_gap(self) -> None:
        """The motors kept going to their last goal meanwhile: hold where the arm is NOW (a joint
        that does not answer keeps its last goal), never where it was before the gap."""
        with self._lock:
            self.raw = [None] * N
        self._read_state()
        self._do_freeze("Stopped: the computer was asleep or too busy")

    def _safety(self, now: float) -> None:
        timeout = float(self.cfg.get("heartbeat_timeout_s", 0.3))
        with self._lock:
            jogging = any(v != 0.0 for v in self.jog_vel)
            jog_age = now - self.last_jog
        # Tricks keep playing without a heartbeat (e.g. hidden tab); only jogs time out.
        if jogging and jog_age > timeout:
            # Jog watchdog: a held key whose release got lost stops quietly (no banner/toast).
            if self.torque_on:
                self._do_freeze(None, quiet=True, keep_take=True)
            else:
                with self._lock:
                    self.jog_vel = [0.0] * N
        if not self.torque_on:
            self._load_since = [None] * N
            return
        if not self.cfg.get("load_autofreeze", False):
            # Load is reported (warn colours) but never stops the arm.
            self._load_since = [None] * N
            return
        lcrit = float(self.cfg.get("load_crit_pct", 75))
        lsecs = float(self.cfg.get("load_crit_secs", 1.5))
        for k in range(N):
            if abs(self.load[k]) >= lcrit and not (k == GRIPPER and self.grip):
                if self._load_since[k] is None:
                    self._load_since[k] = now
                elif now - self._load_since[k] >= lsecs:
                    self._load_since = [None] * N
                    self._do_freeze(f"{self.names[k]} overloaded ({abs(self.load[k]):.0f}%)")
                    self._emit("alarm", f"{self.names[k]} is straining", {"joint": k, "load": self.load[k]})
                    return
            else:
                self._load_since[k] = None

    def _toward(self, k: int, target: float, rate: float, dt: float) -> bool:
        """Move cmd[k] toward target by at most rate*dt. True when reached."""
        d = target - self.cmd[k]
        step = rate * dt
        self.cmd[k] = self._leash(k, target if abs(d) <= step else self.cmd[k] + math.copysign(step, d))
        return self.cmd[k] == target

    def _leash(self, k: int, cmd: float) -> float:
        """A joint being eased into range is slow: its command stays close to it. A command that
        ran far ahead would be caught up with at full speed later, perhaps after a stop."""
        if not self._easing[k]:
            return cmd
        if self.raw[k] is None:
            return self.cmd[k]
        at = self.clamp_raw(k, self.raw[k])
        return min(max(cmd, at - EASE_LEAD_TICKS), at + EASE_LEAD_TICKS)

    def _drop_lead(self) -> None:
        """A move ended: joints still being eased in only finish coming into their range."""
        for k, r in enumerate(self.raw):
            if self._easing[k] and r is not None:
                self.cmd[k] = self.clamp_raw(k, r)

    def _integrate(self, dt: float) -> None:
        if not self.torque_on:
            # relaxed: the target follows the arm so arming / teaching never jumps
            self.cmd = [c if (k == GRIPPER and self.grip) else float(r) if r is not None else c
                        for k, (r, c) in enumerate(zip(self.raw, self.cmd))]
            self.locked = [None if l is None else c for l, c in zip(self.locked, self.cmd)]
            return
        with self._lock:
            scale = self.speed_pct / 100.0
            jog = list(self.jog_vel)
        if self.state == "TELEOP" and any(v != 0.0 for v in jog):
            self._end_teleop("move")          # a jog takes over (state MOVING below)
        if self.state == "TELEOP":
            self._teleop_step(dt)
        elif (self.state == "PLAYING" and self.player is not None and any(self._easing)
              and self.clock() - self._easing_since < PLAY_WAIT_S):
            pass                 # the trick starts once the joints are back in their range
        elif self.state == "PLAYING" and self.player is not None:
            # A recording (TrackPlayer) is repeated as it was: while it holds or repeats its rows
            # nothing here changes their timing. Only the move to its start follows the speed.
            phase = self.player.phase if getattr(self.player, "exact", False) else None
            rate = self._grip_sync(dt) if phase in (None, "lead", "settle") else 1.0
            if phase == "lead" or (phase is None and self._play_loop):
                # a new speed setting applies at once (endless tricks, the move to the start)
                rate *= min(1.0, scale) * 100.0 / self._play_speed
            pose, prog = self.player.sample(dt * rate)
            if pose is None:
                name = self.play_name
                self.player, self.play_name = None, None
                self.state = "HOLDING"
                self._emit("trick_done", f"{name} done", {"name": name})
            else:
                self.play_progress = float(prog)
                floor = 0.0 if phase else float(self.cfg.get("gripper_min_pct_tricks", 15))
                net = PLAY_SPEED_CAP * (scale if phase in (None, "lead") else 1.0)
                for k in range(N):
                    if k < len(pose) and pose[k] is not None:
                        u = max(float(pose[k]), floor) if k == GRIPPER else float(pose[k])
                        self._toward(k, self.clamp_raw(k, self.to_raw(k, u)),
                                     self.max_rate(k) * net, dt)
        elif any(v != 0.0 for v in jog):
            self.goal = [None] * N
            self.state = "MOVING"
            for k in range(N):
                if jog[k] == 0.0:
                    continue
                rate = self.max_rate(k) * scale
                nxt = self.cmd[k] + jog[k] * rate * dt
                if self.raw[k] is not None:   # don't wind up far ahead of a stalled joint
                    lead = rate * JOG_LEAD_S + 20
                    nxt = min(max(nxt, self.raw[k] - lead), self.raw[k] + lead)
                lo, hi = self.soft_range(k)
                hit = nxt <= lo or nxt >= hi
                if hit and not self._at_limit[k]:
                    self._emit("limit", f"{self.names[k]} reached its limit", {"joint": k})
                self._at_limit[k] = hit
                self.cmd[k] = self._leash(k, nxt)
        elif any(g is not None for g in self.goal):
            for k in range(N):
                if self.goal[k] is None:
                    continue
                rate = self.max_rate(k) * scale
                if self.goal_dps[k] is not None:      # set_target "dps": slower, never faster
                    rate = min(rate, self.goal_dps[k] * STEPS_PER_DEG)
                if self._toward(k, self.goal[k], rate, dt):
                    self.goal[k] = None
                    self.goal_dps[k] = None
            self.state = "MOVING" if any(g is not None for g in self.goal) else "HOLDING"
        elif self.state == "MOVING":          # the jog ended
            self.state = "HOLDING"
            self._drop_lead()
        for k in range(N):                    # a locked joint stays where it was locked
            if self.locked[k] is not None:
                self.cmd[k] = self.locked[k]
                self.goal[k] = None
                self.goal_dps[k] = None
        if self.grip:                         # the grip outranks everything, a lock too
            self._grip_step(dt)
        # invariant 3: every goal is clamped to the soft range
        self.cmd = [self.clamp_raw(k, c) for k, c in enumerate(self.cmd)]

    def _teleop_step(self, dt: float) -> None:
        """One TELEOP cycle (PROTOCOL.md "TELEOP"). Reads the leader only via frame()."""
        now = self.clock()
        lc = self._leader_cfg()
        stale_s = float(lc.get("stale_ms", 150) or 150) / 1000.0
        fr = self.leader.frame() if self.leader is not None else None
        stale = (fr is None or fr[1] > stale_s or len(fr[0]) < N
                 or any(v is None or not math.isfinite(v) for v in fr[0][:N]))
        if stale:
            # Hold: cmd unchanged (goals keep being written). A long gap -> catch up again.
            self.tele_stale = True
            self.tele_err = None
            if self._tele_stale_since is None:
                self._tele_stale_since = now
            elif now - self._tele_stale_since >= stale_s:
                self.tele_phase = "catchup"
        else:
            from .leader import leader_map
            lmap = leader_map(self.cfg)
            self.tele_stale = False
            self._tele_stale_since = None
            pose = fr[0]
            target = [self.clamp_raw(k, self.to_raw(k, pose[k] * lmap[k]["scale"] + lmap[k]["offset"]))
                      for k in range(N)]
            if self.tele_phase == "catchup":
                rearm = float(self.cfg.get("rearm_speed_dps", 60))
                tol = float(self.cfg.get("teleop_catchup_tol_deg", 3))
                for k in range(N):
                    if k == GRIPPER:
                        mn, mx = self.lim[k]
                        rate = rearm / 100.0 * (mx - mn)
                    else:
                        rate = rearm * STEPS_PER_DEG
                    self._toward(k, target[k], rate, dt)
                if all(self._easing[k]         # (a blocked joint does not slow the others down)
                       or self.locked[k] is not None or (k == GRIPPER and self.grip)  # held
                       or abs(self.to_user(k, self.cmd[k]) - self.to_user(k, target[k])) <= tol
                       for k in range(N)):
                    self.tele_phase = "follow"
            else:
                for k in range(N):
                    self._toward(k, target[k], self.max_rate(k), dt)
            errs = [abs(self.to_user(k, self.raw[k]) - self.to_user(k, target[k]))
                    for k in range(GRIPPER) if self.raw[k] is not None]
            self.tele_err = round(max(errs), 1) if len(errs) == GRIPPER else None

    def _write_goals(self) -> None:
        goals = [int(round(self.clamp_raw(k, self.cmd[k]))) for k in range(N)]
        wire = [int(round(self.clamp_raw(k, self.cmd[k] + self._assist[k].b))) for k in range(N)]
        self._send_goals(goals, wire)

    # ---- stall assist (stall_assist.py, PROTOCOL.md "Speed")
    def _assist_reset(self) -> None:
        for a in self._assist:
            a.reset()
        self._as_anchor = [None] * N
        self._as_settled_at = self.clock()

    def _assist_gravity(self) -> list[float]:
        """Per joint: ticks of push that hold it up at its command (0 without gravity on it, or
        while its zero is unknown: only calibration puts the model's zero at raw 2047)."""
        if any(self.lim[k][1] - self.lim[k][0] > 3900 for k in (1, 2, 3)):
            return [0.0] * N
        shift = self.model_shift()
        angles = {self.ids[k]: math.radians(self.to_user(k, self.cmd[k]) + shift[k]) for k in (1, 2, 3)}
        tau = hold_torques({i + 2: a for i, a in enumerate(angles.values())})
        ideal = getattr(self.bus, "ideal", None)      # simulated joints without any load
        return [tau[k + 1] * TICKS_PER_NM if k in (1, 2, 3) and not (ideal and ideal(self.ids[k]))
                else 0.0 for k in range(N)]

    def _assist_step(self, now: float, dt: float) -> None:
        """Once per cycle with torque on, after _integrate: each joint's push (stall_assist.py).
        While any arm joint's command moves, the push only follows what the pose needs; once all are
        still it closes what is left."""
        on, cap = self._assist_cfg()
        with self._lock:
            jog = list(self.jog_vel)
        if any(v != 0.0 for v in jog):
            self._as_holdoff = False
        for k in ASSIST_JOINTS:
            at = self._as_anchor[k]
            if at is None or abs(self.cmd[k] - at) > ASSIST_SETTLE_BAND:
                self._as_anchor[k], self._as_settled_at = self.cmd[k], now
        still = now - self._as_settled_at >= ASSIST_SETTLE_S and not any(jog[k] for k in ASSIST_JOINTS)
        push = not self._as_holdoff and dt > 0
        gravity = self._assist_gravity() if on else [0.0] * N
        for k in range(N):
            a = self._assist[k]
            if k not in ASSIST_JOINTS or self._easing[k]:
                a.reset()                       # invariant 2: an easing joint is only gentle
                continue
            if not on:
                a.bleed(dt)                     # switched off while pushing: fade, no jump
                continue
            r = self.raw[k]
            if r is None or self._miss[k] > 0:
                a.forget_speed()                # invariant 8: never act on a stale reading
                continue
            if abs(r - self.clamp_raw(k, r)) > REARM_SETTLE_TICKS:
                a.bleed(dt)                     # out of its range (the wrist roll's seam)
                a.forget_speed()
                continue
            a.step(self.cmd[k], r, now, dt, still, push, gravity[k], self.load[k], cap,
                   lambda x, k=k: self.clamp_raw(k, x))

    def _rearm_progress(self) -> None:
        """After arming, a joint gets normal speed/accel once it is MEASURED back in its soft range
        (one that was in range all along: at once). Never by time: a joint that was held back would
        swing in at full speed when it comes free."""
        if not self.torque_on:
            return
        for k, r in enumerate(self.raw):
            if (not self._easing[k] or r is None or (k == GRIPPER and self.grip)
                    or abs(r - self.clamp_raw(k, r)) > REARM_SETTLE_TICKS):
                continue
            self._easing[k] = False
            if self.state == "TELEOP":
                self.tele_phase = "catchup"    # the leader may be far from this joint by now
            near = self.clamp_raw(k, min(max(self.cmd[k], r - REARM_SETTLE_TICKS),
                                         r + REARM_SETTLE_TICKS))
            if near == self.cmd[k]:
                continue
            # The rest of the way (EASE_LEAD_TICKS at most) at the normal rate, not in one jump.
            if self.state in ("HOLDING", "MOVING") and self.goal[k] is None:
                self.goal[k] = self.cmd[k]
                self.goal_dps[k] = None
            self.cmd[k] = near

    # ============================================================================ state frame
    def _publish(self) -> None:
        lwarn = float(self.cfg.get("load_warn_pct", 50))
        joints = []
        absent = self.state == "ABSENT"      # no board: no readings, no limits (shown as --)
        for k, sid in enumerate(self.ids):
            mn, mx = self.lim[k]
            lo, hi = self.soft_range(k)
            r = self.raw[k]
            oor = r is not None and not self.range_ok(k, r)
            warn = ("comm" if self._miss[k] >= SERVO_STALE_CYCLES else
                    "load" if abs(self.load[k]) >= lwarn and not (k == GRIPPER and self.grip) else
                    "range" if oor else None)
            tgt = self.cmd[k] if self.torque_on else r
            if self._easing[k] and self.goal[k] is not None:
                tgt = self.goal[k]             # its command waits for it (see _leash)
            vel = self.vel[k] / (mx - mn) * 100 if k == GRIPPER else self.vel[k] / STEPS_PER_DEG
            joints.append({
                "id": sid,
                "raw": r,
                "pos": None if r is None else round(self.to_user(k, r), 2),
                "target": None if tgt is None else round(self.to_user(k, tgt), 2),
                "goal_raw": self.goal_sent[k] if self.torque_on else r,
                "min": mn, "max": mx, "soft_min": lo, "soft_max": hi,
                "offset": None if absent else self.offset[k],
                "temp": None if absent else self.temp[k],
                "load": None if absent else self.load[k],
                "volt": None if absent else self.volt[k],
                "current_ma": None if absent else round(self.current_ma[k]),
                "vel": None if absent or r is None else round(vel, 1),
                "moving": False if absent else self.moving[k],
                "out_of_range": oor,
                "locked": self.locked[k] is not None,
                "assist": (round(self._assist[k].b / STEPS_PER_DEG, 2)
                           if self.torque_on and k != GRIPPER else 0.0),
                "warn": warn,
            })
        snap = {
            "type": "state",
            "t": round(self.clock() - self._t0, 3),
            "state": self.state,
            # (a gripped gripper is not "the arm holding": it stays on while the arm is relaxed)
            "torque": any(t == 1 for k, t in enumerate(self.torque) if not (k == GRIPPER and self.grip)),
            "grip": {"on": self.grip, "effort_pct": self.grip_effort()},
            "damping": self.state in ("RELAXED", "TEACH", "CALIBRATING") and any(t == 2 for t in self.torque),
            "speed_pct": self.speed_pct,
            "port": getattr(self.bus, "port", None),
            "sim": bool(getattr(self.bus, "is_sim", False)),
            "joints": joints,
            "playing": ({"name": self.play_name, "progress": round(self.play_progress, 3),
                         "loop": self._play_loop, "phase": getattr(self.player, "phase", None)}
                        if self.state == "PLAYING" else None),
            "alerts": list(self.alerts),
            "rearm_preview": copy.deepcopy(self.rearm_preview),
            "rearming": any(self._easing),
            "fault": self.fault_msg if self.state == "FAULT" else None,
            "setup_summary": copy.deepcopy(self.setup_summary) if self.state == "NEEDS_SETUP" else None,
            "teleop": ({"phase": self.tele_phase, "stale": self.tele_stale,
                        "err_deg": None if self.tele_stale else self.tele_err}
                       if self.state == "TELEOP" else None),
            "rec": {"phase": self.rec.phase, "t": round(self.rec.duration, 1)} if self.rec else None,
        }
        with self._lock:
            self._snap = snap
