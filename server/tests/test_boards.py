"""Board detection & hot-plug (PROTOCOL.md "Board detection & hot-plug"): the watcher with a
fake port list, voltage role detection, known_boards, manual override, ABSENT states, and the
duplicate-ID check on byte patterns recorded on the real (all-on-ID-1) leader.
Fake port lists, SimBuses and FakeSerial only: never a real serial port."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from server import app as app_mod
from server import motor_setup as ms
from server import ports as portsel
from server.app import ArmLab
from server.arm import PLUG_FOLLOWER, Arm, ArmError
from server.feetech import BROADCAST_ID, INST_PING, INST_READ, REG, FeetechBus, checksum
from server.leader import Leader
from server.sim import LEADER_SEED, SEED, SimBus

CFG_PATH = Path(__file__).resolve().parents[2] / "config.json"


def cfg(**over):
    c = json.loads(CFG_PATH.read_text())
    c["follower"] = {"port": "auto"}
    c["leader"] = dict(c["leader"], port="auto")
    c["leader"].pop("usb_serial", None)
    c["known_boards"] = {}
    c.pop("board_pairs", None)      # this computer's own boards never leak into tests
    c.pop("idle_after_s", None)
    c.update(over)
    return c


class FakeReal(SimBus):
    is_sim = False


class Rig:
    """A lab with no boards; `plug(port, serial, volt)` / `unplug(port)` change the fake
    port list; every bus the app makes is a fresh FakeReal SimBus (recorded in `made`)."""

    def __init__(self, tmp_path, monkeypatch, c=None, **kw):
        monkeypatch.setattr(app_mod, "CAL_DIR", tmp_path / "cal")
        self.c = c or cfg()
        self.cpath = tmp_path / "config.json"
        self.cpath.write_text(json.dumps(self.c, indent=2))
        self.ports: dict[str, SimpleNamespace] = {}
        self.boards: dict[str, dict] = {}       # port -> {"volt", "offline", "fresh"}
        self.made: list[SimBus] = []
        self.arm = Arm(portsel.AbsentBus(), self.c)
        self.lab = ArmLab(self.arm, self.c, sim=False, config_path=self.cpath,
                          bus_factory=self.factory, list_ports=lambda: list(self.ports.values()),
                          **kw)
        self.events = []
        orig = self.lab.event

        def spy(kind, msg, data=None):
            self.events.append((kind, msg, data or {}))
            orig(kind, msg, data)
        self.lab.event = spy

    def factory(self, port):
        spec = self.boards[port]
        leader = spec["volt"] < 8
        b = FakeReal(port=port, realtime=False, volt=spec["volt"],
                     seed=LEADER_SEED if leader else SEED, fresh=spec.get("fresh", False))
        if spec.get("offline"):
            b.offline = set(range(1, 7))
        self.made.append(b)
        return b

    def plug(self, port, serial, volt, **spec):
        self.boards[port] = {"volt": volt, **spec}
        self.ports[port] = SimpleNamespace(device=port, vid=0x1A86, pid=0x55D3, serial_number=serial)

    def unplug(self, port):
        self.ports.pop(port, None)

    def poll(self):
        return asyncio.run(self.lab.poll_boards())

    def boards_by_port(self):
        return {b["port"]: b for b in self.lab.boards_frame() if b["present"]}

    def close(self):
        for p in self.lab.pairs.values():
            if p.leader is not None:
                p.leader.stop()


@pytest.fixture
def rig(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch)
    yield r
    r.close()


# ============================================================================ watcher
def test_zero_boards_then_leader_then_follower_by_voltage(rig):
    assert rig.arm.snapshot()["state"] == "ABSENT"
    assert rig.lab.leader_snapshot()["state"] == "ABSENT"
    assert rig.lab.hello()["boards"] == []
    rig.poll()
    assert rig.arm.snapshot()["state"] == "ABSENT"
    # leader only (known_boards empty): identified by its 5 V motors
    rig.plug("COM16", "5B90151232", 5.0)
    assert rig.poll() is True
    assert rig.lab.leader is not None and rig.lab.leader.state == "LIVE"
    assert rig.arm.snapshot()["state"] == "ABSENT"
    b = rig.boards_by_port()["COM16"]
    assert (b["role"], b["how"], b["volt"]) == ("leader", "voltage", 5.0)
    assert json.loads(rig.cpath.read_text())["known_boards"] == {"5B90151232": "leader"}
    assert ("board", "Leader arm plugged in", {"event": "arrived", "port": "COM16", "role": "leader", "pair": "A"}) \
        in rig.events
    # the leader only ever got Torque_Enable=0
    lbus = rig.lab.leader.bus
    assert all(a == REG["Torque_Enable"][0] and v == 0 for _s, a, v, _z in lbus.write_log)
    # follower arrives
    rig.plug("COM15", "5C94086722", 12.2)
    rig.poll()
    assert rig.arm.snapshot()["state"] == "RELAXED" and rig.arm.bus.port == "COM15"
    assert rig.boards_by_port()["COM15"]["how"] == "voltage"
    assert rig.lab.hello()["follower"] == {"port": "COM15", "usb_serial": "5C94086722"}
    st = rig.lab.boards_frame()
    assert {b["role"] for b in st} == {"follower", "leader"}


def test_follower_leaves_and_comes_back_on_another_com_with_a_fresh_bus(rig):
    rig.plug("COM15", "F1", 12.2)
    rig.poll()
    first = rig.arm.bus
    assert rig.arm.snapshot()["state"] == "RELAXED"
    rig.unplug("COM15")
    rig.poll()
    s = rig.arm.snapshot()
    assert s["state"] == "ABSENT" and s["fault"] is None and s["port"] is None
    assert not first.is_open
    assert ("board", "Follower arm unplugged", {"event": "left", "port": "COM15", "role": "follower", "pair": "A"}) \
        in rig.events
    assert rig.boards_by_port() == {}
    assert [b for b in rig.lab.boards_frame() if b["usb_serial"] == "F1"][0]["present"] is False
    # back on another COM number: known (remembered), a NEW bus object, connected again
    rig.plug("COM21", "F1", 12.2)
    rig.poll()
    assert rig.arm.bus is not first and rig.arm.bus.port == "COM21"
    assert rig.arm.snapshot()["state"] == "RELAXED"
    assert rig.boards_by_port()["COM21"]["how"] == "known"


def test_same_board_moving_com_port_between_polls(rig):
    rig.plug("COM16", "L1", 5.0)
    rig.poll()
    old = rig.lab.leader
    rig.unplug("COM16")
    rig.plug("COM17", "L1", 5.0)
    rig.poll()
    assert rig.lab.leader is not old and rig.lab.leader.port == "COM17"
    assert old.state == "ABSENT" and old.frame() is None


def test_two_followers_are_pair_a_and_b_and_a_third_conflicts(rig):
    rig.plug("COM3", "FA", 12.2)
    rig.plug("COM4", "FB", 12.1)
    rig.poll()
    b = rig.boards_by_port()
    assert (b["COM3"]["role"], b["COM3"]["how"], b["COM3"]["pair"]) == ("follower", "voltage", "A")
    assert (b["COM4"]["role"], b["COM4"]["how"], b["COM4"]["pair"]) == ("follower", "voltage", "B")
    arm_b = rig.lab.pairs["B"].arm
    assert rig.arm.bus.port == "COM3" and arm_b.bus.port == "COM4"
    assert arm_b.snapshot()["state"] == "RELAXED" and rig.lab.leader is None
    # a third follower: both pairs have one, it is never opened
    rig.plug("COM5", "FC", 12.0)
    rig.poll()
    b = rig.boards_by_port()
    assert (b["COM5"]["role"], b["COM5"]["how"]) == ("follower", "conflict")
    assert not [m for m in rig.made if m.port == "COM5" and m.is_open]
    # the first one leaves: the second STAYS pair B (pairs are remembered), the third fills A
    rig.unplug("COM3")
    rig.poll()
    assert arm_b.bus.port == "COM4" and rig.arm.bus.port == "COM5"
    assert json.loads(rig.cpath.read_text())["board_pairs"] == {"FA": "A", "FB": "B", "FC": "A"}


def test_known_boards_win_and_migration(tmp_path, monkeypatch):
    c = cfg()
    c["follower"]["usb_serial"] = "OLD-F"
    c["leader"]["usb_serial"] = "OLD-L"
    assert portsel.migrate_known_boards(c) is True
    assert c["known_boards"] == {"OLD-F": "follower", "OLD-L": "leader"}
    assert portsel.migrate_known_boards(c) is False
    # a known board keeps its role whatever its voltage says (here: no motor power at all)
    r = Rig(tmp_path, monkeypatch, c=c)
    r.plug("COM9", "old-l", 5.0, offline=True)
    r.poll()
    b = r.boards_by_port()["COM9"]
    assert (b["role"], b["how"]) == ("leader", "known")
    assert r.lab.leader is not None and r.lab.leader.state == "FAULT"
    assert r.arm.snapshot()["state"] == "ABSENT"
    r.close()


def test_unpowered_board_is_fallback_then_identified_by_the_guard(rig):
    """No motor power: the voltage probe finds nothing, the only unknown board provisionally
    becomes the follower (how 'fallback'), nothing is written. Power on: the arm reads ~5 V
    before any write, so the board is re-assigned to the leader."""
    rig.plug("COM7", "U1", 5.0, offline=True)
    rig.poll()
    b = rig.boards_by_port()["COM7"]
    assert (b["role"], b["how"]) == ("follower", "fallback")
    assert rig.arm.snapshot()["state"] == "FAULT"
    fbus = rig.arm.bus
    rig.boards["COM7"]["offline"] = False            # motor power switched on
    for m in rig.made:
        m.offline = set()
    rig.arm.auto_retry = True
    rig.arm._last_try = -1e9
    rig.arm.tick()                                   # FAULT retry -> voltage guard trips
    assert rig.arm.wrong_role == "leader" and fbus.write_log == []
    rig.poll()
    assert rig.arm.snapshot()["state"] == "ABSENT"
    assert rig.lab.leader is not None and rig.lab.leader.state == "LIVE"
    b = rig.boards_by_port()["COM7"]
    assert (b["role"], b["how"]) == ("leader", "voltage")
    assert json.loads(rig.cpath.read_text())["known_boards"]["U1"] == "leader"


def test_fallback_confirmed_by_voltage_is_remembered(rig):
    rig.plug("COM7", "U2", 12.2, offline=True)
    rig.poll()
    rig.boards["COM7"]["offline"] = False
    for m in rig.made:
        m.offline = set()
    rig.arm.reconnect()
    assert rig.arm.snapshot()["state"] == "RELAXED" and rig.arm.board_volt == 12.2
    rig.poll()
    b = rig.boards_by_port()["COM7"]
    assert (b["role"], b["how"]) == ("follower", "voltage")


def test_two_unpowered_boards_stay_unknown(rig):
    rig.plug("COM7", "U1", 5.0, offline=True)
    rig.plug("COM8", "U2", 12.2, offline=True)
    rig.poll()
    assert {b["how"] for b in rig.lab.boards_frame()} == {"unknown"}
    assert rig.arm.snapshot()["state"] == "ABSENT" and rig.lab.leader is None


def test_manual_override_and_ignore(rig):
    rig.plug("COM15", "F1", 12.2)
    rig.plug("COM16", "L1", 5.0)
    rig.poll()
    r = asyncio.run(rig.lab.cmd_set_board_role({"usb_serial": "L1", "role": "follower"}))
    by = {b["port"]: b for b in r["boards"]}
    assert (by["COM16"]["role"], by["COM16"]["how"]) == ("follower", "manual")
    assert (by["COM15"]["role"], by["COM15"]["how"]) == ("leader", "manual")
    assert rig.arm.bus.port == "COM16" and rig.lab.leader.port == "COM15"
    kb = json.loads(rig.cpath.read_text())["known_boards"]
    assert kb == {"F1": "leader", "L1": "follower"}
    # ignore: let go of it, never opened again
    asyncio.run(rig.lab.cmd_set_board_role({"usb_serial": "F1", "role": "ignore"}))
    assert rig.lab.leader is None
    n = len(rig.made)
    rig.poll()
    assert len(rig.made) == n
    assert rig.boards_by_port()["COM15"]["role"] == "ignore"
    assert rig.lab.leader_snapshot()["state"] == "ABSENT"
    with pytest.raises(ValueError):
        asyncio.run(rig.lab.cmd_set_board_role({"usb_serial": "F1", "role": "boss"}))
    with pytest.raises(ArmError):
        asyncio.run(rig.lab.cmd_set_board_role({"usb_serial": "nope", "role": "leader"}))


def test_pinned_port_but_never_the_other_arms_known_board(tmp_path, monkeypatch):
    c = cfg(known_boards={"L1": "leader"})
    r = Rig(tmp_path, monkeypatch, c=c, pins={"COM16": "follower", "COM20": "follower"})
    r.plug("COM16", "L1", 5.0)                       # pinned as follower, but known leader: L3
    r.plug("COM20", "X9", 5.0)                        # pinned: used as follower whatever it reads
    r.poll()
    assert r.lab.leader.port == "COM16" and r.arm.bus.port == "COM20"
    r.close()


def test_no_leader_flag_never_attaches_a_leader(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch, leader_wanted=False)
    r.plug("COM16", "L1", 5.0)
    r.poll()
    assert r.lab.leader is None and r.lab.leader_snapshot()["state"] == "NONE"
    assert r.boards_by_port()["COM16"]["role"] == "leader"


# ============================================================================ ABSENT + teleop
def test_absent_follower_refuses_motion_quietly(rig):
    a = rig.arm
    for fn in (lambda: a.set_target([0] * 6), a.arm, lambda: a.play([{"pose": [0] * 5, "t": 1}]),
               a.teach_start, lambda: a.set_calibrating(True), a.enter_motor_setup,
               lambda: a.run_exclusive(lambda bus: None)):
        with pytest.raises(ArmError, match=PLUG_FOLLOWER):
            fn()
    a.relax()
    a.freeze()
    a.stop_play()
    a.jog([1, 0, 0, 0, 0, 0])
    a.tick()
    assert a.snapshot()["state"] == "ABSENT" and a.drain_events() == []

    class C:
        sent = []

        def send(self, m, droppable=False):
            self.sent.append(m)
    cl = C()
    asyncio.run(rig.lab._handle(cl, {"cmd": "jog", "vel": [1, 0, 0, 0, 0, 0], "req": 3}))
    assert cl.sent == [{"type": "reply", "req": 3, "ok": True, "data": {}}]
    assert asyncio.run(rig.lab.cmd_reconnect({})) == {}
    assert asyncio.run(rig.lab.cmd_reconnect({"arm": "leader"})) == {}


def test_teleop_ends_when_follower_leaves_and_holds_when_leader_leaves(rig):
    rig.plug("COM15", "F1", 12.2)
    rig.plug("COM16", "L1", 5.0)
    rig.poll()
    a = rig.arm
    a.teleop_start(rig.lab.leader)
    assert a.snapshot()["state"] == "TELEOP"
    # leader gone: the follower holds (stale), teleop continues
    rig.unplug("COM16")
    rig.poll()
    a.tick()
    s = a.snapshot()
    assert s["state"] == "TELEOP" and s["teleop"]["stale"] is True
    # leader back: the follower in TELEOP follows the NEW leader object
    rig.plug("COM16", "L1", 5.0)
    rig.poll()
    assert a.leader is rig.lab.leader
    # follower gone: teleop ends cleanly, ABSENT
    a.drain_events()
    rig.unplug("COM15")
    rig.poll()
    s = a.snapshot()
    assert s["state"] == "ABSENT" and s["teleop"] is None
    ev = [e for e in a.drain_events() if e["kind"] == "teleop"]
    assert ev and ev[-1]["data"] == {"active": False, "reason": "unplugged"}


def test_trick_ends_when_follower_leaves(rig):
    rig.plug("COM15", "F1", 12.2)
    rig.poll()
    rig.arm.play([{"pose": [10, 0, 0, 0, 0], "grip": 30, "t": 5}], "wave")
    assert rig.arm.snapshot()["state"] == "PLAYING"
    rig.unplug("COM15")
    rig.poll()
    s = rig.arm.snapshot()
    assert s["state"] == "ABSENT" and s["playing"] is None


# ============================================================================ sim hot-plug
def test_sim_usb_hot_plug_and_voltage_detection(tmp_path, monkeypatch):
    monkeypatch.setattr(app_mod, "CAL_DIR", tmp_path)
    c = cfg()
    arm = Arm(portsel.AbsentBus(sim=True), c)
    lab = ArmLab(arm, c, sim=True, sim_arms=app_mod.parse_sim_arms("leader"))
    try:
        asyncio.run(lab.poll_boards())
        assert arm.snapshot()["state"] == "ABSENT" and arm.snapshot()["sim"] is True
        assert lab.leader.state == "LIVE" and lab.leader.port == "SIM-LEADER"
        r = asyncio.run(lab.cmd_sim_usb({"arm": "follower", "plugged": True}))
        f = [b for b in r["boards"] if b["usb_serial"] == "SIMF"][0]
        assert (f["role"], f["how"], f["volt"]) == ("follower", "voltage", 12.2)
        assert arm.snapshot()["state"] == "RELAXED"
        asyncio.run(lab.cmd_sim_usb({"arm": "follower", "plugged": False}))
        assert arm.snapshot()["state"] == "ABSENT"
        assert lab.known == {"SIMF": "follower", "SIML": "leader"}      # in memory only
    finally:
        if lab.leader:
            lab.leader.stop()
    assert app_mod.parse_sim_arms(None) == {"follower": True, "leader": True}
    assert app_mod.parse_sim_arms("none") == {"follower": False, "leader": False}
    with pytest.raises(ValueError):
        app_mod.parse_sim_arms("robot")


# ============================================================================ voltage probe
def test_probe_role_from_voltages():
    assert portsel.probe_role(SimBus(volt=5.0, realtime=False)) == ("leader", 5.0)
    assert portsel.probe_role(SimBus(volt=12.2, realtime=False)) == ("follower", 12.2)
    dead = SimBus(realtime=False)
    dead.offline = set(range(1, 7))
    assert portsel.probe_role(dead) == (None, None)
    assert not dead.is_open
    # six factory-fresh motors on ID 1: identical voltage replies still give a reading
    assert portsel.probe_role(SimBus(volt=5.0, realtime=False, fresh=True)) == ("leader", 5.0)


# ============================================================================ byte level
def status(sid, params=b""):
    body = bytes([sid, len(params) + 2, 0]) + bytes(params)
    return b"\xff\xff" + body + bytes([checksum(body)])


# Raw replies recorded on the real leader (all six motors on factory ID 1).
OBSERVED_PING_1 = [bytes.fromhex(h) for h in
                   ("ffff010200fc", "0000f8", "ff010200fe", "ffff010200fc", "0020fa", "ff0000fc")]
OBSERVED_BROADCAST = bytes.fromhex("ffff4020fc")


class FakeSerial:
    def __init__(self, responder):
        self.responder = responder
        self.rx = bytearray()
        self.baudrate = 1_000_000
        self.timeout = 0.01
        self.closed = False

    def write(self, data):
        self.rx += self.responder(bytes(data))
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
        self.closed = True


def observed_leader_responder():
    """Id 1: the recorded ping pattern in turn; reads of id 1: fragments or silence;
    ids 2..6: silent; broadcast ping: the recorded garbled reply."""
    n = {"ping": 0, "read": 0}
    reads = [b"", bytes.fromhex("ff0000fc"), b"", bytes.fromhex("0020fa")]

    def resp(pkt):
        sid, ins = pkt[2], pkt[4]
        if sid == BROADCAST_ID and ins == INST_PING:
            return OBSERVED_BROADCAST
        if sid != 1:
            return b""
        if ins == INST_PING:
            r = OBSERVED_PING_1[n["ping"] % len(OBSERVED_PING_1)]
            n["ping"] += 1
            return r
        if ins == INST_READ:
            r = reads[n["read"] % len(reads)]
            n["read"] += 1
            return r
        return b""
    return resp


def fake_feetech(responder, made=None):
    def factory(port, baud, timeout):
        s = FakeSerial(responder)
        if made is not None:
            made.append(s)
        return s
    return FeetechBus("FAKE", timeout=0.01, serial_factory=factory)


def test_shared_id_suspect_on_recorded_bytes():
    bus = fake_feetech(observed_leader_responder())
    bus.open()
    assert ms.shared_id_suspect(bus, 1) is True
    # a lone healthy motor 1 (the others unplugged) is not a duplicate
    lone = fake_feetech(lambda pkt: (status(1) if pkt[4] == INST_PING else
                                     status(1, (1000).to_bytes(pkt[6], "little")))
                        if pkt[2] == 1 else b"")
    lone.open()
    assert ms.shared_id_suspect(lone, 1) is False
    # clean replies to 1, each with a garbled tail, others silent
    tail = fake_feetech(lambda pkt: status(1) + b"\x00\x00\xf8" if pkt[2] == 1 else b"")
    tail.open()
    assert ms.shared_id_suspect(tail, 1) is True


def test_leader_needs_setup_on_first_connect_from_recorded_bytes():
    c = cfg()
    ld = Leader(fake_feetech(observed_leader_responder()), c)
    ld.connect()
    assert ld.state == "NEEDS_SETUP"
    snap = ld.snapshot()
    assert snap["setup_summary"]["duplicates"] == [1]
    assert snap["setup_summary"]["key"] == "duplicates"
    assert snap["setup_summary"]["summary"].startswith("Several motors share number 1")


def test_follower_needs_setup_from_recorded_bytes_and_motors_scan():
    c = cfg()
    arm = Arm(fake_feetech(observed_leader_responder()), c)
    arm.connect()
    s = arm.snapshot()
    assert s["state"] == "NEEDS_SETUP" and s["setup_summary"]["duplicates"] == [1]
    res = arm.run_exclusive(lambda bus: ms.scan(bus, ids=range(0, 8), shared_check=True))
    assert res["duplicates"] == [1] and res["key"] == "duplicates"


def test_lone_motor_is_missing_only_fault():
    c = cfg()
    lone = fake_feetech(lambda pkt: (status(1) if pkt[4] == INST_PING else
                                     status(1, bytes(pkt[6])))
                        if pkt[2] == 1 else b"")
    arm = Arm(lone, c)
    with pytest.raises(ArmError, match=r"servo\(s\) \[2, 3, 4, 5, 6\] not answering"):
        arm.connect()
    assert arm.snapshot()["state"] == "FAULT"


def test_leader_retry_rescans_after_a_spoiled_first_check():
    """The first check was spoiled (nothing answered: USB glitch). Later every motor answers on
    ID 1: within 10 s the retry fails fast with the same message, but then it re-runs the full
    check and reaches NEEDS_SETUP instead of staying in FAULT for ever."""
    class Clock:
        t = 0.0

        def __call__(self):
            return self.t
    clock = Clock()
    bus = SimBus(realtime=False, seed=LEADER_SEED, fresh=True, volt=5.0)
    bus.offline = set(range(1, 7))
    ld = Leader(bus, cfg(), clock=clock)
    ld._run_cmd(ld._do_connect, None)
    assert ld.state == "FAULT"
    bus.offline = set()                    # the glitch is over: six motors collide on ID 1
    for _ in range(3):                     # quick retries (same silent set, < 10 s)
        clock.t += 2.1
        ld.tick()
        assert ld.state == "FAULT"
    clock.t += 4.0                         # > 10 s since the last full check
    ld.tick()
    assert ld.state == "NEEDS_SETUP" and ld.snapshot()["setup_summary"]["duplicates"] == [1]


def test_follower_fault_retry_reaches_needs_setup():
    class Clock:
        t = 0.0

        def __call__(self):
            return self.t
    clock = Clock()
    bus = SimBus(realtime=False, fresh=True)
    bus.offline = set(range(1, 7))
    arm = Arm(bus, cfg(), clock=clock)
    with pytest.raises(ArmError):
        arm.connect()
    arm.auto_retry = True
    bus.offline = set()
    clock.t += 2.1
    arm.tick()
    clock.t += 2.1
    arm.tick()
    assert arm.snapshot()["state"] == "FAULT"      # same silent set: quick retries only
    clock.t += 8.0
    arm.tick()
    assert arm.snapshot()["state"] == "NEEDS_SETUP"


def test_serial_error_closes_handle_and_reconnect_opens_fresh():
    made = []
    ok = {"on": True}

    def resp(pkt):
        if not ok["on"]:
            return b""
        sid, ins = pkt[2], pkt[4]
        if ins == INST_PING and 1 <= sid <= 6:
            return status(sid)
        return b""
    bus = fake_feetech(resp, made)
    ld = Leader(bus, cfg())
    ld._run_cmd(ld._do_connect, None)      # pings answer, limit reads don't -> FAULT
    assert ld.state == "FAULT"
    assert made[-1].closed and bus.ser is None          # the stale handle is closed
    n = len(made)
    ld._run_cmd(ld._do_connect, None)
    assert len(made) == n + 1                           # a fresh open


# ============================================================================ review fixes
class SpyClient:
    def __init__(self):
        self.sent = []

    def send(self, m, droppable=False):
        self.sent.append(m)

    def kinds(self):
        return [(m.get("kind"), (m.get("data") or {}).get("reason")) for m in self.sent
                if m.get("type") == "event"]


def test_unplug_fault_is_not_an_alarm_but_a_real_fault_is(rig):
    """Pulling the cable makes the controller fault BEFORE the watcher sees the board go:
    that fault (and 'teleop ended by fault') is held, then dropped when the board leaves."""
    rig.plug("COM15", "F1", 12.2)
    rig.plug("COM16", "L1", 5.0)
    rig.poll()
    cl = SpyClient()
    rig.lab.clients.add(cl)
    rig.arm.teleop_start(rig.lab.leader)
    rig.arm.drain_events()

    async def go():
        rig.arm._fault(OSError("could not read from COM15"))     # cable pulled mid-cycle
        rig.lab._pump_events(now=100.0)
        assert ("fault", None) not in cl.kinds()                 # held, not sent yet
        rig.unplug("COM15")
        await rig.lab.poll_boards()
        rig.lab._pump_events(now=105.0)
    asyncio.run(go())
    kinds = cl.kinds()
    assert ("fault", None) not in kinds
    assert ("teleop", "fault") not in kinds and ("teleop", "unplugged") in kinds
    assert rig.lab._held == []
    assert rig.arm.snapshot()["state"] == "ABSENT"

    # leader: lost contact, then really unplugged -> no "Lost contact with the leader"
    cl.sent.clear()

    async def go_leader():
        rig.lab.leader._fault(OSError("device not functioning"))
        rig.lab._pump_events(now=200.0)
        rig.unplug("COM16")
        await rig.lab.poll_boards()
        rig.lab._pump_events(now=205.0)
    asyncio.run(go_leader())
    assert not [m for m in cl.sent if m.get("kind") == "leader"]
    assert ("board", None) in cl.kinds()


def test_real_fault_with_board_still_plugged_is_sent_after_the_hold(rig):
    rig.plug("COM15", "F1", 12.2)
    rig.poll()
    cl = SpyClient()
    rig.lab.clients.add(cl)
    rig.arm.drain_events()

    async def go():
        rig.arm._fault(OSError("servo(s) [3] stopped answering"))
        rig.lab._pump_events(now=10.0)
        await rig.lab.poll_boards()                  # still listed: not an unplug
        rig.lab._pump_events(now=10.5)
        assert ("fault", None) not in cl.kinds()
        rig.lab._pump_events(now=10.0 + app_mod.FAULT_HOLD_S)
    asyncio.run(go())
    assert ("fault", None) in cl.kinds()


def test_fallback_board_gives_way_to_a_proven_follower(rig):
    """Leader USB plugged in before its motor power (fallback follower), then a powered
    follower: the follower gets the role, the unpowered board falls back to leader."""
    rig.plug("COM7", "U1", 5.0, offline=True)
    rig.poll()
    assert rig.boards_by_port()["COM7"]["how"] == "fallback"
    rig.plug("COM8", "F1", 12.2)
    rig.poll()
    by = rig.boards_by_port()
    assert (by["COM8"]["role"], by["COM8"]["how"]) == ("follower", "voltage")
    assert (by["COM7"]["role"], by["COM7"]["how"]) == ("leader", "fallback")
    assert rig.arm.snapshot()["state"] == "RELAXED" and rig.arm.bus.port == "COM8"
    assert rig.lab.leader is not None and rig.lab.leader.port == "COM7"
    assert "conflict" not in {b["how"] for b in rig.lab.boards_frame()}


def test_known_boards_write_failure_is_retried(rig, monkeypatch):
    real = app_mod.write_config_atomic
    calls = {"n": 0}

    def flaky(path, data):
        calls["n"] += 1
        if calls["n"] <= 2:                  # the role write and the pair write of this pass
            raise PermissionError(13, "file is locked")
        real(path, data)
    monkeypatch.setattr(app_mod, "write_config_atomic", flaky)
    rig.plug("COM16", "L1", 5.0)
    rig.poll()
    assert "known_boards" not in json.loads(rig.cpath.read_text()) or \
        json.loads(rig.cpath.read_text())["known_boards"] == {}
    rig.poll()                                       # next watcher pass writes it
    assert json.loads(rig.cpath.read_text())["known_boards"] == {"L1": "leader"}
    assert rig.lab._unsaved == set()


def test_unanswering_board_is_probed_less_and_less(rig):
    rig.plug("COM7", "U1", 5.0, offline=True)
    rig.plug("COM8", "U2", 5.0, offline=True)        # two unknowns: none is a fallback
    rig.poll()
    waits = []
    for _ in range(7):
        b = rig.lab.boards["U1"]
        b["next_probe"] = 0.0
        t0 = __import__("time").monotonic()
        rig.poll()
        waits.append(b["next_probe"] - t0)
    assert waits[0] < waits[1] < waits[2]
    assert max(waits) <= app_mod.REPROBE_MAX_S + 1


def test_unplugged_follower_shows_no_stale_readings(rig):
    rig.plug("COM15", "F1", 12.2)
    rig.poll()
    assert rig.arm.snapshot()["joints"][0]["volt"] == 12.2
    rig.unplug("COM15")
    rig.poll()
    j = rig.arm.snapshot()["joints"][0]
    assert (j["temp"], j["volt"], j["load"], j["offset"], j["current_ma"]) == (None,) * 5
    assert rig.arm.offset == [0] * 6 and rig.arm.lim == [(0, 4095)] * 6


def test_calibration_interrupted_by_unplug_is_reverted_on_replug(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch)
    buses = {}

    def keep(port):                                  # the same motors come back on re-plug
        if port not in buses:
            buses[port] = Rig.factory(r, port)
        return buses[port]
    r.lab._bus_factory = keep
    r.plug("COM15", "F1", 12.2)
    r.poll()
    before = r.arm.lim[:]
    assert before != [(0, 4095)] * 6
    lab = r.lab

    async def wizard():
        await lab.cmd_cal_begin({})
        await lab.cmd_cal_middle({})
        assert lab.cal_eeprom_changed
        r.unplug("COM15")
        await lab.poll_boards()
        assert lab.cal_step is None and "F1" in lab._pending_revert
        r.plug("COM15", "F1", 12.2)
        await lab.poll_boards()
        await lab._apply_pending_revert("follower")   # (also scheduled by the attach)
    asyncio.run(wizard())
    assert lab._pending_revert == {}
    assert r.arm.lim == before
    assert any(k == "saved" and "interrupted" in m for k, m, _d in r.events)
    r.close()


def test_fallback_board_without_motor_power_raises_no_alarm(rig):
    cl = SpyClient()
    rig.lab.clients.add(cl)
    rig.plug("COM7", "U1", 5.0, offline=True)

    async def go():
        await rig.lab.poll_boards()
        rig.lab._pump_events(now=1.0)
        rig.lab._pump_events(now=1.0 + app_mod.FAULT_HOLD_S)
    asyncio.run(go())
    assert rig.arm.snapshot()["state"] == "FAULT"
    assert ("fault", None) not in cl.kinds()
