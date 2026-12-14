"""ik_target: a script (or the page) asks for a tip position; ArmLab solves the IK (PROTOCOL.md "ik_target")."""
import math

import pytest

from server import ik
from server.tests.test_scripts import HOLD, PAGE, Script, ask, live, next_of, one, page  # noqa: F401  (fixtures)

# armkit.kinematics (numpy, same URDF) gave these tip positions, metres
REFERENCE = [
    ([0, 0, 0, 0, 0], (0.391361, -0.000009, 0.226470)),
    ([30, -20, 40, 10, 0], (0.281921, -0.140356, 0.104250)),
    ([-45, 10, -30, 60, 90], (0.273915, 0.223657, 0.171147)),
]
LIMS = [(-110, 110), (-100, 100), (-100, 90), (-95, 95), (-160, 160)]


@pytest.mark.parametrize("pose,want", REFERENCE)
def test_fk_matches_armkit(pose, want):
    got = ik.tip_xyz(pose)
    assert max(abs(a - b) for a, b in zip(got, want)) < 1e-6


def test_solver_reaches_a_reachable_point_and_its_pitch():
    target = ik.tip_xyz([20, -10, 30, 20, 0])
    q, err, perr = ik.solve_ik(target, [0] * 5, LIMS)
    assert err < ik.TOL_M and perr is None
    q, err, perr = ik.solve_ik((0.25, 0.05, 0.10), [0, 0, 0, 0, 0], LIMS, pitch_deg=-60)
    assert err < 0.002 and perr < 1.0


def test_solver_is_cheap_enough_for_30_hz():
    import time
    t = time.perf_counter()
    for _ in range(10):
        ik.solve_ik((0.6, 0.3, 0.1), [0] * 5, LIMS, pitch_deg=-30)   # out of reach: every step runs
    # Typically ~4 ms; slow CI Macs can take 30 ms+. 150 ms still catches a broken (runaway) solver.
    assert (time.perf_counter() - t) / 10 < 0.15


def mtip(arm, pose):
    """Tip of a user pose on this arm: the model is zeroed at the calibrated middle pose."""
    sh = arm.model_shift()
    return ik.tip_xyz([v + sh[k] for k, v in enumerate(list(pose)[:5])])


def armed(one):  # noqa: F811
    lab, arm, run, do = one
    s = Script(lab)
    do(s, cmd="arm", req=1)
    run(1.0)
    return lab, arm, run, do, s


def test_script_moves_the_tip_there(one):  # noqa: F811
    lab, arm, run, do, s = armed(one)
    pg = page(lab)
    target = [round(v, 4) for v in ik.tip_xyz([15, -5, 20, 10, 0])]
    do(s, cmd="ik_target", xyz=target, pitch=None, roll=30, grip=50, req=2)
    r = s.reply(2)
    assert r["ok"] and r["data"]["ok"] and r["data"]["err_mm"] < 1
    assert len(r["data"]["pose"]) == 6 and r["data"]["pose"][4] == 30 and r["data"]["pose"][5] == 50
    ev = [m for m in pg.sent if m.get("type") == "ik"][-1]               # the page sees the target
    assert ev["script"] is True and ev["xyz"] == target and ev["ok"] is True
    run(4.0)
    p = arm.pose()
    tip = mtip(arm, p)
    assert math.dist(tip, target) < 0.004
    assert abs(p[4] - 30) < 1.5 and abs(p[5] - 50) < 3


def test_out_of_reach_goes_as_close_as_it_can(one):  # noqa: F811
    lab, arm, run, do, s = armed(one)
    do(s, cmd="ik_target", xyz=[1.5, 0, 0.2], req=2)
    d = s.reply(2)["data"]
    assert s.reply(2)["ok"] and d["ok"] is False and d["err_mm"] > 500
    seed, lims = arm.ik_frame()
    for k in range(4):                                           # the goal is inside the soft range
        assert lims[k][0] - 0.01 <= d["pose"][k] <= lims[k][1] + 0.01
    run(4.0)
    assert mtip(arm, arm.pose())[0] > 0.35                      # it reached out toward it


@pytest.mark.parametrize("msg,word", [
    ({"xyz": [float("nan"), 0, 0.2]}, "xyz"),
    ({"xyz": [0.2, 0]}, "xyz"),
    ({"xyz": "here"}, "xyz"),
    ({"xyz": [0.2, 0, 0.2], "pitch": float("inf")}, "pitch"),
    ({"xyz": [0.2, 0, 0.2], "grip": 150}, "grip"),
    ({"xyz": [0.2, 0, 0.2], "roll": "x"}, "roll"),
    ({"xyz": [0.2, 0, 0.2], "dps": 0}, "dps"),
    ({"xyz": [0.2, True, 0.2]}, "xyz"),
])
def test_bad_input_is_refused_and_nothing_moves(one, msg, word):  # noqa: F811
    lab, arm, run, do, s = armed(one)
    before = arm.ik_frame()[0]
    do(s, cmd="ik_target", **msg, req=5)
    r = s.reply(5)
    assert r["ok"] is False and word in r["error"]
    assert arm.ik_frame()[0] == before


def test_freeze_in_armlab_holds_it(one):  # noqa: F811
    lab, arm, run, do, s = armed(one)
    do(page(lab), cmd="freeze", all=True)
    before = arm.ik_frame()[0]
    do(s, cmd="ik_target", xyz=[0.25, 0, 0.15], req=3)
    r = s.reply(3)
    assert (r["ok"], r["code"], r["error"]) == (False, "script_hold", HOLD)
    run(0.5)
    assert arm.ik_frame()[0] == before


def test_dps_caps_the_joints(one):  # noqa: F811
    lab, arm, run, do, s = armed(one)
    start = arm.pose()
    target = mtip(arm, [start[0] + 60] + start[1:5])                   # 60 degrees of pan away
    do(s, cmd="ik_target", xyz=list(target), dps=30, req=2)
    assert s.reply(2)["data"]["ok"]
    run(1.0)
    assert 20 < abs(arm.pose()[0] - start[0]) < 36                      # ~30 deg in 1 s, not 60
    run(2.0)
    assert math.dist(mtip(arm, arm.pose()), target) < 0.004


def test_over_a_real_websocket(live):  # noqa: F811
    lab, tc = live
    with tc.websocket_connect("/ws", headers=PAGE) as pg, tc.websocket_connect("/ws?name=reach") as script:
        r = ask(script, cmd="ik_target", xyz=[0.25, 0.0, 0.15], pitch=None, req=1)
        assert r["ok"] and r["data"]["ok"] and len(r["data"]["pose"]) == 6
        ev = next_of(pg, "ik")
        assert ev["script"] is True and ev["xyz"] == [0.25, 0.0, 0.15]
