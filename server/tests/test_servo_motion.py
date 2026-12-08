"""Acceleration, speed and goal as the servos really use them (PROTOCOL.md "Speed").

An STS3215 stores every write but acts on its motion registers only once per control tick (~1 ms),
and only on those of the LAST packet: of two broadcasts sent back to back the first is stored and
ignored. Measured on a real arm: Acceleration followed at once by Goal_Speed was ignored ~3 times
in 4 although the register read back correctly; one packet holding all of them was never ignored.
"""
from types import SimpleNamespace

import pytest

from server.arm import EASE_LEAD_TICKS, STEPS_PER_DEG
from server.feetech import REG
from server.sim import SimBus
from server.tests.test_teleop import CONFIG, lraw, make_rig

ACC, GOAL, SPEED = REG["Acceleration"][0], REG["Goal_Position"][0], REG["Goal_Speed"][0]
MAX_ACC = 85


# ------------------------------------------------------------------------------ the simulated servo
@pytest.fixture
def bus():
    b = SimBus(realtime=False)
    b.open()
    return b


def test_sim_back_to_back_packets_only_the_last_is_acted_on(bus):
    bus.write(1, ACC, 10, 1)
    bus.step(0.001)
    assert bus.in_use(1)["accel"] == 10
    bus.sync_write(ACC, 1, {1: 40})
    bus.sync_write(SPEED, 2, {1: 683})
    bus.step(0.001)
    assert bus.read(1, ACC, 1) == 40                      # stored, looks fine ...
    assert bus.in_use(1)["accel"] == 10                   # ... but the motor still uses 10
    assert bus.in_use(1)["speed"] == 683


def test_sim_a_control_tick_between_packets_applies_both(bus):
    bus.sync_write(ACC, 1, {1: 40})
    bus.step(0.001)
    bus.sync_write(SPEED, 2, {1: 683})
    bus.step(0.001)
    assert (bus.in_use(1)["accel"], bus.in_use(1)["speed"]) == (40, 683)


def test_sim_packets_to_another_servo_do_not_cancel_a_write(bus):
    bus.write(1, ACC, 40, 1)
    bus.write(2, SPEED, 683, 2)
    bus.step(0.001)
    assert bus.in_use(1)["accel"] == 40


def test_sim_one_packet_applies_everything(bus):
    bus.sync_write(ACC, 7, {1: 40 | 2000 << 8 | 683 << 40})
    bus.step(0.001)
    assert bus.in_use(1) == {"accel": 40, "goal": 2000, "speed": 683}


def test_sim_acceleration_is_capped_by_maximum_acceleration(bus):
    assert bus.read(1, MAX_ACC, 1) == 50                  # factory value
    bus.write(1, ACC, 120, 1)
    bus.step(0.001)
    assert bus.in_use(1)["accel"] == 50
    assert bus.read(1, ACC, 1) == 50                      # an applied value shows the cap
    bus.write(1, MAX_ACC, 254, 1)
    bus.step(0.001)
    assert bus.in_use(1)["accel"] == 50                   # no effect until Acceleration is written
    bus.write(1, ACC, 120, 1)
    bus.step(0.001)
    assert bus.in_use(1)["accel"] == 120


def test_sim_logs_a_block_write_register_by_register(bus):
    """So tests that look for Goal_Position writes also see the goals inside a block."""
    bus.sync_write(ACC, 7, {1: 40 | 2000 << 8 | 683 << 40})
    assert bus.write_log == [(1, ACC, 40, 1), (1, GOAL, 2000, 2),
                             (1, REG["Goal_Time"][0], 0, 2), (1, SPEED, 683, 2)]


def test_sim_speed_override_limits_one_motor(bus):
    bus.write(1, REG["Torque_Enable"][0], 1, 1)
    bus.step(0.001)
    start = bus.read(1, REG["Present_Position"][0], 2)
    bus.speed_override[1] = 100
    bus.sync_write(ACC, 7, {1: 40 | (start + 500) << 8})
    bus.step(0.001)
    bus.step(1.0)
    assert bus.read(1, REG["Present_Position"][0], 2) == pytest.approx(start + 100, abs=2)


# ------------------------------------------------------------------------------ the controller
NORMAL = {"accel": CONFIG["servo_accel"], "speed": 0}
REARM = CONFIG["rearm_speed_dps"] * STEPS_PER_DEG            # steps/s
NEAR = 45                                                    # REARM_SETTLE_TICKS and a little
IDS = range(1, 7)


def settings(sim, sid):
    use = sim.in_use(sid)
    return {"accel": use["accel"], "speed": use["speed"]}


def in_range(sim):
    """The simulated arm starts folded: shoulder and elbow rest outside their soft range."""
    sim.push(2, 2200)
    sim.push(3, 2000)


@pytest.fixture
def rig():
    return make_rig()


def test_armed_motors_use_the_configured_acceleration_and_full_speed(rig):
    sim, _, arm, _, _, run, _ = rig
    in_range(sim)
    run(0.1)
    arm.arm()
    run(0.1)
    assert {sid: settings(sim, sid) for sid in IDS} == {sid: NORMAL for sid in IDS}


def test_no_motor_stays_gentle_when_it_misses_the_change_back(rig):
    """The reported fault: slow at 100 % speed. Arming made every motor gentle, and shoulder and
    elbow never acted on the switch back to normal."""
    sim, _, arm, _, _, run, _ = rig
    in_range(sim)
    run(0.1)
    send, quick = sim.sync_write, set(IDS)

    def sync_write(addr, size, values):
        send(addr, size, values)
        for sid in quick:                # a control tick falls right behind this packet
            sim._control_tick(sid)
    sim.sync_write = sync_write
    arm.arm()
    quick -= {2, 3}                      # from here on these two only see the last packet
    run(1.0)
    assert {sid: settings(sim, sid) for sid in IDS} == {sid: NORMAL for sid in IDS}


def test_a_lost_packet_is_repaired_by_the_next_cycle(rig):
    sim, _, arm, _, _, run, _ = rig
    in_range(sim)
    run(0.1)
    arm.arm()
    send, dropped = sim.sync_write, []

    def sync_write(addr, size, values):
        if addr == ACC and values[2] & 0xFF == NORMAL["accel"] and not dropped:
            dropped.append(values[2])
            values = {s: v for s, v in values.items() if s != 2}
        send(addr, size, values)
    sim.sync_write = sync_write
    run(0.2)
    assert dropped
    assert settings(sim, 2) == NORMAL


def test_arming_raises_the_factory_acceleration_cap_without_touching_the_eeprom(rig):
    sim, _, arm, _, _, run, _ = rig
    run(0.1)
    mark = len(sim.write_log)
    arm.arm()
    assert all(sim._get(sid, "Maximum_Acceleration") == 254 for sid in IDS)
    written = {a for _s, a, _v, _n in sim.write_log[mark:]}
    assert REG["Lock"][0] not in written and not any(a < 40 for a in written)
    mark = len(sim.write_log)
    arm.relax()
    arm.arm()
    assert MAX_ACC not in {a for _s, a, _v, _n in sim.write_log[mark:]}      # only when different


def test_cap_is_raised_when_the_arm_was_already_holding(rig):
    sim, _, arm, _, _, run, _ = rig
    in_range(sim)
    for sid in IDS:
        sim._set(sid, "Torque_Enable", 1)
    arm.reconnect()
    run(0.2)
    assert arm.state == "HOLDING"
    assert {sid: settings(sim, sid) for sid in IDS} == {sid: NORMAL for sid in IDS}


def test_a_motor_that_refuses_the_higher_cap_still_works(rig):
    sim, _, arm, _, _, run, _ = rig
    in_range(sim)
    run(0.1)
    write = sim.write
    sim.write = lambda sid, addr, value, size: (
        False if (sid, addr) == (3, MAX_ACC) else write(sid, addr, value, size))
    arm.arm()
    run(0.1)
    assert arm.state == "HOLDING"
    assert settings(sim, 3) == {"accel": 50, "speed": 0}
    assert settings(sim, 2) == NORMAL


def test_connecting_keeps_a_relaxed_arm_on_damping(rig):
    sim, _, arm, _, _, run, _ = rig
    run(0.1)
    arm.relax()
    arm.reconnect()
    run(0.1)
    assert [sim._get(sid, "Torque_Enable") for sid in IDS] == [2] * 6


# ---- easing joints back into range (safety invariant 2)
def test_moving_a_relaxed_arm_that_is_in_range_is_fast_at_once(rig):
    sim, _, arm, _, _, run, _ = rig
    in_range(sim)
    run(0.1)
    arm.set_target([arm.pose()[0] + 60, None, None, None, None, None])
    run(0.1)
    assert arm.snapshot()["rearming"] is False
    assert settings(sim, 1) == NORMAL


def test_only_the_joint_outside_its_range_is_gentle(rig):
    sim, _, arm, _, _, run, _ = rig
    sim.push(3, 2000)                                   # only the shoulder is outside
    run(0.1)
    arm.arm()
    run(0.1)
    assert arm.snapshot()["rearming"] is True
    assert settings(sim, 2) == {"accel": 10, "speed": round(REARM)}
    assert settings(sim, 1) == settings(sim, 3) == NORMAL
    run(3.0)
    assert arm.snapshot()["rearming"] is False
    assert settings(sim, 2) == NORMAL


def block(sim, sid):
    sim.speed_override[sid] = 0.001                      # something holds this joint


def sag(sim, sid, ticks):
    """This motor rests ``ticks`` below every goal (gravity; the position loop has no I term)."""
    tick = sim._control_tick

    def control_tick(s):
        new = s == sid and "Goal_Position" in sim._written[s]
        tick(s)
        if new:
            sim._use[s]["goal"] -= ticks
    sim._control_tick = control_tick


@pytest.mark.parametrize("move", ["target", "jog", "play"])
def test_a_joint_easing_in_is_slow_and_does_not_lunge_when_released(rig, move):
    """Its target may run ahead while it eases in, but it must not race after it afterwards."""
    sim, _, arm, _, _, run, _ = rig
    run(0.1)
    arm.set_speed(30)
    limit = 0.3 * CONFIG["max_joint_speed_dps"] * STEPS_PER_DEG
    lo, goal = arm.soft_range(1)[0], 20.0
    if move == "target":
        arm.set_target([None, goal, None, None, None, None])
    elif move == "play":
        arm.play([{"pose": [None, goal, None, None, None], "grip": None, "t": 0.5}], "up")
    else:
        arm.arm()
    eased, steps, lags, cmd = [], [], [], arm.cmd[1]
    for i in range(350):
        if move == "jog":
            arm.jog([0, 1 if i < 25 else 0, 0, 0, 0, 0])
        run(0.02)
        pos = sim._present(2)
        if pos < lo - NEAR:
            eased.append(abs(sim._vel[2]))
        elif not arm.snapshot()["rearming"]:             # released
            steps.append((arm.cmd[1] - cmd) / 0.02)
            lags.append(arm.cmd[1] - pos)
        cmd = arm.cmd[1]
    assert eased and max(eased) <= REARM + 1
    assert max(steps) <= limit * 1.1 + 1                 # 1.1: PLAY_SPEED_CAP
    assert max(lags) <= NEAR + 2 * limit * 1.1 * 0.02    # nothing to race after
    if move == "jog":                                    # the key was let go before it was in range
        assert arm.raw[1] == pytest.approx(lo, abs=NEAR)
    else:
        assert arm.pose()[1] == pytest.approx(goal, abs=0.5)
        assert arm.state == "HOLDING"


def test_a_short_trick_from_a_folded_arm_still_ends_in_its_last_pose(rig):
    """A pose button is a one-keyframe trick, shorter than easing the shoulder in."""
    sim, _, arm, _, _, run, _ = rig
    run(0.1)
    pose = [0.0, round(arm.to_user(1, arm.soft_range(1)[0])) + 15.0, 10.0, 0.0, 0.0]
    arm.play([{"pose": pose, "grip": 30, "t": 0.3}], "home")
    run(0.4)
    assert arm.snapshot()["rearming"] is True
    run(5.0)
    assert arm.state == "HOLDING"
    assert arm.pose()[:5] == pytest.approx(pose, abs=0.5)


def test_a_trick_lets_folded_joints_come_in_first(rig):
    sim, _, arm, _, _, run, _ = rig
    run(0.1)
    base = sim._present(1)
    arm.play([{"pose": [60, 0, 0, 0, 0], "grip": 30, "t": 0.3}], "turn")
    while arm.snapshot()["rearming"]:
        assert sim._present(1) == pytest.approx(base, abs=2)
        run(0.02)
    run(3.0)
    assert arm.pose()[0] == pytest.approx(60, abs=0.5)


def test_step_clicks_add_up_while_a_joint_eases_in(rig):
    """The Drive tab sends target + step, with the target of the last state frame."""
    sim, _, arm, _, _, run, _ = rig
    run(0.1)
    arm.arm()
    run(0.04)
    start = arm.snapshot()["joints"][1]["target"]
    for _ in range(3):
        arm.set_target([None, arm.snapshot()["joints"][1]["target"] + 10, None, None, None, None])
        run(0.2)
    assert arm.snapshot()["rearming"] is True
    run(3.0)
    assert arm.pose()[1] == pytest.approx(start + 30, abs=0.5)


# ---- stopping while a joint eases in: nothing of the old move may be left over
def run_and_watch(sim, run, secs, sid=2):
    """(highest position, highest speed) of a motor during the next ``secs``. The last few degrees
    to the edge of the range are left out of the speed: the simulator covers them in one cycle."""
    top, fastest = 0.0, 0.0
    for _ in range(int(round(secs / 0.02))):
        before = sim._present(sid)
        run(0.02)
        top = max(top, sim._present(sid))
        if abs(sim._present(sid) - before) > NEAR:
            fastest = max(fastest, abs(sim._vel[sid]))
    return top, fastest


@pytest.mark.parametrize("held", [0.06, 0.3, 0.5, 0.7])
def test_letting_go_of_a_jog_key_stops_a_joint_that_is_easing_in(rig, held):
    sim, _, arm, _, _, run, _ = rig
    run(0.1)
    arm.arm()
    for _ in range(round(held / 0.02)):
        arm.jog([0, 1, 0, 0, 0, 0])
        run(0.02)
    arm.jog([0] * 6)
    top, fastest = run_and_watch(sim, run, 4.0)
    assert fastest == 0 and top <= arm.soft_range(1)[0] + NEAR


@pytest.mark.parametrize("after", [0.1, 0.3, 0.6, 0.8])
def test_stopping_the_leader_stops_a_joint_that_is_easing_in(rig, after):
    fbus, lbus, arm, ld, _, run, _ = rig
    lbus.push(2, lraw(ld, 1, 40))
    run(0.1)
    arm.teleop_start(ld)
    run(after)
    arm.teleop_stop()
    top, fastest = run_and_watch(fbus, run, 4.0)
    assert fastest == 0 and top <= arm.soft_range(1)[0] + NEAR


def test_a_joint_freed_long_after_the_leader_was_stopped_goes_nowhere(rig):
    fbus, lbus, arm, ld, _, run, _ = rig
    lbus.push(2, lraw(ld, 1, 40))
    run(0.1)
    block(fbus, 2)
    arm.teleop_start(ld)
    run(4.0)
    arm.teleop_stop()
    run(10.0)
    del fbus.speed_override[2]
    top, fastest = run_and_watch(fbus, run, 4.0)
    assert fastest == 0 and top <= arm.soft_range(1)[0] + NEAR


@pytest.mark.parametrize("before", ["target", "jog", "teleop"])
def test_a_pose_pressed_while_easing_in_forgets_the_old_destination(rig, before):
    fbus, lbus, arm, ld, _, run, _ = rig
    lbus.push(2, lraw(ld, 1, 40))
    run(0.1)
    if before == "target":
        arm.set_target([None, 60, None, None, None, None])
        run(0.5)
    elif before == "teleop":
        arm.teleop_start(ld)
        run(0.7)
    else:
        arm.arm()
        for _ in range(35):
            arm.jog([0, 1, 0, 0, 0, 0])
            run(0.02)
        arm.jog([0] * 6)
    rest = CONFIG["rest_pose"]["pose"]
    arm.play([{"pose": rest, "grip": 30, "t": 1.5}], "rest")
    top, _ = run_and_watch(fbus, run, 6.0)
    assert arm.to_user(1, top) <= rest[1] + 4            # straight to the pose, no detour
    assert arm.pose()[:5] == pytest.approx(rest, abs=0.5)


def test_a_short_trick_to_where_a_joint_was_already_going_gets_there(rig):
    sim, _, arm, _, _, run, _ = rig
    run(0.1)
    arm.set_target([None, 60, None, None, None, None])
    run(0.5)
    arm.play([{"pose": [None, 60, None, None, None], "grip": None, "t": 0.3}], "up")
    run(6.0)
    assert arm.state == "HOLDING" and arm.pose()[1] == pytest.approx(60, abs=0.5)


def test_freeze_also_stops_an_easing_joint_whose_motor_is_silent_just_then(rig):
    sim, _, arm, _, _, run, _ = rig
    run(0.1)
    arm.set_target([None, 60, None, None, None, None])
    run(0.5)
    sim.offline.add(2)
    run(0.08)
    arm.freeze()
    assert arm.raw[1] is None
    sim.offline.clear()
    run(4.0)
    assert arm.raw[1] <= arm.soft_range(1)[0] + 160      # never on to the old target


@pytest.mark.parametrize("move", ["target", "jog"])
def test_the_command_of_an_easing_joint_stays_close_to_it(rig, move):
    sim, _, arm, _, _, run, _ = rig
    run(0.1)
    arm.arm()
    if move == "target":
        arm.set_target([None, 60, None, None, None, None])
    lo = arm.soft_range(1)[0]
    for _ in range(35):
        if move == "jog":
            arm.jog([0, 1, 0, 0, 0, 0])
        run(0.02)
        assert arm.snapshot()["rearming"] is True and arm.cmd[1] <= lo + EASE_LEAD_TICKS


def test_a_target_just_inside_the_range_is_reached(rig):
    """So close that the command gets there while the joint is still easing in."""
    sim, _, arm, _, _, run, _ = rig
    run(0.1)
    goal = arm.to_user(1, arm.soft_range(1)[0]) + 9
    arm.set_target([None, goal, None, None, None, None])
    run(0.4)
    assert arm.state == "HOLDING" and arm.snapshot()["rearming"] is True
    run(3.0)
    assert arm.pose()[1] == pytest.approx(goal, abs=0.2)


def test_an_easing_joint_reports_where_it_is_going(rig):
    sim, _, arm, _, _, run, _ = rig
    run(0.1)
    arm.set_target([None, 20, None, None, None, None])
    run(0.1)
    assert arm.snapshot()["joints"][1]["target"] == pytest.approx(20, abs=0.1)


# ---- a joint that does not get back into its range
def test_a_blocked_joint_stays_gentle_until_it_is_back_in_range(rig):
    sim, _, arm, _, _, run, _ = rig
    run(0.1)
    block(sim, 2)
    arm.arm()
    run(40.0)
    assert settings(sim, 2) == {"accel": 10, "speed": round(REARM)}
    assert settings(sim, 1) == NORMAL                    # the others are not held back
    del sim.speed_override[2]                            # let go: it must not swing in at full speed
    lo, speeds = arm.soft_range(1)[0], []
    while sim._present(2) < lo - NEAR:
        run(0.02)
        speeds.append(abs(sim._vel[2]))
    assert max(speeds) <= REARM + 1
    run(0.1)
    assert settings(sim, 2) == NORMAL


def test_a_trick_never_starts_by_surprise_because_of_a_blocked_joint(rig):
    """It waits a moment for joints to come in, never until somebody reaches for the jammed arm."""
    sim, _, arm, _, _, run, _ = rig
    trick = [{"pose": [60, None, None, None, None], "grip": None, "t": 0.3}]
    run(0.1)
    block(sim, 2)
    arm.play(trick, "turn")
    run(3.5)
    assert abs(sim._vel[1]) > 0 or arm.pose()[0] > 5
    run(3.0)
    assert arm.state == "HOLDING" and arm.pose()[0] == pytest.approx(60, abs=0.5)
    arm.play([dict(trick[0], pose=[0, None, None, None, None])], "back")    # armed for a while now
    run(0.3)
    assert arm.pose()[0] < 58


@pytest.mark.parametrize("ticks", [50, 120])
def test_a_joint_that_sags_out_of_its_range_still_obeys(rig, ticks):
    sim, _, arm, _, _, run, _ = rig
    sag(sim, 2, ticks)
    run(0.1)
    arm.arm()
    run(5.0)
    lo = arm.soft_range(1)[0]
    assert arm.raw[1] == pytest.approx(lo - ticks, abs=2) and arm.snapshot()["rearming"] is True
    for _ in range(25):
        arm.jog([0, 1, 0, 0, 0, 0])
        run(0.02)
    arm.jog([0] * 6)
    run(0.1)
    assert arm.raw[1] > lo and arm.snapshot()["rearming"] is False
    assert settings(sim, 2) == NORMAL


def test_freeze_while_easing_in_stays_gentle(rig):
    sim, _, arm, _, _, run, _ = rig
    run(0.1)
    arm.set_target([None, 20, None, None, None, None])
    run(0.2)
    arm.freeze()
    lo, speeds = arm.soft_range(1)[0], []
    while sim._present(2) < lo - NEAR:
        run(0.02)
        speeds.append(abs(sim._vel[2]))
    assert max(speeds) <= REARM + 1
    run(1.0)
    assert arm.raw[1] == pytest.approx(lo, abs=2)        # in range, and the old target is forgotten


def test_every_arming_eases_in_again(rig):
    sim, _, arm, _, _, run, _ = rig
    run(0.1)
    arm.arm()
    run(40.0)
    arm.relax()
    sim.push(2, 843)
    run(0.1)
    arm.arm()
    run(0.1)
    assert settings(sim, 2) == {"accel": 10, "speed": round(REARM)}


def test_a_joint_above_its_range_is_eased_in_too(rig):
    sim, _, arm, _, _, run, _ = rig
    in_range(sim)
    sim.push(3, arm.soft_range(2)[1] + 400)
    run(0.1)
    arm.arm()
    run(0.1)
    assert settings(sim, 3) == {"accel": 10, "speed": round(REARM)}
    run(2.0)
    assert settings(sim, 3) == NORMAL


def test_a_silent_motor_does_not_count_as_back_in_range(rig):
    sim, _, arm, _, _, run, _ = rig
    sim.push(3, 2000)
    run(0.1)
    arm.arm()
    run(0.1)
    sim.offline.add(2)
    run(0.1)
    assert arm.raw[1] is None and arm.snapshot()["rearming"] is True


def test_relax_ends_easing(rig):
    sim, _, arm, _, _, run, _ = rig
    run(0.1)
    arm.arm()
    run(0.1)
    assert arm.snapshot()["rearming"] is True
    arm.relax()
    assert arm.snapshot()["rearming"] is False


# ---- teleop
def test_teleop_with_both_arms_folded_eases_in(rig):
    fbus, lbus, arm, ld, _, run, _ = rig
    for sid in IDS:
        lbus.push(sid, round(fbus._present(sid)))        # folded exactly like the follower
    run(0.1)
    arm.teleop_start(ld)
    lo = arm.soft_range(1)[0]
    for _ in range(150):
        run(0.02)
        assert fbus._present(2) >= lo - NEAR or abs(fbus._vel[2]) <= REARM + 1
    assert arm.snapshot()["teleop"]["phase"] == "follow"
    assert all(settings(fbus, sid) == NORMAL for sid in IDS)


def test_a_joint_that_cannot_get_in_does_not_slow_the_others_in_teleop(rig):
    fbus, lbus, arm, ld, _, run, _ = rig
    for sid in IDS:
        lbus.push(sid, round(fbus._present(sid)))
    lbus.push(2, lraw(ld, 1, 40))
    block(fbus, 2)
    run(0.1)
    arm.teleop_start(ld)
    run(2.0)
    lbus.push(1, lraw(ld, 0, 60))
    run(0.5)                                             # 60 deg at 270 deg/s; catch-up needs 1 s
    assert arm.pose()[0] == pytest.approx(60, abs=1)
    assert settings(fbus, 2) == {"accel": 10, "speed": round(REARM)}


def test_teleop_catches_up_gently_with_a_leader_that_moved_on_meanwhile(rig):
    fbus, lbus, arm, ld, _, run, _ = rig
    for sid in IDS:
        lbus.push(sid, round(fbus._present(sid)))
    run(0.1)
    arm.teleop_start(ld)
    run(0.3)
    lbus.push(2, 2400)                                   # the leader is lifted while it eases in
    while arm.snapshot()["rearming"]:
        run(0.02)
    cmd, steps = arm.cmd[1], []
    while arm.snapshot()["teleop"]["phase"] == "catchup":
        run(0.02)
        steps.append((arm.cmd[1] - cmd) / 0.02)
        cmd = arm.cmd[1]
    assert len(steps) > 10 and max(steps) <= REARM + 1
    assert arm.pose()[1] == pytest.approx(ld.frame()[0][1], abs=4)


# ------------------------------------------------------------------------------ realtime simulator
@pytest.mark.parametrize("gap, used", [(0.00005, 10), (0.005, 40)])
def test_realtime_sim_has_a_1_ms_control_tick(monkeypatch, gap, used):
    """Back to back or 5 ms apart matters, not the resolution of the computer's clock."""
    from server import sim as sim_mod
    now = [1000.0]
    monkeypatch.setattr(sim_mod, "time", SimpleNamespace(perf_counter=lambda: now[0],
                                                         monotonic=lambda: now[0]))
    bus = SimBus(realtime=True)
    bus.open()

    def send(addr, size, value, wait):
        bus.sync_write(addr, size, {1: value})
        now[0] += wait
    send(ACC, 1, 10, 0.02)
    bus.ping(1)
    now[0] += 0.00001
    send(ACC, 1, 40, gap)
    send(SPEED, 2, 683, 0.02)
    bus.ping(1)
    assert bus.in_use(1)["accel"] == used and bus.in_use(1)["speed"] == 683
