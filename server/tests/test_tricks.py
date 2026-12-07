"""Tests for server.tricks: Player timing/easing and trick storage."""

import json
import math
from pathlib import Path

import pytest

from server.tricks import (
    LEAD_IN_DPS, LEAD_IN_MIN_S, Player, delete_trick, load_tricks, save_trick, validate_trick,
)

ROOT = Path(__file__).resolve().parents[2]


def run(player, dt=0.02):
    """Collect all samples until done."""
    out = []
    for _ in range(100000):
        pose, prog = player.sample(dt)
        if pose is None:
            return out
        out.append((pose, prog))
    raise AssertionError("player never finished")


def test_lead_in_respects_lead_in_dps_and_min():
    start = [0, 0, 0, 0, 0, 30]
    # 90 deg away -> lead-in must take >= 90/LEAD_IN_DPS s even if t says 0.5
    p = Player([{"pose": [90, 0, 0, 0, 0], "grip": 30, "t": 0.5}], start, 100, 0)
    assert p.duration == pytest.approx(90 / LEAD_IN_DPS)
    samples = run(p, 0.02)
    prev = start
    for pose, _ in samples:
        # cosine easing peaks at pi/2 * average speed
        assert abs(pose[0] - prev[0]) / 0.02 <= LEAD_IN_DPS * math.pi / 2 + 1e-6
        prev = pose
    # tiny move -> minimum LEAD_IN_MIN_S
    p2 = Player([{"pose": [1, 0, 0, 0, 0], "grip": 30, "t": 0.1}], start, 100, 0)
    assert p2.duration == pytest.approx(LEAD_IN_MIN_S)


def test_cosine_easing_midpoint_and_endpoints():
    start = [0, 0, 0, 0, 0, 50]
    kfs = [{"pose": [0, 0, 0, 0, 0], "grip": 50, "t": 1.0},
           {"pose": [20, 0, 0, 0, 0], "grip": 50, "t": 2.0}]
    p = Player(kfs, start, 100, 0)
    assert p.duration == pytest.approx(3.0)
    assert p.pose_at(1.0)[0] == pytest.approx(0.0)
    assert p.pose_at(2.0)[0] == pytest.approx(10.0)          # half way in time = half way in space
    assert p.pose_at(1.5)[0] == pytest.approx(20 * (0.5 - 0.5 * math.cos(math.pi * 0.25)))
    assert p.pose_at(3.0)[0] == pytest.approx(20.0)
    samples = run(p, 0.1)
    assert samples[-1][0][0] == pytest.approx(20.0)            # final pose emitted
    assert samples[-1][1] == pytest.approx(1.0)
    assert p.sample(0.1) == (None, 1.0)                         # stays done


def test_speed_scaling_stretches_time():
    start = [0, 0, 0, 0, 0, 50]
    kfs = [{"pose": [0, 0, 0, 0, 0], "grip": 50, "t": 1.0},
           {"pose": [10, 0, 0, 0, 0], "grip": 50, "t": 1.0}]
    full = Player(kfs, start, 100, 0)
    half = Player(kfs, start, 50, 0)
    assert half.duration == pytest.approx(2 * full.duration)
    assert half.pose_at(3.0)[0] == pytest.approx(full.pose_at(1.5)[0])
    # speed below 10 % is clamped to 10 %
    assert Player(kfs, start, 1, 0).duration == pytest.approx(10 * full.duration)


def test_null_entries_keep_previous():
    start = [1, 2, 3, 4, 5, 40]
    kfs = [{"pose": [10, None, 30, None, 50], "grip": None, "t": 1.0},
           {"pose": None, "grip": 70, "t": 1.0}]
    p = Player(kfs, start, 100, 0)
    assert p.pose_at(p.duration) == pytest.approx([10, 2, 30, 4, 50, 70])
    mid = p.pose_at(p._ends[0])
    assert mid == pytest.approx([10, 2, 30, 4, 50, 40])


def test_grip_floor():
    start = [0, 0, 0, 0, 0, 5]   # starts below the floor
    kfs = [{"pose": [0, 0, 0, 0, 0], "grip": 0, "t": 1.0},
           {"pose": None, "grip": 80, "t": 1.0},
           {"pose": None, "grip": 2, "t": 1.0}]
    p = Player(kfs, start, 100, 15)
    for pose, _ in run(p, 0.05):
        assert 15 <= pose[5] <= 100


def test_progress_monotonic():
    p = Player([{"pose": [10, 0, 0, 0, 0], "grip": 30, "t": 1}], [0] * 5 + [30], 40, 15)
    progs = [pr for _, pr in run(p, 0.02)]
    assert all(b >= a for a, b in zip(progs, progs[1:]))
    assert progs[-1] == pytest.approx(1.0)


def test_builtin_tricks_valid():
    tricks = load_tricks(ROOT / "tricks")
    ids = [t["id"] for t in tricks if t["builtin"]]
    for want in ["home", "ready", "rest", "wave", "nod", "shake", "bow", "look_around",
                 "chomp", "dance", "stretch", "tada", "pick_place"]:
        assert want in ids
    for t in tricks:
        assert t["name"] and t["icon"] and "desc" in t
        validate_trick(t)
        Player(t["keyframes"], [0] * 5 + [30], 50, 15)  # constructs fine


def test_wave_plays_faster_than_before():
    """Presets were sped up: keyframe times x0.6, faster lead-in and speed caps."""
    cfg = json.loads((ROOT / "config.json").read_text())
    assert cfg["speed_default_pct"] == 100
    assert cfg["max_joint_speed_dps"] >= 240 and cfg["max_gripper_speed_pps"] >= 90   # measured on a real gripper (~107 %/s)
    wave = next(t for t in load_tricks(ROOT / "tricks") if t["id"] == "wave")
    assert sum(k["t"] for k in wave["keyframes"]) == pytest.approx(3.0, abs=0.05)   # was 5.0 s
    assert all(k["t"] >= 0.15 for k in wave["keyframes"])
    start = [0, 0, 0, 0, 0, 30]
    new = Player(wave["keyframes"], start, cfg["speed_default_pct"], 15,
                 max_dps=cfg["max_joint_speed_dps"], max_grip_pps=cfg["max_gripper_speed_pps"])
    # Old wave timing: 5.0 s of keyframes at the old 40 % default -> 12.5 s, plus lead-in.
    assert new.duration < 5.0
    assert new.duration < 0.5 * 5.0 / 0.4


def test_save_load_delete_user_trick(tmp_path):
    (tmp_path / "builtin.json").write_text(json.dumps(
        [{"id": "wave", "name": "Wave", "icon": "wave", "desc": "", "keyframes": [
            {"pose": [0, 0, 0, 0, 0], "grip": 30, "t": 1}]}]))
    saved = save_trick(tmp_path, {"name": "My Cool Move!", "keyframes": [
        {"pose": [1, 2, 3, 4, 5], "grip": 50, "t": 0.8}]})
    assert saved["id"] == "my_cool_move" and saved["builtin"] is False
    # builtin ids are reserved
    clash = save_trick(tmp_path, {"id": "wave", "name": "wave", "keyframes": [
        {"pose": None, "grip": 50, "t": 1}]})
    assert clash["id"] != "wave"
    ids = [t["id"] for t in load_tricks(tmp_path)]
    assert ids[0] == "wave" and "my_cool_move" in ids and clash["id"] in ids
    assert delete_trick(tmp_path, "my_cool_move")
    assert not delete_trick(tmp_path, "wave")          # builtins can't be deleted
    assert not delete_trick(tmp_path, "../builtin")    # no path tricks
    assert "my_cool_move" not in [t["id"] for t in load_tricks(tmp_path)]


def test_validate_rejects_bad():
    with pytest.raises(ValueError):
        validate_trick({"keyframes": []})
    with pytest.raises(ValueError):
        validate_trick({"keyframes": [{"pose": [1, 2], "t": 1}]})
    with pytest.raises(ValueError):
        validate_trick({"keyframes": [{"pose": None, "t": -1}]})


def test_every_builtin_trick_is_valid_stays_in_range_and_idles_loop_cleanly():
    """The shipped tricks: valid, inside the arm's joint ranges, never above the speed limit;
    an idle animation is a cycle: it loops straight from its last pose into its first, without
    going back to the ready pose, and stays gentle on the big joints."""
    import json
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    cfg = json.loads((root / "config.json").read_text())
    tricks = load_tricks(root / "tricks")
    builtin = [t for t in tricks if t.get("builtin")]
    assert len(builtin) >= 40 and len([t for t in builtin if t.get("idle")]) >= 14
    assert len({t["id"] for t in builtin}) == len(builtin)
    limit = [110, 72, 89, 60, 169]                       # degrees, inside the soft range
    max_dps = float(cfg["max_joint_speed_dps"])
    start = [0, -15, 15, 0, 0, 30]
    for t in builtin:
        validate_trick(t)
        idle = bool(t.get("idle"))
        p = Player(t["keyframes"], start, 100, 15, max_dps=max_dps,
                   max_grip_pps=cfg["max_gripper_speed_pps"],
                   interp=t.get("interp") or "cosine", lead_in_dps=cfg.get("lead_in_dps"), loop=idle)
        prev, peak_big = start, 0.0
        n = int((p.duration * 2 + 1) / 0.02) if idle else 100000    # an idle: over the seam twice
        for _ in range(n):
            pose, _ = p.sample(0.02)
            if pose is None:
                break
            assert all(abs(pose[j]) <= limit[j] for j in range(5)), t["id"]
            step = [abs(pose[j] - prev[j]) / 0.02 for j in range(5)]
            assert max(step) <= max_dps * 1.02, t["id"]
            peak_big = max(peak_big, *step[:3])
            prev = pose
        assert (pose is None) is not idle, t["id"]       # only an idle goes on for ever
        if idle:
            k0 = t["keyframes"][0]                       # complete: never "wherever the arm was"
            assert k0["grip"] is not None and None not in (k0["pose"] or [None]), t["id"]
            last = p._points[-2]                         # (-1 is the first pose again)
            assert max(abs(last[j] - start[j]) for j in range(5)) > 1, t["id"]
            assert peak_big <= 230, t["id"]              # base / shoulder / elbow never whip


def test_lead_in_speed_is_configurable():
    kf = [{"pose": [90, 0, 0, 0, 0], "grip": 30, "t": 0.1}]
    assert Player(kf, [0] * 6, lead_in_dps=150).duration == pytest.approx(90 / 150)
    assert Player(kf, [0] * 6).duration == pytest.approx(90 / LEAD_IN_DPS)


CYCLE = [{"pose": [10, 0, 0, 0, 0], "grip": 30, "t": 0.5},
         {"pose": [20, 0, 0, 0, 0], "grip": 30, "t": 0.5},
         {"pose": [0, 0, 0, 0, 0], "grip": 30, "t": 1.0}]


def test_loop_goes_from_the_last_keyframe_straight_to_the_first():
    start = [-40, 0, 0, 0, 0, 30]
    p = Player(CYCLE, start, 100, 0, loop=True, lead_in_dps=50)
    lead, cycle = 1.0, 2.0
    assert p.duration == pytest.approx(lead + cycle)
    seen = []
    for _ in range(400):
        pose, prog = p.sample(0.03)
        assert pose is not None and 0.0 <= prog <= 1.0
        seen.append(pose[0])
    assert min(seen[40:]) >= -1e-9                       # never back to where it started from
    for i, x in enumerate(seen[40:], 41):                # no time is lost at the seam
        assert x == pytest.approx(p.pose_at(lead + (i * 0.03 - lead) % cycle)[0], abs=1e-6)


def test_linear_loop_keeps_its_speed_over_the_seam():
    kfs = [{"pose": [x, 0, 0, 0, 0], "grip": 30, "t": 0.5} for x in (5, 10, 5, 0)]
    p = Player(kfs, [0] * 5 + [30], 100, 0, interp="linear", loop=True)
    xs = [p.sample(0.02)[0][0] for _ in range(400)]
    steps = [abs(b - a) for a, b in zip(xs[60:], xs[61:])]
    assert max(steps) <= 0.2 + 1e-6
    assert sum(s < 0.15 for s in steps) <= 8             # only where it turns round


def test_loop_with_a_tiny_cycle_never_ends_or_overruns():
    p = Player([{"pose": None, "grip": None, "t": 0}], [1, 2, 3, 4, 5, 40], loop=True)
    for _ in range(50):
        assert p.sample(0.1)[0] == pytest.approx([1, 2, 3, 4, 5, 40])


def test_ease_out_brings_a_one_shot_linear_trick_to_rest():
    kfs = [{"pose": [x, 0, 0, 0, 0], "grip": 30, "t": 0.5} for x in (0, 10, 20)]
    p = Player(kfs, [0] * 5 + [30], interp="linear", ease_out=True, lead_in_min_s=1.0)
    xs = [s[0][0] for s in run(p, 0.02)]
    steps = [b - a for a, b in zip(xs, xs[1:])]
    assert p.duration == pytest.approx(1.0 + 0.5 + 1.0)
    assert xs[-1] == pytest.approx(20) and steps[-1] < 0.02 and max(steps) <= 0.4 + 1e-6
