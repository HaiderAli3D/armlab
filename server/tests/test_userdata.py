"""The desktop app's data folder: settings merge and the one-time copy from an older install."""
import importlib.util
import json
import os
import shutil
from pathlib import Path

import pytest

from server import calibration as calib
from server import tricks as tr
from server import userdata as ud

REPO = Path(__file__).resolve().parents[2]


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data))


@pytest.fixture
def old(tmp_path):
    o = tmp_path / "ArmLab"
    write(o / "VERSION", "2026-12-06 10:00 abc1234\n")
    write(o / "server" / "app.py", "")
    write(o / "config.json", {"known_boards": {"F1": "follower"}, "loop_hz": 1, "idle_after_s": 60})
    for i, name in enumerate(("backup-b.json", "backup-a.json")):
        write(o / "calibration" / name, {"calibration": [], "usb_serial": "F1"})
        os.utime(o / "calibration" / name, (1000 + i, 1000 + i))
    write(o / "calibration" / "leader" / "backup-l.json", {})
    write(o / "tricks" / "user" / "wave2.json", {"name": "mine"})
    return o


def snapshot(d):
    return {p.relative_to(d).as_posix(): (p.read_bytes(), p.stat().st_mtime)
            for p in d.rglob("*") if p.is_file()}


def test_import_copies_once_and_leaves_the_old_install_alone(old, tmp_path):
    data, before = tmp_path / "data", snapshot(old)
    assert ud.import_old_install(old, data) == 4
    assert snapshot(old) == before
    # "Revert" picks by modified time: backup-a is the newer one although it sorts first
    assert calib.latest_backup(data / "calibration", "F1").endswith("backup-a.json")
    assert (data / "tricks" / "user" / "wave2.json").exists()
    write(old / "tricks" / "user" / "later.json", {})
    assert ud.import_old_install(old, data) is None
    assert not (data / "tricks" / "user" / "later.json").exists()


def test_import_never_overwrites_and_survives_an_interrupted_copy(old, tmp_path):
    data = tmp_path / "data"
    write(data / "tricks" / "user" / "wave2.json", "newer")
    write(data / ud.STAGING / "calibration" / "half.json", "half")
    ud.import_old_install(old, data)
    assert (data / "tricks" / "user" / "wave2.json").read_text() == "newer"
    assert not (data / "calibration" / "half.json").exists()
    assert not (data / ud.STAGING).exists()


def test_import_failure_is_tried_again(old, tmp_path, monkeypatch):
    data = tmp_path / "data"

    def full(*a, **k):
        raise OSError("disk full")
    with monkeypatch.context() as m:
        m.setattr(shutil, "copytree", full)
        with pytest.raises(OSError):
            ud.import_old_install(old, data)
    assert json.loads((data / "config.json").read_text())["known_boards"] == {"F1": "follower"}
    assert ud.import_old_install(old, data) == 4


@pytest.mark.parametrize("spoil", ["git", "version", "missing"])
def test_only_a_real_install_is_imported(old, tmp_path, spoil):
    if spoil == "git":
        (old / ".git").mkdir()
    elif spoil == "version":
        (old / "VERSION").unlink()
    else:
        old = tmp_path / "nothing"
    assert ud.import_old_install(old, tmp_path / "data") is None


def test_config_keeps_the_users_values_and_takes_new_defaults(old, tmp_path):
    res, data = tmp_path / "res", tmp_path / "data"
    write(res / "config.json", {"loop_hz": 50, "known_boards": {}, "new_key": 1})
    ud.import_old_install(old, data)
    ud.prepare_config(res, data)
    cfg = json.loads((data / "config.json").read_text())
    assert cfg["known_boards"] == {"F1": "follower"} and cfg["idle_after_s"] == 60
    assert cfg["loop_hz"] == 50 and cfg["new_key"] == 1


def test_hand_edits_survive_starts_and_updates(tmp_path):
    res, data = tmp_path / "res", tmp_path / "data"
    v1 = {"loop_hz": 50, "speed": 1, "leader_map": [{"scale": 1}, {"scale": 1}], "gone": 1}
    write(res / "config.json", v1)
    ud.prepare_config(res, data)
    cfg = json.loads((data / "config.json").read_text())
    cfg["leader_map"][0]["scale"] = -1
    cfg["speed"] = 7
    write(data / "config.json", cfg)
    ud.prepare_config(res, data)
    assert json.loads((data / "config.json").read_text()) == cfg
    write(res / "config.json", {"loop_hz": 60, "speed": 2, "new": 3,
                                "leader_map": [{"scale": 1}, {"scale": 2}]})
    for _ in range(2):
        ud.prepare_config(res, data)
        got = json.loads((data / "config.json").read_text())
        assert got["loop_hz"] == 60 and got["speed"] == 7 and got["new"] == 3 and "gone" not in got
        assert got["leader_map"] == [{"scale": -1}, {"scale": 2}]


def test_documented_edits_come_from_the_old_install(tmp_path):
    new = {"joints": [{"id": 1, "dir": 1}], "load_autofreeze": False, "leader_map": [], "x": 1}
    old = {"joints": [{"id": 1, "dir": -1}], "load_autofreeze": True, "leader_map": [{}], "x": 0}
    assert ud.documented_edits(old, new) == {**old, "x": 1}


def test_unreadable_config_is_kept_aside(tmp_path):
    res, data = tmp_path / "res", tmp_path / "data"
    write(res / "config.json", {"a": 1})
    write(data / "config.json", "{broken")
    ud.prepare_config(res, data)
    assert json.loads((data / "config.json").read_text())["a"] == 1
    assert (data / "config.json.bad").read_text() == "{broken"


def test_same_rules_as_the_installer_script(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "keep_arm_roles", REPO / "installer" / "setup" / "keep_arm_roles.py")
    keep = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(keep)
    new = json.loads((REPO / "config.json").read_text())
    for prev in ({}, {"known_boards": {"X": "leader"}, "board_pairs": {"X": "B"}, "idle_after_s": 0},
                 {"follower": {"port": "COM3", "usb_serial": "Z", "other": 1}, "leader": None},
                 {"known_boards": {}, "board_pairs": [], "loop_hz": 3}):
        write(tmp_path / "p.json", prev)
        write(tmp_path / "n.json", new)
        keep.main(str(tmp_path / "p.json"), str(tmp_path / "n.json"))
        assert ud.carry_over(prev, new) == json.loads((tmp_path / "n.json").read_text())


def test_user_tricks_in_their_own_folder(tmp_path):
    write(tmp_path / "t" / "builtin.json", [])
    trick = {"name": "Mine", "keyframes": [{"pose": None, "grip": 1, "t": 1}]}
    user = tmp_path / "u"
    tr.save_trick(tmp_path / "t", trick, user)
    assert (user / "mine.json").exists() and not (tmp_path / "t" / "user").exists()
    assert [t["id"] for t in tr.load_tricks(tmp_path / "t", user)] == ["mine"]
    assert tr.delete_trick(tmp_path / "t", "mine", user) and not (user / "mine.json").exists()
