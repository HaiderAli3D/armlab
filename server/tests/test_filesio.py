"""Trick and calibration files opened from the desktop app's File menu."""
import asyncio
import json

import pytest

from server import app as app_mod
from server import filesio
from server import tricks as tr
from server.arm import ArmError
from server.tests.test_boards import Rig

KF = [{"pose": [1, 2, 3, 4, 5], "grip": 50, "t": 1}]


def put(tmp_path, data):
    p = tmp_path / "in.json"
    p.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return p


def test_trick_round_trip(tmp_path):
    t = filesio.read_trick(put(tmp_path, {"name": "My wave", "builtin": True, "keyframes": KF}))
    assert t["id"] == "my_wave" and t["builtin"] is False


@pytest.mark.parametrize("bad", ["", "[]", "{}", "[" * 100_000, {"keyframes": []},
                                 {"keyframes": [{"pose": [[1], 2, 3, 4, 5]}]},
                                 {"keyframes": [{"pose": None, "grip": {}}]},
                                 " " * (filesio.MAX_BYTES + 1)],
                         ids=["empty", "list", "object", "deep", "no-frames", "nested", "grip", "huge"])
def test_bad_trick_files_give_a_readable_error(tmp_path, bad):
    with pytest.raises(ValueError) as e:
        filesio.read_trick(put(tmp_path, bad))
    assert str(e.value)


def test_names_windows_reserves_still_make_a_file(tmp_path):
    assert tr.save_trick(tmp_path, {"name": "CON", "keyframes": KF})["id"] == "con_trick"
    assert [t["id"] for t in tr.load_tricks(tmp_path)] == ["con_trick"]


def test_free_id_is_the_id_it_is_saved_under(tmp_path):
    (tmp_path / "builtin.json").write_text(json.dumps([{"id": "home", "name": "Home"}]))
    t = tr.save_trick(tmp_path, {"name": "Home", "keyframes": KF})
    assert t["id"] == tr.free_id("home", tr.load_tricks(tmp_path)) == "home_2"


def good_cal(serial="F1"):
    return {"usb_serial": serial, "calibration": [
        {"id": i, "homing_offset": -5, "range_min": 1000, "range_max": 3000} for i in range(1, 7)]}


def broken(**change):
    c = good_cal()
    c["calibration"][2].update(change)
    return c


def test_calibration_backup_is_accepted_for_its_own_board(tmp_path):
    assert len(filesio.read_calibration_backup(put(tmp_path, good_cal("f1")), "F1")["calibration"]) == 6


@pytest.mark.parametrize("data,serial", [
    (good_cal("F2"), "F1"), (good_cal(None), "F1"), (good_cal(), None),
    (broken(range_min=3000), "F1"), (broken(range_max=4096), "F1"), (broken(range_min=1.5), "F1"),
    (broken(range_min=True), "F1"), (broken(homing_offset=2048), "F1"), (broken(id=1), "F1"),
    ({"usb_serial": "F1", "calibration": good_cal()["calibration"][:5]}, "F1"),
    ({"usb_serial": "F1", "calibration": [1] * 6}, "F1"),
    ({"shoulder_pan": {"id": 1, "homing_offset": 0}}, "F1")])
def test_other_calibration_files_are_refused(tmp_path, data, serial):
    with pytest.raises(ValueError):
        filesio.read_calibration_backup(put(tmp_path, data), serial)


@pytest.fixture
def rig(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch)
    r.plug("COM15", "F1", 12.2)
    r.poll()
    yield r
    r.close()


def test_back_up_then_restore(rig):
    lab = rig.lab

    async def go():
        assert lab.calibratable() == [("A", "follower")] and lab.board_serial("A", "follower") == "F1"
        saved = await lab.calibration_backup("A", "follower")
        before = rig.arm.lim[:]
        await lab.restore_calibration("A", "follower", good_cal())
        assert rig.arm.lim == [(1000, 3000)] * 6 and rig.arm.state == "RELAXED"
        await lab.restore_calibration("A", "follower", saved)
        assert rig.arm.lim == before
    asyncio.run(go())
    assert not lab._pending_revert and not lab._interrupted_path().exists()
    rig.arm.arm()


def test_a_failed_restore_puts_the_old_values_back(rig, monkeypatch):
    lab, before, real = rig.lab, rig.arm.lim[:], app_mod.calib.revert
    calls = []

    def revert(bus, path):
        calls.append(1)
        out = real(bus, path)
        if len(calls) == 1:
            raise app_mod.calib.CalibrationError("lost a motor half way")
        return out
    monkeypatch.setattr(app_mod.calib, "revert", revert)

    async def go():
        with pytest.raises(app_mod.calib.CalibrationError):
            await lab.restore_calibration("A", "follower", good_cal())
        with pytest.raises(ArmError):
            rig.arm.arm()
        await lab.poll_boards()
    asyncio.run(go())
    assert rig.arm.lim == before
    rig.arm.arm()


def test_a_backup_file_is_not_what_revert_goes_back_to(rig):
    lab = rig.lab

    async def go():
        before = rig.arm.lim[:]
        await lab.restore_calibration("A", "follower", good_cal())
        await lab.calibration_backup("A", "follower")
        await lab.cmd_cal_revert({})
        assert rig.arm.lim == before
    asyncio.run(go())


def during_restore(rig, monkeypatch, act, fail=False):
    """Run act() on the server loop while the motors are being written."""
    lab, real, loop = rig.lab, app_mod.calib.revert, []

    def revert(bus, path):
        out = real(bus, path)
        asyncio.run_coroutine_threadsafe(act(), loop[0]).result(10)
        if fail:
            raise OSError("cable pulled")
        return out

    async def go():
        loop.append(asyncio.get_running_loop())
        with monkeypatch.context() as m:
            m.setattr(app_mod.calib, "revert", revert)
            await lab.restore_calibration("A", "follower", good_cal())
    return go


def test_no_role_change_while_restoring(rig, monkeypatch):
    lab = rig.lab

    async def swap():
        with pytest.raises(ArmError, match="restored"):
            await lab._set_role(lab._attached("follower"), "leader")
        with pytest.raises(ArmError, match="restored"):
            await lab.cmd_cal_begin({})
    asyncio.run(during_restore(rig, monkeypatch, swap)())
    assert not lab.restoring and not lab._pending_revert and not lab._interrupted_path().exists()


def test_cable_pulled_while_restoring_still_needs_the_old_values(rig, monkeypatch):
    lab = rig.lab

    async def pull():
        lab._attached("follower")["attached"] = None      # the watcher saw it leave first
    with pytest.raises((ArmError, OSError)):
        asyncio.run(during_restore(rig, monkeypatch, pull, fail=True)())
    assert "F1" in lab._pending_revert and not lab.restoring


def test_restore_is_refused_at_the_wrong_moment(rig):
    lab = rig.lab

    async def go():
        with pytest.raises(ArmError):
            await lab.restore_calibration("A", "follower", good_cal("F2"))
        await lab.cmd_cal_begin({})
        for job in (lab.restore_calibration("A", "follower", good_cal()),
                    lab.calibration_backup("A", "follower")):
            with pytest.raises(ArmError):
                await job
        await lab.cmd_cal_cancel({})
        lab.closing = True
        with pytest.raises(ArmError):
            await lab.restore_calibration("A", "follower", good_cal())
    asyncio.run(go())
