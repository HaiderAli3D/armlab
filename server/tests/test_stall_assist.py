"""Stall assist (server/stall_assist.py, PROTOCOL.md "Speed").

A loaded joint under a P-only position loop rests short of its goal, and a small move from rest
never starts. The assist adds a growing offset to the Goal_Position written to that motor, only
once the arm's command is still and the joint is not getting there by itself. The simulator's
servo_model gives a joint that sag and stick-slip.
"""
import pytest

from server.arm import ASSIST_SETTLE_S, STEPS_PER_DEG
from server.feetech import REG
from server.stall_assist import (BLEED_TPS, DONE, GIVEUP_S, GROW_TPS, MAX_FLIPS, REOPEN, UNBLOCK,
                                 JointAssist)
from server.tests.test_teleop import CONFIG, make_rig

GOAL = REG["Goal_Position"][0]
DT = 0.02
CAP = round(4.0 * STEPS_PER_DEG)             # the default stall_assist_max_deg in ticks
LOADED = {"sag": 30, "stick": 15, "kin": 10}
K, SID = 2, 3                                # the elbow


# ------------------------------------------------------------------------------ JointAssist alone
def drive(a, c, raws, t0=0.0, cap=CAP, load=0.0, lo=0, hi=4095, may_grow=True):
    """Feed one reading per cycle (``raws``: a list, or a function of the current offset)."""
    t = t0
    n = len(raws) if isinstance(raws, list) else raws[1]
    for i in range(n):
        t += DT
        r = raws[i] if isinstance(raws, list) else raws[0](a.b)
        a.step(c, r, t, DT, may_grow, load, cap, lambda x: min(max(x, lo), hi))
    return t


def test_no_push_until_the_joint_was_watched_a_whole_window():
    a = JointAssist()
    drive(a, 2000, [1970] * 10)               # 0.2 s: the window just filled
    assert a.b == 0


def test_a_stalled_joint_gets_a_growing_push():
    a = JointAssist()
    drive(a, 2000, [1970] * 61)               # 1.2 s, 1 s of it growing
    assert a.b == pytest.approx(GROW_TPS * 1.0, abs=2) and a.mode == "push"


def test_no_push_while_the_arm_has_not_settled():
    a = JointAssist()
    drive(a, 2000, [1970] * 100, may_grow=False)
    assert a.b == 0


def test_a_joint_getting_there_by_itself_is_left_alone():
    a = JointAssist()
    drive(a, 2000, [1900 + i for i in range(80)])     # 50 ticks/s toward its command
    assert a.b == 0


def test_a_joint_that_just_follows_the_push_still_counts_as_stalled():
    """Its progress is the push's own doing: the push keeps growing until it is there."""
    a = JointAssist()
    drive(a, 2000, (lambda b: 1970 + b, 150))         # rests 30 short of every goal
    assert abs(2000 - (1970 + a.b)) <= DONE and a.mode == "held"


def test_a_joint_sliding_away_is_pushed():
    a = JointAssist()
    drive(a, 2000, [1970 - i // 5 for i in range(60)])
    assert a.b > 20


def test_a_moving_command_takes_the_push_down_by_its_travel():
    a = JointAssist()
    a.b = 30.0
    a.fade(-12)
    assert a.b == pytest.approx(27.0)
    a.fade(500)
    assert a.b == 0


def test_an_arrived_joint_keeps_its_push_and_ignores_noise():
    a = JointAssist()
    t = drive(a, 2000, (lambda b: 1970 + b, 150))
    b = a.b
    drive(a, 2000, [1998, 2001, 1999, 2002, 1997, 2000] * 30, t0=t)   # +-3 ticks of noise
    assert a.b == b and a.mode == "held"


def test_a_blocked_joint_gives_up_and_the_push_fades():
    a = JointAssist()
    t = drive(a, 2000, [1970] * int((0.2 + CAP / GROW_TPS + GIVEUP_S + 0.2) / DT))
    assert a.mode == "blocked"
    t = drive(a, 2000, [1970] * int((CAP / BLEED_TPS + 0.1) / DT), t0=t)
    assert a.b == 0
    drive(a, 2000, [1970 + UNBLOCK + 2] * 20, t0=t)    # it moved by itself: try again
    assert a.mode != "blocked"


def test_a_push_that_helped_is_kept_at_its_cap():
    """Too heavy for the cap: it got closer, so the push stays rather than fading."""
    a = JointAssist()
    drive(a, 2000, (lambda b: 1920 + b, int((0.2 + CAP / GROW_TPS + GIVEUP_S + 0.5) / DT)))
    assert a.mode == "done" and a.b == CAP


def test_no_push_against_a_heavy_load():
    a = JointAssist()
    drive(a, 2000, [1970] * 100, load=65)
    assert a.b == 0


def test_the_written_goal_never_leaves_the_soft_range():
    a = JointAssist()
    drive(a, 2000, [1970] * 200, hi=2010)
    assert 2000 + a.b <= 2010


def test_a_hand_or_obstacle_far_off_gets_no_push():
    a = JointAssist()
    a.b = 20.0
    drive(a, 2000, [1800] * 30)
    assert a.b == 0


def test_turning_round_is_limited():
    """A joint that jumps past every time: at most MAX_FLIPS turn rounds, then the push stays."""
    a = JointAssist()
    pos = [1980.0]

    def jumpy(b):
        if b > 10:
            pos[0] = 2030.0                  # breaks free far past the command
        elif b < -10:
            pos[0] = 1970.0
        return pos[0]
    drive(a, 2000, (jumpy, 2000))
    assert a.flips <= MAX_FLIPS + 1 and a.mode == "done"


# ------------------------------------------------------------------------------ the simulator model
def test_sim_without_a_model_tracks_exactly():
    sim, _, arm, _, _, run, _ = ready()
    move(arm, run, 1.0)
    run(1.0)
    assert sim._present(SID) == pytest.approx(arm.goal_sent[K], abs=0.5)


def test_sim_model_small_moves_from_rest_never_start_and_big_ones_end_short():
    sim, _, arm, _, _, run, _ = ready(on=False)
    sim.servo_model[SID] = dict(LOADED)
    run(1.0)
    assert arm.cmd[K] - arm.raw[K] == pytest.approx(LOADED["sag"] - LOADED["kin"], abs=1)
    here = arm.raw[K]
    move(arm, run, 1.0)
    run(2.0)
    assert arm.raw[K] == here
    move(arm, run, 20.0)
    run(2.0)
    assert arm.cmd[K] - arm.raw[K] == pytest.approx(LOADED["sag"] + LOADED["kin"], abs=1)


# ------------------------------------------------------------------------------ the arm
def ready(on=True, **cfg):
    rig = make_rig(dict(CONFIG, stall_assist=on, **cfg))
    sim, _, arm, _, _, run, _ = rig
    sim.push(2, 2200)                         # the simulated arm starts folded
    sim.push(3, 2000)
    run(0.1)
    arm.arm()
    run(3.0)
    assert not arm.snapshot()["rearming"]
    return rig


def move(arm, run, deg, k=K):
    pose = [None] * 6
    pose[k] = arm.to_user(k, arm.cmd[k]) + deg
    arm.set_target(pose)
    run(DT)


def loaded(on=True, model=LOADED):
    rig = ready(on)
    rig[0].servo_model[SID] = dict(model)
    rig[5](3.0)
    return rig


@pytest.mark.parametrize("deg", [1.0, -1.0])
def test_a_small_move_under_load_now_happens(deg):
    _, _, off, _, _, run_off, _ = loaded(on=False)
    move(off, run_off, deg)
    run_off(5.0)
    assert abs(off.cmd[K] - off.raw[K]) >= 15          # the bug: it never gets there (up: it
                                                       # does not move; down: it sags short)

    _, _, arm, _, _, run, _ = loaded()
    move(arm, run, deg)
    run(4.0)
    snap = arm.snapshot()["joints"][K]
    assert abs(arm.cmd[K] - arm.raw[K]) <= REOPEN
    assert abs(snap["target"] - snap["pos"]) < 0.8      # no "-> x" text, no ghost
    assert snap["goal_raw"] == arm.goal_sent[K] == round(arm.cmd[K])   # both stay unbiased
    assert snap["assist"] == pytest.approx(arm._assist[K].b / STEPS_PER_DEG, abs=0.01)


def test_a_big_move_under_load_ends_where_it_was_sent():
    _, _, arm, _, _, run, _ = loaded()
    move(arm, run, -25.0)
    run(3.0)
    assert abs(arm.cmd[K] - arm.raw[K]) <= REOPEN and arm.state == "HOLDING"


def test_a_saved_pose_is_reached_from_a_strained_one():
    _, _, arm, _, _, run, _ = loaded()
    move(arm, run, -20.0)
    run(3.0)
    pose = arm.pose()
    move(arm, run, 30.0)
    run(3.0)
    arm.set_target(pose)
    run(4.0)
    assert arm.pose()[K] == pytest.approx(pose[K], abs=REOPEN / STEPS_PER_DEG)


def goal_writes(sim, sid, start):
    return [w[2] for w in sim.write_log[start:] if w[0] == sid and w[1] == GOAL]


def test_moves_without_load_are_exactly_as_before():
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
        assert all(a.b == 0 for a in arm._assist)
    assert logs[0] == logs[1]


def test_a_move_from_an_assisted_hold_is_not_bent():
    """The written goal always moves the way the command does, the push only shrinks while the
    command moves, and the commanded goals (what recordings keep) are those of a run without it."""
    rigs = [loaded(on) for on in (True, False)]
    _, _, arm, _, _, run, _ = rigs[0]
    assert arm._assist[K].b > 10
    arm.set_speed(20)
    for _, _, a, _, _, _, _ in rigs:
        a.set_speed(20)
        pose = [None] * 6
        pose[K] = a.to_user(K, a.cmd[K]) - 15
        a.set_target(pose)
    sent = [[], []]
    prev = (arm.cmd[K], arm.goal_wire[K], abs(arm._assist[K].b))
    while arm.goal[K] is not None:
        for i, (_, _, a, _, _, r, _) in enumerate(rigs):
            r(DT)
            sent[i].append(a.goal_sent[K])
        dc, dw = arm.cmd[K] - prev[0], arm.goal_wire[K] - prev[1]
        assert dw * dc >= 0                       # never backwards
        assert abs(arm._assist[K].b) <= prev[2] + 1e-9
        prev = (arm.cmd[K], arm.goal_wire[K], abs(arm._assist[K].b))
    assert sent[0] == sent[1]


def test_overshoot_is_corrected_without_endless_hunting():
    """Breaking free jumps 30 ticks: past the target. It turns round, a few times at most, and
    then the goal written stays put."""
    _, _, arm, _, _, run, _ = loaded(model={"sag": 0, "stick": 35, "kin": 5})
    move(arm, run, 1.5)
    run(12.0)
    a = arm._assist[K]
    assert a.flips <= MAX_FLIPS + 1 and a.mode in ("held", "done")
    wire = []
    for _ in range(100):
        run(DT)
        wire.append(arm.goal_wire[K])
    assert len(set(wire)) == 1


def test_a_blocked_joint_is_pushed_a_little_then_let_off():
    sim, _, arm, _, _, run, _ = ready()
    sim.speed_override[SID] = 0.001               # something holds the elbow
    move(arm, run, 3.0)
    lo, hi = arm.soft_range(K)
    extra = []
    for _ in range(int((ASSIST_SETTLE_S + 0.2 + CAP / GROW_TPS + GIVEUP_S + CAP / BLEED_TPS + 0.5) / DT)):
        run(DT)
        extra.append(abs(arm.goal_wire[K] - arm.goal_sent[K]))
        assert lo <= arm.goal_wire[K] <= hi
    assert max(extra) <= CAP + 1 and max(extra) > CAP / 2
    for _ in range(250):
        run(DT)
        assert arm.goal_wire[K] == arm.goal_sent[K]


def test_no_push_against_a_heavy_load_reading():
    sim, _, arm, _, _, run, _ = loaded(on=True, model={"sag": 0, "stick": 15, "kin": 5})
    sim.load_override[SID] = 65.0
    move(arm, run, 1.0)
    run(3.0)
    assert arm._assist[K].b == 0


def test_stop_lets_go_of_the_push_until_the_next_move():
    sim, _, arm, _, _, run, _ = loaded()
    assert arm._assist[K].b > 10
    arm.freeze()
    run(DT)
    assert arm.goal_wire == arm.goal_sent
    run(5.0)
    assert all(a.b == 0 for a in arm._assist)
    move(arm, run, 1.0)
    run(3.0)
    assert arm._assist[K].b > 10


def test_an_overload_freeze_lets_go_too():
    sim, _, arm, _, _, run, _ = ready(load_autofreeze=True, load_crit_pct=75, load_crit_secs=0.2)
    sim.servo_model[SID] = dict(LOADED)
    run(3.0)
    assert arm._assist[K].b > 10
    sim.load_override[SID] = 90.0
    run(0.5)
    assert arm.state == "HOLDING" and arm.alerts
    sim.load_override.pop(SID)
    run(3.0)
    assert arm._assist[K].b == 0 and arm.goal_wire == arm.goal_sent


def test_the_gripper_is_never_pushed():
    sim, _, arm, _, _, run, _ = ready()
    sim.servo_model[6] = {"sag": 40, "stick": 20, "kin": 10}     # closed on something
    run(4.0)
    assert arm._assist[5].b == 0 and arm.goal_wire[5] == arm.goal_sent[5]


def test_a_joint_easing_in_is_never_pushed():
    sim, _, arm, _, _, run, _ = make_rig(dict(CONFIG, stall_assist=True))
    run(0.1)
    arm.arm()                                     # folded: shoulder and elbow ease in
    sim.speed_override[2] = 0.001                 # and the shoulder can't
    for _ in range(200):
        run(DT)
        assert arm._assist[1].b == 0 and arm.goal_wire[1] == arm.goal_sent[1]


def test_a_missing_reading_freezes_the_push():
    sim, _, arm, _, _, run, _ = loaded(model={"sag": 60, "stick": 15, "kin": 10})
    move(arm, run, 1.0)
    run(ASSIST_SETTLE_S + 0.4)
    b = arm._assist[K].b
    assert arm._assist[K].mode == "push"
    sim.offline.add(SID)
    run(2 * DT)
    assert arm._assist[K].b == b
    sim.offline.discard(SID)


def test_a_joint_outside_its_range_gets_no_push():
    """The wrist roll read past its soft end (its seam): no push for that."""
    sim, _, arm, _, _, run, _ = ready()
    lo, _ = arm.soft_range(4)
    sim.speed_override[5] = 0.001
    sim.push(5, lo - 80)
    run(4.0)
    assert arm._assist[4].b == 0


def test_switching_it_off_fades_the_push():
    sim, _, arm, _, _, run, _ = loaded()
    assert arm._assist[K].b > 10
    arm.cfg = dict(arm.cfg, stall_assist=False)
    run(1.0)
    assert arm._assist[K].b == 0 and arm.goal_wire == arm.goal_sent


def test_a_waiting_recording_is_not_started_by_the_push():
    """The joint sags and is pushed back up: it moves, but nobody moved it."""
    sim, _, arm, _, _, run, _ = ready()
    arm.rec_start()
    run(0.5)
    sim.servo_model[SID] = dict(LOADED)
    run(3.0)
    assert arm._assist[K].b > 10
    assert arm.rec.phase == "waiting"


def test_recordings_keep_the_commanded_goals():
    _, _, arm, _, _, run, _ = loaded()
    arm.rec_start()
    move(arm, run, -10.0)
    run(3.0)
    assert arm.rec.phase == "recording"
    assert arm._assist[K].b > 10
    assert arm.rec.frames[-1][1][K] == pytest.approx(round(arm.to_user(K, arm.goal_sent[K]), 2))


def test_the_push_is_reported():
    _, _, arm, _, _, run, _ = loaded()
    j = arm.snapshot()["joints"]
    assert j[K]["assist"] > 0.5 and j[5]["assist"] == 0.0
    info = arm.servo_info()["assist"]
    assert info == {"on": True, "max_deg": round(CAP / STEPS_PER_DEG, 2),
                    "rate_dps": round(GROW_TPS / STEPS_PER_DEG, 1)}
    arm.relax()
    run(DT)
    assert arm.snapshot()["joints"][K]["assist"] == 0.0


@pytest.mark.parametrize("value, on, deg", [(0, False, 0.0), (20, True, 8.0), ("x", True, 4.0)])
def test_the_cap_setting_is_read_safely(value, on, deg):
    _, _, arm, _, _, _, _ = make_rig(dict(CONFIG, stall_assist_max_deg=value))
    info = arm.servo_info()["assist"]
    assert info["on"] is on and info["max_deg"] == pytest.approx(deg, abs=0.05)
