"""Two leader -> follower pairs (PROTOCOL.md "Pairs") and idle animations."""
import asyncio
import json
import time

import pytest

from server import app as app_mod
from server import calibration as cal
from server.app import ArmLab
from server.arm import Arm, ArmError
from server.sim import SimBus
from server.tests.test_boards import Rig, SpyClient, cfg


@pytest.fixture
def rig(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch)
    yield r
    r.close()


def four(rig):
    rig.plug("COM3", "FA", 12.2)
    rig.plug("COM4", "LA", 5.0)
    rig.plug("COM5", "FB", 12.1)
    rig.plug("COM6", "LB", 5.1)
    rig.poll()
    return rig.lab.pairs["A"], rig.lab.pairs["B"]


def client(pair="A"):
    c = SpyClient()
    c.pair = pair
    c.jogging = False
    c.arm_fail_at = -1e9
    return c


def frames(c, typ="state"):
    return [m for m in c.sent if m.get("type") == typ]


# ============================================================================ detection
def test_four_boards_make_two_pairs(rig):
    a, b = four(rig)
    assert (a.arm.bus.port, a.leader.port, b.arm.bus.port, b.leader.port) == \
        ("COM3", "COM4", "COM5", "COM6")
    assert a.leader.state == "LIVE" and b.leader.state == "LIVE"
    assert a.arm.snapshot()["state"] == "RELAXED" and b.arm.snapshot()["state"] == "RELAXED"
    by = rig.boards_by_port()
    assert [by[p]["pair"] for p in ("COM3", "COM4", "COM5", "COM6")] == ["A", "A", "B", "B"]
    assert "conflict" not in {x["how"] for x in by.values()}
    disk = json.loads(rig.cpath.read_text())
    assert disk["board_pairs"] == {"FA": "A", "LA": "A", "FB": "B", "LB": "B"}
    assert disk["known_boards"] == {"FA": "follower", "LA": "leader", "FB": "follower", "LB": "leader"}
    assert ("board", "Follower arm B plugged in",
            {"event": "arrived", "port": "COM5", "role": "follower", "pair": "B"}) in rig.events
    pf = {p["id"]: p for p in rig.lab.pairs_frame()}
    assert pf["A"]["boards"] == 2 and pf["B"]["boards"] == 2 and pf["B"]["leader"] == "LIVE"


def test_pairs_are_remembered_in_any_plug_order(tmp_path, monkeypatch):
    c = cfg(known_boards={"FA": "follower", "LA": "leader", "FB": "follower", "LB": "leader"},
            board_pairs={"FA": "A", "LA": "A", "FB": "B", "LB": "B"})
    r = Rig(tmp_path, monkeypatch, c=c)
    try:
        r.plug("COM9", "LB", 5.0)             # pair B's boards first, on other COM numbers
        r.plug("COM8", "FB", 12.2)
        r.poll()
        a, b = r.lab.pairs["A"], r.lab.pairs["B"]
        assert b.arm.bus.port == "COM8" and b.leader.port == "COM9"
        assert a.arm.snapshot()["state"] == "ABSENT" and a.leader is None
        r.plug("COM7", "FA", 12.2)
        r.plug("COM6", "LA", 5.0)
        r.poll()
        assert a.arm.bus.port == "COM7" and a.leader.port == "COM6"
        assert b.arm.bus.port == "COM8" and b.leader.port == "COM9"     # untouched
    finally:
        r.close()


def test_unplugging_pair_b_leaves_pair_a_alone(rig):
    a, b = four(rig)
    bus_a = a.arm.bus
    rig.unplug("COM5")
    rig.unplug("COM6")
    rig.poll()
    assert b.arm.snapshot()["state"] == "ABSENT" and b.leader is None
    assert a.arm.bus is bus_a and a.arm.snapshot()["state"] == "RELAXED" and a.leader.state == "LIVE"
    assert ("board", "Leader arm B unplugged",
            {"event": "left", "port": "COM6", "role": "leader", "pair": "B"}) in rig.events


def test_set_board_role_moves_a_board_to_the_other_pair(rig):
    a, b = four(rig)

    async def go():
        # leader LA joins pair B: LB (pair B's leader) takes its place in pair A
        await rig.lab.cmd_set_board_role({"usb_serial": "LA", "role": "leader", "pair": "B"})
    asyncio.run(go())
    assert a.leader.port == "COM6" and b.leader.port == "COM4"
    assert a.arm.bus.port == "COM3" and b.arm.bus.port == "COM5"       # followers stay
    disk = json.loads(rig.cpath.read_text())
    assert disk["board_pairs"]["LA"] == "B" and disk["board_pairs"]["LB"] == "A"
    with pytest.raises(ValueError):
        asyncio.run(rig.lab.cmd_set_board_role({"usb_serial": "LA", "role": "leader", "pair": "C"}))


def test_swap_arms_stays_inside_the_clients_pair(rig):
    a, b = four(rig)
    cl = client("B")

    async def go():
        await rig.lab._handle(cl, {"cmd": "swap_arms", "req": 1})
    asyncio.run(go())
    assert [m for m in cl.sent if m.get("type") == "reply"][-1]["ok"] is True
    assert a.arm.bus.port == "COM3" and a.leader.port == "COM4"        # pair A untouched
    by = rig.boards_by_port()
    assert (by["COM5"]["role"], by["COM5"]["pair"]) == ("leader", "B")
    assert (by["COM6"]["role"], by["COM6"]["pair"]) == ("follower", "B")
    # a 5 V board driven as a follower is the user's explicit choice (manual), as with one pair
    assert by["COM6"]["how"] == "manual"


# ============================================================================ routing / frames
def test_each_client_gets_its_pairs_frames_and_commands(rig):
    a, b = four(rig)
    ca, cb = client("A"), client("A")
    rig.lab.clients.update({ca, cb})

    async def go():
        await rig.lab._handle(cb, {"cmd": "select_pair", "pair": "B", "req": 1})
        assert cb.pair == "B"
        h = frames(cb, "hello")[-1]
        assert h["pair"] == "B" and h["port"] == "COM5" and h["leader"]["port"] == "COM6"
        assert h["follower"]["usb_serial"] == "FB"
        await rig.lab._handle(cb, {"cmd": "arm", "req": 2})
        assert b.arm.snapshot()["torque"] is True and a.arm.snapshot()["torque"] is False
        await rig.lab._handle(ca, {"cmd": "teleop_start", "req": 3})
        await rig.lab._handle(cb, {"cmd": "teleop_start", "req": 4})
        assert a.arm.leader is a.leader and b.arm.leader is b.leader   # each its own leader
        rig.lab.broadcast_once()
        fa, fb = frames(ca)[-1], frames(cb)[-1]
        assert (fa["pair"], fa["port"], fa["leader"]["port"]) == ("A", "COM3", "COM4")
        assert (fb["pair"], fb["port"], fb["leader"]["port"]) == ("B", "COM5", "COM6")
        assert fa["state"] == "TELEOP" and fb["state"] == "TELEOP"
        assert [p["teleop"] for p in fa["pairs"]] == [True, True]
        # every frame carries the live pose of BOTH pairs (all arms are drawn in one view)
        assert fa["arms"] == fb["arms"] and [x["pair"] for x in fa["arms"]] == ["A", "B"]
        assert all(x["present"] and len(x["joints"]) == 6 and len(x["leader"]["joints"]) == 6
                   for x in fa["arms"])
        # an explicit "pair" on a command wins over the client's pair
        await rig.lab._handle(ca, {"cmd": "freeze", "pair": "B", "req": 5})
        assert b.arm.snapshot()["state"] == "HOLDING" and a.arm.snapshot()["state"] == "TELEOP"
        rig.lab.broadcast_once()
        # pair events only reach the clients of that pair
        assert ("teleop", "freeze") in cb.kinds() and ("teleop", "freeze") not in ca.kinds()
        await rig.lab._handle(ca, {"cmd": "select_pair", "pair": "Z", "req": 6})
        assert [m for m in ca.sent if m.get("req") == 6][0]["ok"] is False
    asyncio.run(go())


def test_leader_of_pair_b_is_never_driven(rig):
    a, b = four(rig)
    lbus = b.leader.bus

    async def go():
        cb = client("B")
        await rig.lab._handle(cb, {"cmd": "teleop_start", "req": 1})
        for _ in range(20):
            b.leader.tick()
            b.arm.tick()
    asyncio.run(go())
    ta = cal.REG["Torque_Enable"][0]
    assert lbus.write_log and all(w[1] == ta and w[2] == 0 for w in lbus.write_log)


def test_calibration_and_exports_are_per_pair(rig, tmp_path):
    a, b = four(rig)
    cb = client("B")

    async def go():
        await rig.lab._handle(cb, {"cmd": "cal_begin", "arm": "follower", "req": 1})
        r = [m for m in cb.sent if m.get("req") == 1][0]
        assert r["ok"], r
        assert (tmp_path / "cal" / "b") in __import__("pathlib").Path(r["data"]["backup"]).parents
        assert b.cal_step == "begin" and a.cal_step is None
        assert b.arm.snapshot()["state"] == "CALIBRATING" and a.arm.snapshot()["state"] == "RELAXED"
        # pair A can still be used while pair B calibrates
        ca = client("A")
        await rig.lab._handle(ca, {"cmd": "teleop_start", "req": 2})
        assert a.arm.snapshot()["state"] == "TELEOP"
        await rig.lab._handle(cb, {"cmd": "cal_cancel", "req": 3})
        assert b.cal_step is None
        await rig.lab._handle(cb, {"cmd": "cal_export", "arm": "leader", "req": 4})
        p = [m for m in cb.sent if m.get("req") == 4][0]["data"]["path"]
        assert p.endswith("lerobot_so101_leader_b.json")
    asyncio.run(go())


def test_sim_second_pair():
    assert app_mod.parse_sim_arms("all") == {"follower": True, "leader": True,
                                             "follower2": True, "leader2": True}
    c = cfg()
    lab = ArmLab(Arm(app_mod.AbsentBus(sim=True), c), c, sim=True,
                 sim_arms=app_mod.parse_sim_arms("follower,leader,follower2,leader2"))
    try:
        asyncio.run(lab.poll_boards())
        a, b = lab.pairs["A"], lab.pairs["B"]
        assert a.arm.bus.port == "SIM" and b.arm.bus.port == "SIM-2"
        assert a.leader.port == "SIM-LEADER" and b.leader.port == "SIM-LEADER-2"
        asyncio.run(lab.cmd_sim_usb({"arm": "leader", "pair": "B", "plugged": False}))
        assert b.leader is None and a.leader is not None
    finally:
        for p in lab.pairs.values():
            if p.leader is not None:
                p.leader.stop()


# ============================================================================ idle
class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


IDLE = [{"id": "i1", "name": "I1", "idle": True, "interp": "cosine",
         "keyframes": [{"pose": [0, -15, 15, 0, 0], "grip": 30, "t": 0.5},
                       {"pose": [5, -15, 15, 0, 0], "grip": 30, "t": 0.5}]},
        {"id": "i2", "name": "I2", "idle": True, "interp": "cosine",
         "keyframes": [{"pose": [0, -15, 15, 0, 0], "grip": 30, "t": 0.5},
                       {"pose": [-5, -15, 15, 0, 0], "grip": 30, "t": 0.5}]}]


def idle_lab(tmp_path, monkeypatch, **over):
    monkeypatch.setattr(app_mod, "CAL_DIR", tmp_path)
    c = cfg(**over)
    clock = Clock()
    bus = SimBus(port="SIM", realtime=False)
    arm = Arm(bus, c, clock=clock)
    arm.connect()
    lab = ArmLab(arm, c, sim=True)
    lab.tricks = [t for t in lab.tricks if not t.get("idle")] + IDLE

    def run(secs, dt=0.02):
        for _ in range(int(round(secs / dt))):
            clock.t += dt
            bus.step(dt)
            arm.tick()
    return lab, arm, run


def test_idle_loop_keeps_playing_until_something_else_happens(tmp_path, monkeypatch):
    lab, arm, run = idle_lab(tmp_path, monkeypatch)
    cl = client()
    lab.clients.add(cl)

    async def go():
        await lab._handle(cl, {"cmd": "idle_start", "name": "i1", "req": 1})
        assert [m for m in cl.sent if m.get("req") == 1][0]["data"] == {"idle": {"name": "i1", "mode": "loop"}}
        assert arm.snapshot()["torque"] is True              # idle_start arms like play does
        run(12.0)                                            # many times the trick's length
        s = arm.snapshot()
        assert s["state"] == "PLAYING" and s["playing"]["name"] == "i1" and s["playing"]["loop"]
        lab.broadcast_once()
        assert frames(cl)[-1]["idle"] == {"name": "i1", "mode": "loop"}
        assert ("trick_done", None) not in cl.kinds()
        await lab._handle(cl, {"cmd": "freeze"})
        run(0.2)
        lab.broadcast_once()
        assert arm.snapshot()["state"] == "HOLDING" and frames(cl)[-1]["idle"] is None
        run(5.0)
        assert arm.snapshot()["state"] == "HOLDING"          # and it stays stopped
    asyncio.run(go())


def test_idle_shuffle_plays_one_idle_trick_after_another(tmp_path, monkeypatch):
    lab, arm, run = idle_lab(tmp_path, monkeypatch)
    cl = client()
    lab.clients.add(cl)

    async def go():
        await lab._handle(cl, {"cmd": "idle_start", "req": 1})
        first = arm.snapshot()["playing"]["name"]
        assert first in ("i1", "i2") and arm.snapshot()["playing"]["loop"] is False
        run(6.0)
        assert arm.snapshot()["state"] == "HOLDING"
        lab.broadcast_once()                                 # sees it ended: starts the next
        await asyncio.sleep(0.2)
        second = arm.snapshot()["playing"]["name"]
        assert second in ("i1", "i2") and second != first
        lab.broadcast_once()
        assert frames(cl)[-1]["idle"] == {"name": second, "mode": "shuffle"}
        assert ("trick_done", None) not in cl.kinds()        # no "done" toast between idles
        await lab._handle(cl, {"cmd": "stop"})
        run(0.2)
        lab.broadcast_once()
        await asyncio.sleep(0.1)
        assert lab.idle is None and arm.snapshot()["state"] == "HOLDING"
    asyncio.run(go())


def test_idle_loop_does_not_stall_and_follows_the_speed_slider(tmp_path, monkeypatch):
    lab, arm, run = idle_lab(tmp_path, monkeypatch)
    swing = [{"pose": [x, -15, 15, 0, 0], "grip": 30, "t": 0.5} for x in (20, 30, 40, 30)]
    lab.tricks.append({"id": "sw", "name": "Sw", "idle": True, "interp": "linear", "keyframes": swing})

    def moved(secs):
        xs = []
        for _ in range(int(secs / 0.02)):
            run(0.02)
            xs.append(arm.to_user(0, arm.cmd[0]))
        assert min(xs) >= 19.5 and max(xs) <= 40.5       # stays in its cycle, never to the middle
        return sum(abs(b - a) for a, b in zip(xs, xs[1:])) / secs

    async def go():
        await lab._handle(client(), {"cmd": "speed", "pct": 100})
        await lab._handle(client(), {"cmd": "idle_start", "name": "sw"})
        run(6.0)
        assert moved(8.0) == pytest.approx(20, rel=0.06)
        await lab._handle(client(), {"cmd": "speed", "pct": 50})
        assert moved(8.0) == pytest.approx(10, rel=0.06)
        await lab._handle(client(), {"cmd": "speed", "pct": 100})
        assert moved(8.0) == pytest.approx(20, rel=0.06)
        await lab._handle(client(), {"cmd": "stop"})
        run(0.2)
        assert arm.snapshot()["state"] == "HOLDING"
    asyncio.run(go())


def test_shuffle_goes_straight_into_the_next_idle(tmp_path, monkeypatch):
    lab, arm, run = idle_lab(tmp_path, monkeypatch)
    lab.tricks = [{"id": i, "name": i, "idle": True, "keyframes": [
        {"pose": [x, -15, 15, 0, 0], "grip": 30, "t": 0.1}]} for i, x in (("a", 40), ("b", 60))]

    async def go():
        await lab._handle(client(), {"cmd": "idle_start"})
        run(6.0)
        lab.broadcast_once()
        await asyncio.sleep(0.2)
        assert arm.snapshot()["state"] == "PLAYING"
        assert arm.player.duration >= 1.0                # a gentle lead-in, also in shuffle
        for _ in range(150):
            run(0.02)
            assert arm.to_user(0, arm.cmd[0]) >= 39.5    # not through the middle
    asyncio.run(go())


def test_auto_idle_only_starts_on_an_arm_that_already_holds(tmp_path, monkeypatch):
    lab, arm, run = idle_lab(tmp_path, monkeypatch, idle_after_s=5)

    async def go():
        lab.last_active = time.monotonic() - 60
        lab.broadcast_once()
        await asyncio.sleep(0.1)
        assert arm.snapshot()["state"] == "RELAXED" and lab.idle is None   # never arms by itself
        await lab._handle(client(), {"cmd": "arm"})
        lab.broadcast_once()
        await asyncio.sleep(0.1)
        assert lab.idle is None                               # a command was just sent
        lab.last_active = time.monotonic() - 60
        lab.broadcast_once()
        await asyncio.sleep(0.2)
        assert arm.snapshot()["state"] == "PLAYING" and lab.idle["mode"] == "shuffle"
        with pytest.raises(ArmError):
            lab.cal_step = "begin"
            try:
                await lab.cmd_idle_start({})
            finally:
                lab.cal_step = None
    asyncio.run(go())


def test_idle_auto_setting_is_saved(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch)
    try:
        assert asyncio.run(r.lab.cmd_idle_auto({"seconds": 90})) == {"idle_after_s": 90.0}
        assert json.loads(r.cpath.read_text())["idle_after_s"] == 90.0
        assert r.lab.state_frame()["idle_after_s"] == 90.0
    finally:
        r.close()


# ============================================================================ review fixes
def test_pair_b_wizard_with_real_controller_threads(rig, tmp_path):
    """Closures handed to run_exclusive run on the arm thread, where no pair is 'current':
    they must not read pair attributes there (pair B would get pair A's wizard state)."""
    a, b = four(rig)
    ca, cb = client("A"), client("B")

    def reply(c, req):
        return [m for m in c.sent if m.get("req") == req][0]

    async def go():
        await rig.lab.startup()
        try:
            await asyncio.sleep(0.5)
            await rig.lab._handle(ca, {"cmd": "cal_begin", "req": 1})
            await rig.lab._handle(cb, {"cmd": "cal_begin", "req": 1})
            assert reply(ca, 1)["ok"] and reply(cb, 1)["ok"]
            await rig.lab._handle(cb, {"cmd": "cal_middle", "req": 2})
            assert reply(cb, 2)["ok"], reply(cb, 2)
            assert b.cal_acc is not None and any(v is not None for v in b.cal_acc["min"])
            assert a.cal_acc is None                              # A's wizard was not touched
            backup_b = b.cal_backup
            seen = []
            real = cal.revert

            def spy(bus, path):
                seen.append(str(path))
                return real(bus, path)
            cal_mod = app_mod.calib
            cal_mod.revert = spy
            try:
                await rig.lab._handle(cb, {"cmd": "cal_cancel", "req": 3})
            finally:
                cal_mod.revert = real
            assert reply(cb, 3)["ok"], reply(cb, 3)
            assert seen == [str(backup_b)] and b.cal_step is None and a.cal_step == "begin"
            await rig.lab._handle(ca, {"cmd": "cal_cancel", "req": 4})
        finally:
            await rig.lab.shutdown()
    asyncio.run(go())


def test_boards_without_usb_serial_keep_and_change_their_pair(rig):
    for port, volt in (("COM3", 12.2), ("COM4", 5.0), ("COM5", 12.1), ("COM6", 5.1)):
        rig.plug(port, None, volt)
    rig.poll()
    a, b = rig.lab.pairs["A"], rig.lab.pairs["B"]
    assert (a.arm.bus.port, b.arm.bus.port) == ("COM3", "COM5")
    asyncio.run(rig.lab.cmd_set_board_role({"usb_serial": "COM3", "role": "follower", "pair": "B"}))
    assert (a.arm.bus.port, b.arm.bus.port) == ("COM5", "COM3")
    rig.unplug("COM4")
    rig.poll()
    cb = client("B")
    asyncio.run(rig.lab._handle(cb, {"cmd": "swap_arms", "req": 1}))
    by = rig.boards_by_port()
    assert (by["COM3"]["role"], by["COM3"]["pair"]) == ("leader", "B")
    assert (by["COM6"]["role"], by["COM6"]["pair"]) == ("follower", "B")
    assert a.leader is None and a.arm.bus.port == "COM5"          # pair A untouched
    assert "board_pairs" not in json.loads(rig.cpath.read_text())  # never saved


def test_jog_and_arm_end_a_looping_idle(tmp_path, monkeypatch):
    lab, arm, run = idle_lab(tmp_path, monkeypatch)
    cl = client()

    async def go():
        await lab._handle(cl, {"cmd": "idle_start", "name": "i1"})
        run(1.0)
        await lab._handle(cl, {"cmd": "jog", "vel": [1, 0, 0, 0, 0, 0]})
        run(0.2)
        s = arm.snapshot()
        assert lab.idle is None and s["playing"] is None and s["state"] == "MOVING"
        await lab._handle(cl, {"cmd": "jog", "vel": [0] * 6})
        run(0.2)
        await lab._handle(cl, {"cmd": "idle_start", "name": "i1"})
        run(1.0)
        await lab._handle(cl, {"cmd": "arm"})
        run(3.0)
        assert lab.idle is None and arm.snapshot()["state"] == "HOLDING"
    asyncio.run(go())


def test_auto_idle_waits_again_after_a_fault_and_never_overrides_a_takeover(tmp_path, monkeypatch):
    lab, arm, run = idle_lab(tmp_path, monkeypatch, idle_after_s=5)

    async def go():
        await lab._handle(client(), {"cmd": "arm"})
        lab.last_active = time.monotonic() - 60
        arm.state = "FAULT"                      # e.g. contact lost while the user was away
        arm._publish()
        lab.broadcast_once()
        await asyncio.sleep(0.05)
        assert lab.idle is None
        arm.state = "HOLDING"                    # contact is back: the delay starts over
        arm._publish()
        lab.broadcast_once()
        await asyncio.sleep(0.1)
        assert lab.idle is None and arm.snapshot()["state"] == "HOLDING"
        # the user takes over between "auto-idle fires" and the trick starting: nothing plays
        st = {"name": None, "mode": "shuffle", "prev": None, "starting": True}
        lab.idle = st
        t = asyncio.create_task(lab._idle_next(st))
        lab.idle = None
        await t
        assert arm.snapshot()["playing"] is None and arm.snapshot()["state"] == "HOLDING"
        # ... and an idle that starts by itself never starts under a jog
        st = {"name": None, "mode": "shuffle", "prev": None, "starting": True}
        lab.idle = st
        arm.jog([1, 0, 0, 0, 0, 0])
        await lab._idle_next(st)
        assert arm.snapshot()["playing"] is None and lab.idle is None
    asyncio.run(go())


def update_page(lab):
    """post(path) -> (status, body) as the ArmLab page sends it; ``lab.updater`` only counts."""
    from fastapi.testclient import TestClient

    class Counting:
        version, applied = None, 0

        def apply(self):
            self.applied += 1
            return {"ok": True}
    lab.updater = Counting()
    lab.origin_hosts, lab.origin_port, lab.origin_extra = app_mod.LOOPBACK, 8000, ()
    tc = TestClient(app_mod.create_app(lab))         # no "with": the arm's own clock stays in charge

    def post(path, origin="http://localhost:8000"):
        r = tc.post(path, headers={"origin": origin})
        return r.status_code, r.json()
    return post


def test_no_auto_idle_behind_the_open_update_dialog(tmp_path, monkeypatch):
    """The dialog covers FREEZE. It reports every 10 s, or once a minute when the page is hidden."""
    lab, arm, run = idle_lab(tmp_path, monkeypatch, idle_after_s=5)
    post = update_page(lab)
    real, later = time.monotonic, [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: real() + later[0])

    async def broadcast():
        lab._last_bcast = None                       # a jump of the clock is not a sleeping laptop
        lab.broadcast_once()
        await asyncio.sleep(0.2)
    asyncio.run(lab._handle(client(), {"cmd": "arm"}))
    asyncio.run(broadcast())
    assert post("/api/update/open", "https://evil.example")[0] == 403 and not lab.update_open_until
    assert post("/api/update/open") == (200, {"ok": True})
    asyncio.run(lab._handle(client(), {"cmd": "speed", "pct": 50}))      # does not shorten it
    for later[0] in (10.0, 30.0, 70.0):
        asyncio.run(broadcast())
        assert lab.idle is None and arm.snapshot()["state"] == "HOLDING"
    later[0] = 80.0                                  # the dialog was closed: idles again
    asyncio.run(broadcast())
    assert lab.idle is not None and arm.snapshot()["state"] == "PLAYING"


def test_update_now_ends_idling_but_never_a_trick(tmp_path, monkeypatch):
    lab, arm, run = idle_lab(tmp_path, monkeypatch, idle_after_s=5)
    post = update_page(lab)
    cl = client()
    for name in ("i1", "shuffle"):
        asyncio.run(lab._handle(cl, {"cmd": "idle_start", "name": name}))
        run(1.0)
        assert arm.snapshot()["state"] == "PLAYING"
        before = lab.updater.applied
        assert post("/api/update") == (200, {"ok": True}) and lab.updater.applied == before + 1
        assert lab.idle is None and arm.snapshot()["state"] == "HOLDING"
    asyncio.run(lab._handle(cl, {"cmd": "play", "name": "wave"}))
    run(0.5)
    before = lab.updater.applied
    code, body = post("/api/update")
    assert code == 409 and "Stop the arm first" in body["error"]
    assert lab.updater.applied == before and arm.snapshot()["state"] == "PLAYING"


def test_websocket_only_from_our_own_page():
    ok = app_mod.origin_allowed
    hosts = app_mod.local_hosts("127.0.0.1")
    assert hosts == {"localhost", "127.0.0.1", "::1"}
    assert ok(None, hosts, 8000)                                       # scripts, tests
    assert ok("http://localhost:8000", hosts, 8000) and ok("http://127.0.0.1:8000", hosts, 8000)
    assert not ok("http://localhost:5500", hosts, 8000)                # another local server...
    assert ok("http://localhost:5500", hosts, 8000, ("http://localhost:5500",))   # ...unless allowed
    assert not ok("https://evil.example", hosts, 8000)
    # DNS rebinding: a foreign name that resolves to this computer, on our port
    assert not ok("http://evil.example:8000", hosts, 8000)
    assert not ok("null", hosts, 8000) and not ok("file://", hosts, 8000)
    assert not ok("http://localhost:99999", hosts, 8000)
    lan = app_mod.local_hosts("0.0.0.0")
    assert {"localhost", "127.0.0.1"} <= lan and "0.0.0.0" not in lan
    assert "192.168.7.7" in app_mod.local_hosts("192.168.7.7")
    from fastapi.testclient import TestClient
    c = cfg()
    lab = ArmLab(Arm(app_mod.AbsentBus(sim=True), c), c, sim=True, list_ports=lambda: [])
    with TestClient(app_mod.create_app(lab)) as tc:
        with tc.websocket_connect("/ws") as ws:
            assert ws.receive_json()["type"] == "hello"
        with pytest.raises(Exception):
            with tc.websocket_connect("/ws", headers={"origin": "https://evil.example"}) as ws:
                ws.receive_json()


def test_two_followers_and_no_leader_at_all(rig):
    """Two followers, no leader plugged in: both are usable, each as its own pair."""
    rig.plug("COM3", "FA", 12.2)
    rig.plug("COM5", "FB", 12.1)
    rig.poll()
    a, b = rig.lab.pairs["A"], rig.lab.pairs["B"]
    assert a.leader is None and b.leader is None
    ca, cb = client("A"), client("B")
    rig.lab.clients.update({ca, cb})

    def reply(c, req):
        return [m for m in c.sent if m.get("req") == req][0]

    async def go():
        for c in (ca, cb):
            await rig.lab._handle(c, {"cmd": "arm", "req": 1})
            await rig.lab._handle(c, {"cmd": "play", "name": "wave", "req": 2})
            assert reply(c, 1)["ok"] and reply(c, 2)["ok"], c.sent
        assert a.arm.snapshot()["state"] == "PLAYING" and b.arm.snapshot()["state"] == "PLAYING"
        await rig.lab._handle(cb, {"cmd": "idle_start", "req": 3})
        assert reply(cb, 3)["ok"] and b.idle is not None and a.idle is None
        await rig.lab._handle(cb, {"cmd": "jog", "vel": [0.5, 0, 0, 0, 0, 0], "req": 4})
        assert reply(cb, 4)["ok"]
        # no leader: teleop / recording say so, nothing breaks
        for cmd in ("teleop_start", "record_start"):
            await rig.lab._handle(cb, {"cmd": cmd, "req": cmd})
            r = reply(cb, cmd)
            assert r["ok"] is False and "No leader" in r["error"]
        await rig.lab._handle(cb, {"cmd": "cal_read", "arm": "follower", "req": 5})
        assert len(reply(cb, 5)["data"]["calibration"]) == 6
        await rig.lab._handle(cb, {"cmd": "recheck_arms", "req": 6})
        assert "Follower B: OK" in reply(cb, 6)["data"]["summary"]
        rig.lab.broadcast_once()
        fa, fb = frames(ca)[-1], frames(cb)[-1]
        assert (fa["port"], fb["port"]) == ("COM3", "COM5")
        assert fa["leader"]["state"] == "ABSENT" and fb["leader"]["state"] == "ABSENT"
        assert [p["boards"] for p in fb["pairs"]] == [1, 1]
        h = frames(cb, "hello")[-1] if frames(cb, "hello") else None
        with rig.lab._as("B"):
            hb = rig.lab.hello()
        assert hb["port"] == "COM5" and hb["leader"]["connected"] is False and len(hb["calibration"]) == 6
    asyncio.run(go())


def test_freeze_all_and_no_jog_leak_on_select(rig):
    a, b = four(rig)
    c = client("A")
    rig.lab.clients.add(c)

    async def go():
        await rig.lab._handle(c, {"cmd": "arm"})
        await rig.lab._handle(c, {"cmd": "arm", "pair": "B"})
        await rig.lab._handle(c, {"cmd": "play", "name": "wave"})
        await rig.lab._handle(c, {"cmd": "idle_start", "pair": "B"})
        await rig.lab._handle(c, {"cmd": "freeze", "all": True})
        for p in (a, b):
            p.arm.tick()
            assert p.arm.snapshot()["state"] == "HOLDING" and p.idle is None
        # a stick still held while the user clicks the other arm never moves that arm
        await rig.lab._handle(c, {"cmd": "jog", "vel": [1, 0, 0, 0, 0, 0]})
        await rig.lab._handle(c, {"cmd": "select_pair", "pair": "B"})
        await rig.lab._handle(c, {"cmd": "jog", "vel": [1, 0, 0, 0, 0, 0]})
        assert not any(b.arm.jog_vel) and not any(a.arm.jog_vel) and c.jogging is False
        await rig.lab._handle(c, {"cmd": "jog", "vel": [0] * 6})          # let go ...
        await rig.lab._handle(c, {"cmd": "jog", "vel": [1, 0, 0, 0, 0, 0]})   # ... then it drives B
        assert b.arm.jog_vel[0] == 1.0 and not any(a.arm.jog_vel)
    asyncio.run(go())


def test_two_boards_never_keep_the_same_remembered_pair(tmp_path, monkeypatch):
    c = cfg(known_boards={"FA": "follower", "FB": "follower"}, board_pairs={"FA": "A", "FB": "A"})
    r = Rig(tmp_path, monkeypatch, c=c)
    try:
        r.plug("COM3", "FA", 12.2)
        r.plug("COM5", "FB", 12.2)
        r.poll()
        assert json.loads(r.cpath.read_text())["board_pairs"] == {"FA": "A", "FB": "B"}
    finally:
        r.close()
