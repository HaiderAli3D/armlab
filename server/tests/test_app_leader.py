"""App-level leader routing: hello/state fields, cal_* per arm, teleop/record commands, swap_arms.
Only simulated buses (never a real serial port)."""
import asyncio
import json
from pathlib import Path

import pytest

from server import app as app_mod
from server import calibration as cal
from server.app import ArmLab
from server.arm import Arm, ArmError
from server.leader import Leader
from server.sim import LEADER_SEED, SEED, SimBus

CFG_PATH = Path(__file__).resolve().parents[2] / "config.json"


def cfg():
    c = json.loads(CFG_PATH.read_text())
    # config.json also holds what THIS computer learned about its boards: tests start from
    # the two boards of the original setup, whatever has been plugged in since.
    c["known_boards"] = {"5C94086722": "follower", "5B90151232": "leader"}
    c["follower"] = dict(c.get("follower") or {}, usb_serial="5C94086722")
    c["leader"] = dict(c.get("leader") or {}, usb_serial="5B90151232")
    c.pop("board_pairs", None)
    c.pop("idle_after_s", None)
    return c


def make_lab(tmp_path, monkeypatch, with_leader=True, sim=True, **kw):
    monkeypatch.setattr(app_mod, "CAL_DIR", tmp_path)
    c = kw.pop("config", None) or cfg()
    fbus = SimBus(port=kw.pop("fport", "SIM"), realtime=False)
    arm = Arm(fbus, c)
    arm.connect()
    ld = None
    lbus = None
    if with_leader:
        lbus = SimBus(port=kw.pop("lport", "SIM-LEADER"), realtime=False, seed=LEADER_SEED)
        ld = Leader(lbus, c)
        ld.connect()
    lab = ArmLab(arm, c, sim=sim, leader=ld, **kw)
    return lab, arm, ld, fbus, lbus


def test_hello_and_state_with_and_without_leader(tmp_path, monkeypatch):
    lab, arm, ld, *_ = make_lab(tmp_path, monkeypatch)
    lab.leader_calibration = cal.read_calibration(ld.bus)
    h = lab.hello()
    assert h["leader"]["port"] == "SIM-LEADER" and h["leader"]["connected"] and h["leader"]["sim"]
    assert h["leader"]["enabled"] is True and h["follower"]["port"] == "SIM"
    assert len(h["leader_calibration"]) == 6 and h["leader_uncalibrated"] is False
    snap = lab.leader_snapshot()
    assert snap["state"] == "LIVE" and len(snap["joints"]) == 6
    assert arm.snapshot()["teleop"] is None
    lab2, *_ = make_lab(tmp_path, monkeypatch, with_leader=False)
    h2 = lab2.hello()
    assert h2["leader"]["port"] is None and h2["leader"]["connected"] is False
    assert h2["leader_calibration"] == [] and h2["leader_uncalibrated"] is False
    # leader enabled but no board plugged in (the sim watcher is active): ABSENT, not NONE
    assert lab2.leader_snapshot() == {**app_mod.NO_LEADER, "state": "ABSENT"}
    lab3, *_ = make_lab(tmp_path, monkeypatch, with_leader=False, leader_wanted=False)
    assert lab3.leader_snapshot() == app_mod.NO_LEADER          # --no-leader: NONE
    assert app_mod.leader_uncalibrated([{"id": i, "range_min": 0, "range_max": 4095, "homing_offset": 0}
                                        for i in range(1, 7)])


def test_teleop_and_record_commands(tmp_path, monkeypatch):
    lab, arm, ld, fbus, lbus = make_lab(tmp_path, monkeypatch)

    async def flow():
        r = await lab.cmd_record_start({})
        assert r == {"teleop_started": True}
        assert arm.snapshot()["state"] == "TELEOP"
        # the catch-up glide is not recorded: run until following, then record a bit
        n_follow = 0
        for _ in range(2000):
            fbus.step(0.02)
            ld.tick()
            arm.tick()
            if arm.tele_phase == "catchup":
                assert arm.rec_buf == []
            else:
                n_follow += 1
                if n_follow >= 30:
                    break
            await asyncio.sleep(0.001)
        assert n_follow >= 30
        rec = await lab.cmd_record_stop({})
        assert rec["frames"] >= 1 and rec["interp"] == "linear"
        assert (await lab.cmd_record_start({}))["teleop_started"] is False
        await lab.cmd_teleop_stop({})
        assert arm.snapshot()["state"] == "HOLDING"
        await lab.cmd_play({"keyframes": rec["keyframes"], "name": "rec", "interp": "linear"})
        assert arm.player.interp == "linear"
        with pytest.raises(ValueError):
            await lab.cmd_play({"keyframes": rec["keyframes"], "interp": "cubic"})
    asyncio.run(flow())


def test_teleop_refused_without_leader_or_during_wizard(tmp_path, monkeypatch):
    lab, arm, ld, *_ = make_lab(tmp_path, monkeypatch)
    lab2, *_ = make_lab(tmp_path, monkeypatch, with_leader=False)

    async def flow():
        with pytest.raises(ArmError, match="No leader"):
            await lab2.cmd_teleop_start({})
        await lab.cmd_cal_begin({"arm": "follower"})
        with pytest.raises(ArmError, match="calibration"):
            await lab.cmd_teleop_start({})
        await lab.cmd_cal_cancel({})
        await lab.cmd_cal_begin({"arm": "leader"})
        with pytest.raises(ArmError, match="calibration"):
            await lab.cmd_teleop_start({})
        with pytest.raises(ArmError, match="running on the leader"):
            await lab.cmd_cal_middle({"arm": "follower"})
        await lab.cmd_cal_cancel({"arm": "leader"})
        assert ld.state == "LIVE"
        assert (await lab.cmd_teleop_start({}))["phase"] == "catchup"
    asyncio.run(flow())


def test_leader_wizard_end_to_end(tmp_path, monkeypatch):
    lab, arm, ld, fbus, lbus = make_lab(tmp_path, monkeypatch)
    follower_before = cal.read_calibration(fbus)

    async def flow():
        await lab.cmd_teleop_start({})
        r = await lab.cmd_cal_begin({"arm": "leader"})
        assert r["arm"] == "leader" and Path(r["backup"]).parent == tmp_path / "sim" / "leader"
        assert ld.state == "CALIBRATING" and arm.snapshot()["state"] == "HOLDING"   # teleop ended
        await lab.cmd_cal_middle({})
        assert lab.cal_step == "sweep" and lab.cal_arm == "leader"
        for raw in (900, 3100):
            lbus.push(2, raw)
            ld.tick()
            await asyncio.sleep(0.12)
        return await lab.cmd_cal_done({"arm": "leader"})

    res = asyncio.run(flow())
    by = {x["id"]: x for x in res["calibration"]}
    assert (by[2]["range_min"], by[2]["range_max"]) == (900, 3100)
    assert res["arm"] == "leader" and lab.leader_calibration == res["calibration"]
    assert ld.state == "LIVE" and lab.cal_step is None and lab.cal_arm is None
    assert cal.read_calibration(fbus) == follower_before      # follower untouched
    # leader backups are separate; revert uses the newest leader backup
    r = asyncio.run(lab.cmd_cal_revert({"arm": "leader"}))
    assert Path(r["backup"]).parent == tmp_path / "sim" / "leader"
    by = {x["id"]: x for x in r["calibration"]}
    assert (by[2]["range_min"], by[2]["range_max"]) == (SEED[2][1], SEED[2][2])
    # leader writes: torque 0 + calibration EEPROM only
    allowed = {app_mod.calib.REG[n][0] for n in ("Torque_Enable", "Lock", "Homing_Offset",
                                                    "Min_Position_Limit", "Max_Position_Limit")}
    assert all(a in allowed for _s, a, _v, _z in lbus.write_log)
    assert all(v == 0 for _s, a, v, _z in lbus.write_log if a == app_mod.calib.REG["Torque_Enable"][0])


def test_cal_read_and_export_per_arm(tmp_path, monkeypatch):
    lab, arm, ld, *_ = make_lab(tmp_path, monkeypatch)

    async def flow():
        r = await lab.cmd_cal_read({"arm": "leader"})
        assert r["arm"] == "leader" and len(r["calibration"]) == 6
        assert (await lab.cmd_cal_read({}))["arm"] == "follower"
        e = await lab.cmd_cal_export({"arm": "leader"})
        assert Path(e["path"]) == tmp_path / "sim" / "lerobot_so101_leader.json"   # sim -> calibration/sim/
        assert json.loads(Path(e["path"]).read_text())["shoulder_pan"]["range_min"] == SEED[1][1]
        f = await lab.cmd_cal_export({})
        assert Path(f["path"]) == tmp_path / "sim" / "lerobot_so101_follower.json"
        with pytest.raises(ValueError):
            await lab.cmd_cal_read({"arm": "both"})
    asyncio.run(flow())


def test_shutdown_mid_leader_wizard_reverts(tmp_path, monkeypatch):
    lab, arm, ld, fbus, lbus = make_lab(tmp_path, monkeypatch)

    async def flow():
        await lab.cmd_cal_begin({"arm": "leader"})
        await lab.cmd_cal_middle({})
        assert ld.lim[1] == (0, 4095)
        await lab.shutdown()
    asyncio.run(flow())
    lbus.open()
    c = {x["id"]: x for x in cal.read_calibration(lbus)}
    assert (c[2]["range_min"], c[2]["range_max"]) == (SEED[2][1], SEED[2][2])


def test_reconnect_leader_creates_sim_leader(tmp_path, monkeypatch):
    lab, arm, ld, *_ = make_lab(tmp_path, monkeypatch, with_leader=False)

    async def flow():
        await lab.cmd_reconnect({"arm": "leader"})
        assert lab.leader is not None and lab.leader.port == "SIM-LEADER"
        lab.leader.stop()
    asyncio.run(flow())


def test_swap_arms_in_sim_and_refused_with_one_board(tmp_path, monkeypatch):
    lab, arm, ld, *_ = make_lab(tmp_path, monkeypatch)
    r = asyncio.run(lab.cmd_swap_arms({}))
    assert r["follower"]["usb_serial"] == "SIML" and r["leader"]["usb_serial"] == "SIMF"
    assert arm.bus.port == "SIM-LEADER" and lab.leader.port == "SIM"
    lab.known.clear()
    lab2, *_ = make_lab(tmp_path, monkeypatch, with_leader=False, leader_wanted=False)
    with pytest.raises(ArmError, match="both arms"):
        asyncio.run(lab2.cmd_swap_arms({}))


def test_swap_arms_swaps_roles_and_buses(tmp_path, monkeypatch):
    """Simulated buses dressed up as real ports (is_sim False); nothing touches a real port."""
    lab, arm, ld, c, cpath, made = _real_swap_lab(tmp_path, monkeypatch)
    fbus, lbus = arm.bus, ld.bus
    r = asyncio.run(lab.cmd_swap_arms({}))
    assert r["follower"] == {"port": "COMB", "usb_serial": "5B90151232"}
    assert r["leader"] == {"port": "COMA", "usb_serial": "5C94086722"}
    disk = json.loads(cpath.read_text())
    assert disk["known_boards"] == {"5C94086722": "leader", "5B90151232": "follower"}
    assert disk["leader"]["stale_ms"] == 150 and disk["joints"] == c["joints"]   # other keys kept
    assert c["known_boards"]["5B90151232"] == "follower"          # in-memory cfg too
    assert arm.bus.port == "COMB" and lab.leader.port == "COMA" and lab.leader.state == "LIVE"
    assert not fbus.is_open and not lbus.is_open
    assert {b["port"]: (b["role"], b["how"]) for b in r["boards"]} == {
        "COMA": ("leader", "manual"), "COMB": ("follower", "manual")}
    # the new leader board only ever got torque 0
    newl = [b for b in made if b.port == "COMA"][-1]
    ta = app_mod.calib.REG["Torque_Enable"][0]
    assert newl.write_log and all(a == ta and v == 0 for _s, a, v, _z in newl.write_log)
    # swapping again goes back
    asyncio.run(lab.cmd_swap_arms({}))
    assert arm.bus.port == "COMA" and lab.leader.port == "COMB"
    lab.leader.stop()


def _real_swap_lab(tmp_path, monkeypatch, ports_info=None):
    """Follower on COMA, leader on COMB; boards are SimBuses dressed up as real ports."""
    class FakeReal(SimBus):
        is_sim = False

    c = cfg()
    cpath = tmp_path / "config.json"
    cpath.write_text(json.dumps(c, indent=2))
    made = []

    def factory(port):
        b = FakeReal(port=port, realtime=False, seed=LEADER_SEED if port == "COMA" else SEED)
        made.append(b)
        return b

    monkeypatch.setattr(app_mod, "CAL_DIR", tmp_path / "cal")
    fbus = FakeReal(port="COMA", realtime=False)
    lbus = FakeReal(port="COMB", realtime=False, seed=LEADER_SEED)
    arm = Arm(fbus, c)
    arm.connect()
    ld = Leader(lbus, c)
    ld.connect()
    info = ports_info or {"follower": {"port": "COMA", "usb_serial": "5C94086722"},
                          "leader": {"port": "COMB", "usb_serial": "5B90151232"}}
    lab = ArmLab(arm, c, sim=False, leader=ld, ports_info=info, config_path=cpath, bus_factory=factory)
    return lab, arm, ld, c, cpath, made


def test_swap_arms_remembers_detected_serials(tmp_path, monkeypatch):
    """Boards XA/XB match no configured serial: the swap is remembered in known_boards."""
    info = {"follower": {"port": "COMA", "usb_serial": "XA"},
            "leader": {"port": "COMB", "usb_serial": "XB"}}
    lab, arm, ld, c, cpath, _ = _real_swap_lab(tmp_path, monkeypatch, ports_info=info)
    asyncio.run(lab.cmd_swap_arms({}))
    disk = json.loads(cpath.read_text())
    assert disk["known_boards"]["XB"] == "follower" and disk["known_boards"]["XA"] == "leader"
    lab.leader.stop()


def test_revert_after_swap_uses_this_boards_backup(tmp_path, monkeypatch):
    """A leader backup of board 5B90... must not be restored onto board 5C94... after a swap."""
    lab, arm, ld, c, cpath, _ = _real_swap_lab(tmp_path, monkeypatch)
    lab.cal_dir.mkdir(parents=True, exist_ok=True)
    legacy_f = cal.backup(arm.bus, lab.cal_dir)                       # untagged follower backup
    lb = ld.run_exclusive(lambda b: cal.backup(b, lab.leader_cal_dir, "5B90151232"))
    asyncio.run(lab.cmd_swap_arms({}))
    assert cal.backup_serial(legacy_f) == "5C94086722"                # stamped before the swap
    assert lab._board_serial("leader") == "5C94086722"
    r = asyncio.run(lab.cmd_cal_revert({"arm": "leader"}))
    assert r["backup"] == legacy_f                                    # this board's, not lb
    r = asyncio.run(lab.cmd_cal_revert({"arm": "follower"}))
    assert r["backup"] == lb
