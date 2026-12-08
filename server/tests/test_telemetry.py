"""Telemetry the Maths tab relies on: joint speed, signed motor current, the servo settings in
hello, and the simulator's holding load (PROTOCOL.md "Maths tab")."""
import pytest

from server.arm import GRIPPER, STEPS_PER_DEG
from server.feetech import SIGN_BITS
from server.sim import SimBus
from server.tests.test_app_leader import make_lab
from server.tests.test_arm import CONFIG, rig  # noqa: F401  (rig is a fixture)


def joints(arm):
    return arm.snapshot()["joints"]


def hold_at(arm, run, pose, secs=6.0):
    arm.set_target(list(pose))
    run(secs)
    assert arm.snapshot()["state"] == "HOLDING"


# ---------------------------------------------------------------- joint speed
def test_vel_is_deg_per_s_and_follows_the_direction_of_pos(rig):
    sim, arm, clock, run = rig
    hold_at(arm, run, [0, 0, 0, 0, 0, 50])
    assert [j["vel"] for j in joints(arm)] == [0.0] * 6
    arm.set_speed(20)
    arm.set_target([40, None, None, None, None, None])
    run(0.2)
    p0 = joints(arm)[0]["pos"]
    run(0.1)
    j = joints(arm)[0]
    assert j["vel"] > 20
    assert j["vel"] == pytest.approx(sim._vel[1] / STEPS_PER_DEG, abs=0.06)
    assert (j["pos"] - p0) / 0.1 == pytest.approx(j["vel"], rel=0.15)


def test_gripper_vel_is_percent_per_s(rig):
    sim, arm, clock, run = rig
    hold_at(arm, run, [0, 0, 0, 0, 0, 20])
    arm.set_target([None, None, None, None, None, 90])
    run(0.2)
    p0 = joints(arm)[GRIPPER]["pos"]
    run(0.1)
    j = joints(arm)[GRIPPER]
    assert (j["pos"] - p0) / 0.1 == pytest.approx(j["vel"], rel=0.15)


def test_vel_is_null_for_a_silent_servo(rig):
    sim, arm, clock, run = rig
    run(0.1)
    sim.offline.add(3)
    run(0.1)
    assert joints(arm)[2]["raw"] is None and joints(arm)[2]["vel"] is None
    assert joints(arm)[1]["vel"] is not None


# ---------------------------------------------------------------- current
def test_reverse_current_is_negative_not_hundreds_of_amps(rig, monkeypatch):
    sim, arm, clock, run = rig
    real = sim.sync_read_bytes

    def reverse(ids, addr, size):
        out = {}
        for sid, b in real(ids, addr, size).items():
            b = bytearray(b)
            b[13], b[14] = 100, 0x80            # 100 units with the sign bit (15) set
            out[sid] = bytes(b)
        return out
    monkeypatch.setattr(sim, "sync_read_bytes", reverse)
    run(0.04)
    assert SIGN_BITS["Present_Current"] == 15
    assert [j["current_ma"] for j in joints(arm)] == [-650] * 6


# ---------------------------------------------------------------- servo settings in hello
def test_servo_info_lists_what_armlab_writes(rig):
    sim, arm, clock, run = rig
    info = arm.servo_info()
    assert info["eeprom"]["P_Coefficient"] == 16 and info["eeprom"]["D_Coefficient"] == 32
    assert info["gripper"]["Max_Torque_Limit"] == 500
    assert info["accel"] == CONFIG["servo_accel"]
    info["eeprom"]["P_Coefficient"] = 99        # a copy: the caller cannot change the real settings
    assert arm.servo_info()["eeprom"]["P_Coefficient"] == 16


def test_hello_carries_servo_info(tmp_path, monkeypatch):
    lab, arm, *_ = make_lab(tmp_path, monkeypatch)
    assert lab.hello()["servo"] == arm.servo_info()


# ---------------------------------------------------------------- simulator: holding load
# Torque the model needs at these poses (N.m, joints 2-4); the same numbers are checked against
# the URDF in kinematics.test.mjs.
HOLD = {
    (0, 0, 0): (-0.5382, -0.4523, -0.1168),
    (-15, 15, 0): (-0.4312, -0.4523, -0.1168),
    (70, -70, -5): (-0.8587, -0.4515, -0.1160),
}


@pytest.mark.parametrize("q,tau", HOLD.items())
def test_sim_holding_load_matches_the_arm_model(rig, q, tau):
    sim, arm, clock, run = rig
    hold_at(arm, run, [0, *q, 0, 30])
    js = joints(arm)
    for k, t in zip((1, 2, 3), tau):
        assert js[k]["load"] == pytest.approx(t / 2.942 * 100, abs=0.6)
        assert js[k]["current_ma"] / 1000 * 1.079 == pytest.approx(abs(t), abs=0.02)
    assert js[0]["load"] == 0 and js[4]["load"] == 0      # nothing to hold about these axes


def test_sim_limp_arm_and_leader_carry_no_load(rig):
    sim, arm, clock, run = rig
    hold_at(arm, run, [0, 0, 0, 0, 0, 30])
    arm.relax()
    run(0.2)
    assert [j["load"] for j in joints(arm)] == [0] * 6
    leader = SimBus(realtime=False, volt=5.0)
    leader.step(0.02)
    assert not leader._hold


def test_sim_load_override_still_wins(rig):
    sim, arm, clock, run = rig
    hold_at(arm, run, [0, 0, 0, 0, 0, 30])
    sim.load_override[2] = 60.0
    run(0.1)
    assert joints(arm)[1]["load"] == 60.0


def test_sim_fast_moves_never_reach_the_load_warning(rig):
    sim, arm, clock, run = rig
    arm.set_speed(100)
    worst = 0.0
    for i in range(12):
        s = 1 if i % 2 else -1
        arm.set_target([60 * s, 70 * s, -90 * s, 60 * s, 90 * s, 50 + 40 * s])
        for _ in range(10):
            run(0.06)
            js = joints(arm)
            worst = max(worst, *(abs(j["load"]) for j in js))
            assert all(j["warn"] != "load" for j in js)
    assert 20 < worst <= 45
