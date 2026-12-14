"""Grip (PROTOCOL.md "Grip"): the gripper closes on what it holds and keeps squeezing at a fixed
effort; nothing else moves, relaxes or re-calibrates it until Ungrip."""
import asyncio

import pytest

from server import calibration as calib
from server.arm import GRIPPER, GRIPPER_EEPROM_CONFIG, Arm, ArmError
from server.feetech import REG
from server.program_bus import ProgramBus
from server.sim import SimBus
from server.tests.test_teleop import CONFIG, make_rig

G, SID = GRIPPER, 6
GOAL, TL, TE = REG["Goal_Position"][0], REG["Torque_Limit"][0], REG["Torque_Enable"][0]
NORMAL = GRIPPER_EEPROM_CONFIG["Max_Torque_Limit"]


def ready(armed=True, **cfg):
    rig = make_rig(dict(CONFIG, **cfg))
    sim, _, arm, _, _, run, _ = rig
    sim.push(2, 2200)                         # the simulated arm starts folded
    sim.push(3, 2000)
    sim.push(SID, int(arm.to_raw(G, 80)))     # and nearly closed: open it, then put "a cup" in
    run(0.1)
    if armed:
        arm.arm()
        run(3.0)
    sim.obstacle[SID] = arm.to_raw(G, 40)
    run(0.1)
    return rig


def gripped(**kw):
    rig = ready(**kw)
    rig[2].set_grip(True)
    rig[5](2.0)
    return rig


def writes(sim, start, addr, sid=SID):
    return [w[2] for w in sim.write_log[start:] if w[0] == sid and w[1] == addr]


def closed(arm):
    return arm.lim[G][0]


# ------------------------------------------------------------------------------ grip / ungrip
def test_grip_squeezes_what_it_holds_at_the_grip_effort():
    sim, _, arm, _, _, run, _ = gripped()
    assert sim._get(SID, "Torque_Limit") == 200
    assert arm.goal_sent[G] == closed(arm)             # it keeps closing...
    assert arm.raw[G] == pytest.approx(sim.obstacle[SID], abs=2)   # ...on the object
    snap = arm.snapshot()
    j = snap["joints"][G]
    assert snap["grip"] == {"on": True, "effort_pct": 20}
    assert j["load"] == pytest.approx(-20, abs=0.5) and j["warn"] is None
    assert snap["state"] == "HOLDING" and snap["torque"] is True


def test_the_effort_comes_from_the_config_and_stays_under_the_overload_trip():
    assert gripped(grip_effort_pct=12)[0]._get(SID, "Torque_Limit") == 120
    assert gripped(grip_effort_pct=90)[0]._get(SID, "Torque_Limit") == 240
    assert gripped(grip_effort_pct="x")[0]._get(SID, "Torque_Limit") == 200


def test_ungrip_holds_where_the_jaws_are_before_the_normal_limit_comes_back():
    sim, _, arm, _, _, run, _ = gripped()
    here = arm.raw[G]
    start = len(sim.write_log)
    assert arm.set_grip(False) is False
    log = [w for w in sim.write_log[start:] if w[0] == SID]
    i_goal = next(i for i, w in enumerate(log) if w[1] == GOAL)
    i_tl = next(i for i, w in enumerate(log) if w[1] == TL)
    assert i_goal < i_tl and log[i_goal][2] == here and log[i_tl][2] == NORMAL
    run(1.0)
    assert arm.raw[G] == pytest.approx(here, abs=2) and arm.goal_sent[G] == here
    assert arm.snapshot()["grip"]["on"] is False and arm.snapshot()["joints"][G]["load"] == 0


def test_grip_on_a_relaxed_arm_powers_only_the_gripper_where_it_is():
    sim, _, arm, _, _, run, _ = ready(armed=False)
    here = arm.clamp_raw(G, arm.raw[G])
    start = len(sim.write_log)
    arm.set_grip(True)
    log = [w for w in sim.write_log[start:] if w[0] == SID and w[1] in (GOAL, TE)]
    assert log[0] == (SID, GOAL, here, 2) and log[1][1:3] == (TE, 1)     # invariant 2
    run(2.0)
    assert [sim._get(i, "Torque_Enable") for i in range(1, 7)] == [0, 0, 0, 0, 0, 1]
    assert arm.goal_sent[G] == closed(arm) and arm.raw[G] == pytest.approx(sim.obstacle[SID], abs=2)
    snap = arm.snapshot()
    assert snap["state"] == "RELAXED" and snap["torque"] is False and snap["grip"]["on"]
    assert writes(sim, start, GOAL, 1) == []          # nothing else got a goal
    arm.set_grip(False)
    assert sim._get(SID, "Torque_Enable") in (0, 2) and sim._get(SID, "Torque_Limit") == NORMAL


def test_grip_is_refused_without_an_arm_or_while_calibrating():
    _, _, arm, _, _, _, _ = ready()
    arm.set_calibrating(True)
    with pytest.raises(ArmError, match="calibrating"):
        arm.set_grip(True)
    arm.set_calibrating(False)
    arm.detach()
    with pytest.raises(ArmError, match="Plug in"):
        arm.set_grip(True)


# ------------------------------------------------------------------------------ it outranks everything
def test_nothing_else_moves_the_gripped_gripper():
    sim, lbus, arm, ld, _, run, _ = gripped()
    start = len(sim.write_log)
    arm.jog([0, 0, 0, 0, 0, 1])
    run(0.5)
    arm.jog([0] * 6)
    arm.set_target([None, None, None, None, None, 90])
    run(0.5)
    arm.set_target([20, None, None, None, None, 90])
    run(1.0)
    arm.play([{"pose": [0, 0, 0, 0, 0], "grip": 100, "t": 0.5}], "open up")
    run(2.0)
    lbus.push(SID, int(ld.lim[G][1]))                 # the leader's gripper wide open
    arm.teleop_start(ld)
    run(3.0)
    arm.teleop_stop()
    arm.freeze()
    run(0.5)
    assert set(writes(sim, start, GOAL)) == {closed(arm)}
    assert writes(sim, start, TL) == [] and writes(sim, start, TE) == []
    assert writes(sim, start, GOAL, 1)                # the other joints did move
    assert arm.grip and sim._get(SID, "Torque_Limit") == 200


def test_a_gripper_only_command_has_no_side_effects():
    sim, _, arm, ld, _, run, _ = gripped()
    arm.teleop_start(ld)
    run(0.5)
    arm.set_target([None, None, None, None, None, 70])
    arm.jog([0, 0, 0, 0, 0, -1])
    run(0.2)
    assert arm.state == "TELEOP"                      # not taken over by a move
    arm.teleop_stop()
    arm.relax()
    arm.set_target([None, None, None, None, None, 70])
    run(0.2)
    assert arm.state == "RELAXED"                     # a gripper-only move arms nothing


def test_relax_teach_and_arm_keep_the_grip():
    sim, _, arm, _, _, run, _ = gripped()
    start = len(sim.write_log)
    arm.relax()
    run(1.0)
    assert [sim._get(i, "Torque_Enable") for i in range(1, 7)] == [2, 2, 2, 2, 2, 1]
    snap = arm.snapshot()
    assert snap["state"] == "RELAXED" and snap["torque"] is False and snap["damping"] is True
    assert arm.maybe_powered is True
    arm.teach_start()
    run(1.0)
    assert sim._get(SID, "Torque_Enable") == 1
    arm.arm()
    run(2.0)
    assert set(writes(sim, start, GOAL)) == {closed(arm)}
    assert arm.raw[G] == pytest.approx(sim.obstacle[SID], abs=2)
    assert sim._get(SID, "Torque_Limit") == 200 and arm.state == "HOLDING"


def test_teleop_catch_up_finishes_with_a_gripped_and_a_locked_joint():
    sim, _, arm, ld, _, run, _ = gripped()
    arm.set_target([40, None, None, None, None, None])     # far from the leader's shoulder pan
    run(2.0)
    arm.set_lock(0, True)
    arm.teleop_start(ld)
    run(6.0)
    assert arm.tele_phase == "follow"


def test_a_recording_keeps_where_the_jaws_were_not_the_grip_goal():
    sim, _, arm, _, _, run, _ = gripped()
    arm.rec_start()
    run(0.2)
    arm.set_target([20, None, None, None, None, None])
    run(1.5)
    arm.rec_stop()
    rows = arm.takes()[0].rows()
    assert {round(r[6]) for r in rows} == {40}


# ------------------------------------------------------------------------------ connection
def test_a_reconnect_keeps_a_grip_that_still_has_power():
    sim, _, arm, _, _, run, _ = gripped()
    arm.relax()
    arm.reconnect()
    run(1.0)
    assert arm.grip and arm.state == "RELAXED"
    assert [sim._get(i, "Torque_Enable") for i in range(1, 6)] == [2] * 5   # nothing else powered
    assert sim._get(SID, "Torque_Limit") == 200 and arm.goal_sent[G] == closed(arm)


def test_a_gripper_that_lost_power_ends_the_grip_and_never_closes_again_by_itself():
    sim, _, arm, _, _, run, _ = gripped()
    sim.mem[SID][TE] = 0
    arm.reconnect()
    run(1.0)
    assert not arm.grip and sim._get(SID, "Torque_Enable") == 1   # (re-armed with the arm)
    assert any("Grip lost" in a for a in arm.alerts)
    assert arm.goal_sent[G] != closed(arm)


def test_the_watchdog_sees_a_gripper_that_switched_itself_off():
    sim, _, arm, _, _, run, _ = gripped()
    sim.mem[SID][TE] = 0                              # overheated / overloaded: it let go
    run(1.5)
    assert not arm.grip and "Grip lost" in " ".join(arm.alerts)
    sim.mem[SID][TE] = 1
    sim._set(SID, "Torque_Limit", 1000)
    run(1.5)
    assert sim._get(SID, "Torque_Limit") == 1000      # (not gripped any more: left alone)


def test_the_watchdog_puts_a_lost_grip_limit_back():
    sim, _, arm, _, _, run, _ = gripped()
    sim._set(SID, "Torque_Limit", 1000)
    run(1.5)
    assert sim._get(SID, "Torque_Limit") == 200


def test_an_app_restart_releases_the_grip_and_holds_everything():
    sim, _, arm, _, _, run, _ = gripped()
    arm.relax()                                       # only the gripper is on
    run(0.5)
    here = arm.raw[G]
    fresh = Arm(sim, CONFIG)                          # ArmLab starts again
    fresh.connect()
    assert fresh.state == "HOLDING" and not fresh.grip
    assert [sim._get(i, "Torque_Enable") for i in range(1, 7)] == [1] * 6
    assert sim._get(SID, "Torque_Limit") == NORMAL
    assert sim._get(SID, "Goal_Position") == fresh.clamp_raw(G, here)


def test_motor_setup_and_real_to_virtual_ask_for_ungrip():
    _, _, arm, _, _, _, _ = gripped()
    with pytest.raises(ArmError, match="Ungrip first"):
        arm.enter_motor_setup()
    with pytest.raises(ArmError, match="Ungrip first"):
        arm.detach(only_if_limp=True)
    arm.relax()
    with pytest.raises(ArmError, match="Ungrip first"):
        arm.detach(only_if_limp=True)


def test_close_relax_lets_go_of_everything():
    sim, _, arm, _, _, run, _ = gripped()
    arm.relax_confirmed()
    assert not arm.grip and all(sim._get(i, "Torque_Enable") in (0, 2) for i in range(1, 7))
    assert sim._get(SID, "Torque_Limit") == NORMAL and arm.maybe_powered is False


def test_unplugging_ends_the_grip():
    _, _, arm, _, _, _, _ = gripped()
    arm.detach()
    assert not arm.grip and arm.snapshot()["grip"]["on"] is False


# ------------------------------------------------------------------------------ calibration
def test_calibration_leaves_a_gripped_gripper_alone(tmp_path, monkeypatch):
    from server import app as app_mod
    from server.app import ArmLab
    monkeypatch.setattr(app_mod, "CAL_DIR", tmp_path)
    sim = SimBus(realtime=False)
    arm = Arm(sim, CONFIG)
    arm.connect()
    arm.arm()
    arm.set_grip(True)
    lab = ArmLab(arm, CONFIG, sim=True)
    before = calib.read_calibration(sim)[5]
    start = len(sim.write_log)

    async def flow():
        await lab.cmd_cal_begin({})
        assert sim._get(SID, "Torque_Enable") == 1
        await lab.cmd_cal_middle({})
        sim.push(2, 900)
        arm.tick()
        await asyncio.sleep(0.12)
        sim.push(2, 3100)
        arm.tick()
        await asyncio.sleep(0.12)
        return await lab.cmd_cal_done({})

    res = asyncio.run(flow())
    assert calib.read_calibration(sim)[5] == before
    assert "gripper: kept (gripping)" in res["kept"]
    touched = {w[1] for w in sim.write_log[start:] if w[0] == SID}
    assert touched <= {GOAL, REG["Acceleration"][0], REG["Goal_Speed"][0], REG["Goal_Time"][0]}
    assert arm.grip and sim._get(SID, "Torque_Enable") == 1
    by = {x["id"]: x for x in res["calibration"]}
    assert (by[2]["range_min"], by[2]["range_max"]) == (900, 3100)


def test_calibration_functions_skip_what_they_are_told():
    sim = SimBus(realtime=False)
    sim.open()
    before = calib.read_calibration(sim)
    calib.set_middle(sim, skip=(6,))
    after = calib.read_calibration(sim)
    assert after[5] == before[5] and after[0] != before[0]


# ------------------------------------------------------------------------------ programs
def test_a_program_cannot_move_power_or_rehome_a_gripped_gripper():
    from server.program_bus import Session
    bus = ProgramBus(realtime=False)
    bus._set(SID, "Torque_Enable", 1)
    bus._set(SID, "Torque_Limit", 200)
    bus._set(SID, "Goal_Position", 1600)
    bus.hold(SID)
    bus.begin_program(Session())
    assert bus._get(SID, "Torque_Limit") == 200       # not "powered up" for the program
    for addr, data in ((TE, b"\x00"), (TE, b"\x80"), (GOAL, b"\x00\x0c"), (TL, b"\xe8\x03"),
                       (REG["Homing_Offset"][0], b"\x10\x00"), (REG["Min_Position_Limit"][0], b"\x00\x00")):
        bus._wire_store(SID, addr, data)
        bus._wire_store(1, addr, data)
    assert bus._get(SID, "Torque_Enable") == 1 and bus._get(SID, "Goal_Position") == 1600
    assert bus._get(SID, "Torque_Limit") == 200 and bus._get(SID, "Min_Position_Limit") != 0
    assert bus._get(1, "Torque_Limit") == 1000 and bus._get(1, "Goal_Position") == 0xC00
    bus.end_program()
    assert bus.held is None
    assert bus._get(SID, "Torque_Enable") == 1 and bus._get(SID, "Torque_Limit") == 200


def test_ungrip_while_a_program_drives_lets_go_on_the_bus():
    from server.program_bus import Session
    bus = ProgramBus(realtime=False)
    bus._set(SID, "Torque_Enable", 1)
    bus._set(SID, "Torque_Limit", 200)
    bus.hold(SID)
    bus.begin_program(Session())
    bus.release_held(SID)
    assert bus.held is None and bus._get(SID, "Torque_Limit") == bus._get(SID, "Max_Torque_Limit")
    bus._wire_store(SID, TE, b"\x00")
    assert bus._get(SID, "Torque_Enable") == 0        # the program has it now


# ------------------------------------------------------------------------------ through the app
def test_the_page_grips_and_the_rest_of_the_app_respects_it(tmp_path, monkeypatch):
    from server.tests.test_app_record import Rig
    rig = Rig(tmp_path, monkeypatch)
    arm = rig.arm

    async def flow():
        await rig.ready()                                 # armed, gripper 40 % open
        with pytest.raises(ArmError, match="true or false"):
            await rig.do(cmd="grip", on="yes")
        assert (await rig.do(cmd="grip", on=True)) == {"on": True}
        rig.run(2.0)
        assert rig.lab.state_frame()["grip"] == {"on": True, "effort_pct": 20}
        assert rig.lab.hello()["servo"]["grip_effort_pct"] == 20
        await rig.do(cmd="relax")
        await rig.do(cmd="jog", vel=[0, 0, 0, 0, 0, 1])   # gripper only: arms nothing
        rig.run(0.3)
        assert arm.state == "RELAXED" and arm.jog_vel == [0.0] * 6
        r = await rig.do(cmd="ik_target", xyz=[0.25, 0.0, 0.15], grip=100)
        assert r["pose"][5] != 100
        with pytest.raises(ArmError, match="Ungrip first"):
            await rig.do(cmd="motors_setup_begin", arm="follower", method="chain")
        assert rig.lab.close_arms() == [{"pair": "A", "status": "holding"}]
        assert (await rig.do(cmd="grip", on=False)) == {"on": False}
        rig.lab.broadcast_once()
        assert [m["msg"] for m in rig.c.events("grip")][-1] == "Let go"

    asyncio.run(flow())


def test_a_program_on_a_gripped_virtual_arm_cannot_let_go(tmp_path, monkeypatch):
    import time
    from server import app as app_mod
    from server.tests.test_virtual_port import Live, driver, frame, until, vbus
    monkeypatch.setattr(app_mod, "PROGRAM_BACK_S", 0.3)
    live = Live(tmp_path, monkeypatch)
    try:
        live.virtual()
        live.do(cmd="arm")
        live.do(cmd="grip", on=True)
        time.sleep(1.0)
        bus = vbus(live)
        s = live.open()
        d = driver(s)
        d.write(SID, TE, 0, 1)                            # relax it...
        d.sync_write(GOAL, 2, {SID: 3000, 1: 2400})       # ...open it
        d.write(SID, TL, 1000, 2)
        time.sleep(0.5)
        assert bus.mem[SID][TE] == 1 and bus._get(SID, "Torque_Limit") == 200
        assert bus._get(SID, "Goal_Position") != 3000
        assert bus._get(1, "Goal_Position") == 2400       # the rest is the program's
        d.close()
        until(lambda: frame(live)["state"] == "HOLDING")
        assert frame(live)["grip"]["on"] and bus._get(SID, "Torque_Limit") == 200
        s = live.open()                                   # Ungrip while a program has it
        live.do(cmd="grip", on=False)
        until(lambda: not frame(live)["grip"]["on"])     # (the next state frame)
        assert bus._get(SID, "Torque_Limit") == 500 and bus.held is None
        s.close()
    finally:
        live.close()


# ------------------------------------------------------------------------------ review fixes
def test_no_torque_answer_from_the_gripper_on_reconnect_keeps_the_grip_and_retries():
    sim, _, arm, _, _, run, _ = gripped()
    arm.relax()
    real = sim.read

    def silent_te(sid, addr, size):
        return None if (sid, addr) == (SID, TE) else real(sid, addr, size)
    sim.read = silent_te
    with pytest.raises(ArmError):
        arm.reconnect()
    assert arm.state == "FAULT" and arm.grip
    assert sim._get(SID, "Torque_Limit") == 200       # never 500 on a squeezing gripper
    sim.read = real
    arm.reconnect()
    assert arm.grip and arm.state == "RELAXED"


def test_ungrip_needs_a_connected_arm():
    sim, _, arm, _, _, run, _ = gripped()
    sim.fail = True
    run(0.1)
    assert arm.state == "FAULT"
    with pytest.raises(ArmError, match="Reconnect"):
        arm.set_grip(False)
    assert arm.grip


def test_a_grip_that_ended_by_itself_leaves_the_normal_limit():
    sim, _, arm, _, _, run, _ = gripped()
    sim.mem[SID][TE] = 0
    run(1.5)
    assert not arm.grip and sim._get(SID, "Torque_Limit") == NORMAL
    sim._set(SID, "Torque_Limit", 200)                # (a lost Ungrip write)
    arm.relax()
    arm.arm()
    assert sim._get(SID, "Torque_Limit") == NORMAL


def test_grip_on_a_relaxed_arm_never_opens_first():
    sim, _, arm, _, _, run, _ = ready(armed=False)
    sim.obstacle.pop(SID)
    sim.push(SID, arm.lim[G][0] + 5)                  # closed further than the soft range
    run(0.1)
    start = len(sim.write_log)
    arm.set_grip(True)
    first = writes(sim, start, GOAL)[0]
    assert first == arm.raw[G]


def test_a_program_taking_the_arm_finds_the_gripper_fully_closing_and_held():
    bus = ProgramBus(realtime=False)
    bus.open()
    arm = Arm(bus, CONFIG)
    arm.connect()
    arm.set_grip(True)                                # (relaxed arm: the gripper only)
    arm.detach(keep_grip=True)
    assert bus.held == SID and arm.grip
    assert bus._get(SID, "Goal_Position") == bus._get(SID, "Min_Position_Limit")   # closed end
    other = ProgramBus(realtime=False)
    plain = Arm(other, CONFIG)
    plain.connect()
    other.held = 3
    plain.detach(keep_grip=True)                     # not gripped: nothing is held
    assert other.held is None
