"""Saved poses: Teach's Save pose button, going back to one and holding (PROTOCOL.md "Saved poses")."""
import json

import pytest

from server import tricks as tr
from server.arm import ArmError
from server.tests.test_app_record import Client, flow, rig  # noqa: F401  (fixture)


def test_validate_keeps_pose_flag_and_names():
    t = tr.validate_trick(tr.pose_trick([1, 2, 3, 4, 5], 40, "Pose 1", "pose_1"))
    assert t["pose"] is True and len(t["keyframes"]) == 1 and t["keyframes"][0]["grip"] == 40
    assert "pose" not in tr.validate_trick({"name": "x", "keyframes": [{"pose": None, "t": 1}]})
    assert tr.next_pose_name([{"name": "Pose 2"}, {"name": "Home"}]) == "Pose 3"
    assert tr.next_pose_name([]) == "Pose 1"


def test_builtin_poses_are_marked():
    from server.app import TRICKS_DIR
    marked = {t["id"] for t in tr.load_tricks(TRICKS_DIR, user_dir=TRICKS_DIR / "__none__") if t.get("pose")}
    assert marked == {"home", "ready", "rest"}


@flow
async def test_save_pose_then_go_back_and_hold(rig):
    await rig.ready()
    await rig.do(cmd="set_target", pose=[25, -20, 30, 10, -15, 60])
    rig.run(4)
    want = rig.arm.pose()
    r = await rig.do(cmd="save_pose")
    t = r["trick"]
    assert t["name"] == "Pose 1" and t["id"] == "pose_1" and t["pose"] is True
    kf = t["keyframes"][0]
    assert kf["pose"] == pytest.approx(want[:5], abs=0.05) and kf["grip"] == pytest.approx(want[5], abs=0.1)
    assert (rig.user / "pose_1.json").is_file()
    ev = rig.c.events()[-1]["data"]
    assert ev["pose"] is True and ev["pair"] == "A"

    r2 = await rig.do(cmd="save_pose")
    assert r2["trick"]["name"] == "Pose 2" and r2["trick"]["id"] == "pose_2"

    await rig.do(cmd="set_target", pose=[-30, -10, 10, 0, 0, 20])
    rig.run(4)
    await rig.do(cmd="play", name="pose_1")
    rig.run(6)
    snap = rig.arm.snapshot()
    assert snap["state"] == "HOLDING" and snap["torque"]
    assert rig.arm.pose()[:5] == pytest.approx(want[:5], abs=2.0)

    await rig.do(cmd="rename_trick", id="pose_1", name="Over the cup")
    lib = {x["id"]: x for x in rig.lab.tricks}
    assert lib["pose_1"]["name"] == "Over the cup" and lib["pose_1"]["pose"] is True
    await rig.do(cmd="delete_trick", id="pose_1")
    assert "pose_1" not in {x["id"] for x in rig.lab.tricks}
    # a new one never reuses a name still taken, and fills the free id
    r3 = await rig.do(cmd="save_pose")
    assert r3["trick"]["id"] == "pose_1" and r3["trick"]["name"] == "Pose 3"


@flow
async def test_save_pose_refused_while_recording(rig):
    await rig.ready()
    await rig.do(cmd="rec_start")
    with pytest.raises(ArmError, match="recording"):
        await rig.do(cmd="save_pose")
