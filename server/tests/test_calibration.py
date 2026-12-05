"""Tests for server.calibration against the SimBus (never a real serial port)."""

import json

import pytest

from server import calibration as cal
from server.feetech import REG, decode_sm
from server.sim import SEED, SimBus


@pytest.fixture
def bus():
    b = SimBus(realtime=False)
    b.open()
    yield b
    b.close()


def present(bus, sid):
    a, s = REG["Present_Position"]
    return decode_sm(bus.read(sid, a, s), 15)


def torque_writes(bus):
    ta = REG["Torque_Enable"][0]
    return [v for (_sid, addr, v, _size) in bus.write_log if addr == ta]


def test_read_calibration_matches_seed(bus):
    c = cal.read_calibration(bus)
    assert [x["id"] for x in c] == [1, 2, 3, 4, 5, 6]
    for x in c:
        _pos, mn, mx, off_raw = SEED[x["id"]]
        assert x["range_min"] == mn and x["range_max"] == mx
        assert x["homing_offset"] == decode_sm(off_raw, 11)
    assert c[0]["homing_offset"] == -1805         # 3853 = sign bit 11 + 1805
    assert c[4]["range_min"] == 0 and c[4]["range_max"] == 4095


def test_backup_and_lerobot_export_roundtrip(bus, tmp_path):
    path = cal.backup(bus, tmp_path)
    assert "backup-" in path
    data = json.loads(open(path, encoding="utf-8").read())
    assert data["calibration"] == cal.read_calibration(bus)
    out = cal.export_lerobot(data["calibration"], tmp_path / "lerobot_so101_follower.json")
    loaded = json.loads((tmp_path / "lerobot_so101_follower.json").read_text())
    assert loaded == out
    assert set(loaded) == set(cal.NAMES)
    assert loaded["shoulder_pan"] == {"id": 1, "drive_mode": 0, "homing_offset": -1805,
                                      "range_min": 569, "range_max": 3253}


def test_set_middle_centres_every_joint(bus, tmp_path):
    cal.begin(bus, tmp_path)
    res = cal.set_middle(bus)
    assert len(res) == 6
    for sid in cal.IDS:
        assert abs(present(bus, sid) - 2047) <= 1
    assert bus.eeprom_violations == []
    assert set(torque_writes(bus)) <= {0}           # calibration never enables torque


def test_sweep_commit_writes_limits(bus, tmp_path):
    cal.begin(bus, tmp_path)
    cal.set_middle(bus)
    acc = cal.new_sweep()
    cal.sweep_sample(bus, acc)
    assert len(cal.validate_sweep(acc)) == 5         # nothing moved yet (informational only)
    # move each joint by hand to both ends
    lows = {1: 700, 2: 900, 3: 1000, 4: 1100, 5: 300, 6: 2000}
    highs = {1: 3300, 2: 3100, 3: 3000, 4: 2900, 5: 3900, 6: 3000}
    for sid in cal.IDS:
        bus.push(sid, lows[sid])
    cal.sweep_sample(bus, acc)
    for sid in cal.IDS:
        bus.push(sid, highs[sid])
    cal.sweep_sample(bus, acc)
    new = cal.commit(bus, acc)
    for x in new:
        if x["id"] == 5:                            # wrist roll stays full-turn
            assert (x["range_min"], x["range_max"]) == (0, 4095)
        else:
            assert x["range_min"] == lows[x["id"]] and x["range_max"] == highs[x["id"]]
    assert bus.mem[1][REG["Lock"][0]] == 1           # re-locked
    assert bus.eeprom_violations == []


def test_revert_restores_backup(bus, tmp_path):
    before = cal.read_calibration(bus)
    path = cal.begin(bus, tmp_path)
    cal.set_middle(bus)
    assert cal.read_calibration(bus) != before
    after = cal.revert(bus, path)
    assert after == before
    assert bus.eeprom_violations == []
    assert set(torque_writes(bus)) <= {0}


def test_eeprom_write_unacked_raises(bus):
    orig = bus.write

    def lossy(sid, addr, value, size):            # servo 3 never acks the unlock
        if sid == 3 and addr == REG["Lock"][0] and value == 0:
            return False
        return orig(sid, addr, value, size)
    bus.write = lossy
    with pytest.raises(cal.CalibrationError):
        cal._eeprom_write(bus, {3: [("Min_Position_Limit", 900)]})


def test_eeprom_write_readback_mismatch_raises(bus):
    orig = bus.write

    def liar(sid, addr, value, size):             # acks but the value never lands
        if addr == REG["Max_Position_Limit"][0]:
            return True
        return orig(sid, addr, value, size)
    bus.write = liar
    with pytest.raises(cal.CalibrationError, match="reads"):
        cal._eeprom_write(bus, {2: [("Max_Position_Limit", 3000)]})


def test_one_shot_commit_unswept_joint_keeps_old_limits(bus, tmp_path):
    """Only some joints swept: the others silently keep their old physical range (shifted
    into the new offset frame), wrist_roll stays 0..4095, min never equals max."""
    old = cal.read_calibration(bus)
    cal.begin(bus, tmp_path)
    mid = {r["id"]: r for r in cal.set_middle(bus)}
    acc = cal.new_sweep()
    cal.sweep_sample(bus, acc)                       # every joint at ~2047, nothing moved
    bus.push(1, 700)
    cal.sweep_sample(bus, acc)
    bus.push(1, 3300)
    cal.sweep_sample(bus, acc)                       # only shoulder_pan swept
    warnings = []
    new = cal.commit(bus, acc, old, warnings)       # no exception
    assert warnings == []
    by = {x["id"]: x for x in new}
    assert (by[1]["range_min"], by[1]["range_max"]) == (700, 3300)
    assert (by[5]["range_min"], by[5]["range_max"]) == (0, 4095)
    for o in old:
        sid = o["id"]
        if sid in (1, 5):
            continue
        # Same physical end stops in the new frame: every tick of the kept range must map back
        # (mod 4096) inside the old range; never the old numbers in the wrong frame.
        d = o["homing_offset"] - mid[sid]["offset"]
        mn, mx = by[sid]["range_min"], by[sid]["range_max"]
        assert 0 <= mn < mx <= 4095
        for t in (mn, mx):
            back = (t - d) % 4096
            assert o["range_min"] <= back <= o["range_max"], (sid, t, back, o)
        if mx - mn != o["range_max"] - o["range_min"]:      # clipped only when it wraps the seam
            assert o["range_min"] + d < 0 or o["range_max"] + d > 4095 or (o["range_min"] + d) % 4096 > (o["range_max"] + d) % 4096
    assert bus.eeprom_violations == []


def test_kept_range_wraps_modulo_4096():
    """Unswept joint whose offset moved a lot: the shift is taken mod 4096 (Present wraps)."""
    old = {"range_min": 1745, "range_max": 3211, "homing_offset": 1528}
    # d = 1528 - (-1721) = 3249 == -847 (mod 4096): same physical stops read 898..2364
    assert cal._kept_range(old, -1721) == (898, 2364)
    # crossing the seam: keep the larger piece that is still inside the old physical range
    old = {"range_min": 874, "range_max": 3051, "homing_offset": 1302}
    mn, mx = cal._kept_range(old, -1789)          # d = 3091 == -1005 -> -131..2046
    assert (mn, mx) == (0, 2046)
    assert cal._kept_range({"range_min": 10, "range_max": 4000, "homing_offset": 0}, 0) == (10, 4000)
    assert cal._kept_range(None, 5) == (0, 4095)


def test_one_shot_commit_readback_failure_is_a_warning(bus, tmp_path):
    old = cal.read_calibration(bus)
    cal.begin(bus, tmp_path)
    cal.set_middle(bus)
    acc = cal.new_sweep()
    for p in (800, 3000):
        for sid in cal.IDS:
            bus.push(sid, p)
        cal.sweep_sample(bus, acc)
    orig = bus.write

    def liar(sid, addr, value, size):             # servo 3 acks Max limit but it never lands
        if sid == 3 and addr == REG["Max_Position_Limit"][0]:
            return True
        return orig(sid, addr, value, size)
    bus.write = liar
    warnings = []
    new = cal.commit(bus, acc, old, warnings)
    assert len(warnings) == 1 and "servo 3" in warnings[0]
    by = {x["id"]: x for x in new}
    assert (by[2]["range_min"], by[2]["range_max"]) == (800, 3000)   # others still written
    assert bus.mem[3][REG["Lock"][0]] == 1                           # re-locked anyway


def test_shutdown_mid_wizard_restores_backup(tmp_path):
    """Server stopped after set_middle (limits opened to 0..4095): shutdown reverts the backup."""
    import asyncio
    from pathlib import Path as _P
    from server.app import ArmLab
    from server.arm import Arm

    cfg = json.loads((_P(__file__).resolve().parents[2] / "config.json").read_text())
    sim = SimBus(realtime=False)
    arm = Arm(sim, cfg)
    arm.connect()
    lab = ArmLab(arm, cfg, sim=True)
    arm.set_calibrating(True)
    lab.cal_backup = arm.run_exclusive(lambda b: cal.begin(b, tmp_path))
    arm.run_exclusive(cal.set_middle)
    lab.cal_step, lab.cal_eeprom_changed = "middle", True
    assert arm.lim[1] == (0, 4095)                # open limits right now
    asyncio.run(lab.shutdown())
    assert lab.cal_step is None
    sim.open()                                    # arm.stop() closed it
    c = cal.read_calibration(sim)
    for x in c:
        _pos, mn, mx, _off = SEED[x["id"]]
        assert (x["range_min"], x["range_max"]) == (mn, mx)


def test_app_two_click_flow_commits_on_done(tmp_path, monkeypatch):
    """cal_begin (works even while holding) -> cal_middle (starts the sweep) -> cal_done commits."""
    import asyncio
    from pathlib import Path as _P
    from server import app as app_mod
    from server.app import ArmLab
    from server.arm import Arm

    monkeypatch.setattr(app_mod, "CAL_DIR", tmp_path)
    cfg = json.loads((_P(__file__).resolve().parents[2] / "config.json").read_text())
    sim = SimBus(realtime=False)
    arm = Arm(sim, cfg)
    arm.connect()
    arm.arm()
    lab = ArmLab(arm, cfg, sim=True)
    old = cal.read_calibration(sim)

    async def flow():
        r = await lab.cmd_cal_begin({})
        assert r["backup"] and list((tmp_path / "sim").glob("backup-*.json"))   # sim: own folder
        assert arm.snapshot()["state"] == "CALIBRATING"
        await lab.cmd_cal_middle({})
        assert lab.cal_step == "sweep" and lab._sweep_task is not None
        sim.push(2, 900)
        arm.tick()
        await asyncio.sleep(0.12)
        sim.push(2, 3100)
        arm.tick()
        await asyncio.sleep(0.12)
        return await lab.cmd_cal_done({})

    res = asyncio.run(flow())
    by = {x["id"]: x for x in res["calibration"]}
    assert (by[2]["range_min"], by[2]["range_max"]) == (900, 3100)
    assert (by[5]["range_min"], by[5]["range_max"]) == (0, 4095)
    assert all(x["range_max"] > x["range_min"] for x in res["calibration"])
    assert len(res["kept"]) == 4 and res["warnings"] == []
    assert lab.cal_step is None and arm.snapshot()["state"] == "RELAXED"
    assert by[1]["range_max"] - by[1]["range_min"] == old[0]["range_max"] - old[0]["range_min"]


def test_backups_are_matched_to_the_board_serial(tmp_path):
    import json as _json
    import os as _os
    fdir, ldir = tmp_path / "f", tmp_path / "f" / "leader"
    bus = SimBus(realtime=False)
    bus.open()
    legacy = cal.backup(bus, fdir)                       # untagged, older
    _os.utime(legacy, (1, 1))
    a = cal.backup(bus, fdir, "5c94086722")
    _os.utime(a, (2, 2))
    b = cal.backup(bus, ldir, "5B90151232")
    _os.utime(b, (3, 3))
    assert _json.loads(open(a).read())["usb_serial"] == "5C94086722"
    assert cal.backup_serial(legacy) is None
    # each board gets its own backup, wherever it sits (after Swap arms the folders are crossed)
    assert cal.latest_backup(fdir, "5C94086722", also=(ldir,)) == a
    assert cal.latest_backup(fdir, "5B90151232", also=(ldir,)) == b
    assert cal.latest_backup(ldir, "5C94086722", also=(fdir,)) == a
    # never another board's backup; untagged only from the role's own folder
    assert cal.latest_backup(ldir, "XXXX", also=(fdir,)) is None
    assert cal.latest_backup(fdir, "XXXX", also=(ldir,)) == legacy
    assert cal.latest_backup(fdir) == a                  # no serial known: legacy newest
    # swap_arms stamps legacy backups (mtime kept)
    assert cal.tag_untagged_backups(fdir, "5C94086722") == 1
    assert cal.backup_serial(legacy) == "5C94086722" and _os.stat(legacy).st_mtime == 1
    assert cal.latest_backup(fdir, "XXXX", also=(ldir,)) is None
