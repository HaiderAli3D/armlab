"""Recording a movement (PROTOCOL.md "Recorded movements"): when it starts and what is kept.

Pure logic: no bus, no threads. Arm feeds it once per control cycle with the goals just sent to the
motors (raw ticks), the measured positions (raw ticks) and those goals in user units, which are what
is kept: sending the same goals again gives the same movement, while repeating measured positions
would add the motors' lag and sag a second time.
"""
from __future__ import annotations

from collections import deque

N = 6
# A movement: a joint MEASURED this far from where it was, in the direction it was COMMANDED to go,
# this many cycles in a row. The command half rejects reading noise, sag and pushes (the goal does
# not change), so the measured half can be small enough for the +1 degree button (11 ticks).
MOVE_TICKS = 5
CMD_TICKS = 6
MOVE_CYCLES = 2
WINDOW_S = 2.0        # "where it was": at most this long ago
ONSET_TICKS = 2       # the command counts as begun once it is further than this from where it was
PRE_ROLL_S = 0.1      # stillness kept before the command began
# After motion that is not part of the take (leader catch-up, a trick): wait until the joints are
# still, or this long if they never are (the user is already moving the leader).
# By hand (a limp arm in Teach): what it would be held at is where it is, so the goal half of the
# rule says nothing. A hand moves the arm faster than it sinks by itself or jitters: this far
# within this long.
HAND_TICKS = 34       # 3 degrees
HAND_WINDOW_S = 0.5
SETTLE_TICKS = 3
SETTLE_S = 0.2
SETTLE_MAX_S = 0.5
MAX_S = 300.0
MAX_FRAMES = 15000


class Recorder:
    """phase "waiting" -> "recording". ``frames``: [(clock time, pose6 in user units), ...]."""

    def __init__(self):
        self.phase = "waiting"
        self.frames: list[tuple[float, tuple]] = []
        self.full = False
        self._ring: deque = deque()                  # (t, goals, raw, pose)
        self._from = [float("-inf")] * N             # rows before this do not count for joint k
        self._hits = 0
        self._settle: tuple | None = None            # (give up at, raw, still since)

    @property
    def duration(self) -> float:
        return self.frames[-1][0] - self.frames[0][0] if self.frames else 0.0

    def rest(self, now, goals, raw, pose) -> None:
        """Waiting, and the arm is limp: only where it is now matters."""
        self._ring.clear()
        self._ring.append((now, tuple(goals), tuple(raw), tuple(pose)))
        self._hits, self._settle = 0, None

    def armed(self, goals, raw, pose) -> None:
        """Waiting, and a limp arm was just armed where it is now: nothing before that (a hand
        still moving it) counts. Keeps the time of the last row: the first command comes after."""
        if self._ring:
            self.rest(self._ring[-1][0], goals, raw, pose)

    def hold(self, now, goals, raw, pose) -> None:
        """Waiting, and the arm is moving on its own account (leader catch-up, a trick)."""
        self.rest(now, goals, raw, pose)
        self._settle = (now + SETTLE_MAX_S, tuple(raw), now)

    def step(self, now, goals, raw, pose, easing, hand: bool = False) -> None:
        if self.phase == "recording":
            self.full = len(self.frames) >= MAX_FRAMES or now - self.frames[0][0] > MAX_S
            if not self.full:
                self.frames.append((now, tuple(pose)))
            return
        if self._settle is not None and not self._settled(now, raw):
            settle = self._settle
            self.rest(now, goals, raw, pose)
            self._settle = settle
            return
        self._ring.append((now, tuple(goals), tuple(raw), tuple(pose)))
        while self._ring[0][0] < now - WINDOW_S:
            self._ring.popleft()
        for k in range(N):
            if easing[k]:
                self._from[k] = now
        onsets = [self._onset(k, now, hand) for k in range(N)]
        self._hits = self._hits + 1 if any(moved for moved, _ in onsets) else 0
        if self._hits >= MOVE_CYCLES:
            start = min(t for _, t in onsets if t is not None) - PRE_ROLL_S
            self.frames = [(t, p) for t, _g, _r, p in self._ring if t >= start - 1e-6]
            self._ring.clear()
            self.phase = "recording"

    def _settled(self, now, raw) -> bool:
        until, ref, since = self._settle
        if any(a is None or b is None or abs(a - b) > SETTLE_TICKS for a, b in zip(raw, ref)):
            ref, since = tuple(raw), now
        self._settle = (until, ref, since)
        if now < until and now - since < SETTLE_S:
            return False
        self._settle = None
        return True

    def _onset(self, k: int, now: float, hand: bool) -> tuple[bool, float | None]:
        """(joint k is moving as commanded, when that command began or None without one)."""
        rows = self._ring
        since = max(self._from[k], now - HAND_WINDOW_S) if hand else self._from[k]
        base = next((r for r in rows if r[0] >= since and r[2][k] is not None), None)
        last = rows[-1]
        if base is None or last[2][k] is None:
            return False, None
        cmd = last[1][k] - base[1][k]
        if abs(cmd) < (HAND_TICKS if hand else CMD_TICKS):
            return False, None
        way = 1 if cmd > 0 else -1
        onset = base[0]
        for r in reversed(rows):
            if r[0] < base[0]:
                break
            if (r[1][k] - base[1][k]) * way <= ONSET_TICKS:
                onset = r[0]
                break
        return (last[2][k] - base[2][k]) * way >= MOVE_TICKS, onset
