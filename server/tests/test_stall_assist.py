"""Stall assist (server/stall_assist.py, PROTOCOL.md "Speed").

A loaded joint under a P-only position loop rests short of its goal, and a small move from rest never
starts. The assist adds a push to the Goal_Position written to that motor. The simulator's servo_model
is a motor fitted to a real arm (2026-12-15), so these tests can ask for speed and smoothness too.
"""
import math

import pytest

from server.arm import ASSIST_MAX_DEG, STEPS_PER_DEG
from server.feetech import REG
from server.stall_assist import (BLEED_TPS, EPISODE_S, EXTRA, GIVEUP_S, KNOWN_TPS, MAX_FLIPS, REOPEN,
                                 UNBLOCK, JointAssist, known_push)
from server.tests.test_teleop import CONFIG, make_rig

GOAL = REG["Goal_Position"][0]
DT = 0.02
CAP = round(ASSIST_MAX_DEG * STEPS_PER_DEG)
SHOULDER, ELBOW, WRIST = 1, 2, 3
K, SID = ELBOW, 3


# ------------------------------------------------------------------------------ JointAssist alone
class Joint:
    """Feeds one JointAssist; ``c`` is the command, time goes on by itself."""

    def __init__(self, c=2000.0, cap=CAP, lo=0, hi=4095):
        self.a, self.c, self.cap, self.lo, self.hi, self.t = JointAssist(), c, cap, lo, hi, 0.0

    def feed(self, raws, still=True, push=True, gravity=0.0, load=0.0):
        for r in raws:
            self.t += DT
            r = r(self.a.b) if callable(r) else r
            self.a.step(self.c, r, self.t, DT, still, push, gravity, load, self.cap,
                        lambda x: min(max(x, self.lo), self.hi))
        return self.a


def test_a_stalled_joint_is_pushed_soon_and_fast():
    j = Joint()
    assert j.feed([1970] * 5).b == 0                  # it may just not have reacted yet
    j.feed([1970] * 5)
    assert 10 < j.a.b <= 21 and j.a.mode == "push"    # (200 ticks/s: a literal bound on purpose)
    j.feed([1970] * 5)                                # 0.3 s: the first version had not begun yet
    assert j.a.b == EXTRA == 25


def test_what_the_pose_is_known_to_need_comes_without_waiting():
    j = Joint()
    j.feed([2000])
    j.c -= 11                                         # one step up
    j.feed([2000], still=False, gravity=-20.0)
    j.feed([2000] * 5, gravity=-20.0)                 # 0.1 s, and not more than that
    assert j.a.b == pytest.approx(known_push(-20, -1))


def test_a_joint_that_breaks_free_gives_the_surplus_back():
    """It takes more push to start than to keep going: kept, it would carry the joint past."""
    j = Joint()
    j.feed([2000])
    j.c -= 60
    j.feed([2000], still=False, gravity=-30.0)
    j.feed([2000] * 20, gravity=-30.0)
    stuck = j.a.b
    assert stuck < known_push(-30, -1) - 10
    j.feed([2000 - 8 * i for i in range(1, 6)], gravity=-30.0)       # 400 ticks/s
    assert stuck < j.a.b <= known_push(-30, -1) + 1e-9


def test_a_swing_after_arriving_is_not_fought():
    """Play in the gears: an arrived joint swings out of its band and back."""
    j = Joint()
    j.feed([1970] * 12 + list(range(1970, 2000, 3)) + [2000] * 2)
    b = j.a.b
    j.feed([2000 + round(12 * math.sin(i * 2 * math.pi * 3 * DT)) for i in range(60)])
    assert j.a.b == b
    j.feed([1985] * 20)                               # it stays out: worked on again
    assert j.a.b > b


def test_the_push_grows_less_the_faster_the_joint_closes_in():
    grown = []
    for per_cycle in (0, 3, 4, 5):                    # 0, 150, 200, 250 ticks/s toward the command
        j = Joint(c=2100.0)
        j.feed([2000 + i * per_cycle for i in range(12)])
        grown.append(j.a.b)
    assert grown == sorted(grown, reverse=True) and grown[0] > grown[1] > grown[2] > grown[3] > 0
    j = Joint(c=2500.0)                               # still racing in from a big move
    assert j.feed([2100 + 25 * i for i in range(12)]).b == 0


def test_a_joint_sliding_away_is_pushed():
    assert Joint().feed([1970 - i // 5 for i in range(20)]).b == 25


def test_no_push_when_it_may_not():
    assert Joint().feed([1970] * 100, push=False).b == 0


def test_known_push_works_against_the_way_the_joint_travels():
    """Measured: ~52 ticks lifting and ~2 lowering with 27 of gravity; a little less on purpose."""
    assert known_push(-40, -1) == pytest.approx(-60)  # lifting
    assert known_push(-40, 1) == pytest.approx(-20)   # lowering: friction helps
    assert known_push(-40, 0) == -40
    assert known_push(0, 1) == 0
    j = Joint()
    assert j.feed([2000] * 50, gravity=-40.0).b == 0  # never sent anywhere yet: nothing


def test_the_known_push_comes_along_with_the_command():
    j, seen = Joint(), []
    for _ in range(20):
        j.c -= 10
        before = j.c + 10 + j.a.b
        j.feed([2000], still=False, gravity=-30.0)
        seen.append(j.c + j.a.b - before)             # how the written goal moved
    assert j.a.b == pytest.approx(known_push(-30, -1))
    assert all(-10 - KNOWN_TPS * DT - 2.5 - 1e-6 <= d < 0 for d in seen)


def test_turning_round_never_makes_the_written_goal_run_backwards():
    j = Joint()
    for _ in range(30):
        j.c -= 5
        j.feed([2000], still=False, gravity=-30.0)
    j.a.extra = -20.0
    j.a.b -= 20.0
    for _ in range(60):
        before = j.c + j.a.b
        j.c -= 1                                      # same way on, suddenly without gravity
        j.feed([j.c], still=False, gravity=0.0)
        assert j.c + j.a.b <= before + 1e-9


@pytest.mark.parametrize("amp, hz", [(2, 8), (4, 5), (4, 8), (5, 3)])
def test_a_trembling_hand_on_the_leader_does_not_swing_the_push(amp, hz):
    j, goals = Joint(), []
    for _ in range(20):
        j.c -= 5
        j.feed([j.c], still=False, gravity=-25.0)
    c = j.c
    for i in range(200):
        j.c = c + amp * math.sin(i * DT * hz * 2 * math.pi)
        j.feed([c], still=False, gravity=-25.0)
        goals.append(j.c + j.a.b)
    assert max(goals[50:]) - min(goals[50:]) <= 2 * 2 * amp + 1      # at most twice the hand's own


def test_an_arrived_joint_keeps_its_push_and_ignores_noise():
    j = Joint()
    b = j.feed([1970] * 12 + [round(2000 - 30 * 0.9 ** i) for i in range(40)]).b
    assert b > 0 and j.a.mode == "held"
    j.feed([1998, 2001, 1999, 2002, 1997, 2000] * 30)
    assert j.a.b == b and j.a.mode == "held"


def test_a_blocked_joint_gives_up_soon_and_the_push_fades():
    j = Joint()
    j.feed([1970] * int((0.3 + GIVEUP_S + 0.1) / DT))
    assert j.a.mode == "blocked"
    j.feed([1970] * int((EXTRA / BLEED_TPS + 0.1) / DT))
    assert j.a.b == 0
    j.feed([1970 + UNBLOCK + 2] * 3)                  # it moved by itself: try again
    assert j.a.mode != "blocked"


def test_a_blocked_joint_is_tried_again_after_a_new_command():
    j = Joint()
    j.feed([1970] * 200)
    assert j.a.mode == "blocked" and j.a.b == 0
    j.c += 20
    j.feed([1970], still=False)
    j.feed([1970] * 10)
    assert j.a.b > 0


def test_a_push_that_helped_is_kept_at_its_cap():
    """Too heavy for the cap: it got closer, so the push stays rather than fading."""
    a = Joint().feed([lambda b: 2000 - CAP - 20 + b] * 150)
    assert a.mode == "done" and a.b == CAP


def test_no_push_against_a_heavy_load():
    assert Joint().feed([1970] * 100, load=65).b == 0


@pytest.mark.parametrize("gravity", [0.0, 60.0])
def test_the_written_goal_never_leaves_the_soft_range(gravity):
    j = Joint(hi=2010)
    for _ in range(100):
        j.feed([1970], gravity=gravity)
        assert 2000 + j.a.b <= 2010
    j.c = 2008.0
    for _ in range(100):
        j.feed([1970], still=False, gravity=gravity)
        assert j.c + j.a.b <= 2010


def test_a_hand_or_obstacle_far_off_gets_no_push():
    j = Joint()
    j.a.b = 20.0
    assert j.feed([1800] * 40).b == 0


def test_turning_round_is_limited():
    """A joint that jumps past every time: a few turn rounds at most, then the push stays."""
    pos = [1980.0]

    def jumpy(b):
        if b > 10:
            pos[0] = 2030.0
        elif b < -10:
            pos[0] = 1970.0
        return pos[0]
    a = Joint().feed([jumpy] * int((EPISODE_S + 1) / DT))
    assert a.flips <= MAX_FLIPS and a.mode in ("done", "blocked")


# ------------------------------------------------------------------------------ on the arm
def ready(on=True, model=None, **cfg):
    """Armed and in range. ``model``: every arm joint is a real, loaded motor ({}: as measured)."""
    rig = make_rig(dict(CONFIG, stall_assist=on, **cfg))
    sim, _, arm, _, _, run, _ = rig
    sim.push(2, 2200)                                 # the simulated arm starts folded
    sim.push(3, 2000)
    run(0.1)
    arm.arm()
    run(3.0)
    assert not arm.snapshot()["rearming"]
    if model is not None:
        for sid in range(1, 6):
            sim.servo_model[sid] = dict(model)
        run(1.0)
    return rig


def move(arm, run, deg, k=K):
    pose = [None] * 6
    pose[k] = arm.to_user(k, arm.cmd[k]) + deg
    arm.set_target(pose)
    run(DT)


def watch(arm, run, deg, k=K, secs=2.5):
    """Move and judge it: seconds until it stays within REOPEN, separate starts, ticks past."""
    pose = [None] * 6
    pose[k] = arm.to_user(k, arm.cmd[k]) + deg
    arm.set_target(pose)
    xs = []
    for _ in range(int(secs / DT)):
        run(DT)
        xs.append(arm.raw[k])
    c, s = arm.cmd[k], 1 if deg > 0 else -1
    late = [i for i, x in enumerate(xs) if abs(x - c) > REOPEN]
    starts, rest = 0, 99
    for a, b in zip(xs, xs[1:]):
        if a != b:
            starts, rest = starts + (rest >= 4), 0
        else:
            rest += 1
    return (late[-1] + 2) * DT if late else 0.0, starts, max(0.0, max((x - c) * s for x in xs))


def error(arm, k=K):
    return abs(arm.cmd[k] - arm.raw[k])


def test_without_the_assist_the_measured_motor_shows_the_fault():
    _, _, arm, _, _, run, _ = ready(on=False, model={})
    watch(arm, run, 10)
    rest = arm.raw[K]
    watch(arm, run, -1)
    assert arm.raw[K] == rest                         # up 1 degree: nothing happens
    watch(arm, run, -3)
    assert error(arm) > 20


@pytest.mark.parametrize("k", [SHOULDER, ELBOW, WRIST])
@pytest.mark.parametrize("deg", [1, 3, 10, 25])
def test_moves_under_load_arrive_fast_and_in_one_go(k, deg):
    """Up, then back down. The first version took 1.4 to 2.4 s with 4 to 6 stops on a real arm."""
    _, _, arm, _, _, run, _ = ready(model={})
    watch(arm, run, -2, k)                            # the push of this pose is known by now
    for d in (-deg, deg):
        secs, starts, past = watch(arm, run, d, k)
        assert error(arm, k) <= REOPEN
        assert secs <= 0.7 and starts <= 2 and past <= REOPEN, (d, secs, starts, past)
    snap = arm.snapshot()["joints"][k]
    assert abs(snap["target"] - snap["pos"]) < 0.8    # no "-> x" text, no ghost
    assert snap["goal_raw"] == arm.goal_sent[k] == round(arm.cmd[k])     # both stay unbiased


@pytest.mark.parametrize("model", [{"load": 0.6}, {"load": 1.5}, {"mu": 0.3}, {"mu": 0.85}, {"stick": 1.1},
                                   {"stick": 1.9}, {"delay": 0.04}, {"f0": 6}, {"tau": 0.07, "kd": 0.03}])
def test_other_motors_and_loads_arrive_too_and_then_rest(model):
    _, _, arm, _, _, run, _ = ready(model=model)
    for k in (SHOULDER, ELBOW):
        for d in (-3, 3, -20, 20):
            secs, starts, _ = watch(arm, run, d, k)
            assert error(arm, k) <= REOPEN and secs <= 1.5 and starts <= 3, (k, d, secs, starts)
            wire = set()
            for _ in range(50):
                run(DT)
                wire.add(tuple(arm.goal_wire))
            assert len(wire) == 1                     # no hunting


def test_a_saved_pose_is_reached_from_a_strained_one():
    _, _, arm, _, _, run, _ = ready(model={})
    pose = arm.pose()
    for k in (SHOULDER, ELBOW):
        watch(arm, run, 20, k)
    arm.set_target(pose)
    run(2.0)
    for k in range(5):
        assert arm.pose()[k] == pytest.approx(pose[k], abs=(REOPEN + 1) / STEPS_PER_DEG)


def goal_writes(sim, sid, start):
    return [w[2] for w in sim.write_log[start:] if w[0] == sid and w[1] == GOAL]


def test_moves_of_an_ideal_arm_are_exactly_as_without_it():
    """The simulator and virtual arms have neither weight nor friction: nothing to add."""
    logs = []
    for on in (False, True):
        sim, _, arm, _, _, run, _ = ready(on)
        start = len(sim.write_log)
        for k, deg in ((0, 60.0), (K, -30.0), (3, 20.0)):
            move(arm, run, deg, k)
            run(1.5)
        arm.play([{"pose": [10, 10, 10, 10, 10], "grip": 40, "t": 1.0}], "trick")
        run(2.5)
        logs.append([goal_writes(sim, sid, start) for sid in range(1, 7)])
    assert logs[0] == logs[1]


@pytest.mark.parametrize("pct", [10, 40, 100])
def test_a_move_is_not_bent(pct):
    """The written goal always moves the way the command does, and the commanded goals (what
    recordings keep) are those of a run without the assist."""
    rigs = [ready(on, model={}) for on in (True, False)]
    sent = [[], []]
    for deg in (-15, 15):
        for _, _, a, _, _, _, _ in rigs:
            a.set_speed(pct)
            pose = [None] * 6
            pose[K] = a.to_user(K, a.cmd[K]) + deg
            a.set_target(pose)
        arm = rigs[0][2]
        c, w = arm.cmd[K], arm.goal_wire[K]
        while arm.goal[K] is not None:
            for i, rig in enumerate(rigs):
                rig[5](DT)
                sent[i].append(rig[2].goal_sent[K])
            assert (arm.goal_wire[K] - w) * (arm.cmd[K] - c) >= 0
            c, w = arm.cmd[K], arm.goal_wire[K]
        for rig in rigs:
            rig[5](1.0)
    assert sent[0] == sent[1]


def test_a_blocked_joint_is_pushed_a_little_then_let_off():
    sim, _, arm, _, _, run, _ = ready()
    sim.speed_override[SID] = 0.001                   # something holds the elbow
    move(arm, run, 3.0)
    lo, hi = arm.soft_range(K)
    extra = []
    for _ in range(int((0.5 + GIVEUP_S + EXTRA / BLEED_TPS + 0.2) / DT)):
        run(DT)
        extra.append(abs(arm.goal_wire[K] - arm.goal_sent[K]))
        assert lo <= arm.goal_wire[K] <= hi
    assert 20 <= max(extra) <= 26                     # 2.2 deg, and 1.9 s in all
    for _ in range(250):
        run(DT)
        assert arm.goal_wire[K] == arm.goal_sent[K]


def hold(arm, sim, run, k, deg, secs, give=0):
    """A hand stops joint k right after it was sent ``deg`` away and lets go after ``secs``, having
    given way by ``give`` ticks. Returns (furthest past the target, ticks off in the end)."""
    sid, s = k + 1, (1 if deg > 0 else -1)
    at = arm.raw[k]
    pose = [None] * 6
    pose[k] = arm.to_user(k, arm.cmd[k]) + deg
    arm.set_target(pose)
    for i in range(int(secs / DT)):
        sim.push(sid, at + (s * give if i * DT > 0.4 else 0))
        sim._loaded.pop(sid, None)
        run(DT)
        sim.push(sid, at + (s * give if i * DT > 0.4 else 0))
    past = 0.0
    for _ in range(200):
        run(DT)
        past = max(past, (arm.raw[k] - arm.cmd[k]) * s)
    return past, error(arm, k)


@pytest.mark.parametrize("secs", [0.5, 0.8, 1.5])
@pytest.mark.parametrize("k, deg", [(0, 5), (SHOULDER, 5), (SHOULDER, -5), (ELBOW, 5), (ELBOW, -5)])
def test_a_joint_let_go_by_a_hand_does_not_lunge(k, deg, secs):
    sim, _, arm, _, _, run, _ = ready(model={})
    past, off = hold(arm, sim, run, k, deg, secs)
    assert past <= 25 and off <= REOPEN               # 2.2 deg; it was 7 deg


@pytest.mark.parametrize("secs", [1.5, 4.0])
@pytest.mark.parametrize("k, deg", [(0, 5), (SHOULDER, 5), (ELBOW, -5)])
def test_a_joint_does_not_stay_past_its_target_after_a_yielding_hand(k, deg, secs):
    sim, _, arm, _, _, run, _ = ready(model={})
    past, off = hold(arm, sim, run, k, deg, secs, give=10)
    assert past <= 35 and off <= REOPEN + 1


def test_small_moves_of_another_joint_do_not_keep_a_blocked_one_pushed():
    """A trembling leader, or any other joint that keeps moving a little."""
    sim, _, arm, _, _, run, _ = ready(model={})
    at = arm.raw[ELBOW]
    pan = arm.pose()[0]
    arm.set_target([None, None, arm.pose()[ELBOW] + 3.5, None, None, None])
    worst = []
    for i in range(500):
        if i % 15 == 0:
            arm.set_target([pan + (0.7 if i % 30 else 0), None, None, None, None, None])
        sim.push(SID, at)
        sim._loaded.pop(SID, None)
        run(DT)
        worst.append(abs(arm.goal_wire[ELBOW] - arm.goal_sent[ELBOW]))
    assert max(worst) <= 50 and max(worst[250:]) == 0


def test_moving_another_joint_does_not_stir_one_that_arrived():
    _, _, arm, _, _, run, _ = ready(model={})
    for k, deg in ((SHOULDER, 7), (ELBOW, -9), (WRIST, 12), (SHOULDER, -11), (ELBOW, 6)):
        watch(arm, run, deg, k)
        rest = arm.raw[1:4]
        for d in (20, -20):                           # the base: no gravity changes
            watch(arm, run, d, 0, secs=1.5)
            assert all(abs(a - b) <= 1 for a, b in zip(arm.raw[1:4], rest))


@pytest.mark.parametrize("load, mu", [(2.5, 0.3), (2.0, 0.45), (1.5, 0.3)])
def test_a_heavy_load_is_not_dropped_when_another_joint_moves(load, mu):
    _, _, arm, _, _, run, _ = ready(model={"load": load, "mu": mu})
    watch(arm, run, -15, SHOULDER, secs=4)
    rest = arm.raw[SHOULDER]
    for d in (20, -20, 20):
        arm.set_target([arm.pose()[0] + d] + [None] * 5)
        for _ in range(150):
            run(DT)
            assert abs(arm.raw[SHOULDER] - rest) <= REOPEN


def test_an_uncalibrated_arm_gets_no_known_push():
    """Its zero is unknown: gravity could be taken the wrong way round."""
    _, _, arm, _, _, _, _ = ready(model={})
    assert any(arm._assist_gravity())
    arm.lim[SHOULDER] = (0, 4095)
    assert not any(arm._assist_gravity())


def test_what_was_learnt_is_kept_the_same_way_and_dropped_on_a_turn():
    j = Joint()
    j.feed([2000])
    for _ in range(10):
        j.c -= 5
        j.feed([j.c], still=False, gravity=-20.0)
    j.feed([lambda b: j.c + 48 + b] * 60, gravity=-20.0)           # needs 48, known are 30
    learnt = j.a.b
    assert j.a.mode == "held" and learnt < -40
    for _ in range(10):
        j.c -= 5
        j.feed([j.c], still=False, gravity=-20.0)
    assert j.a.b == pytest.approx(learnt)
    for _ in range(20):
        j.c += 5
        j.feed([j.c], still=False, gravity=-20.0)
    assert j.a.b == pytest.approx(known_push(-20, 1))


def test_pushing_ends_after_four_seconds():
    """A joint that creeps on and on without arriving."""
    j = Joint(c=2060.0)
    j.feed([2000 + i // 12 for i in range(int(4.4 / DT))])
    assert j.a.mode == "done"


def test_the_speed_starts_afresh_after_missing_readings():
    j = Joint()
    j.feed([1900])
    j.a.forget_speed()
    j.feed([1950])
    assert j.a.v == 0


def test_a_jog_after_a_freeze_brings_the_push_back():
    _, _, arm, _, _, run, _ = ready(model={})
    arm.freeze()
    run(1.0)
    for _ in range(25):
        arm.jog([0, 0, -0.3, 0, 0, 0])
        run(DT)
    arm.jog([0] * 6)
    run(1.0)
    assert abs(arm._assist[K].b) > 10 and error(arm) <= REOPEN


def test_no_push_against_a_heavy_load_reading():
    sim, _, arm, _, _, run, _ = ready()
    sim.speed_override[SID] = 0.001
    sim.load_override[SID] = 65.0
    move(arm, run, 1.0)
    run(3.0)
    assert arm._assist[K].b == 0


def test_stop_lets_go_of_the_push_until_the_next_move():
    _, _, arm, _, _, run, _ = ready(model={})
    move(arm, run, -5)
    run(2.0)
    assert abs(arm._assist[K].b) > 10
    arm.freeze()
    run(DT)
    assert arm.goal_wire == arm.goal_sent
    run(5.0)
    assert all(a.b == 0 for a in arm._assist)
    move(arm, run, -1)
    run(2.0)
    assert abs(arm._assist[K].b) > 10


def test_stop_in_the_middle_of_a_move_lets_go_too():
    _, _, arm, _, _, run, _ = ready(model={})
    arm.set_speed(20)
    move(arm, run, -20)
    run(0.2)
    assert arm._assist[K].b
    arm.freeze()
    for _ in range(100):
        run(DT)
        assert arm.goal_wire == arm.goal_sent


def test_an_overload_freeze_lets_go_too():
    sim, _, arm, _, _, run, _ = ready(model={}, load_autofreeze=True, load_crit_pct=75, load_crit_secs=0.2)
    move(arm, run, -5)
    run(2.0)
    assert abs(arm._assist[K].b) > 10
    sim.load_override[SID] = 90.0
    run(0.5)
    assert arm.state == "HOLDING" and arm.alerts
    sim.load_override.pop(SID)
    run(3.0)
    assert arm._assist[K].b == 0 and arm.goal_wire == arm.goal_sent


def test_arming_pushes_nothing_by_itself():
    """Switched on, the arm holds where it is: what a pose needs is only known once it moves."""
    sim, _, arm, _, _, run, _ = make_rig(dict(CONFIG))
    sim.push(2, 2200)
    sim.push(3, 2000)
    for sid in range(1, 6):
        sim.servo_model[sid] = {}
    run(0.1)
    arm.arm()
    run(DT)
    assert arm.goal_wire == arm.goal_sent


def test_the_gripper_is_never_pushed():
    sim, _, arm, _, _, run, _ = ready(model={})
    sim.speed_override[6] = 0.001                     # closed on something
    arm.set_target([None] * 5 + [80])
    for _ in range(150):
        run(DT)
        assert arm._assist[5].b == 0 and arm.goal_wire[5] == arm.goal_sent[5]


def test_a_joint_easing_in_is_never_pushed():
    sim, _, arm, _, _, run, _ = make_rig(dict(CONFIG))
    for sid in (2, 3):
        sim.servo_model[sid] = {}
    run(0.1)
    arm.arm()                                         # folded: shoulder and elbow ease in
    sim.speed_override[2] = 0.001                     # and the shoulder can't
    arm.set_target([None, 10, None, None, None, None])
    for _ in range(200):
        run(DT)
        assert arm._assist[1].b == 0 and arm.goal_wire[1] == arm.goal_sent[1]


def test_a_missing_reading_freezes_the_push():
    sim, _, arm, _, _, run, _ = ready()
    sim.speed_override[SID] = 0.001
    move(arm, run, 2.0)
    run(0.2)
    b = arm._assist[K].b
    assert arm._assist[K].mode == "push"
    sim.offline.add(SID)
    run(2 * DT)
    assert arm._assist[K].b == b
    sim.offline.discard(SID)
    run(2 * DT)
    assert arm._assist[K].b > b


def test_a_joint_outside_its_range_gets_no_push():
    """The wrist roll read past its soft end (its seam): no push for that, and one it had fades."""
    sim, _, arm, _, _, run, _ = ready()
    lo, _ = arm.soft_range(4)
    arm._assist[4].b = -30.0
    sim.speed_override[5] = 0.001
    sim.push(5, lo - 80)
    run(4.0)
    assert arm._assist[4].b == 0


def test_switching_it_off_fades_the_push():
    _, _, arm, _, _, run, _ = ready(model={})
    move(arm, run, -5)
    run(2.0)
    assert abs(arm._assist[K].b) > 10
    arm.cfg = dict(arm.cfg, stall_assist=False)
    run(1.5)
    assert arm._assist[K].b == 0 and arm.goal_wire == arm.goal_sent


def test_a_waiting_recording_is_not_started_by_the_push():
    """The joint sags and is pushed back up: it moves, but nobody moved it."""
    sim, _, arm, _, _, run, _ = ready()
    arm.rec_start()
    run(0.5)
    for sid in range(1, 6):
        sim.servo_model[sid] = {"load": 1.5, "mu": 0.2}     # little friction: it sags
    run(3.0)
    assert abs(arm._assist[SHOULDER].b) > 10
    assert arm.rec.phase == "waiting"


def test_recordings_keep_the_commanded_goals():
    _, _, arm, _, _, run, _ = ready(model={})
    arm.rec_start()
    move(arm, run, -10.0)
    run(2.0)
    assert arm.rec.phase == "recording" and abs(arm._assist[K].b) > 10
    assert arm.rec.frames[-1][1][K] == pytest.approx(round(arm.to_user(K, arm.goal_sent[K]), 2))


def test_a_locked_joint_is_held_at_its_lock():
    _, _, arm, _, _, run, _ = ready(model={})
    arm.set_lock(SHOULDER, True)
    at = arm.locked[SHOULDER]
    watch(arm, run, -25, ELBOW)
    assert abs(arm.raw[SHOULDER] - at) <= REOPEN and arm.cmd[SHOULDER] == at


def test_gravity_is_that_of_the_pose():
    """Nothing on pan, roll and gripper; the most on the shoulder with the arm stretched out."""
    _, _, arm, _, _, run, _ = ready(model={})
    g = arm._assist_gravity()
    assert g[0] == g[4] == g[5] == 0 and g[SHOULDER] < g[WRIST] < 0
    shift = arm.model_shift()
    arm.cmd = [arm.to_raw(k, -shift[k] + (-90 if k == ELBOW else 0)) for k in range(6)]
    assert abs(arm._assist_gravity()[ELBOW]) < abs(g[ELBOW]) / 3      # forearm upright


def test_the_push_is_reported():
    _, _, arm, _, _, run, _ = ready(model={})
    move(arm, run, -5)
    run(1.0)
    j = arm.snapshot()["joints"]
    assert j[K]["assist"] == pytest.approx(arm._assist[K].b / STEPS_PER_DEG, abs=0.01)
    assert j[K]["assist"] < -0.5 and j[5]["assist"] == 0.0
    info = arm.servo_info()["assist"]
    assert info["on"] is True and info["max_deg"] == round(CAP / STEPS_PER_DEG, 2)
    arm.relax()
    run(DT)
    assert arm.snapshot()["joints"][K]["assist"] == 0.0


@pytest.mark.parametrize("value, on, deg", [(0, False, 0.0), (20, True, 8.0), ("x", True, ASSIST_MAX_DEG),
                                            (math.nan, True, ASSIST_MAX_DEG)])
def test_the_cap_setting_is_read_safely(value, on, deg):
    _, _, arm, _, _, _, _ = make_rig(dict(CONFIG, stall_assist_max_deg=value))
    info = arm.servo_info()["assist"]
    assert info["on"] is on and info["max_deg"] == pytest.approx(deg, abs=0.05)
