"""Stall assist (PROTOCOL.md "Speed"): push a stalled joint harder until it really gets there.

Each STS3215 runs its own position loop with P only (no I term): its effort is about P x error.
Under load (gravity, gear friction) a small error gives too little push, so a small move from
rest never starts and a loaded joint rests short of its goal. Big moves are fine: their error is
big.

The assist is an offset ``b`` (raw ticks) added only to the Goal_Position written to the motor,
never to the command (Arm.cmd, goal_sent, target), so the ghost, recordings and saved poses stay
true. It grows only when the whole arm's command has been still a while (Arm decides: moves,
jogs, tricks and the leader are left exactly as they were) and the joint is short of its command
and NOT getting there on its own. It never grows while the joint makes progress, holds once the
joint has arrived, turns round (at half the rate, a few times at most) if it went past, and gives
up (fading back to nothing) when the joint does not move at all: a hand, the table, an obstacle.

Pure bookkeeping, one object per joint: no bus, no Arm. Units are raw ticks (11.4 per degree).
"""
from __future__ import annotations

import math
from collections import deque
from typing import Callable

DONE = 4               # ticks: arrived
REOPEN = 8             # ticks: an arrived joint is worked on again only beyond this (under the
                       # 0.8 deg "-> x" text and the 2.5 deg ghost of the UI)
WINDOW_S = 0.20        # progress is judged over this long
PROGRESS_TICKS = 3     # moved this much toward its command in the window, by itself: getting there
GROW_TPS = 40.0        # ticks/s the push grows by while stalled (halved on each turn round)
MAX_FLIPS = 3          # turn rounds per settled pose; then the push is kept as it is ("done")
EPISODE_S = 6.0        # pushing (growing or turning round) this long per settled pose: "done"
MAX_ERR = 120          # ticks (10.5 deg): a bigger error is a hand or an obstacle, not load
LOAD_CAP = 60.0        # % load: no more push above this (load_crit_pct is 75)
GIVEUP_S = 1.5         # more push refused (cap, soft limit, load) this long: stop trying
GAINED = 6             # ...then if it got at least this much closer, the push is kept ("done"),
                       # otherwise it is blocked and the push fades away
BLEED_TPS = 60.0       # ticks/s a push fades by when it is not wanted
FADE_FRAC = 0.25       # a moving command takes the push down by this fraction of its travel
UNBLOCK = 20           # ticks: a blocked joint that moved this far on its own is tried again


class JointAssist:
    """The push of one joint. ``mode``: idle / push / held / done / blocked."""

    def __init__(self):
        self.reset()

    def reset(self) -> None:
        self.b = 0.0
        self.hist: deque = deque()     # (t, raw, b) over the last WINDOW_S
        self.dir = 0                   # sign of the last growth
        self.flips = 0
        self.maxed_t: float | None = None
        self.block_raw: float | None = None
        self.e0: float | None = None   # |error| when this push began
        self.push_s = 0.0              # time spent pushing for this settled pose
        self.mode = "idle"

    def fade(self, travel: float) -> None:
        """The command moved ``travel`` ticks: the push shrinks with it (never by time, so the
        goal written always moves the same way as the command)."""
        self.b = math.copysign(max(0.0, abs(self.b) - FADE_FRAC * abs(travel)), self.b)

    def new_episode(self) -> None:
        """The command moved: whatever was learnt about this pose is over (the push is kept)."""
        self.flips, self.dir, self.maxed_t, self.e0, self.push_s = 0, 0, None, None, 0.0
        self.hist.clear()
        if self.mode != "push":
            self.mode = "idle"

    def bleed(self, dt: float) -> None:
        step = BLEED_TPS * dt
        self.b = 0.0 if abs(self.b) <= step else self.b - math.copysign(step, self.b)

    def step(self, c: float, r: float, now: float, dt: float, may_grow: bool, load: float,
             cap: float, clamp: Callable[[float], float]) -> None:
        """One control cycle. c: the command, r: a fresh reading (raw ticks). ``may_grow``: the
        arm has settled (otherwise the push is only kept). ``clamp``: Arm.clamp_raw of this joint,
        so that the written goal c + b always stays in the soft range."""
        self.hist.append((now, r, self.b))
        while now - self.hist[0][0] > WINDOW_S + 1e-6:
            self.hist.popleft()
        if not may_grow:
            return
        e = c - r
        ae = abs(e)
        if ae > MAX_ERR:                        # a hand or an obstacle: no push for that
            self.bleed(dt)
            self.maxed_t = None
            return
        if self.mode == "blocked":
            if self.block_raw is None or abs(r - self.block_raw) > UNBLOCK:
                self.mode, self.flips, self.dir, self.e0 = "idle", 0, 0, None
            else:
                self.bleed(dt)
                return
        if self.mode == "done":
            return
        s = 1 if e > 0 else -1
        if ae <= DONE or (self.mode == "push" and self.dir and s != self.dir and ae <= REOPEN):
            self.mode, self.maxed_t = "held", None   # arrived (or went past by a hair): keep it
            return
        if self.mode == "held" and ae <= REOPEN:
            return
        t0, r0, b0 = self.hist[0]
        if now - t0 < WINDOW_S - 0.005:
            return                              # not watched long enough yet
        # Progress it made by itself: what the push added does not count (a joint that just
        # follows the growing push is not getting there on its own).
        if ((r - r0) - (self.b - b0)) * s >= PROGRESS_TICKS:
            self.maxed_t = None
            return
        self.push_s += dt
        if self.push_s > EPISODE_S:             # a stubborn stick-slip: stop hunting
            self.mode = "done"
            return
        if self.dir and s != self.dir:          # went past: turn round, more gently
            self.flips += 1
            if self.flips > MAX_FLIPS:
                self.mode = "done"
                return
            self.e0 = None
        self.dir = s
        if self.e0 is None:
            self.e0 = ae
        nb = self.b + s * GROW_TPS / 2 ** self.flips * dt
        nb = max(-cap, min(cap, nb))
        nb = clamp(c + nb) - c                  # never past the soft range (anti-windup too)
        growing = self.b == 0 or (self.b > 0) == (s > 0)
        if growing and (abs(nb) <= abs(self.b) + 1e-9 or abs(load) >= LOAD_CAP):
            if self.maxed_t is None:
                self.maxed_t = now
            if now - self.maxed_t >= GIVEUP_S:
                if self.e0 - ae >= GAINED:
                    self.mode = "done"          # it helped, as far as it may: keep it
                else:
                    self.mode, self.block_raw = "blocked", r
            return
        self.b, self.mode, self.maxed_t = nb, "push", None
