"""Arm controller tests against the SimBus (deterministic: fake clock, manual ticks)."""
import json
import time
from pathlib import Path

import pytest

from server.arm import Arm, ArmError, STEPS_PER_DEG
from server.feetech import REG
from server.sim import SimBus

CONFIG = json.loads((Path(__file__).resolve().parents[2] / "config.json").read_text())
GOAL_ADDR = REG["Goal_Position"][0]
TORQUE_ADDR = REG["Torque_Enable"][0]
SPEED_ADDR = REG["Goal_Speed"][0]


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class FakePlayer:
    """Moves joint 0 from start to +10 deg over 10 samples, gripper asked to close fully."""
    def __init__(self, keyframes, start_pose, speed_pct, grip_floor, **kw):
        self.kw = kw
        self.start = list(start_pose)
        self.n = 0
        self.args = (keyframes, speed_pct, grip_floor)

    def sample(self, dt):
        self.n += 1
        if self.n > 10:
            return None, 1.0
        p = list(self.start)
        p[0] = self.start[0] + self.n
        p[5] = 0.0
        return p, self.n / 10


@pytest.fixture
def rig():
    sim = SimBus(realtime=False)
    clock = Clock()
    arm = Arm(sim, CONFIG, clock=clock, player_factory=FakePlayer)
    arm.connect()

    def run(secs, dt=0.02, hb=True):
        for _ in range(int(round(secs / dt))):
            clock.t += dt
            sim.step(dt)
            if hb:   # like ws.js: heartbeat, plus the active jog re-sent with it
                arm.heartbeat()
                if any(arm.jog_vel):
                    arm.jog(arm.jog_vel)
            arm.tick()
    return sim, arm, clock, run


def goal_writes(sim, start=0):
    return [(i, w) for i, w in enumerate(sim.write_log[start:], start) if w[1] == GOAL_ADDR]


def assert_goals_in_soft_range(sim, arm):
    for _, (sid, _addr, val, _size) in goal_writes(sim):
        lo, hi = arm.soft_range(sid - 1)
        assert lo <= val <= hi, (sid, val, lo, hi)


# ------------------------------------------------------------------------------ connect
def test_connect_relaxed_and_config(rig):
    sim, arm, _, run = rig
    run(0.1)
    s = arm.snapshot()
    assert s["state"] == "RELAXED" and s["torque"] is False
    assert all(sim._get(i, "Torque_Enable") == 0 for i in range(1, 7))
    assert all(sim._get(i, "P_Coefficient") == 16 for i in range(1, 7))
    assert all(sim._get(i, "Return_Delay_Time") == 0 for i in range(1, 7))
    assert sim._get(6, "Max_Torque_Limit") == 500
    assert sim._get(6, "Protection_Current") == 250
    assert sim._get(6, "Overload_Torque") == 25
    assert all(sim._get(i, "Lock") == 1 for i in range(1, 7))
    assert sim.eeprom_violations == []
    j1 = s["joints"][0]
    assert (j1["offset"], j1["soft_min"], j1["soft_max"]) == (-1805, 649, 3172)
    assert j1["pos"] == pytest.approx((1963 - (569 + 3253) / 2) / STEPS_PER_DEG, abs=0.01)
    oor = [j["id"] for j in s["joints"] if j["out_of_range"]]
    # elbow is only 15 ticks past its max: inside the slack, so no badge; shoulder is 531 past
    assert oor == [2]
    assert s["joints"][1]["warn"] == "range"
    assert not goal_writes(sim)   # nothing commanded while relaxed


def test_connect_with_torque_already_on_holds(rig):
    sim, arm, _, run = rig
    for i in range(1, 7):
        sim.mem[i][TORQUE_ADDR] = 1
    arm.reconnect()
    assert arm.state == "HOLDING"
    assert_goals_in_soft_range(sim, arm)
    run(1.0)
    assert arm.state == "HOLDING"


# ------------------------------------------------------------------------------ re-arm
def test_arm_out_of_range_arms_without_confirm(rig):
    """ARM never asks any more: out-of-range joints are eased back in, torque goes on."""
    sim, arm, _, run = rig
    run(0.1)
    res = arm.arm(confirm=False)
    assert res["needs_confirm"] is False
    assert [m["joint"] for m in res["moves"]] == [1, 2]
    m2 = res["moves"][0]
    assert m2["to"] > m2["from"]        # shoulder lift comes up into range
    assert arm.state == "HOLDING"
    assert all(sim._get(i, "Torque_Enable") == 1 for i in range(1, 7))
    assert arm.snapshot()["rearm_preview"] is None
    assert_goals_in_soft_range(sim, arm)


def test_rearm_confirm_goal_before_torque_and_slow(rig):
    sim, arm, _, run = rig
    run(0.1)
    mark = len(sim.write_log)
    res = arm.arm(confirm=True)
    assert res["needs_confirm"] is False and len(res["moves"]) == 2
    log = sim.write_log[mark:]
    slow = round(CONFIG["rearm_speed_dps"] * STEPS_PER_DEG)
    for sid in range(1, 7):
        i_goal = next(i for i, w in enumerate(log) if w[0] == sid and w[1] == GOAL_ADDR)
        i_speed = next(i for i, w in enumerate(log) if w[0] == sid and w[1] == SPEED_ADDR)
        i_torque = next(i for i, w in enumerate(log) if w[0] == sid and w[1] == TORQUE_ADDR)
        assert i_speed < i_torque and i_goal < i_torque
        assert log[i_speed][2] == slow
        assert log[i_torque][2] == 1
        lo, hi = arm.soft_range(sid - 1)
        assert lo <= log[i_goal][2] <= hi
    # id 2 sits at 843, goal is its soft_min; it must glide there at ~rearm speed
    lo2 = arm.soft_range(1)[0]
    assert log[next(i for i, w in enumerate(log) if w[0] == 2 and w[1] == GOAL_ADDR)][2] == lo2
    run(0.4)
    moved = arm.raw[1] - 843
    assert 0 < moved <= slow * 0.4 + 5
    assert arm.snapshot()["rearming"] is True
    run(40)
    s = arm.snapshot()
    assert s["state"] == "HOLDING" and s["torque"] is True and s["rearming"] is False
    assert not any(j["out_of_range"] for j in s["joints"])
    assert sim._get(2, "Goal_Speed") == 0       # normal speed restored after settling
    assert_goals_in_soft_range(sim, arm)


def test_arm_without_out_of_range_needs_no_confirm(rig):
    sim, arm, _, run = rig
    sim.push(2, 2000)
    sim.push(3, 2000)
    run(0.1)
    res = arm.arm(confirm=False)
    assert res == {"needs_confirm": False, "moves": []}
    assert arm.state == "HOLDING"


# ------------------------------------------------------------------------------ clamping
def test_set_target_is_clamped(rig):
    sim, arm, _, run = rig
    arm.arm(confirm=True)
    run(40)
    arm.set_target([500, -500, 500, None, 9999, 150])
    run(10)
    assert_goals_in_soft_range(sim, arm)
    for k in (0, 1, 2, 4, 5):
        lo, hi = arm.soft_range(k)
        assert arm.goal_sent[k] in (lo, hi)
    assert arm.state == "HOLDING"


def test_set_target_respects_speed_limit(rig):
    sim, arm, _, run = rig
    sim.push(2, 2200)
    sim.push(3, 2000)
    run(0.1)
    arm.arm()
    run(2)
    arm.set_speed(50)
    before = arm.cmd[0]
    arm.set_target([90, None, None, None, None, None])
    run(0.5)
    step = arm.cmd[0] - before
    assert step == pytest.approx(0.5 * 0.5 * CONFIG["max_joint_speed_dps"] * STEPS_PER_DEG, rel=0.05)
    assert arm.state == "MOVING"


def test_jog_stops_at_soft_limit_with_event(rig):
    sim, arm, _, run = rig
    arm.arm(confirm=True)
    run(40)
    arm.drain_events()
    arm.set_speed(100)
    arm.jog([1, 0, 0, 0, 0, 0])
    run(40)
    lo, hi = arm.soft_range(0)
    assert arm.goal_sent[0] == hi
    assert any(e["kind"] == "limit" for e in arm.drain_events())
    assert_goals_in_soft_range(sim, arm)


def test_motion_commands_auto_arm_when_relaxed(rig):
    sim, arm, _, run = rig
    run(0.1)
    arm.set_target([0] * 6)
    assert arm.torque_on and arm.state == "MOVING"
    assert_goals_in_soft_range(sim, arm)
    arm.relax()
    run(0.1)
    arm.play([{"pose": [0] * 5, "grip": 50, "t": 1}], "x")
    assert arm.state == "PLAYING"
    arm.relax()
    assert arm.ensure_armed() is True and arm.state == "HOLDING"
    assert arm.ensure_armed() is False


def test_motion_refused_while_calibrating(rig):
    sim, arm, _, run = rig
    arm.set_calibrating(True)
    with pytest.raises(ArmError):
        arm.set_target([0] * 6)
    with pytest.raises(ArmError):
        arm.ensure_armed()
    arm.set_calibrating(False)


def test_hot_motor_does_not_stop_anything(rig):
    """Over-temperature handling was removed (the servo firmware has its own cutoff)."""
    sim, arm, _, run = rig
    sim.temp_override[1] = 75
    run(0.06)
    arm.play([{"pose": [0] * 5, "grip": 50, "t": 1}], "x")
    assert arm.torque_on and arm.state == "PLAYING"
    s = arm.snapshot()
    assert s["alerts"] == [] and "over_temp" not in s
    assert s["joints"][0]["temp"] == 75 and s["joints"][0]["warn"] != "temp"


# ------------------------------------------------------------------------------ watchdogs
def test_jog_watchdog_stops_jog_quietly(rig):
    sim, arm, _, run = rig
    arm.arm(confirm=True)
    run(40)
    arm.drain_events()
    arm.jog([0.5, 0, 0, 0, 0, 0])
    run(0.5, hb=True)
    assert arm.state == "MOVING"
    run(0.5, hb=False)
    s = arm.snapshot()
    assert s["state"] == "HOLDING"
    assert arm.jog_vel == [0.0] * 6
    assert s["alerts"] == []                                     # no banner
    assert not any(e["kind"] == "freeze" for e in arm.drain_events())   # no toast
    held = arm.goal_sent[0]
    run(1.0, hb=False)
    assert arm.goal_sent[0] == held          # really stopped


def test_load_does_not_freeze_by_default(rig):
    sim, arm, _, run = rig
    assert CONFIG.get("load_autofreeze") is False
    arm.arm(confirm=True)
    run(40)
    arm.jog([0, 0, 0, 0.3, 0, 0])
    sim.load_override[4] = 80.0
    run(2.0)
    s = arm.snapshot()
    assert s["state"] == "MOVING" and s["alerts"] == []
    assert s["joints"][3]["warn"] == "load"      # still shown as a warning colour


def test_load_auto_freeze_when_enabled(rig):
    sim, arm, _, run = rig
    arm.cfg = {**CONFIG, "load_autofreeze": True}
    arm.arm(confirm=True)
    run(40)
    arm.jog([0, 0, 0, 0.3, 0, 0])
    sim.load_override[4] = 80.0
    run(1.0)
    assert arm.state == "MOVING"             # not yet: needs load_crit_secs
    run(0.7)
    s = arm.snapshot()
    assert s["state"] == "HOLDING"
    assert arm.jog_vel == [0.0] * 6
    assert any("overloaded" in a for a in s["alerts"])
    assert s["joints"][3]["warn"] == "load"


def test_relax_uses_damping_with_readback(rig):
    sim, arm, _, run = rig
    arm.arm(confirm=True)
    run(1)
    arm.relax()
    assert all(sim._get(i, "Torque_Enable") == 2 for i in range(1, 7))
    assert arm.snapshot()["state"] == "RELAXED"
    # firmware without damping: read-back fails -> fall back to 0
    sim.damping_supported = False
    arm.arm(confirm=True)
    arm.relax()
    assert all(sim._get(i, "Torque_Enable") == 0 for i in range(1, 7))


def test_relaxed_follows_hand_and_writes_no_goals(rig):
    sim, arm, _, run = rig
    arm.teach_start()
    mark = len(sim.write_log)
    sim.push(1, 2500)
    run(0.1)
    assert arm.raw[0] == 2500
    assert arm.state == "TEACH"
    assert arm.pose()[0] == pytest.approx((2500 - 1911) / STEPS_PER_DEG, abs=0.01)
    assert not goal_writes(sim, mark)


def test_freeze_holds_present(rig):
    sim, arm, _, run = rig
    arm.arm(confirm=True)
    run(40)
    arm.set_target([30, None, None, None, None, None])
    run(0.2)
    arm.freeze()
    assert arm.state == "HOLDING"
    assert arm.goal_sent[0] == arm.raw[0]


# ------------------------------------------------------------------------------ playback
def test_play_uses_player_and_grip_floor(rig):
    sim, arm, _, run = rig
    arm.arm(confirm=True)
    run(40)
    arm.drain_events()
    arm.set_speed(100)    # FakePlayer steps 50 deg/s; at 100 % that's under the rate cap
    start = arm.to_user(0, arm.cmd[0])
    arm.play([{"pose": [0] * 5, "grip": 0, "t": 1}], "wave")
    assert isinstance(arm.player, FakePlayer)
    assert arm.player.args[2] == CONFIG["gripper_min_pct_tricks"]
    run(0.1)
    s = arm.snapshot()
    assert s["state"] == "PLAYING" and s["playing"]["name"] == "wave"
    run(1.0)
    assert arm.state == "HOLDING"
    assert arm.to_user(0, arm.cmd[0]) == pytest.approx(start + 10, abs=0.05)
    # gripper asked for 0 % but never commanded below the trick floor
    floor_raw = arm.to_raw(5, CONFIG["gripper_min_pct_tricks"])
    assert arm.cmd[5] >= floor_raw - 1e-6
    assert any(e["kind"] == "trick_done" for e in arm.drain_events())


def test_play_keeps_going_without_heartbeat(rig):
    """A hidden tab (no heartbeat) no longer stops a running trick."""
    sim, arm, _, run = rig
    arm.arm(confirm=True)
    run(40)
    arm._player_factory = None    # real tricks.Player
    arm.play([{"pose": [0] * 5, "grip": 50, "t": 3}], "wave")
    run(1.0, hb=False)
    assert arm.state == "PLAYING" and arm.player is not None
    run(10, hb=False)
    assert arm.state == "HOLDING"
    assert any(e["kind"] == "trick_done" for e in arm.drain_events())


# ------------------------------------------------------------------------------ fault / exclusive
def test_serial_failure_faults_and_reconnect_recovers(rig):
    sim, arm, _, run = rig
    arm.arm(confirm=True)
    run(1)
    sim.fail = True
    run(0.1)
    s = arm.snapshot()
    assert s["state"] == "FAULT" and s["fault"]
    sim.fail = False
    arm.reconnect()
    assert arm.state == "HOLDING"            # torque was still on in the servos: hold, don't drop
    arm.relax()
    arm.reconnect()
    assert arm.state == "RELAXED"


def test_servos_silent_faults(rig):
    sim, arm, _, run = rig
    sim.offline = {1, 2, 3, 4, 5, 6}
    run(1.0)
    assert arm.state == "FAULT"


def test_run_exclusive_and_calibrating(rig):
    sim, arm, _, run = rig
    arm.set_calibrating(True)
    assert arm.state == "CALIBRATING"
    with pytest.raises(ArmError):
        arm.arm(confirm=True)
    assert arm.run_exclusive(lambda bus: bus.read(1, 56, 2)) == arm.raw[0]
    arm.set_calibrating(False)
    assert arm.state == "RELAXED"


# ------------------------------------------------------------------------------ never 128
def test_never_writes_128(rig):
    sim, arm, _, run = rig
    calls = []
    orig_w, orig_sw = sim.write, sim.sync_write

    def spy_w(sid, addr, value, size):
        calls.append((addr, value, size))
        return orig_w(sid, addr, value, size)

    def spy_sw(addr, size, values):
        for v in values.values():
            calls.append((addr, v, size))
        return orig_sw(addr, size, values)
    sim.write, sim.sync_write = spy_w, spy_sw
    arm.arm(confirm=False)
    arm.arm(confirm=True)
    run(3)
    arm.jog([1, -1, 1, -1, 1, -1])
    run(2)
    arm.freeze()
    arm.relax()
    arm.teach_start()
    arm.arm(confirm=True)
    arm.reconnect()
    arm.stop(relax=True)
    torque_vals = {v for a, v, s in calls if a <= TORQUE_ADDR < a + s}
    assert torque_vals and torque_vals <= {0, 1, 2}
    assert all(w[2] != 128 for w in sim.write_log if w[1] == TORQUE_ADDR)
    with pytest.raises(ValueError):
        sim.write(1, TORQUE_ADDR, 128, 1)
    with pytest.raises(ValueError):
        sim.sync_write(TORQUE_ADDR, 1, {1: 128})


# ------------------------------------------------------------------------------ threaded
def test_threaded_loop_smoke():
    sim = SimBus(realtime=True)
    arm = Arm(sim, CONFIG, player_factory=FakePlayer)
    arm.start()
    try:
        deadline = time.monotonic() + 3
        while arm.snapshot()["state"] != "RELAXED" and time.monotonic() < deadline:
            time.sleep(0.02)
        assert arm.snapshot()["state"] == "RELAXED"
        assert arm.arm(confirm=False)["needs_confirm"] is False
        arm.heartbeat()
        time.sleep(0.2)
        assert arm.snapshot()["state"] == "HOLDING"
        assert arm.snapshot()["t"] > 0
        arm.freeze()
    finally:
        arm.stop()
    assert not sim.is_open


# ------------------------------------------------------------------------------ review fixes
def test_playback_respects_speed_slider():
    sim = SimBus(realtime=False)
    clock = Clock()
    arm = Arm(sim, CONFIG, clock=clock)           # real tricks.Player
    arm.connect()
    arm.arm(confirm=True)
    for _ in range(2000):
        clock.t += 0.02; sim.step(0.02); arm.heartbeat(); arm.tick()
    arm.set_speed(10)
    arm.play([{"pose": [-75, None, None, None, None], "grip": None, "t": 1},
              {"pose": [75, None, None, None, None], "grip": None, "t": 0.2}], "teach")
    peak, prev = 0.0, arm.cmd[0]
    for _ in range(int(120 / 0.02)):
        clock.t += 0.02; sim.step(0.02); arm.heartbeat(); arm.tick()
        peak = max(peak, abs(arm.cmd[0] - prev) / 0.02 / STEPS_PER_DEG)
        prev = arm.cmd[0]
        if arm.state != "PLAYING":
            break
    limit = CONFIG["max_joint_speed_dps"] * 0.10
    assert arm.state == "HOLDING"
    assert peak <= limit * 1.1 + 1e-6, peak


def test_one_silent_servo_goes_stale_then_faults(rig):
    sim, arm, _, run = rig
    arm.arm(confirm=True)
    run(40)
    arm.set_target([None, None, 30, None, None, None])
    sim.offline = {3}
    run(0.08)
    s = arm.snapshot()
    assert s["joints"][2]["raw"] is None and s["joints"][2]["warn"] == "comm"
    assert s["state"] != "FAULT"
    run(0.4)
    s = arm.snapshot()
    assert s["state"] == "FAULT" and "3" in s["fault"]


def test_one_silent_servo_faults_when_relaxed(rig):
    sim, arm, _, run = rig
    sim.offline = {5, 6}
    run(0.5)
    assert arm.state == "FAULT"


def test_jog_watchdog_ignores_other_clients_heartbeat(rig):
    sim, arm, clock, run = rig
    arm.arm(confirm=True)
    run(40)
    arm.jog([0.5, 0, 0, 0, 0, 0])
    run(0.2)
    assert arm.state == "MOVING"
    # the jogging tab stalls; another tab keeps sending plain heartbeats
    for _ in range(25):
        clock.t += 0.02
        sim.step(0.02)
        arm.heartbeat()
        arm.tick()
    assert arm.state == "HOLDING" and arm.jog_vel == [0.0] * 6


def test_open_limits_do_not_refuse_arm(rig):
    """Invariant 9 was removed: open limits (0..4095) no longer block ARM."""
    sim, arm, _, run = rig
    sim._set(2, "Lock", 0)
    sim._set(2, "Min_Position_Limit", 0)
    sim._set(2, "Max_Position_Limit", 4095)
    sim._set(2, "Lock", 1)
    arm.reconnect()
    arm.arm(confirm=True)
    assert arm.state == "HOLDING"


def test_arm_failure_falls_back_to_relax_not_limp(rig):
    sim, arm, _, run = rig
    arm.relax()                                   # resting on damping
    orig = sim.write

    def flaky(sid, addr, value, size):            # servo 4 never acks torque-on
        if sid == 4 and addr == TORQUE_ADDR and value == 1:
            return False
        return orig(sid, addr, value, size)
    sim.write = flaky
    with pytest.raises(ArmError):
        arm.arm(confirm=True)
    assert arm.state == "RELAXED"
    assert all(sim._get(i, "Torque_Enable") == 2 for i in range(1, 7))


def test_out_of_range_badge_has_slack(rig):
    sim, arm, _, run = rig
    run(0.1)
    mn, mx = arm.lim[0]
    slack = max(50, 0.05 * (mx - mn))
    assert arm.range_ok(0, mn) and arm.range_ok(0, mx)          # resting at the end stop: fine
    assert arm.range_ok(0, mx + slack - 1)
    assert not arm.range_ok(0, mx + slack + 5)
    assert arm.range_ok(4, 0) and arm.range_ok(4, 4095)         # wrist roll is full-turn
