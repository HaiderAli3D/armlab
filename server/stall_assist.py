"""Stall assist (PROTOCOL.md "Speed"): push a loaded joint so that it really gets there, smoothly.

Each STS3215 runs its own position loop with P only (no I term): its effort is about P x error.
Under load a small error gives too little push, so a small move from rest never starts and a loaded
joint rests short of its goal. Big moves are fine: their error is big.

The assist is an offset ``b`` (raw ticks) added only to the Goal_Position written to the motor,
never to the command (Arm.cmd, goal_sent, target), so the ghost, recordings and saved poses stay
true. It has two parts:

1. What the pose needs, known beforehand (``known_push``): gravity, plus the gear friction it causes,
   which always works against the way the joint travels. Measured on a real SO-101: moving up in a
   heavy pose a joint needs ~50 ticks, moving down almost none. It goes along with the command, so a
   joint mostly lands on its target the first time.
2. What is left (an object in the gripper, another arm's friction) once the arm's command is still:
   the push is steered by how fast the joint closes in. Not moving: it grows quickly. Closing in at
   the speed wanted for the distance left: it grows just enough to keep that up. Faster: not at all.
   There is no waiting and no on/off, which is what made the first version slow and jerky.

It holds once the joint has arrived, turns round (more gently after the first time, a few times at most) if it
went past, and gives up (fading away) when the joint does not move at all: a hand, an obstacle.

Pure bookkeeping, one object per joint: no bus, no Arm. Units are raw ticks (11.4 per degree).
"""
from __future__ import annotations

import math
from typing import Callable

# Measured on a real SO-101 (2026-12-15, P 16): slow ramps and steps of shoulder and elbow.
TICKS_PER_NM = 38.5    # error that makes the motor give 1 N.m of holding torque
FRICTION = 0.5         # gear friction while moving, as a share of the gravity on the joint (measured
                       # 0.63; a little less, so that a joint does not land past its target)

DONE = 3               # ticks: arrived
REOPEN = 8             # ticks: an arrived joint is worked on again only beyond this (under the
                       # 0.8 deg "-> x" text and the 2.5 deg ghost of the UI) ...
REOPEN_S = 0.20        # ... for this long: gears have play, a joint that carries little swings in it
                       # by +-5 ticks for a moment after a move (pushing back would keep it going)
TURN = 3               # ticks the command must travel the other way to count as turned round
KNOWN_TPS = 250.0      # ticks/s the known push is brought in at
KNOWN_TRAVEL = 0.25    # ... plus this fraction of the command's own travel
CLOSE_IN = 5.0         # 1/s: speed wanted per tick of distance left
SPEED_MIN, SPEED_MAX = 25.0, 150.0   # ticks/s: that speed stays within these
SPEED_GAIN = 1.0       # extra growth per tick/s the joint is slower than that
GROW_MAX = 200.0       # ticks/s the push grows by at most
SPEED_SMOOTH = 0.4     # share of each new speed reading (one encoder tick per cycle is 50 ticks/s)
LOOK_AHEAD_S = 0.04    # the motor reacts this much later: judge where the joint will be then
REACT_S = 0.12         # a joint at rest starts to move this long after its command: no more than the
                       # known push until then (the surplus would throw it past its target)
MAX_FLIPS = 3          # turn rounds per settled pose; then the push is kept as it is ("done")
EPISODE_S = 4.0        # pushing this long per settled pose: "done"
MAX_ERR = 120          # ticks (10.5 deg): a bigger error that is not closing is a hand or an
FAR_S = 0.3            # obstacle, not load: after this long the push fades
LOAD_CAP = 60.0        # % load: no more push above this (load_crit_pct is 75)
GIVEUP_S = 0.7         # more push refused (cap, soft limit, load) this long: stop trying
GAINED = 6             # ...then if it got at least this much closer, the push is kept ("done"),
                       # otherwise it is blocked and the push fades away
BLEED_TPS = 60.0       # ticks/s a push fades by when it is not wanted
UNBLOCK = 20           # ticks: a blocked joint that moved this far on its own is tried again


def known_push(gravity: float, way: int) -> float:
    """Ticks of push a joint needs to keep moving. ``gravity``: ticks that hold it up (signed like its
    position), ``way``: the direction it travels (-1, 1; 0: not known yet)."""
    return gravity + way * FRICTION * abs(gravity) if way else 0.0


class JointAssist:
    """The push of one joint. ``mode``: idle / push / held / done / blocked."""

    def __init__(self):
        self.reset()

    def reset(self) -> None:
        self.b = 0.0
        self.extra = 0.0               # the part of b that known_push did not know about
        self.way = 0                   # the way the command last travelled
        self.run = 0.0                 # how far it has travelled that way
        self.c: float | None = None    # the last command
        self.r: float | None = None    # the last reading
        self.v = 0.0                   # the joint's speed (ticks/s, smoothed)
        self._new_pose()
        self.mode = "idle"

    def _new_pose(self) -> None:
        self.dir = 0                   # sign of the last growth
        self.flips = 0
        self.maxed_t: float | None = None
        self.far_t: float | None = None
        self.out_t: float | None = None   # since when an arrived joint is out of its band
        self.block_raw: float | None = None
        self.e0: float | None = None   # |error| when this push began
        self.push_s = 0.0              # time spent pushing for this settled pose
        self.still_s = 0.0             # how long the command has been still

    def forget_speed(self) -> None:
        """Readings were missing or unusable: the next one starts the speed afresh."""
        self.r, self.v = None, 0.0

    def bleed(self, dt: float) -> None:
        step = BLEED_TPS * dt
        self.b = 0.0 if abs(self.b) <= step else self.b - math.copysign(step, self.b)

    def step(self, c: float, r: float, now: float, dt: float, still: bool, may_push: bool,
             gravity: float, load: float, cap: float, clamp: Callable[[float], float]) -> None:
        """One control cycle. c: the command, r: a fresh reading (raw ticks). ``still``: the arm's
        command has settled. ``may_push`` False: the push is only kept. ``gravity``: ticks that hold
        this joint up at its command. ``clamp``: Arm.clamp_raw of this joint, so that the written
        goal c + b always stays in the soft range."""
        if self.r is not None and dt > 0:
            self.v += SPEED_SMOOTH * ((r - self.r) / dt - self.v)
        self.r = r
        dc = 0.0 if self.c is None else c - self.c
        self.c = c
        if not may_push:
            return
        if dc:
            self._turned(dc)
        if not still:
            self._follow(c, dc, dt, gravity, cap, clamp)
        else:
            self._close_in(c, r, now, dt, gravity, load, cap, clamp)

    def _turned(self, dc: float) -> None:
        s = 1 if dc > 0 else -1
        self.run = dc if self.run * dc < 0 else self.run + dc
        if s != self.way and abs(self.run) >= TURN:
            self.way = s
            self.extra = 0.0           # learnt while travelling the other way

    def _limit(self, b: float, c: float, cap: float, clamp) -> float:
        return clamp(c + max(-cap, min(cap, b))) - c     # never past the soft range

    def _follow(self, c, dc, dt, gravity, cap, clamp) -> None:
        """The command moves: bring in what the new pose needs, gradually."""
        if self.mode == "blocked":
            self.extra = 0.0
        self._new_pose()
        self.mode = "idle"
        want = self._limit(known_push(gravity, self.way) + self.extra, c, cap, clamp)
        step, most = want - self.b, KNOWN_TPS * dt + KNOWN_TRAVEL * abs(dc)
        if step * dc < 0:              # against the command: never so much that the goal turns round
            most = KNOWN_TRAVEL * abs(dc)
        self.b += max(-most, min(most, step))

    def _close_in(self, c, r, now, dt, gravity, load, cap, clamp) -> None:
        """The command is still: get the joint there."""
        e = c - r
        ae, s = abs(e), (1 if e > 0 else -1)
        toward = self.v * s
        if ae > MAX_ERR and toward < SPEED_MIN:
            if self.far_t is None:
                self.far_t = now
            if now - self.far_t >= FAR_S:
                self.bleed(dt)         # a hand or an obstacle: no push for that
                self.extra = 0.0
            self.maxed_t = None
            return
        self.far_t = None
        if self.mode == "blocked":
            if self.block_raw is None or abs(r - self.block_raw) <= UNBLOCK:
                self.bleed(dt)
                return
            self._new_pose()
            self.mode = "idle"
        if self.mode == "done":
            return
        if self.mode == "held":
            if ae <= REOPEN:
                self.out_t = None
                return
            if self.out_t is None:
                self.out_t = now
            if now - self.out_t < REOPEN_S:
                return
            self.out_t = None
        self.still_s += dt
        passed = self.dir and s != self.dir
        lands = ae <= REOPEN and (e - self.v * LOOK_AHEAD_S) * s <= DONE
        if ae <= DONE or lands or (passed and (ae <= REOPEN or abs(self.v) >= SPEED_MIN)):
            self.mode, self.maxed_t = "held", None       # arrived, about to, or swinging past: keep
            return                                       # the push and see where it comes to rest
        self.push_s += dt
        if self.push_s > EPISODE_S or (passed and self.flips >= MAX_FLIPS):
            self.mode = "done"                           # stubborn: stop hunting
            return
        if passed:                                       # went past: turn round
            self.flips += 1
            self.e0 = None
        self.dir = s
        if self.e0 is None:
            self.e0 = ae
        speed = max(SPEED_MIN, min(SPEED_MAX, CLOSE_IN * ae))
        rate = max(-KNOWN_TPS, min(GROW_MAX, speed + SPEED_GAIN * (speed - toward)))
        short = (known_push(gravity, s) - self.b) * s    # > 0: less than it is known to need
        if short > 0:
            rate = max(rate, KNOWN_TPS) if rate > 0 else 0.0
            if self.still_s < REACT_S:
                rate = min(rate, short / dt)
        elif rate < 0:
            rate = max(rate, short / dt)                 # too fast: take back the surplus only
        elif self.still_s < REACT_S:
            return
        nb = self._limit(self.b + s * rate / 2 ** max(0, self.flips - 1) * dt, c, cap, clamp)
        growing = self.b == 0 or (self.b > 0) == (s > 0)
        if rate > 0 and growing and ((nb - self.b) * s <= 1e-9 or abs(load) >= LOAD_CAP):
            if toward >= SPEED_MIN:
                self.maxed_t = None
                return
            if self.maxed_t is None:
                self.maxed_t = now
            if now - self.maxed_t >= GIVEUP_S:
                if self.e0 - ae >= GAINED:
                    self.mode = "done"                   # it helped, as far as it may: keep it
                else:
                    self.mode, self.block_raw = "blocked", r
            return
        self.b, self.mode, self.maxed_t = nb, "push", None
        self.extra = self.b - known_push(gravity, self.way)
