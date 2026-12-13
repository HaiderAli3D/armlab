"""When a recording starts, and what it keeps (server/recorder.py). No arm, no bus."""
import math
import random

import pytest

from server.recorder import PRE_ROLL_S, Recorder

DT = 0.02
NO = [False] * 6


class Feed:
    """One joint (k) of a fake arm: step(goal, raw) is one control cycle."""

    def __init__(self, k=0):
        self.k, self.t, self.n = k, 50.0, 0
        self.r = Recorder()

    def step(self, goal, raw, easing=NO, hold=False, hand=False):
        self.t += DT
        self.n += 1
        goals, raws = [2000] * 6, [2000] * 6
        goals[self.k], raws[self.k] = goal, raw
        pose = tuple(float(g) for g in goals)
        if hold:
            self.r.hold(self.t, goals, raws, pose)
        else:
            self.r.step(self.t, goals, raws, pose, easing, hand=hand)
        return self.r.phase == "recording"

    def still(self, secs, goal=2000, raw=2000):
        for _ in range(round(secs / DT)):
            assert not self.step(goal, raw)


def test_nothing_starts_while_the_arm_is_still():
    f, rnd = Feed(), random.Random(1)
    for _ in range(3000):                                  # a minute of reading noise
        assert not f.step(2000, 2000 + rnd.randint(-2, 2))


@pytest.mark.parametrize("sag", [30, 60, 150])
def test_sagging_or_being_pushed_is_not_a_movement(sag):
    f = Feed()
    f.still(0.5)
    for i in range(100):
        assert not f.step(2000, 2000 - sag * i // 100)


def test_a_command_the_motor_does_not_follow_does_not_start():
    f = Feed()
    f.still(0.5)
    for i in range(200):
        assert not f.step(2000 + min(400, 10 * i), 2000)
    assert not f.step(2000 + 400, 1990)                    # the other way


def test_one_small_step_starts_it():
    """The +1 degree button: 11 ticks."""
    f = Feed()
    f.still(3.0)
    started = [f.step(2011, 2000 + min(11, 3 * i)) for i in range(12)]
    assert any(started)
    assert f.r.frames[0][1][0] == 2000 and f.r.frames[-1][1][0] == 2011


def test_small_steps_with_long_pauses_start_it():
    f = Feed()
    f.still(3.0)
    assert any(f.step(2008, 2000 + min(8, i)) for i in range(100))


@pytest.mark.parametrize("k,delay", [(0, 0.06), (5, 0.35)])
def test_the_start_is_not_cut(k, delay):
    """The motor answers late (a gripper up to 0.35 s): everything since the command is kept."""
    f = Feed(k)
    f.still(4.0)
    t_cmd, goals = f.t + DT, []
    for i in range(100):
        goal = 2000 + 20 * (i + 1)
        j = i - round(delay / DT)
        goals.append(goal)
        if f.step(goal, 2000 + 20 * max(0, j)):
            break
    assert f.r.phase == "recording"
    kept = [(t, p[k]) for t, p in f.r.frames]
    assert [p for _, p in kept if p != 2000] == goals      # every commanded step
    assert t_cmd - PRE_ROLL_S - 1.5 * DT <= kept[0][0] < t_cmd


def test_a_trembling_leader_hand_adds_no_dead_time():
    f, rnd = Feed(), random.Random(3)
    for _ in range(500):
        n = rnd.randint(-2, 2)
        assert not f.step(2000 + n, 2000 + n)
    t_cmd = f.t + DT
    for i in range(50):
        g = 2000 + 15 * (i + 1) + rnd.randint(-2, 2)
        if f.step(g, g - 15):
            break
    assert f.r.phase == "recording"
    assert f.r.frames[0][0] >= t_cmd - PRE_ROLL_S - 0.1


def test_a_slow_drag_starts_it():
    f = Feed()
    f.still(1.0)
    v = 1.0 * 4096 / 360                                   # 1 degree per second
    assert any(f.step(round(2000 + v * i * DT), round(2000 + v * max(0, i - 4) * DT))
               for i in range(150))


def test_a_joint_easing_into_its_range_does_not_start_it():
    f = Feed()
    easing = [True] + [False] * 5
    for i in range(100):
        assert not f.step(2000 + 2 * i, 2000 + 2 * i, easing)
    f.still(1.0, 2198, 2198)                               # nor does the memory of it
    assert any(f.step(2198 + 10 * i, 2198 + 10 * max(0, i - 2)) for i in range(20))


def test_held_back_motion_never_counts_nor_does_its_tail():
    """Leader catch-up, or Home pressed first: not part of the take, nor the arm settling after."""
    f = Feed()
    for i in range(100):
        assert not f.step(2000 + 10 * i, 2000 + 10 * max(0, i - 5), hold=True)
    g, raw = 3000 + 30, 2950.0                             # follow: the last 3 degrees at once
    for _ in range(60):
        raw += (g - raw) * 0.25
        assert not f.step(g, round(raw))
    t0 = f.t
    assert any(f.step(g + 10 * i, g + 10 * max(0, i - 2)) for i in range(20))
    assert f.r.frames[0][0] >= t0 - PRE_ROLL_S - 2 * DT


def test_a_leader_that_never_stops_moving_still_starts_soon():
    f = Feed()
    f.step(2000, 2000, hold=True)
    n = next(i for i in range(100) if f.step(2000 + 20 * i, 2000 + 20 * max(0, i - 3)))
    assert n * DT < 0.8


def test_recording_keeps_every_cycle_until_it_is_full():
    f = Feed()
    f.still(0.5)
    while not f.step(2000 + 10 * (f.n - 25), 2000 + 10 * (f.n - 27)):
        pass
    n = len(f.r.frames)
    for i in range(100):
        f.step(2500, 2500)                                 # pauses are part of it
    assert len(f.r.frames) == n + 100 and not f.r.full
    gaps = [b[0] - a[0] for a, b in zip(f.r.frames, f.r.frames[1:])]
    assert all(math.isclose(g, DT, abs_tol=1e-6) for g in gaps)
    f.t += 400
    f.step(2500, 2500)
    assert f.r.full


# ------------------------------------------------------------------------------ by hand (Teach)
def hand(f, goal_raw):
    """A limp arm: what it would be held at is where it is."""
    return f.step(goal_raw, goal_raw, hand=True)


@pytest.mark.parametrize("dps", [0.5, 1, 2])
def test_a_limp_arm_sinking_slowly_does_not_start_it(dps):
    f, v = Feed(), dps * 4096 / 360
    for i in range(1500):
        assert not hand(f, round(2000 - v * i * DT))


def test_a_limp_arm_jittering_does_not_start_it():
    f, rnd = Feed(), random.Random(5)
    for _ in range(1500):
        assert not hand(f, 2000 + rnd.randint(-3, 3))


def test_moving_it_by_hand_starts_it_without_cutting_the_start():
    f = Feed()
    for _ in range(100):
        hand(f, 2000)
    t0 = f.t + DT
    v = 20 * 4096 / 360                                # 20 degrees per second
    n = next(i for i in range(100) if hand(f, round(2000 + v * (i + 1) * DT)))
    assert n * DT < 0.5
    assert t0 - PRE_ROLL_S - 1.5 * DT <= f.r.frames[0][0] < t0
    assert f.r.frames[0][1][0] == 2000
