"""TELEOP (leader drives), recording and linear playback (PROTOCOL.md "Leader arm")."""
import copy
import json
from pathlib import Path

import pytest

from server.arm import Arm, ArmError, STEPS_PER_DEG
from server.feetech import REG
from server.leader import Leader
from server.sim import LEADER_SEED, SimBus
from server.tricks import Player, validate_trick

CONFIG = json.loads((Path(__file__).resolve().parents[2] / "config.json").read_text())
GOAL_ADDR = REG["Goal_Position"][0]


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def make_rig(cfg=None):
    cfg = cfg or CONFIG
    fbus = SimBus(realtime=False)
    lbus = SimBus(port="SIM-LEADER", realtime=False, seed=LEADER_SEED)
    clock = Clock()
    arm = Arm(fbus, cfg, clock=clock)
    ld = Leader(lbus, cfg, clock=clock)
    arm.connect()
    ld.connect()
    state = {"leader_on": True}

    def run(secs, dt=0.02):
        for _ in range(int(round(secs / dt))):
            clock.t += dt
            fbus.step(dt)
            lbus.step(dt)
            if state["leader_on"]:
                ld.tick()
            arm.tick()
    return fbus, lbus, arm, ld, clock, run, state


@pytest.fixture
def rig():
    return make_rig()


def lraw(ld, k, user):
    """Leader raw ticks for a user value on joint k."""
    mn, mx = ld.lim[k]
    if k == 5:
        return int(round(mn + user / 100 * (mx - mn)))
    return int(round(user * STEPS_PER_DEG + (mn + mx) / 2))


def goal_writes(sim, start=0):
    return [w for w in sim.write_log[start:] if w[1] == GOAL_ADDR]


def test_teleop_start_arms_catches_up_slowly_then_follows(rig):
    fbus, lbus, arm, ld, clock, run, _ = rig
    run(0.1)
    r = arm.teleop_start(ld)
    assert r == {"phase": "catchup", "armed": True}
    s = arm.snapshot()
    assert s["state"] == "TELEOP" and s["teleop"]["phase"] == "catchup" and arm.torque_on
    # catch-up never faster than rearm_speed_dps
    rearm = CONFIG["rearm_speed_dps"] * STEPS_PER_DEG
    prev = list(arm.cmd)
    for _ in range(20):
        run(0.02)
        for k in range(5):     # (a joint back in range: its command may drop back towards it)
            away = abs(arm.cmd[k] - arm.raw[k]) - abs(prev[k] - arm.raw[k])
            assert away <= rearm * 0.02 + 1e-6
        prev = list(arm.cmd)
    run(4.0)
    s = arm.snapshot()
    assert s["teleop"]["phase"] == "follow"
    # follower is near the leader's pose
    lp = ld.frame()[0]
    for k in range(5):
        assert abs(arm.to_user(k, arm.cmd[k]) - arm.to_user(k, arm.clamp_raw(k, arm.to_raw(k, lp[k])))) < 0.5
    # follow: move the leader, the follower copies (at most max speed)
    lbus.push(1, lraw(ld, 0, 20.0))
    run(0.02)
    maxr = CONFIG["max_joint_speed_dps"] * STEPS_PER_DEG
    c0 = arm.cmd[0]
    run(0.02)
    assert abs(arm.cmd[0] - c0) <= maxr * 0.02 + 1e-6
    run(0.5)
    assert arm.to_user(0, arm.cmd[0]) == pytest.approx(20.0, abs=0.2)
    assert arm.snapshot()["teleop"]["err_deg"] is not None


def test_teleop_targets_clamped_to_soft_range(rig):
    fbus, lbus, arm, ld, clock, run, _ = rig
    arm.teleop_start(ld)
    run(4.0)
    mn, mx = ld.lim[1]
    lbus.push(2, mn + 5)          # leader at its hard end -> beyond the follower soft range
    start = len(fbus.write_log)
    run(2.0)
    lo, hi = arm.soft_range(1)
    assert arm.cmd[1] == pytest.approx(lo)
    for sid, _a, val, _s in goal_writes(fbus, start):
        lo_k, hi_k = arm.soft_range(sid - 1)
        assert lo_k <= val <= hi_k


def test_leader_map_scale_and_offset():
    cfg = copy.deepcopy(CONFIG)
    cfg["leader_map"][0] = {"scale": -1, "offset": 5}
    fbus, lbus, arm, ld, clock, run, _ = make_rig(cfg)
    lbus.push(1, lraw(ld, 0, 10.0))
    run(0.05)
    assert ld.snapshot()["joints"][0]["mapped"] == pytest.approx(-5.0, abs=0.1)
    arm.teleop_start(ld)
    run(4.0)
    assert arm.to_user(0, arm.cmd[0]) == pytest.approx(-5.0, abs=0.2)


def test_stale_leader_holds_then_catches_up_again(rig):
    fbus, lbus, arm, ld, clock, run, st = rig
    arm.teleop_start(ld)
    run(4.0)
    assert arm.snapshot()["teleop"]["phase"] == "follow"
    st["leader_on"] = False             # leader thread stalls: frames age
    lbus.push(1, lraw(ld, 0, 30.0))     # (not read)
    held = list(arm.cmd)
    run(0.5)
    s = arm.snapshot()
    assert s["state"] == "TELEOP" and s["teleop"]["stale"] is True and s["teleop"]["err_deg"] is None
    assert arm.cmd == held
    assert s["teleop"]["phase"] == "catchup"     # stale >= stale_ms -> catch up again
    st["leader_on"] = True
    run(0.04)
    assert arm.snapshot()["teleop"]["stale"] is False
    # catch-up speed, not a jump to 30 deg
    assert abs(arm.cmd[0] - held[0]) <= CONFIG["rearm_speed_dps"] * STEPS_PER_DEG * 0.06 + 1
    run(2.0)
    assert arm.to_user(0, arm.cmd[0]) == pytest.approx(30.0, abs=0.5)


def test_leader_fault_does_not_end_teleop(rig):
    fbus, lbus, arm, ld, clock, run, _ = rig
    arm.teleop_start(ld)
    run(1.0)
    lbus.fail = True
    run(0.5)
    assert ld.state == "FAULT" and arm.snapshot()["state"] == "TELEOP"
    assert arm.snapshot()["teleop"]["stale"] is True
    lbus.fail = False
    run(2.5)
    assert ld.state == "LIVE" and arm.snapshot()["teleop"]["stale"] is False


@pytest.mark.parametrize("how,reason,state", [
    ("freeze", "freeze", "HOLDING"), ("relax", "relax", "RELAXED"), ("stop", "stop", "HOLDING"),
    ("teleop_stop", "stop", "HOLDING"), ("teach", "relax", "TEACH"),
    ("calibrate", "calibrate", "CALIBRATING"), ("target", "move", "MOVING"),
    ("jog", "move", "MOVING"), ("fault", "fault", "FAULT"),
])
def test_teleop_ends(rig, how, reason, state):
    fbus, lbus, arm, ld, clock, run, _ = rig
    arm.teleop_start(ld)
    run(0.2)
    arm.drain_events()
    if how == "freeze":
        arm.freeze()
    elif how == "relax":
        arm.relax()
    elif how == "stop":
        arm.stop_play()
    elif how == "teleop_stop":
        arm.teleop_stop()
    elif how == "teach":
        arm.teach_start()
    elif how == "calibrate":
        arm.set_calibrating(True)
    elif how == "target":
        arm.set_target([10, None, None, None, None, None])
    elif how == "jog":
        arm.jog([0.5, 0, 0, 0, 0, 0])
        arm.tick()
    elif how == "fault":
        fbus.fail = True
        arm.tick()
    s = arm.snapshot()
    assert s["state"] == state and s["teleop"] is None
    ev = [e for e in arm.drain_events() if e["kind"] == "teleop"]
    assert ev and ev[0]["data"] == {"active": False, "reason": reason}


def test_teleop_refusals(rig):
    fbus, lbus, arm, ld, clock, run, _ = rig
    with pytest.raises(ArmError):
        arm.teleop_start(None)
    ld.set_calibrating(True)
    with pytest.raises(ArmError):
        arm.teleop_start(ld)
    ld.set_calibrating(False)
    arm.set_calibrating(True)
    with pytest.raises(ArmError):
        arm.teleop_start(ld)
    arm.set_calibrating(False)
    assert arm.teleop_start(ld)["phase"] == "catchup"
    assert arm.teleop_start(ld) == {"phase": "catchup", "armed": False}   # no-op
    assert arm.teleop_stop() == {} and arm.teleop_stop() == {}


def test_record_requires_teleop_and_returns_linear_keyframes(rig):
    fbus, lbus, arm, ld, clock, run, _ = rig
    with pytest.raises(ArmError):
        arm.record_start()
    with pytest.raises(ArmError):
        arm.record_stop()
    arm.teleop_start(ld)
    run(4.0)
    arm.record_start()
    for k, v in enumerate((10, 20, 30, 20, 10)):
        lbus.push(1, lraw(ld, 0, v))
        run(0.4)
    s = arm.snapshot()["teleop"]
    assert s["recording"] and s["frames"] == pytest.approx(20, abs=1)
    assert s["rec_s"] == pytest.approx(2.0, abs=0.15)
    arm.teleop_stop()                     # buffer kept after teleop ends
    rec = arm.record_stop()
    assert rec["interp"] == "linear" and rec["frames"] == len(rec["keyframes"])
    assert rec["frames"] == pytest.approx(20, abs=1)
    assert all(kf["t"] == 0.1 and len(kf["pose"]) == 5 for kf in rec["keyframes"])
    assert rec["duration"] == round(rec["frames"] * 0.1, 2)
    assert max(kf["pose"][0] for kf in rec["keyframes"]) > 25
    # it is a valid trick and plays back on the follower with linear interpolation
    t = validate_trick({"name": "rec", "keyframes": rec["keyframes"], "interp": rec["interp"],
                        "source": "leader"})
    assert t["interp"] == "linear" and t["source"] == "leader"
    arm.play(t["keyframes"], "rec", interp="linear")
    assert arm.player.interp == "linear"
    run(rec["duration"] + 2.0)
    s = arm.snapshot()
    assert s["state"] == "HOLDING"
    assert arm.to_user(0, arm.cmd[0]) == pytest.approx(rec["keyframes"][-1]["pose"][0], abs=0.5)


def test_recording_full_stops_by_itself(rig, monkeypatch):
    import server.arm as arm_mod
    monkeypatch.setattr(arm_mod, "MAX_REC_FRAMES", 5)
    fbus, lbus, arm, ld, clock, run, _ = rig
    arm.teleop_start(ld)
    run(4.0)                              # catch-up done: only following is recorded
    assert arm.tele_phase == "follow"
    arm.record_start()
    arm.drain_events()
    run(1.0)
    assert not arm.recording and len(arm.rec_buf) == 5 and arm.snapshot()["state"] == "TELEOP"
    ev = [e for e in arm.drain_events() if e["kind"] == "teleop"]
    assert ev and ev[0]["data"] == {"active": True, "reason": "full"}


def test_arm_never_touches_leader_bus(rig):
    fbus, lbus, arm, ld, clock, run, _ = rig
    n = len(lbus.write_log)
    arm.teleop_start(ld)
    run(3.0)
    arm.record_start()
    run(1.0)
    arm.record_stop()
    arm.freeze()
    run(0.2)
    new = lbus.write_log[n:]
    assert new == []
    assert all((a, v) == (REG["Torque_Enable"][0], 0) for _s, a, v, _z in lbus.write_log)


def test_catchup_glide_is_not_recorded(rig):
    """Record from HOLDING: the slow glide toward the leader is not part of the take."""
    fbus, lbus, arm, ld, clock, run, _ = rig
    arm.teleop_start(ld)
    arm.record_start()
    assert arm.tele_phase == "catchup"
    while arm.tele_phase == "catchup":
        assert arm.recording and arm.rec_buf == []
        run(0.02)
    run(0.5)
    assert 4 <= len(arm.rec_buf) <= 6 and arm.snapshot()["teleop"]["recording"]


# ------------------------------------------------------------------ Player linear interp
def test_player_linear_interp_and_speed_bound():
    start = [0, 0, 0, 0, 0, 30]
    kfs = [{"pose": [0, 0, 0, 0, 0], "grip": 30, "t": 0.5},
           {"pose": [10, 0, 0, 0, 0], "grip": 30, "t": 1.0}]
    lin = Player(kfs, start, 100, 0, interp="linear")
    cos = Player(kfs, start, 100, 0)
    seg1 = lin._ends[0]
    assert lin.pose_at(seg1 + 0.25)[0] == pytest.approx(2.5)
    assert cos.pose_at(seg1 + 0.25)[0] < 2.0
    # speed bound: linear uses factor 1, cosine pi/2
    fast = [{"pose": [0, 0, 0, 0, 0], "grip": 30, "t": 0.5},
            {"pose": [60, 0, 0, 0, 0], "grip": 30, "t": 0.01}]
    lin = Player(fast, start, 100, 0, max_dps=240, interp="linear")
    cos = Player(fast, start, 100, 0, max_dps=240)
    assert lin._durs[1] == pytest.approx(60 / 240)
    assert cos._durs[1] == pytest.approx(60 * 3.14159265 / 2 / 240, rel=1e-6)
    # the lead-in is always eased
    lead = Player([{"pose": [10, 0, 0, 0, 0], "grip": 30, "t": 1.0}], start, 100, 0, interp="linear")
    assert lead.pose_at(lead._durs[0] / 4)[0] < 2.5
    with pytest.raises(ValueError):
        Player(kfs, start, 100, 0, interp="cubic")


def test_validate_trick_interp_source():
    base = {"name": "x", "keyframes": [{"pose": None, "grip": 50, "t": 0.1}]}
    t = validate_trick(base)
    assert t["interp"] == "cosine" and t["source"] is None
    assert validate_trick(dict(base, source="bogus"))["source"] is None
    assert validate_trick(dict(base, source="teach"))["source"] == "teach"
    with pytest.raises(ValueError):
        validate_trick(dict(base, interp="cubic"))
    many = {"name": "long", "keyframes": [{"pose": None, "grip": 50, "t": 0.1}] * 3000}
    assert len(validate_trick(many)["keyframes"]) == 3000
    with pytest.raises(ValueError):
        validate_trick({"name": "too", "keyframes": [{"pose": None, "grip": 50, "t": 0.1}] * 3001})


def test_ease_flag_smooths_joins_in_a_linear_trick():
    """A recorded take joined to another: the join segment ("ease": true) starts/ends at rest."""
    start = [0, 0, 0, 0, 0, 30]
    kfs = [{"pose": [0, 0, 0, 0, 0], "grip": 30, "t": 0.1},
           {"pose": [90, 0, 0, 0, 0], "grip": 30, "t": 0.1, "ease": True},
           {"pose": [92, 0, 0, 0, 0], "grip": 30, "t": 0.1}]
    t = validate_trick({"name": "x", "keyframes": kfs, "interp": "linear"})
    assert t["keyframes"][1]["ease"] is True and "ease" not in t["keyframes"][0]
    p = Player(t["keyframes"], start, max_dps=240, interp="linear")
    import math as _m
    assert p._durs[1] == pytest.approx(90 * _m.pi / 2 / 240)     # pi/2 peak factor
    assert p._durs[2] == pytest.approx(0.1)                       # dense sample stays linear
    t0, d = p._ends[0], p._durs[1]
    early = p.pose_at(t0 + 0.05 * d)[0]
    assert early < 90 * 0.05                                     # eased in (linear would be 4.5)
    pl = Player(kfs[:1] + [dict(kfs[1], ease=False)], start, max_dps=240, interp="linear")
    assert pl.pose_at(pl._ends[0] + 0.05 * pl._durs[1])[0] == pytest.approx(4.5)


# ============================================================================ gripper sync
def _grip_rig(steps_per_s, sync=True):
    cfg = dict(CONFIG, gripper_sync=sync)
    fbus, lbus, arm, ld, clock, run, state = make_rig(cfg)
    state["leader_on"] = False
    arm.arm()
    run(1.0)
    fbus.speed_override[6] = steps_per_s         # a gripper motor that travels only this fast
    return fbus, arm, run


CLAP = [{"pose": [0, -15, 15, 0, 0], "grip": 20, "t": 0.5}] + \
    [k for _ in range(4) for k in ({"pose": None, "grip": 85, "t": 0.15}, {"pose": None, "grip": 20, "t": 0.15})]


def _swings(arm, run, kfs):
    arm.play(kfs, "clap")
    lo, hi, seen = [], [], []
    while arm.snapshot()["state"] == "PLAYING":
        run(0.02)
        seen.append(arm.pose()[5])
    return min(seen), max(seen), len(seen) * 0.02


def test_slow_gripper_completes_every_swing_with_sync():
    span = 3022 - 1532                               # SEED gripper limits
    for pps in (50, 30):                             # the slower real gripper, and slower still
        fbus, arm, run = _grip_rig(pps / 100 * span, sync=True)
        lo, hi, secs = _swings(arm, run, CLAP)
        assert hi >= 85 - 3, (pps, lo, hi)          # the gripper really opens ...
        fbus2, arm2, run2 = _grip_rig(pps / 100 * span, sync=False)
        lo2, hi2, secs2 = _swings(arm2, run2, CLAP)
        assert hi2 < hi - 5 and secs2 < secs, (pps, hi2, hi)   # without sync it falls short


def test_gripper_sync_never_waits_for_a_blocked_gripper():
    fbus, arm, run = _grip_rig(1.0, sync=True)       # gripper effectively stuck (holding)
    kfs = [{"pose": [0, -15, 15, 0, 0], "grip": 20, "t": 0.5}, {"pose": None, "grip": 90, "t": 0.3},
           {"pose": [20, -15, 15, 0, 0], "grip": None, "t": 1.0}]
    *_, secs = _swings(arm, run, kfs)
    assert secs < 3.5                                # waits at most ~0.6 s per stalled move


def test_fast_gripper_is_not_slowed_down():
    fbus, arm, run = _grip_rig(3000.0, sync=True)
    *_, fast = _swings(arm, run, CLAP)
    fbus2, arm2, run2 = _grip_rig(3000.0, sync=False)
    *_, plain = _swings(arm2, run2, CLAP)
    assert fast <= plain * 1.15
