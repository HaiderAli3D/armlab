"""Motor setup (PROTOCOL.md "Motor setup"): collision detection, NEEDS_SETUP connect, chain-walk
and loose wizards, wrong-baud fix, resume, and the leader write guard. Simulated / fake buses
only (never a real serial port)."""
import asyncio
import json
from pathlib import Path

import pytest

from server import app as app_mod
from server import motor_setup as ms
from server.app import ArmLab
from server.arm import NUMBER_FIRST, Arm, ArmError
from server.feetech import FeetechBus, REG, checksum, INST_PING, INST_READ
from server.leader import Leader, LeaderWriteRefused
from server.sim import LEADER_SEED, SimBus

CFG_PATH = Path(__file__).resolve().parents[2] / "config.json"
ALLOWED_LEADER = {REG["Lock"][0], REG["ID"][0], REG["Baud_Rate"][0]}


def cfg():
    return json.loads(CFG_PATH.read_text())


# ============================================================================ byte level
class FakeSerial:
    def __init__(self, responder):
        self.responder = responder
        self.rx = bytearray()
        self.tx = []
        self.baudrate = 1_000_000
        self.timeout = 0.01

    def write(self, data):
        self.tx.append(bytes(data))
        self.rx += self.responder(bytes(data), self.baudrate)
        return len(data)

    def read(self, n):
        out = bytes(self.rx[:n])
        del self.rx[:n]
        return out

    @property
    def in_waiting(self):
        return len(self.rx)

    def reset_input_buffer(self):
        self.rx.clear()

    def close(self):
        pass


def status(sid, params=b""):
    body = bytes([sid, len(params) + 2, 0]) + bytes(params)
    return b"\xff\xff" + body + bytes([checksum(body)])


def motors_responder(motors):
    """motors: list of dicts {id, pos, baud}. Several on one id -> their replies overlap."""
    def resp(pkt, baud):
        sid, ins = pkt[2], pkt[4]
        out = []
        for m in motors:
            if m["id"] != sid or m.get("baud", 1_000_000) != baud:
                continue
            if ins == INST_PING:
                out.append(status(sid))
            elif ins == INST_READ:
                addr, size = pkt[5], pkt[6]
                val = m["pos"] if addr == REG["Present_Position"][0] else 777
                out.append(status(sid, int(val).to_bytes(size, "little")))
        if len(out) > 1:          # colliding replies: AND them together, plus a stray tail
            n = max(map(len, out))
            junk = bytearray(b"\xff" * n)
            for o in out:
                for i, b in enumerate(o):
                    junk[i] &= b
            return bytes(junk) + b"\x00"
        return out[0] if out else b""
    return resp


def fake_bus(motors):
    fake = FakeSerial(motors_responder(motors))
    bus = FeetechBus("FAKE", timeout=0.01, serial_factory=lambda p, b, t: fake)
    bus.open()
    return bus, fake


def test_raw_classification_byte_level():
    bus, fake = fake_bus([{"id": 3, "pos": 1000}])
    assert bus.ping_raw(3)[0] == "ok"
    st, raw, val = bus.read_raw(3, 56, 2)
    assert st == "ok" and val == 1000
    assert bus.ping_raw(4) == ("none", b"")
    # echo of our own packet is stripped
    fake.responder = lambda pkt, baud: pkt + status(3)
    assert bus.ping_raw(3)[0] == "ok"
    # two clean packets back to back, bad checksum, partial packet, wrong id -> garbled
    for junk in (status(3) + status(3), status(3)[:-1] + b"\x00", status(3)[:4],
                 status(5)):
        fake.responder = lambda pkt, baud, j=junk: j
        assert bus.ping_raw(3)[0] == "garbled", junk


def test_collision_detected_by_probe_and_scan_on_fake_serial():
    bus, _ = fake_bus([{"id": 1, "pos": 100}, {"id": 1, "pos": 3000}, {"id": 2, "pos": 5},
                       {"id": 7, "pos": 5, "baud": 57_600}])
    assert ms.probe(bus, 1)["status"] == "collision"
    assert ms.probe(bus, 2) == {"status": "ok", "model": 777}
    res = ms.scan(bus, ids=range(0, 9), bauds=(1_000_000, 57_600), expected=(1, 2))
    assert res["duplicates"] == [1]
    assert [m["id"] for m in res["motors"]] == [2, 7]
    assert res["wrong_baud"] == [{"id": 7, "baud": 57_600}]
    assert res["ok"] is False and bus.baud == 1_000_000          # baud restored


def test_identical_ping_overlap_caught_by_position_reads():
    """Two motors whose PING replies overlap cleanly still collide on the position read."""
    bus, fake = fake_bus([{"id": 1, "pos": 100}, {"id": 1, "pos": 3000}])
    inner = fake.responder

    def resp(pkt, baud):
        if pkt[4] == INST_PING:
            return status(1)      # identical replies look like one
        return inner(pkt, baud)
    fake.responder = resp
    assert ms.probe(bus, 1)["status"] == "collision"


# ============================================================================ SimBus
def test_simbus_fresh_duplicates_and_wiring():
    sim = SimBus(realtime=False, fresh=True)
    sim.open()
    assert not sim.ping(1) and sim.read(1, 56, 2) is None
    assert sim.ping_raw(1)[0] == "garbled"
    assert sim.sync_read([1], 56, 2) == {}
    assert sim.write(1, REG["Lock"][0], 0, 1) is False            # reaches all, no clean ack
    assert all(sim.mem[s][REG["Lock"][0]] == 0 for s in range(1, 7))
    res = ms.scan(sim)
    assert res["duplicates"] == [1] and res["missing"] == [2, 3, 4, 5, 6]
    assert res["key"] == "duplicates" and not res["ok"]
    sim.set_wiring(connected_upto=1)
    assert sim.ping(1) and ms.scan(sim)["motors"] == [{"id": 1, "model": 777, "baud": 1_000_000}]
    sim.set_wiring(loose=True, plugged=4)
    assert sim.ping(1) and sim._targets(1) == [4]
    sim.set_wiring(plugged=None)
    assert ms.scan(sim)["key"] == "no_motors"


def test_scan_summary_texts():
    sim = SimBus(realtime=False)
    sim.open()
    good = ms.scan(sim)
    assert good["ok"] and good["key"] == "all_good" and good["missing"] == []
    sim2 = SimBus(realtime=False, bauds={3: 57_600})
    sim2.open()
    r = ms.scan(sim2, bauds=ms.SWEEP_BAUDS)
    assert r["wrong_baud"] == [{"id": 3, "baud": 57_600}] and r["key"] == "wrong_baud"
    assert "Motor 3" in r["summary"]


# ============================================================================ connect
def test_arm_needs_setup_on_shared_ids_without_writes():
    sim = SimBus(realtime=False, fresh=True)
    arm = Arm(sim, cfg())
    arm.connect()
    s = arm.snapshot()
    assert s["state"] == "NEEDS_SETUP" and s["setup_summary"]["duplicates"] == [1]
    assert sim.write_log == []
    with pytest.raises(ArmError, match="Number the motors"):
        arm.arm()
    with pytest.raises(ArmError, match="Number the motors"):
        arm.set_target([0, 0, 0, 0, 0, 0])
    arm.relax()                                  # no-op
    with pytest.raises(ArmError):
        arm.set_calibrating(True)
    for _ in range(10):
        arm.tick()
    assert arm.state == "NEEDS_SETUP" and sim.write_log == []
    ev = arm.drain_events()
    assert ev and ev[-1]["data"].get("setup") is True


def test_missing_only_still_faults():
    sim = SimBus(realtime=False)
    sim.offline = {3}
    arm = Arm(sim, cfg())
    with pytest.raises(ArmError):
        arm.connect()
    assert arm.state == "FAULT"


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_leader_needs_setup_no_retry_no_writes():
    bus = SimBus(realtime=False, fresh=True, seed=LEADER_SEED, drift=True)
    clock = Clock()
    ld = Leader(bus, cfg(), clock=clock)
    ld.connect()
    assert ld.state == "NEEDS_SETUP"
    snap = ld.snapshot()
    assert snap["setup_summary"]["duplicates"] == [1] and snap["connected"] is False
    assert ld.frame() is None and all(j["raw"] is None for j in snap["joints"])
    ev = ld.drain_events()
    assert ev[-1]["data"] == {"connected": False, "port": "SIM", "error": None, "setup": True}
    for _ in range(300):                        # 6 s: no retry loop
        clock.t += 0.02
        ld.tick()
    assert ld.state == "NEEDS_SETUP" and bus.write_log == []
    with pytest.raises(ArmError):
        ld.run_exclusive(lambda b: None, 5.0, True)   # setup window only in MOTOR_SETUP
    with pytest.raises(LeaderWriteRefused):
        ld._g.write(1, REG["ID"][0], 2, 1)


# ============================================================================ app helpers
def make_lab(tmp_path, monkeypatch, fresh_leader=False, fresh_follower=False, fkw=None, lkw=None,
             with_leader=True):
    monkeypatch.setattr(app_mod, "CAL_DIR", tmp_path)
    c = cfg()
    fbus = SimBus(port="SIM", realtime=False, fresh=fresh_follower, **(fkw or {}))
    arm = Arm(fbus, c)
    try:
        arm.connect()
    except ArmError:
        pass
    ld = lbus = None
    if with_leader:
        lbus = SimBus(port="SIM-LEADER", realtime=False, seed=LEADER_SEED, drift=True,
                      fresh=fresh_leader, **(lkw or {}))
        ld = Leader(lbus, c)
        try:
            ld.connect()
        except ArmError:
            pass
    lab = ArmLab(arm, c, sim=True, leader=ld)
    lab._ms_autopoll = False
    return lab, arm, ld, fbus, lbus


async def wiggle(lab, bus, slot):
    bus.sim_wiggle(slot)
    for _ in range(30):
        bus.step(0.03)
        if await lab._ms_poll_once():
            return True
    return False


def slot_ids(bus):
    return {s: bus._slot_id(s) for s in range(1, 7)}


def assert_leader_safe(bus):
    for sid, addr, val, size in bus.write_log:
        if addr == REG["Torque_Enable"][0]:
            assert val == 0
        else:
            assert addr in ALLOWED_LEADER, (sid, addr, val)


# ============================================================================ wizard: chain
def test_chain_walk_leader_all_on_id1(tmp_path, monkeypatch):
    lab, arm, ld, fbus, lbus = make_lab(tmp_path, monkeypatch, fresh_leader=True)
    assert ld.state == "NEEDS_SETUP"
    arm.arm()

    async def flow():
        r = await lab.cmd_motors_setup_begin({"arm": "leader", "method": "chain"})
        f = r["motors_setup"]
        assert f["phase"] == "instruct" and f["step"] == 1 and f["cable"] == {"reach": 1, "unplug_after": 1}
        assert ld.state == "MOTOR_SETUP" and lbus.drift_hold
        assert "first motor" in f["message"]
        # everything still plugged in: the new motors collide
        f = (await lab.cmd_motors_setup_check({}))["motors_setup"]
        assert f["phase"] == "instruct" and f["hint"]["key"] == "too_many_shared"
        await lab.cmd_sim_cable({"arm": "leader", "connected_upto": 0})
        f = (await lab.cmd_motors_setup_check({"bauds": True}))["motors_setup"]
        assert f["hint"]["key"] == "none_new_power"
        for k in range(1, 7):
            await lab.cmd_sim_cable({"arm": "leader", "connected_upto": k})
            f = (await lab.cmd_motors_setup_check({}))["motors_setup"]
            assert f["phase"] == "wiggle", f
            assert f["found"]["id"] == 10 + k and f["expected_joint"] == k
            assert f["wiggle"]["level"] == 0
            # drift is held: no false detection without a wiggle
            for _ in range(10):
                lbus.step(0.1)
                assert not await lab._ms_poll_once()
            assert await wiggle(lab, lbus, k)
            f = lab.ms.to_frame()
            assert f["phase"] == "found" and f["found"]["joint"] == k and f["found"]["auto"]
            r = await lab.cmd_motors_setup_next({})
        assert r["motors_setup"]["phase"] == "done" and r["scan"]["ok"]
        assert lab.ms.to_frame()["done"]["ok"]
        assert slot_ids(lbus) == {s: s for s in range(1, 7)}
        assert ld.state == "LIVE" and not lbus.drift_hold
        assert not ms.session_path(lab.cal_dir).exists()
        await lab.cmd_motors_setup_cancel({})
        assert lab.ms is None
    asyncio.run(flow())
    assert_leader_safe(lbus)
    assert arm.state in ("HOLDING", "RELAXED")     # follower not involved


def test_chain_order_differs_resolved_by_override(tmp_path, monkeypatch):
    # cable order board -> 1 -> 2 -> 3 -> 5 -> 4 -> 6
    lab, arm, ld, fbus, lbus = make_lab(tmp_path, monkeypatch, fresh_follower=True,
                                        fkw={"chain": [1, 2, 3, 5, 4, 6]}, with_leader=False)
    assert arm.state == "NEEDS_SETUP"

    async def flow():
        await lab.cmd_motors_setup_begin({"arm": "follower", "method": "chain"})
        assert arm.state == "MOTOR_SETUP"
        for k in range(1, 7):
            await lab.cmd_sim_cable({"arm": "follower", "connected_upto": k})
            f = (await lab.cmd_motors_setup_check({}))["motors_setup"]
            assert f["phase"] == "wiggle"
            slot = fbus.chain[k - 1]
            if k == 4:
                assert f["expected_joint"] == 4
                assert not await wiggle(lab, fbus, 4)      # wiggling joint 4 moves nothing here
                lab.ms.wig_since -= 9
                assert lab.ms.to_frame()["hint"]["key"] == "wiggle_help"
                with pytest.raises(ms.MotorSetupError):
                    await lab.cmd_motors_setup_assign_joint({"joint": 3})   # taken
                f = (await lab.cmd_motors_setup_assign_joint({"joint": 5}))["motors_setup"]
                assert f["phase"] == "found" and f["found"]["joint"] == 5 and not f["found"]["auto"]
            else:
                if k == 5:
                    assert f["expected_joint"] == 4                  # 5 is taken
                assert await wiggle(lab, fbus, slot)
                assert lab.ms.parked[10 + k] == slot
            await lab.cmd_motors_setup_next({})
        assert lab.ms.phase == "done"
    asyncio.run(flow())
    assert slot_ids(fbus) == {s: s for s in range(1, 7)}
    assert arm.state == "RELAXED"


def test_chain_back_and_already_good(tmp_path, monkeypatch):
    lab, arm, ld, fbus, lbus = make_lab(tmp_path, monkeypatch)

    async def flow():
        r = await lab.cmd_motors_setup_begin({"arm": "follower", "method": "chain"})
        assert r["motors_setup"]["phase"] == "done" and r["motors_setup"]["key"] == "already_good"
        assert arm.state == "RELAXED" and fbus.eeprom_violations == []
        await lab.cmd_motors_setup_cancel({})
        # leader: walk 2 steps, go back
        lab2, arm2, ld2, _, lb2 = make_lab(tmp_path, monkeypatch, fresh_leader=True)
        await lab2.cmd_motors_setup_begin({"arm": "leader", "method": "chain"})
        await lab2.cmd_sim_cable({"arm": "leader", "connected_upto": 1})
        await lab2.cmd_motors_setup_check({})
        assert await wiggle(lab2, lb2, 1)
        await lab2.cmd_motors_setup_next({})
        f = (await lab2.cmd_motors_setup_back({}))["motors_setup"]
        assert f["step"] == 1 and f["phase"] == "instruct" and f["parked"] == {}
        f = (await lab2.cmd_motors_setup_check({}))["motors_setup"]   # re-park 11 without writes
        assert f["phase"] == "wiggle" and f["found"]["from_id"] == 11
        with pytest.raises(ArmError):
            await lab2.cmd_motors_setup_begin({"arm": "follower", "method": "chain"})
        with pytest.raises(ArmError):
            await lab2.cmd_cal_begin({"arm": "follower"})
        with pytest.raises(ArmError):
            await lab2.cmd_motors_setup_finish({})
    asyncio.run(flow())


# ============================================================================ wizard: loose
def test_loose_method_with_wrong_baud_motor(tmp_path, monkeypatch):
    lab, arm, ld, fbus, lbus = make_lab(tmp_path, monkeypatch, fresh_follower=True,
                                        fkw={"bauds": {3: 57_600}}, with_leader=False)

    async def flow():
        r = await lab.cmd_motors_setup_begin({"arm": "follower", "method": "loose"})
        f = r["motors_setup"]
        assert f["plug"] == {"joint": 6} and f["key"] == "loose_step"
        f = (await lab.cmd_motors_setup_check({}))["motors_setup"]          # all plugged
        assert f["hint"]["key"] == "too_many_loose"
        await lab.cmd_sim_plug({"arm": "follower", "joint": None})
        f = (await lab.cmd_motors_setup_check({}))["motors_setup"]
        assert f["hint"]["key"] == "none_new_loose"
        for k, j in enumerate(ms.LOOSE_ORDER, start=1):
            await lab.cmd_sim_plug({"arm": "follower", "joint": j})
            f = (await lab.cmd_motors_setup_check({"bauds": j == 3}))["motors_setup"]
            assert f["phase"] == "found", f
            assert f["found"]["id"] == j and fbus._slot_id(j) == j
            assert fbus._slot_baud(j) == 1_000_000
            if j == 3:
                assert f["found"]["from_baud"] == 57_600
            if k == 2:   # re-plugging an already numbered motor is caught
                await lab.cmd_motors_setup_back({})
                await lab.cmd_motors_setup_check({})
            if k == 3:
                await lab.cmd_motors_setup_next({})
                await lab.cmd_sim_plug({"arm": "follower", "joint": 6})
                f = (await lab.cmd_motors_setup_check({}))["motors_setup"]
                assert f["hint"]["key"] == "loose_wrong_motor"
                await lab.cmd_motors_setup_back({})
                await lab.cmd_sim_plug({"arm": "follower", "joint": 4})
                await lab.cmd_motors_setup_check({})
            r = await lab.cmd_motors_setup_next({})
        assert lab.ms.phase == "done" and lab.ms.key == "loose_done"
        # only the last motor (1) is plugged: quiet NEEDS_SETUP (missing 2..6), not a FAULT alarm
        assert arm.state == "NEEDS_SETUP", arm.state
        assert arm.setup_summary["missing"] == [2, 3, 4, 5, 6]
        await lab.cmd_motors_setup_cancel({})
        await lab.cmd_sim_cable({"arm": "follower", "connected_upto": 6})
        res = await lab.cmd_motors_scan({"arm": "follower"})              # all plugged -> ok
        assert res["ok"] and arm.state == "RELAXED"
    asyncio.run(flow())
    assert slot_ids(fbus) == {s: s for s in range(1, 7)}
    arm.reconnect()
    assert arm.state == "RELAXED"


# ============================================================================ fix baud
def test_fix_baud_shortcut(tmp_path, monkeypatch):
    lab, arm, ld, fbus, lbus = make_lab(tmp_path, monkeypatch, fkw={"bauds": {3: 57_600}},
                                        with_leader=False)
    assert arm.state == "FAULT"

    async def flow():
        r = await lab.cmd_motors_scan({"arm": "follower", "bauds": True})
        assert r["wrong_baud"] == [{"id": 3, "baud": 57_600}] and r["arm"] == "follower"
        r = await lab.cmd_motors_fix_baud({"arm": "follower", "id": 3, "baud": 57_600})
        assert r["scan"]["ok"] and r["baud"] == 1_000_000
    asyncio.run(flow())
    assert arm.state == "RELAXED" and fbus._slot_baud(3) == 1_000_000


def test_scan_ok_reconnects_needs_setup_arm(tmp_path, monkeypatch):
    lab, arm, ld, fbus, lbus = make_lab(tmp_path, monkeypatch, fresh_leader=True)

    async def flow():
        r = await lab.cmd_motors_scan({"arm": "leader"})
        assert r["duplicates"] == [1] and ld.snapshot()["setup_summary"]["duplicates"] == [1]
        # someone fixes the ids behind our back
        for s in range(1, 7):
            lbus._set(s, "ID", s)
        r = await lab.cmd_motors_scan({"arm": "leader"})
        assert r["ok"]
        assert ld.state == "LIVE"
    asyncio.run(flow())


# ============================================================================ resume
def test_resume_after_restart_and_cancel_keeps_progress(tmp_path, monkeypatch):
    lab, arm, ld, fbus, lbus = make_lab(tmp_path, monkeypatch, fresh_leader=True)

    async def first():
        await lab.cmd_motors_setup_begin({"arm": "leader", "method": "chain"})
        for k in (1, 2):
            await lab.cmd_sim_cable({"arm": "leader", "connected_upto": k})
            await lab.cmd_motors_setup_check({})
            assert await wiggle(lab, lbus, k)
            await lab.cmd_motors_setup_next({})
        snap = {}
        lab._add_motor_frames(snap)                  # page reload: the frame is still there
        assert snap["motors_setup"]["step"] == 3 and snap["motors_setup_saved"] is None
        assert snap["sim_wiring"]["leader"]["connected_upto"] == 2
    asyncio.run(first())
    saved = json.loads(ms.session_path(lab.cal_dir).read_text())
    assert saved["step"] == 3 and saved["parked"] == {"11": 1, "12": 2}

    # server restart: a new app + leader on the same (half numbered) bus
    ld2 = Leader(lbus, cfg())
    lbus.set_drift_hold(False)
    ld2.connect()
    assert ld2.state == "NEEDS_SETUP"              # 11, 12 answer: unusual ids
    assert ld2.snapshot()["setup_summary"]["unexpected_ids"] == [11, 12]
    lab2 = ArmLab(arm, cfg(), sim=True, leader=ld2)
    lab2._ms_autopoll = False
    snap = {}
    lab2._add_motor_frames(snap)
    assert snap["motors_setup"] is None
    assert snap["motors_setup_saved"] == {"arm": "leader", "method": "chain", "step": 3,
                                          "total": 6, "parked_count": 2}

    async def second():
        f = (await lab2.cmd_motors_setup_begin({"arm": "leader", "method": "chain"}))["motors_setup"]
        assert f["step"] == 3 and f["parked"] == {"11": 1, "12": 2}
        await lab2.cmd_sim_cable({"arm": "leader", "connected_upto": 3})
        await lab2.cmd_motors_setup_check({})
        assert await wiggle(lab2, lbus, 3)
        await lab2.cmd_motors_setup_next({})
        await lab2.cmd_motors_setup_cancel({})       # keeps the file
        assert ld2.state == "NEEDS_SETUP"
        assert json.loads(ms.session_path(lab2.cal_dir).read_text())["step"] == 4
        f = (await lab2.cmd_motors_setup_begin({"arm": "leader", "method": "chain"}))["motors_setup"]
        assert f["step"] == 4
        for k in (4, 5, 6):
            await lab2.cmd_sim_cable({"arm": "leader", "connected_upto": k})
            await lab2.cmd_motors_setup_check({})
            assert await wiggle(lab2, lbus, k)
            await lab2.cmd_motors_setup_next({})
        assert lab2.ms.phase == "done"
        await lab2.cmd_motors_setup_cancel({"discard": True})
    asyncio.run(second())
    assert slot_ids(lbus) == {s: s for s in range(1, 7)}
    assert ld2.state == "LIVE"
    assert not ms.session_path(lab2.cal_dir).exists()
    assert_leader_safe(lbus)


def test_sim_commands_refused_on_real_bus(tmp_path, monkeypatch):
    lab, *_ = make_lab(tmp_path, monkeypatch, with_leader=False)
    lab.sim = False

    async def flow():
        with pytest.raises(ArmError, match="Simulator only"):
            await lab.cmd_sim_cable({"arm": "follower", "connected_upto": 1})
        with pytest.raises(ArmError, match="No leader"):
            await lab.cmd_motors_setup_begin({"arm": "leader", "method": "chain"})
    asyncio.run(flow())


def test_set_id_refuses_when_not_single():
    sim = SimBus(realtime=False, fresh=True)
    sim.open()
    with pytest.raises(ms.MotorSetupError) as e:
        ms.set_id(sim, 1, 11)
    assert e.value.key == "too_many_ok"
    assert all(sim._slot_id(s) == 1 for s in range(1, 7))
    assert NUMBER_FIRST.startswith("Number")


# ============================================================================ review fixes
def test_wiggle_after_help_hint_asks_which_joint():
    """After the 'try the other joints' hint a detected wiggle is NOT labelled as the expected
    joint (the kid may have moved any joint): the kid has to tap it."""
    clock = Clock()
    s = ms.SetupSession("follower", "chain", [f"j{k}" for k in range(1, 7)], clock=clock)
    s.phase, s.wig_id, s.wig_since, s.found = "wiggle", 11, clock.t, {"id": 11, "joint": None, "auto": False}
    s.parked[11] = None
    clock.t += ms.WIGGLE_HELP_S + 1
    assert s.to_frame()["hint"]["key"] == "wiggle_help"
    assert not s.wiggle_sample(2000)
    clock.t += 0.1
    assert s.wiggle_sample(2300)
    f = s.to_frame()
    assert f["phase"] == "found" and f["key"] == "which_joint"
    assert f["found"]["joint"] is None and f["found"]["auto"] is False and s.parked[11] is None
    with pytest.raises(ms.MotorSetupError) as e:
        s.next()
    assert e.value.key == "pick_joint"
    s.assign_joint(3)
    assert s.parked[11] == 3 and s.to_frame()["key"] == "assigned"
    assert s.next() is False and s.step == 2
    # a wiggle that starts before the hint is still the expected joint (auto)
    s.phase, s.wig_since, s.found = "wiggle", clock.t, {"id": 12, "joint": None, "auto": False}
    s.wig_id = 12
    s.wiggle_sample(1000)
    clock.t += 1.0
    s.wiggle_sample(1100)
    clock.t += ms.WIGGLE_HELP_S
    assert s.wiggle_sample(1200)
    assert s.parked[12] == s.expected_joint() and s.found["auto"] is True


class FailingIdSim(SimBus):
    """A sim whose `fail_after`-th ID write is lost (cable glitch) and raises like a dead port."""
    fail_after = None

    def write(self, sid, addr, value, size):
        if addr == REG["ID"][0] and self.fail_after is not None:
            if self.fail_after == 0:
                self.fail_after = None
                raise OSError("glitch")
            self.fail_after -= 1
        return super().write(sid, addr, value, size)


def parked_sim(order=(1, 2, 3, 4, 5, 6)):
    sim = FailingIdSim(realtime=False)
    sim.open()
    for slot in range(1, 7):
        sim._set(slot, "ID", 10 + slot)
    s = ms.SetupSession("follower", "chain", [f"j{k}" for k in range(1, 7)])
    s.step, s.phase = 6, "found"
    s.parked = {10 + k: order[k - 1] for k in range(1, 7)}
    return sim, s


def test_finish_is_resumable_after_partial_rename(tmp_path):
    sim, s = parked_sim(order=(2, 1, 3, 4, 6, 5))
    sim.fail_after = 2                              # 11->2 and 12->1 land, 13->3 fails
    assert s.finish(sim) is None
    assert s.phase == "error" and s.finishing
    assert sim._slot_id(1) == 2 and sim._slot_id(2) == 1 and sim._slot_id(3) == 13
    with pytest.raises(ms.MotorSetupError):
        s.back()                                    # can't undo real numbers
    # cancel + reload: the saved file brings the finishing state back
    d = json.loads(json.dumps(s.to_json()))
    assert d["finishing"] and d["parked"]["16"] == 5
    s2 = ms.SetupSession.from_json(d, [f"j{k}" for k in range(1, 7)])
    assert s2.phase == "error" and s2.error["key"] == "finish_retry" and s2.finishing
    s2.check(sim)                                   # "Try again" -> finish again
    assert s2.phase == "done" and s2.done["ok"]
    assert {slot: sim._slot_id(slot) for slot in range(1, 7)} == {1: 2, 2: 1, 3: 3, 4: 4, 5: 6, 6: 5}


def test_finish_retry_after_verify_failed():
    sim, s = parked_sim()
    sim.offline = {9}
    real_scan = ms.scan
    calls = {"n": 0}

    def flaky_scan(bus, *a, **kw):
        calls["n"] += 1
        res = real_scan(bus, *a, **kw)
        if calls["n"] == 1:
            res = dict(res, ok=False, summary="noise")
        return res
    ms_scan, ms.scan = ms.scan, flaky_scan
    try:
        s.finish(sim)
        assert s.phase == "error" and s.error["key"] == "verify_failed"
        s.check(sim)                                # all already renamed -> just verifies
    finally:
        ms.scan = ms_scan
    assert s.phase == "done"
    assert all(sim._slot_id(k) == k for k in range(1, 7))


def test_back_waits_for_running_check(tmp_path, monkeypatch):
    lab, arm, ld, fbus, lbus = make_lab(tmp_path, monkeypatch, fresh_leader=True)

    async def flow():
        await lab.cmd_motors_setup_begin({"arm": "leader", "method": "chain"})
        await lab.cmd_sim_cable({"arm": "leader", "connected_upto": 1})
        await lab.cmd_motors_setup_check({})
        assert await wiggle(lab, lbus, 1)
        await lab.cmd_motors_setup_next({})
        await lab.cmd_sim_cable({"arm": "leader", "connected_upto": 2})
        # Back is tapped while the step-2 check is still on the bus
        chk = asyncio.create_task(lab.cmd_motors_setup_check({}))
        await asyncio.sleep(0)
        assert lab.ms.busy
        f = (await lab.cmd_motors_setup_back({}))["motors_setup"]
        await chk
        # the check landed first (motor 2 parked at 12, wiggle), then Back undid it at step 2
        assert f["step"] == 2 and f["phase"] == "instruct" and f["parked"] == {"11": 1}
        assert lab.ms.wig_id is None
    asyncio.run(flow())


def test_leader_loose_finish_and_cancel_are_quiet(tmp_path, monkeypatch):
    lab, arm, ld, fbus, lbus = make_lab(tmp_path, monkeypatch, fresh_leader=True)

    async def flow():
        await lab.cmd_motors_setup_begin({"arm": "leader", "method": "loose"})
        await lab.cmd_sim_plug({"arm": "leader", "joint": 6})
        f = (await lab.cmd_motors_setup_check({}))["motors_setup"]
        assert f["phase"] == "found"
        ld.drain_events()
        await lab.cmd_motors_setup_cancel({})       # paused with one motor plugged in
        assert ld.state == "NEEDS_SETUP", ld.state
        assert ld.snapshot()["setup_summary"]["motors"]
        ev = ld.drain_events()
        assert not any("Lost contact" in e["msg"] for e in ev)
    asyncio.run(flow())
    # the arm is put together later: the leader comes back by itself (cheap ping retry)
    for s in range(1, 7):
        lbus._set(s, "ID", s)
    lbus.set_wiring(connected_upto=6, loose=False)
    clock = Clock()
    ld.clock = clock
    ld._last_try = None
    n_reads = len(lbus.write_log)
    for _ in range(3):
        clock.t += 2.5
        ld.tick()
    assert ld.state == "LIVE"
    assert all(a == REG["Torque_Enable"][0] for _, a, _, _ in lbus.write_log[n_reads:])


def test_probe_tolerates_one_garbled_reply():
    bus, fake = fake_bus([{"id": 3, "pos": 1000}])
    inner = fake.responder
    n = {"ping": 0, "read": 0}

    def resp(pkt, baud):
        out = inner(pkt, baud)
        if pkt[4] == INST_PING and pkt[2] == 3:
            n["ping"] += 1
            if n["ping"] == 1:
                return out[:-2]                    # one truncated reply
        if pkt[4] == INST_READ and pkt[2] == 3:
            n["read"] += 1
            if n["read"] == 2:
                return out + b"\x00"               # one noisy read
        return out
    fake.responder = resp
    assert ms.probe(bus, 3)["status"] == "ok"


def test_transact_raw_drains_bytes_after_a_late_wakeup():
    """The thread wakes after the deadline with the reply already queued: still collected."""
    class LateSerial(FakeSerial):
        first = True

        def read(self, n):
            if self.first:                         # sleep through the whole window
                self.first = False
                import time as _t
                _t.sleep(0.02)
                return b""
            return super().read(n)
    fake = LateSerial(motors_responder([{"id": 2, "pos": 5}]))
    bus = FeetechBus("FAKE", timeout=0.01, serial_factory=lambda p, b, t: fake)
    bus.open()
    assert bus.ping_raw(2)[0] == "ok"
