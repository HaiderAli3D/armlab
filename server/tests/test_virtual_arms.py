"""Virtual arms chosen in the Arms menu of the normal app (PROTOCOL.md "Virtual arms"): mixed with
"real" boards (FakeReal SimBuses behind a fake port list). Never a real serial port."""
import asyncio
import json
import threading
import time

import pytest
from fastapi import WebSocketDisconnect

from server import app as app_mod
from server.arm import ArmError
from server.feetech import REG
from server.tests.test_boards import Rig

TORQUE = REG["Torque_Enable"][0]
GOAL = REG["Goal_Position"][0]
HOME = [0.0, 0.0, 0.0, 0.0, 0.0, 50.0]


class FakeClient:
    def __init__(self, pair="A"):
        self.pair, self.jogging, self.arm_fail_at, self.sent = pair, False, -1e9, []

    def send(self, msg, droppable=False):
        self.sent.append(msg)


@pytest.fixture
def rig(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch)
    yield r
    r.close()


def do(rig, **msg):
    """One websocket command as a page would send it -> its data, or ArmError."""
    c = FakeClient()
    asyncio.run(rig.lab._handle(c, {"req": 1, **msg}))
    r = next(m for m in c.sent if m.get("type") == "reply")
    if not r["ok"]:
        raise ArmError(r["error"])
    return r["data"]


def virtual(rig, arm, on=True, **kw):
    return do(rig, cmd="virtual_arm", arm=arm, on=on, **kw)


def spin(ctl, secs):
    """Run a controller by hand; its bus (realtime off) follows the same made-up time."""
    ctl.bus.realtime = False
    for _ in range(round(secs / 0.01)):
        ctl.bus.step(0.01)
        ctl.tick()


def frame(rig, pid="A"):
    with rig.lab._as(pid):
        return rig.lab.state_frame()


def moved_or_powered(bus):
    return [w for w in bus.write_log if w[1] == GOAL or (w[1] == TORQUE and w[2] == 1)]


def plug_follower(rig, port="COM15", serial="F1"):
    rig.plug(port, serial, 12.2)
    rig.poll()


# ============================================================================ choosing
def test_both_virtual_arms_work_without_any_board(rig):
    before = rig.cpath.read_text()
    rig.poll()
    virtual(rig, "follower")
    virtual(rig, "leader")
    st = frame(rig)
    assert st["state"] == "RELAXED" and st["virtual"] is True and st["sim"] is False
    assert st["leader"]["state"] == "LIVE" and st["leader"]["sim"] is True
    assert all(b["virtual"] and b["how"] == "virtual" for b in rig.lab.boards_frame())
    for _ in range(3):
        rig.poll()                                  # the watcher leaves them alone
    assert frame(rig)["state"] == "RELAXED"
    do(rig, cmd="arm")
    do(rig, cmd="pose", name="home")
    assert frame(rig)["state"] == "PLAYING"
    do(rig, cmd="stop")
    do(rig, cmd="teleop_start")
    assert frame(rig)["state"] == "TELEOP"
    virtual(rig, "leader", False)
    virtual(rig, "follower", False)
    st = frame(rig)
    assert st["state"] == "ABSENT" and st["virtual"] is False and st["leader"]["state"] == "ABSENT"
    assert rig.lab.boards_frame() == [] and rig.lab.close_arms() == []
    assert rig.cpath.read_text() == before
    assert not [e for e in rig.events if e[0] == "board"]


def test_choosing_twice_is_harmless(rig):
    virtual(rig, "follower")
    bus = rig.arm.bus
    virtual(rig, "follower")
    assert rig.arm.bus is bus
    virtual(rig, "follower", False)
    virtual(rig, "follower", False)
    assert frame(rig)["state"] == "ABSENT"


def test_pair_b(rig):
    virtual(rig, "follower", pair="B")
    assert frame(rig, "B")["virtual"] is True and frame(rig, "A")["state"] == "ABSENT"
    plug_follower(rig)                               # pair A is free: no need to replace B's
    assert frame(rig, "A")["state"] == "RELAXED" and frame(rig, "B")["virtual"] is True
    assert rig.lab.pairs["A"].arm.motion_block is None


def test_refused_in_the_simulator_and_with_the_leader_off(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch, leader_wanted=False)
    with pytest.raises(ArmError, match="turned off"):
        virtual(r, "leader")
    r.lab.sim = True
    with pytest.raises(ArmError, match="simulator"):
        virtual(r, "follower")


# ============================================================================ real board set aside
def test_real_follower_is_set_aside_and_comes_back(rig):
    plug_follower(rig)
    before = rig.cpath.read_text()
    virtual(rig, "follower")
    for _ in range(3):
        rig.poll()
    assert frame(rig)["virtual"] is True
    b = rig.boards_by_port()["COM15"]
    assert (b["role"], b["how"], b["aside"], b["virtual"], b["volt"]) == (
        "follower", "aside", True, False, 12.2)
    virtual(rig, "follower", False)
    assert rig.arm.bus.port == "COM15" and frame(rig)["virtual"] is False
    assert rig.boards_by_port()["COM15"]["aside"] is False
    assert rig.cpath.read_text() == before


def test_setting_the_role_of_the_board_set_aside_brings_it_back(rig):
    plug_follower(rig)
    virtual(rig, "follower")
    do(rig, cmd="set_board_role", usb_serial="F1", role="follower", pair="A")
    assert rig.arm.bus.port == "COM15" and rig.arm.motion_block
    assert [b["port"] for b in rig.lab.boards_frame()] == ["COM15"]


def test_replugging_the_board_set_aside_takes_over(rig):
    plug_follower(rig)
    virtual(rig, "follower")
    rig.unplug("COM15")
    rig.poll()
    assert frame(rig)["virtual"] is True
    plug_follower(rig)
    assert rig.arm.bus.port == "COM15" and frame(rig)["virtual"] is False


def test_another_board_takes_over_and_the_first_is_not_lost(rig):
    plug_follower(rig)
    virtual(rig, "follower")
    plug_follower(rig, "COM20", "F2")
    assert rig.lab.pairs["A"].arm.bus.port == "COM20"
    assert not any(b["virtual"] or b["aside"] for b in rig.lab.boards_frame())
    rig.poll()                                       # two real followers: pairs A and B, as always
    assert rig.lab.pairs["B"].arm.bus.port == "COM15"


def test_a_holding_real_follower_is_never_let_go(rig):
    plug_follower(rig)
    do(rig, cmd="arm")
    with pytest.raises(ArmError, match="Relax the follower first"):
        virtual(rig, "follower")
    assert rig.arm.bus.port == "COM15" and rig.arm.torque_on
    assert rig.lab._attached("follower", "A")["port"] == "COM15"
    assert not any(b["aside"] for b in rig.lab.boards_frame())
    do(rig, cmd="relax")
    virtual(rig, "follower")
    assert frame(rig)["virtual"] is True


def test_armed_while_the_choice_waits_for_the_watcher(rig):
    plug_follower(rig)

    async def go():
        lab, c = rig.lab, FakeClient()
        lab._poll_lock = asyncio.Lock()
        async with lab._poll_lock:
            t = asyncio.create_task(lab._handle(
                c, {"cmd": "virtual_arm", "arm": "follower", "on": True, "req": 1}))
            await asyncio.sleep(0.05)
            await asyncio.to_thread(rig.arm.arm)
        await t
        return c.sent
    assert any(m.get("ok") is False for m in asyncio.run(go()))
    assert rig.arm.bus.port == "COM15" and rig.arm.torque_on


def test_each_pair_gets_its_own_board_back(rig):
    plug_follower(rig)
    plug_follower(rig, "COM20", "F2")
    virtual(rig, "follower", pair="A")
    virtual(rig, "follower", pair="B")
    virtual(rig, "follower", False, pair="B")
    rig.poll()
    assert frame(rig, "A")["virtual"] is True and rig.lab.pairs["B"].arm.bus.port == "COM20"
    virtual(rig, "follower", pair="B")
    virtual(rig, "follower", False, pair="A")
    rig.poll()
    assert rig.lab.pairs["A"].arm.bus.port == "COM15" and frame(rig, "B")["virtual"] is True


def test_a_follower_pushed_out_of_its_pair_replaces_the_other_pairs_virtual_arm(rig):
    plug_follower(rig)
    rig.plug("COM16", "L1", 5.0)
    plug_follower(rig, "COM20", "F2")
    do(rig, cmd="set_board_role", usb_serial="F2", role="ignore")
    virtual(rig, "follower", pair="B")
    do(rig, cmd="set_board_role", usb_serial="F2", role="follower", pair="A")
    assert rig.lab.pairs["A"].arm.bus.port == "COM20"
    assert rig.lab.pairs["B"].arm.bus.port == "COM15" and rig.lab.pairs["B"].arm.motion_block


def test_unpowered_unknown_board_never_displaces_a_virtual_arm(rig):
    virtual(rig, "follower")
    virtual(rig, "leader")
    rig.plug("COM9", "X9", 12.2, offline=True)
    for _ in range(2):
        rig.poll()
    assert frame(rig)["virtual"] is True and rig.lab.leader.is_sim


# ============================================================================ takeover
@pytest.mark.parametrize("busy", ["nothing", "holding", "jog", "play", "teleop", "idle"])
def test_takeover_stops_everything_and_waits_for_the_arm_button(rig, busy):
    virtual(rig, "follower")
    virtual(rig, "leader")
    if busy != "nothing":
        do(rig, cmd="arm")
    if busy == "jog":
        do(rig, cmd="jog", vel=[1, 0, 0, 0, 0, 0])
    elif busy == "play":
        do(rig, cmd="pose", name="home")
    elif busy == "teleop":
        do(rig, cmd="teleop_start")
    elif busy == "idle":
        do(rig, cmd="idle_start")
    plug_follower(rig)
    bus = rig.arm.bus
    st = frame(rig)
    assert bus.port == "COM15"
    assert st["state"] == "RELAXED" and st["virtual"] is False and st["motion_block"]
    assert rig.lab.idle is None and rig.lab.close_arms() == []
    ev = [e for e in rig.events if e[0] == "board"]
    assert len(ev) == 1 and "replaces the virtual one" in ev[0][1] and "ARM" in ev[0][1]
    # whatever the page still sends for the virtual arm, the real one stays limp
    for msg in ({"cmd": "jog", "vel": [1, 0, 0, 0, 0, 0]}, {"cmd": "set_target", "pose": HOME},
                {"cmd": "pose", "name": "home"}, {"cmd": "arm"}, {"cmd": "teleop_start"},
                {"cmd": "idle_start"}, {"cmd": "rec_start"}, {"cmd": "teach_start"}):
        with pytest.raises(ArmError, match="Click ARM"):
            do(rig, **msg)
    spin(rig.arm, 0.2)
    assert moved_or_powered(bus) == []
    for msg in ({"cmd": "freeze"}, {"cmd": "stop"}, {"cmd": "relax"},
                {"cmd": "jog", "vel": [0] * 6}):
        do(rig, **msg)
    do(rig, cmd="arm", unlock=True)
    assert rig.arm.torque_on and frame(rig)["motion_block"] is None
    do(rig, cmd="set_target", pose=HOME)
    assert frame(rig)["state"] == "MOVING"


def test_takeover_by_a_follower_that_is_already_powered(rig):
    """Its motors are on: it keeps holding, and still nothing moves it before ARM."""
    make = rig.lab._bus_factory

    def powered(port):
        b = make(port)
        for mem in b.mem.values():
            mem[TORQUE] = 1
        return b
    rig.lab._bus_factory = powered
    virtual(rig, "follower")
    plug_follower(rig)
    assert frame(rig)["state"] == "HOLDING"
    for msg in ({"cmd": "jog", "vel": [1, 0, 0, 0, 0, 0]}, {"cmd": "set_target", "pose": HOME},
                {"cmd": "teach_start"}):
        with pytest.raises(ArmError, match="Click ARM"):
            do(rig, **msg)
    rig.arm.jog([1, 0, 0, 0, 0, 0])                 # a jog that was already past the app's check
    assert rig.arm.jog_vel == [0.0] * 6
    rig.lab.cfg["idle_after_s"] = 1.0               # and it never idles by itself
    rig.lab.last_active = -1e9
    rig.lab._idle_tick(rig.arm.snapshot())
    assert rig.lab.idle is None
    do(rig, cmd="arm", unlock=True)
    do(rig, cmd="set_target", pose=HOME)
    assert frame(rig)["state"] == "MOVING"


def test_a_failed_unlock_stays_locked(rig):
    virtual(rig, "follower")
    plug_follower(rig)
    rig.arm.arm_block = "nope"
    with pytest.raises(ArmError, match="nope"):
        do(rig, cmd="arm", unlock=True)
    assert rig.arm.motion_block


def test_the_lock_is_only_for_a_replaced_virtual_arm(rig):
    plug_follower(rig)
    assert rig.arm.motion_block is None
    virtual(rig, "follower")
    assert rig.arm.motion_block is None             # a virtual arm needs no click
    virtual(rig, "follower", False)
    assert rig.arm.motion_block
    virtual(rig, "follower")
    assert rig.arm.motion_block is None


def test_the_lock_outlives_a_loose_cable_and_a_move_to_the_other_pair(rig):
    """Only ARM ends it: the input meant for the virtual arm may be held all that time."""
    virtual(rig, "follower")
    plug_follower(rig)
    rig.unplug("COM15")
    rig.poll()
    assert frame(rig)["state"] == "ABSENT" and frame(rig)["motion_block"] is None   # nothing to ARM
    with pytest.raises(ArmError, match="Plug in"):
        do(rig, cmd="set_target", pose=HOME)
    plug_follower(rig, "COM17")                      # Windows gave it another port
    for msg in ({"cmd": "arm"}, {"cmd": "jog", "vel": [1, 0, 0, 0, 0, 0]}):
        with pytest.raises(ArmError, match="Click ARM"):
            do(rig, **msg)
    do(rig, cmd="set_board_role", usb_serial="F1", role="follower", pair="B")
    with pytest.raises(ArmError, match="Click ARM"):
        do(rig, cmd="arm", pair="B")
    do(rig, cmd="arm", pair="B", unlock=True)
    do(rig, cmd="relax", pair="B")
    rig.unplug("COM17")
    rig.poll()
    plug_follower(rig, "COM17")
    do(rig, cmd="arm", pair="B")                     # unlocked once: an ordinary arm again


def test_changing_the_leader_ends_teleop(rig):
    plug_follower(rig)
    virtual(rig, "leader")
    do(rig, cmd="teleop_start")
    rig.plug("COM16", "L1", 5.0)
    rig.poll()
    assert rig.lab.leader.port == "COM16" and not rig.lab.leader.is_sim
    st = frame(rig)
    assert st["state"] == "HOLDING" and st["motion_block"] is None and rig.arm.leader is None
    do(rig, cmd="teleop_start")
    virtual(rig, "leader")                          # a real follower that holds is fine here
    assert frame(rig)["state"] == "HOLDING" and rig.arm.torque_on and rig.lab.leader.is_sim


# ============================================================================ never mixed with real data
def test_calibration_motor_and_swap_commands_are_refused(rig, tmp_path):
    rig.plug("COM16", "L1", 5.0)
    rig.poll()
    virtual(rig, "follower")
    before = rig.cpath.read_text()
    for msg in ({"cmd": "cal_begin"}, {"cmd": "cal_revert"}, {"cmd": "cal_export"},
                {"cmd": "motors_setup_begin", "method": "chain"}, {"cmd": "motors_scan"},
                {"cmd": "motors_fix_baud", "id": 1, "baud": 115200}):
        with pytest.raises(ArmError, match="virtual arm"):
            do(rig, **msg)
    with pytest.raises(ArmError, match="two real arms"):
        do(rig, cmd="swap_arms")
    with pytest.raises(ArmError, match="virtual arm"):
        do(rig, cmd="set_board_role", usb_serial="ARMLAB", role="leader")
    with pytest.raises(ArmError, match="virtual arm"):
        asyncio.run(rig.lab.calibration_backup("A", "follower"))
    with pytest.raises(ArmError, match="virtual arm"):
        asyncio.run(rig.lab.restore_calibration("A", "follower", {"usb_serial": None}))
    assert rig.lab.calibratable() == [("A", "leader")]
    assert rig.cpath.read_text() == before
    assert json.loads(before)["known_boards"] == {"L1": "leader"}
    assert not list((tmp_path / "cal").rglob("*.json"))


def test_refused_during_a_wizard_and_while_limits_are_restored(rig):
    plug_follower(rig)
    do(rig, cmd="cal_begin")
    with pytest.raises(ArmError, match="calibration"):
        virtual(rig, "follower")
    do(rig, cmd="cal_cancel")
    rig.lab._reverting = 1
    with pytest.raises(ArmError, match=app_mod.RESTORING):
        virtual(rig, "follower")
    rig.lab._reverting = 0
    virtual(rig, "follower")


def test_closing_never_asks_about_a_virtual_arm(rig):
    virtual(rig, "follower")
    do(rig, cmd="arm")
    assert rig.arm.torque_on and rig.lab.close_arms() == [] and rig.lab.quiet()


# ============================================================================ moving the virtual leader
def test_virtual_leader_moves_only_when_asked_and_slowly(rig):
    virtual(rig, "leader")
    ld = rig.lab.leader
    start = ld.pose()
    spin(ld, 2.0)
    assert ld.pose() == start
    do(rig, cmd="virtual_leader_pose", pose=[45.0, None, None, None, None, None])
    spin(ld, 0.1)
    assert 4.0 < ld.pose()[0] - start[0] < 14.0      # about 90 deg/s
    spin(ld, 1.0)
    assert ld.pose()[0] == pytest.approx(45.0, abs=0.2)
    assert ld.pose()[1:] == start[1:]
    do(rig, cmd="virtual_leader_pose", pose=[9999, None, None, None, -9999, 200])
    spin(ld, 6.0)
    raw = [j["raw"] for j in ld.snapshot()["joints"]]
    assert raw[0] == ld.lim[0][1] and raw[4] == ld.lim[4][0] and raw[5] == ld.lim[5][1]
    assert all(w[1] == TORQUE and w[2] == 0 for w in ld.bus.write_log)


def test_only_a_virtual_leader_can_be_moved(rig):
    with pytest.raises(ArmError, match="virtual"):
        do(rig, cmd="virtual_leader_pose", pose=HOME)
    rig.plug("COM16", "L1", 5.0)
    rig.poll()
    with pytest.raises(ArmError, match="virtual"):
        do(rig, cmd="virtual_leader_pose", pose=HOME)
    with pytest.raises(ArmError, match="virtual"):
        rig.lab.leader.move_virtual(HOME)
    virtual(rig, "leader")
    for bad in (None, [1, 2], ["x"] * 6, [float("nan")] * 6):
        with pytest.raises(ArmError):
            do(rig, cmd="virtual_leader_pose", pose=bad)


def test_with_real_controller_threads(tmp_path, monkeypatch):
    """As the app runs it: threads, the watcher, the virtual leader driving, then a takeover."""
    r = Rig(tmp_path, monkeypatch)

    async def until(fn, secs=8.0):
        for _ in range(int(secs / 0.02)):
            if fn():
                return True
            await asyncio.sleep(0.02)
        return False

    async def go():
        lab, c = r.lab, FakeClient()
        await lab.startup()
        try:
            for arm in ("follower", "leader"):
                await lab._handle(c, {"cmd": "virtual_arm", "arm": arm, "on": True, "req": 1})
            assert await until(lambda: lab.leader is not None and lab.leader.state == "LIVE")
            await lab._handle(c, {"cmd": "teleop_start", "req": 2})
            await lab._handle(c, {"cmd": "virtual_leader_pose", "req": 3,
                                  "pose": [20, None, None, None, None, None]})
            assert [m for m in c.sent if m.get("type") == "reply" and not m["ok"]] == []

            def there():
                r.arm.heartbeat()
                return abs((r.arm.snapshot()["joints"][0]["pos"] or 0) - 20) < 2
            assert await until(there)
            r.plug("COM15", "F1", 12.2)
            assert await until(lambda: r.arm.bus.port == "COM15" and r.arm.state == "RELAXED")
            assert r.arm.motion_block and moved_or_powered(r.arm.bus) == []
        finally:
            await lab.shutdown()
    asyncio.run(go())


def test_a_choice_that_timed_out_changes_nothing_later(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch)
    plug_follower(r)
    r.arm.start()
    submit = r.arm._submit
    monkeypatch.setattr(r.arm, "_submit", lambda fn, timeout=2.0, keep=False: submit(
        fn, 0.2 if timeout == 10.0 else timeout, keep))
    try:
        t = threading.Thread(target=lambda: r.arm.run_exclusive(lambda bus: time.sleep(1.0)))
        t.start()
        time.sleep(0.1)
        with pytest.raises(ArmError, match="in time"):
            virtual(r, "follower")
        t.join()
        time.sleep(0.2)
        assert r.arm.bus.port == "COM15" and r.arm.state == "RELAXED"
    finally:
        r.arm.stop()


def test_freeze_is_not_held_up_by_a_choice_that_takes_long(rig):
    """The page has one socket and its messages are handled in turn."""
    class Socket:
        # a browser always sends Origin (without it, it would be a script: PROTOCOL.md "Scripts")
        headers, query_params = {"origin": "http://localhost:8000"}, {}

        def __init__(self):
            self.inbox, self.out = asyncio.Queue(), []

        async def accept(self):
            pass

        async def send_text(self, text):
            self.out.append(json.loads(text))

        async def receive_text(self):
            text = await self.inbox.get()
            if text is None:
                raise WebSocketDisconnect()
            return text

    async def go():
        ws, lab = Socket(), rig.lab
        lab._poll_lock = asyncio.Lock()
        task = asyncio.create_task(lab.session(ws))
        async with lab._poll_lock:                   # a watcher pass that takes its time
            ws.inbox.put_nowait(json.dumps({"cmd": "virtual_arm", "arm": "leader", "on": True, "req": 1}))
            ws.inbox.put_nowait(json.dumps({"cmd": "select_pair", "pair": "B"}))
            ws.inbox.put_nowait(json.dumps({"cmd": "freeze", "all": True, "req": 2}))
            await asyncio.sleep(0.3)
            assert [m["req"] for m in ws.out if m["type"] == "reply" and m.get("req")] == [2]
        await asyncio.sleep(0.5)
        assert [m["req"] for m in ws.out if m["type"] == "reply" and m.get("req")] == [2, 1]
        assert lab.pairs["A"].leader is not None and lab.pairs["B"].leader is None
        ws.inbox.put_nowait(None)
        await task
    asyncio.run(go())
