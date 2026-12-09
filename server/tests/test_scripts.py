"""Scripts: Python programs that drive the arm through ArmLab's own websocket (PROTOCOL.md "Scripts").

A /ws client without an Origin header is a script. A person's FREEZE / RELAX / STOP in ArmLab, a
follower fault or Disconnect latches `script_hold` on that pair, and nothing a script sends moves
the arm again until the person clicks Resume scripts (or the last script on that pair leaves)."""
import asyncio
import json
import os
import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from server import app as app_mod
from server import server_file
from server.app import ArmLab
from server.arm import Arm, ArmError
from server.ports import AbsentBus
from server.runner import ServerHandle, bind
from server.sim import SimBus
from server.tests.test_boards import Rig, SpyClient, cfg

PAGE = {"origin": "http://localhost:8000"}        # what a browser sends: ArmLab's own page
HOLD = "Frozen in ArmLab: click Resume scripts"


def until(cond, secs=10.0):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def ask(ws, **msg):
    """Send a command with a req and return its reply (state frames in between are skipped)."""
    ws.send_json(msg)
    for _ in range(2000):
        m = ws.receive_json()
        if m.get("type") == "reply" and m.get("req") == msg["req"]:
            return m
    raise AssertionError(f"no reply to {msg}")


def next_of(ws, typ, cond=lambda m: True, n=500):
    for _ in range(n):
        m = ws.receive_json()
        if m.get("type") == typ and cond(m):
            return m
    raise AssertionError(f"no {typ} frame")


@pytest.fixture
def live(tmp_path, monkeypatch):
    """The simulator's ArmLab, served for real: websockets connect as a page or as a script."""
    monkeypatch.setattr(app_mod, "CAL_DIR", tmp_path / "cal")
    monkeypatch.setattr(app_mod, "USER_TRICKS_DIR", tmp_path / "user")
    c = cfg()
    lab = ArmLab(Arm(AbsentBus(sim=True), c), c, sim=True, config_path=tmp_path / "config.json")
    with TestClient(app_mod.create_app(lab)) as tc:
        assert until(lambda: lab.pairs["A"].arm.snapshot()["state"] == "RELAXED")
        yield lab, tc


def pan_target(arm):
    return arm.snapshot()["joints"][0]["target"]


# ============================================================================ the problem
def test_freeze_in_armlab_stops_a_script(live):
    """Before scripts were known, a script's next set_target moved the arm again within ~30 ms
    of the person pressing FREEZE."""
    lab, tc = live
    arm = lab.pairs["A"].arm
    with tc.websocket_connect("/ws", headers=PAGE) as page, \
            tc.websocket_connect("/ws?role=script&name=wave") as script:
        assert ask(script, cmd="set_target", pose=[20, None, None, None, None, None], req=1)["ok"]
        assert ask(page, cmd="freeze", all=True, req=1)["ok"]
        assert until(lambda: arm.snapshot()["state"] == "HOLDING")
        held = pan_target(arm)
        r = ask(script, cmd="set_target", pose=[-20, None, None, None, None, None], req=2)
        time.sleep(0.3)
        assert arm.snapshot()["state"] == "HOLDING" and abs(pan_target(arm) - held) < 0.5, \
            "the script moved the arm after FREEZE"
        assert r["ok"] is False and r["code"] == "script_hold"
        assert r["error"] == HOLD


# ============================================================================ over real sockets
def test_a_client_without_origin_is_a_script(live):
    lab, tc = live
    with tc.websocket_connect("/ws", headers=PAGE) as page:
        hello = next_of(page, "hello")
        assert hello["scripts"] == [] and hello["script_hold"] is False
        with tc.websocket_connect("/ws?role=script&name=face%20follow") as script:
            h = next_of(script, "hello")
            assert h["scripts"] == [{"id": h["scripts"][0]["id"], "name": "face follow", "pair": "A",
                                     "jogging": False}]
            st = next_of(page, "state", lambda m: m["scripts"])
            assert [s["name"] for s in st["scripts"]] == ["face follow"]
            assert st["script_hold"] is False
        assert until(lambda: not lab.scripts_frame())
    with tc.websocket_connect("/ws?name=" + "x" * 60 + "%07") as script:     # long, unprintable
        assert next_of(script, "hello")["scripts"][0]["name"] == "x" * 40
    with tc.websocket_connect("/ws") as script:
        assert next_of(script, "hello")["scripts"][0]["name"] == "script"


def test_a_script_may_only_drive_the_arm(live):
    lab, tc = live
    with tc.websocket_connect("/ws?name=probe") as script:
        for n, cmd in enumerate(["virtual_arm", "cal_begin", "teleop_start", "set_board_role",
                                 "motors_scan", "idle_start", "rec_start", "teach_start",
                                 "script_resume", "script_disconnect", "nonsense"], 1):
            r = ask(script, cmd=cmd, req=n)
            assert (r["ok"], r["code"]) == (False, "not_for_scripts"), cmd
        r = ask(script, cmd="speed", pct=50, req=20)
        assert r["ok"] and r["data"] == {"pct": 50.0}
        assert ask(script, cmd="cal_read", req=21)["ok"]
        r = ask(script, cmd="freeze", pair="B", req=22)        # only the arm it is connected to
        assert r["code"] == "not_for_scripts" and "select_pair" in r["error"]
        assert ask(script, cmd="select_pair", pair="B", req=23)["data"] == {"pair": "B"}
        assert lab.scripts_frame()[0]["pair"] == "B"


def test_resume_scripts_lets_them_move_again(live):
    lab, tc = live
    arm = lab.pairs["A"].arm
    with tc.websocket_connect("/ws", headers=PAGE) as page, \
            tc.websocket_connect("/ws?name=wave") as script:
        assert ask(script, cmd="arm", req=1)["ok"]
        assert ask(page, cmd="stop", req=1)["ok"]
        ev = next_of(script, "event", lambda m: m["kind"] == "script")
        assert ev["data"] == {"hold": True, "pair": "A"} and "STOP" in ev["msg"]
        assert ask(script, cmd="pose", name="ready", req=2)["code"] == "script_hold"
        assert next_of(page, "state", lambda m: m["script_hold"])["script_hold"] is True
        assert ask(page, cmd="script_resume", req=2)["data"] == {"hold": False}
        assert next_of(script, "event", lambda m: m["kind"] == "script")["data"]["hold"] is False
        assert ask(script, cmd="set_target", pose=[15, None, None, None, None, None], req=3)["ok"]
        assert until(lambda: abs(arm.snapshot()["joints"][0]["pos"] - 15) < 1.5)


def test_the_page_disconnects_a_script(live):
    lab, tc = live
    with tc.websocket_connect("/ws", headers=PAGE) as page, \
            tc.websocket_connect("/ws?name=first") as one, \
            tc.websocket_connect("/ws?name=second") as two:
        ids = {s["name"]: s["id"] for s in next_of(one, "hello")["scripts"]}
        assert set(ids) <= {"first", "second"}
        assert until(lambda: len(lab.scripts_frame()) == 2)
        ids = {s["name"]: s["id"] for s in lab.scripts_frame()}
        assert ask(page, cmd="script_disconnect", id=ids["first"], req=1)["ok"]
        with pytest.raises(WebSocketDisconnect) as gone:
            for _ in range(500):
                one.receive_json()
        assert gone.value.code == 4001
        assert until(lambda: [s["name"] for s in lab.scripts_frame()] == ["second"])
        # the other script on that arm is held until the person resumes it
        assert lab.pairs["A"].script_hold
        assert ask(two, cmd="set_target", pose=[0] * 6, req=1)["code"] == "script_hold"
        r = ask(page, cmd="script_disconnect", id=ids["first"], req=2)
        assert r["ok"] is False and "not connected" in r["error"]
        assert ask(page, cmd="script_disconnect", id=ids["second"], req=3)["ok"]
        # the last script on the arm has gone: nothing is held any more
        assert until(lambda: not lab.scripts_frame() and not lab.pairs["A"].script_hold)


# ============================================================================ the latch, step by step
class Script(SpyClient):
    """A script's websocket as _handle sees it."""

    def __init__(self, lab, name="s", pair="A"):
        super().__init__()
        lab._client_seq += 1
        self.id, self.name, self.pair, self.script = lab._client_seq, name, pair, True
        self.jogging, self.arm_fail_at, self.cut = False, -1e9, False
        self.closed = None
        lab.clients.add(self)
        me = self

        class WS:
            async def close(self, code=1000, reason=""):
                me.closed = code
        self.ws = WS()

    def reply(self, req):
        return [m for m in self.sent if m.get("type") == "reply" and m.get("req") == req][-1]


def page(lab, pair="A"):
    c = SpyClient()
    c.pair, c.jogging, c.arm_fail_at = pair, False, -1e9
    lab.clients.add(c)
    return c


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


@pytest.fixture
def one(tmp_path, monkeypatch):
    """A lab with one simulated follower whose time only moves in run(seconds)."""
    monkeypatch.setattr(app_mod, "CAL_DIR", tmp_path)
    c = cfg()
    clock = Clock()
    bus = SimBus(port="SIM", realtime=False)
    arm = Arm(bus, c, clock=clock)
    arm.connect()
    lab = ArmLab(arm, c, sim=True)

    def run(secs, dt=0.02):
        for _ in range(int(round(secs / dt))):
            clock.t += dt
            bus.step(dt)
            arm.tick()

    def do(client, **msg):
        asyncio.run(lab._handle(client, msg))
    return lab, arm, run, do


def test_set_target_dps_caps_the_joints_but_not_the_gripper(one):
    lab, arm, run, do = one
    s = Script(lab)
    do(s, cmd="arm", req=1)
    run(1.0)
    start = arm.pose()
    do(s, cmd="set_target", pose=[start[0] + 60, None, None, None, None, start[5] + 40], dps=30, req=2)
    assert s.reply(2)["ok"]
    run(1.0)
    p = arm.pose()
    assert 25 < p[0] - start[0] < 35                       # ~30 deg in 1 s, not 60
    assert abs(p[5] - (start[5] + 40)) < 3                 # the gripper went at its own speed
    run(1.5)
    assert abs(arm.pose()[0] - (start[0] + 60)) < 1.5
    do(s, cmd="set_target", pose=[start[0], None, None, None, None, None], req=3)   # no dps: full speed
    run(0.5)
    assert abs(arm.pose()[0] - start[0]) < 1.5
    for n, bad in enumerate([0, -5, "fast", float("nan"), [1]], 10):
        do(s, cmd="set_target", pose=[0] * 6, dps=bad, req=n)
        assert s.reply(n)["ok"] is False and "dps" in s.reply(n)["error"]
    pg = page(lab)                                        # the page may use it too
    do(pg, cmd="set_target", pose=[start[0] + 20, None, None, None, None, None], dps=10, req=30)
    run(1.0)
    assert 7 < arm.pose()[0] - start[0] < 13


def test_page_freeze_relax_and_stop_pause_scripts_their_own_do_not(one):
    lab, arm, run, do = one
    s = Script(lab)
    for cmd in ("freeze", "stop", "relax"):
        do(s, cmd=cmd)
        assert not lab.pairs["A"].script_hold, cmd
    for cmd in ("freeze", "stop", "relax"):
        lab.pairs["A"].script_hold = False
        do(page(lab), cmd=cmd)
        assert lab.pairs["A"].script_hold, cmd


def test_nothing_is_held_without_a_script(one):
    lab, arm, run, do = one
    pg = page(lab)
    do(pg, cmd="freeze", all=True)
    assert not lab.pairs["A"].script_hold
    s = Script(lab)                       # a script that comes later is not held
    do(s, cmd="arm", req=1)
    assert s.reply(1)["ok"]
    assert not [m for m in pg.sent if m.get("kind") == "script"]


def test_while_held_script_motion_is_refused_and_its_jog_stops_at_once(one):
    lab, arm, run, do = one
    s, pg = Script(lab), page(lab)
    do(s, cmd="jog", vel=[0.5, 0, 0, 0, 0, 0])
    run(0.2)
    assert s.jogging and arm.snapshot()["state"] == "MOVING"
    lab.broadcast_once()
    assert lab.scripts_frame()[0]["jogging"] is True
    do(pg, cmd="freeze", all=True)
    assert lab.pairs["A"].script_hold and not s.jogging and arm.jog_vel == [0.0] * 6
    ev = [m for m in s.sent if m.get("kind") == "script"]
    assert ev and ev[-1]["data"] == {"hold": True, "pair": "A"}
    assert [m for m in pg.sent if m.get("kind") == "script"]          # the page hears it too
    before = list(s.sent)
    do(s, cmd="jog", vel=[0.5, 0, 0, 0, 0, 0])                         # no req: no reply at all
    assert s.sent == before
    run(0.3)
    assert arm.snapshot()["state"] == "HOLDING" and arm.jog_vel == [0.0] * 6
    for n, msg in enumerate([{"cmd": "jog", "vel": [0.5] + [0] * 5},
                             {"cmd": "set_target", "pose": [10] + [None] * 5},
                             {"cmd": "play", "name": "wave"}, {"cmd": "pose", "name": "home"},
                             {"cmd": "arm"}], 1):
        do(s, **msg, req=n)
        assert (s.reply(n)["ok"], s.reply(n)["code"], s.reply(n)["error"]) == (False, "script_hold", HOLD)
    for n, cmd in enumerate(("freeze", "stop", "relax", "speed", "cal_read"), 10):
        do(s, cmd=cmd, pct=30, req=n)                    # stopping and reading still work
        assert s.reply(n)["ok"], cmd
    lab.broadcast_once()
    assert [m for m in pg.sent if m.get("type") == "state"][-1]["script_hold"] is True
    do(pg, cmd="set_target", pose=[10] + [None] * 5, req=20)        # the page is not held
    assert pg.sent[-1]["ok"]


def test_a_stop_that_comes_first_wins_on_the_controller_thread(one, monkeypatch):
    """The script's command passed the check on the event loop, but the person's stop reached the
    controller first: the guard, checked again right before the command runs, refuses it."""
    lab, arm, run, do = one
    s = Script(lab)
    do(s, cmd="arm", req=1)
    p = lab.pairs["A"]
    monkeypatch.setattr(lab, "_script_may", lambda client, msg: True)
    p.script_hold = True
    for n, msg in enumerate([{"cmd": "set_target", "pose": [10] + [None] * 5},
                             {"cmd": "play", "name": "wave"}, {"cmd": "pose", "name": "home"},
                             {"cmd": "arm"}], 2):
        do(s, **msg, req=n)
        assert s.reply(n)["code"] == "script_hold", msg
    do(s, cmd="relax")
    do(s, cmd="jog", vel=[0.5] + [0] * 5, req=9)       # its auto-arm is refused too
    assert s.reply(9)["code"] == "script_hold" and arm.snapshot()["state"] == "RELAXED"
    run(0.3)
    assert arm.snapshot()["state"] == "RELAXED"
    with pytest.raises(ArmError):
        arm.set_target([10] + [None] * 5, guard=lambda: False)
    assert arm.goal == [None] * 6


def test_a_stop_while_a_scripts_jog_waits_wins(one, monkeypatch):
    """A jog waits for the idle animation to end; the person's FREEZE lands meanwhile."""
    lab, arm, run, do = one
    s, pg = Script(lab), page(lab)
    do(s, cmd="arm", req=1)
    lab.idle = {"name": "i1", "mode": "loop"}

    async def takeover():
        if lab.idle is None:             # (FREEZE ends idling too: only the first time)
            return
        lab.idle = None
        await lab._handle(pg, {"cmd": "freeze", "all": True})
    monkeypatch.setattr(lab, "_idle_takeover", takeover)
    do(s, cmd="jog", vel=[0.5, 0, 0, 0, 0, 0], req=2)
    assert s.reply(2)["code"] == "script_hold" and arm.jog_vel == [0.0] * 6 and not s.jogging
    run(0.3)
    assert arm.snapshot()["state"] == "HOLDING"


def test_a_fault_pauses_scripts(one):
    lab, arm, run, do = one
    s = Script(lab)
    lab.broadcast_once()
    arm._fault(OSError("could not read from SIM"))
    run(0.04)
    lab.broadcast_once()
    assert lab.pairs["A"].script_hold
    assert [m["data"] for m in s.sent if m.get("kind") == "script"] == [{"hold": True, "pair": "A"}]


def test_a_script_cannot_end_motion_block(one):
    lab, arm, run, do = one
    s = Script(lab)
    arm.block_motion("Real arm connected. Click ARM to use it.")
    do(s, cmd="arm", unlock=True, req=1)
    assert s.reply(1)["ok"] is False and arm.motion_block
    do(page(lab), cmd="arm", unlock=True, req=2)
    assert arm.motion_block is None


def test_the_hold_goes_with_the_last_script_of_that_arm(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch)
    try:
        for port, serial, volt in (("COM3", "FA", 12.2), ("COM5", "FB", 12.1)):
            r.plug(port, serial, volt)
        r.poll()
        lab = r.lab
        sa, sb, pg = Script(lab, "a"), Script(lab, "b", pair="B"), page(lab)
        asyncio.run(lab._handle(pg, {"cmd": "freeze"}))          # only the page's arm (A)
        assert lab.pairs["A"].script_hold and not lab.pairs["B"].script_hold
        asyncio.run(lab._handle(pg, {"cmd": "freeze", "all": True}))
        assert lab.pairs["B"].script_hold
        asyncio.run(lab._handle(sa, {"cmd": "select_pair", "pair": "B"}))   # A has no script left
        assert not lab.pairs["A"].script_hold and lab.pairs["B"].script_hold
        asyncio.run(lab._handle(pg, {"cmd": "script_disconnect", "id": sb.id, "req": 1}))
        assert sb.closed == 4001 and sb.cut and sb not in lab.clients
        asyncio.run(lab._handle(sb, {"cmd": "set_target", "pose": [0] * 6, "req": 5}))
        assert not [m for m in sb.sent if m.get("req") == 5]       # cut off: nothing counts
        assert lab.pairs["B"].script_hold                          # "a" is still on B
        lab.clients.discard(sa)                                    # (as the session ends)
        lab._scripts_left("B")
        assert not lab.pairs["B"].script_hold
    finally:
        r.close()


def test_disconnect_does_not_hold_up_the_pages_freeze(one):
    """A script that does not read its socket can take ~20 s to close. The page's FREEZE comes
    on the same socket as its Disconnect, so the page must never wait for that close."""
    lab, arm, run, do = one
    s, pg = Script(lab, "stuck"), page(lab)
    never = asyncio.Event()

    class StuckWS:
        async def close(self, code=1000, reason=""):
            await never.wait()          # the close frame never gets through
    s.ws = StuckWS()

    async def go():
        await asyncio.wait_for(lab._handle(pg, {"cmd": "script_disconnect", "id": s.id, "req": 1}), 1.0)
        await asyncio.wait_for(lab._handle(pg, {"cmd": "freeze", "all": True, "req": 2}), 1.0)
    asyncio.run(go())
    assert [m["ok"] for m in pg.sent if m.get("type") == "reply"] == [True, True]
    assert s.cut and s not in lab.clients


def test_disconnect_stops_what_the_script_set_going(one):
    """A slow set_target (or a looping trick) of a script does not go on once the person
    disconnected that script: the arm stops where it is, as with STOP."""
    lab, arm, run, do = one
    s, pg = Script(lab), page(lab)
    do(s, cmd="arm", req=1)
    run(0.5)
    start = arm.pose()[0]
    do(s, cmd="set_target", pose=[start + 60] + [None] * 5, dps=10, req=2)
    run(0.5)
    assert arm.snapshot()["state"] == "MOVING"
    do(pg, cmd="script_disconnect", id=s.id, req=3)
    assert pg.sent[-1]["ok"]
    at = arm.pose()[0]
    run(1.0)
    assert arm.snapshot()["state"] == "HOLDING" and abs(arm.pose()[0] - at) < 1.0, \
        "the arm kept moving to the disconnected script's goal"


def test_disconnect_leaves_the_pages_own_motion_alone_when_scripts_were_paused(one):
    """Scripts already paused cannot have moved the arm since: a trick the page started then is
    the page's own and Disconnect does not stop it."""
    lab, arm, run, do = one
    s, pg = Script(lab), page(lab)
    do(pg, cmd="freeze", all=True)
    assert lab.pairs["A"].script_hold
    do(pg, cmd="arm", req=1)
    run(0.5)
    start = arm.pose()[0]
    do(pg, cmd="set_target", pose=[start + 40] + [None] * 5, dps=10, req=2)
    run(0.3)
    do(pg, cmd="script_disconnect", id=s.id, req=3)
    run(1.0)
    assert arm.pose()[0] - start > 9, "the page's own move was stopped"


@pytest.mark.parametrize("msg", [{"cmd": "set_target", "pose": [25] + [None] * 5},
                                 {"cmd": "jog", "vel": [0.8, 0, 0, 0, 0, 0]},
                                 {"cmd": "pose", "name": "ready"}])
def test_a_command_of_a_script_the_page_cut_off_meanwhile_never_runs(one, monkeypatch, msg):
    """The script's command waits (idle animation ending) while the person clicks Disconnect.
    It was the last script on the arm, so the latch is already cleared again by then: the
    command must still not run, because its script is gone."""
    lab, arm, run, do = one
    s, pg = Script(lab), page(lab)
    do(s, cmd="arm", req=1)
    run(0.5)
    before = arm.snapshot()["joints"][0]["target"]
    lab.idle = {"name": "i1", "mode": "loop"}

    async def takeover():
        if lab.idle is None:
            return
        lab.idle = None
        await lab._handle(pg, {"cmd": "script_disconnect", "id": s.id, "req": 50})
    monkeypatch.setattr(lab, "_idle_takeover", takeover)
    do(s, **msg, req=2)
    assert [m for m in pg.sent if m.get("req") == 50][-1]["ok"]
    assert not lab.pairs["A"].script_hold          # (the last script left)
    run(0.5)
    assert arm.snapshot()["state"] == "HOLDING", msg
    assert abs(arm.snapshot()["joints"][0]["target"] - before) < 0.5, f"{msg['cmd']} ran after Disconnect"
    assert arm.jog_vel == [0.0] * 6


def test_the_desktop_apps_freeze_all_pauses_scripts(one):
    """The desktop app's own FREEZE (Arm menu, a page that crashed or reloads, closing) calls
    freeze_all() directly, not through a websocket: it pauses scripts too."""
    lab, arm, run, do = one
    s = Script(lab)
    do(s, cmd="arm", req=1)
    do(s, cmd="jog", vel=[0.5, 0, 0, 0, 0, 0])
    assert s.jogging
    asyncio.run(lab.freeze_all())
    assert lab.pairs["A"].script_hold and not s.jogging and arm.jog_vel == [0.0] * 6
    do(s, cmd="set_target", pose=[10] + [None] * 5, req=2)
    assert s.reply(2)["code"] == "script_hold"
    assert not lab.pairs["B"].script_hold              # no script there


def test_programs_and_pages_are_not_scripts(one):
    """A page client (Origin header) keeps every command; the old fake clients have no flag."""
    lab, arm, run, do = one
    pg = page(lab)
    do(pg, cmd="idle_auto", seconds=0, req=1)
    assert pg.sent[-1]["ok"]
    assert lab.scripts_frame() == []


# ============================================================================ ~/.armlab/server.json
def test_server_json_is_written_while_armlab_listens(tmp_path, monkeypatch):
    f = tmp_path / "home" / "server.json"
    monkeypatch.setenv("ARMLAB_SERVER_FILE", str(f))
    monkeypatch.setattr(app_mod, "CAL_DIR", tmp_path / "cal")
    monkeypatch.setattr(app_mod, "USER_TRICKS_DIR", tmp_path / "user")
    lab = app_mod.build_lab(app_mod.parse_args(["--sim", "--sim-arms", "none", "--no-browser"]))
    sock = bind([0])
    port = sock.getsockname()[1]
    lab.origin_port = port
    srv = ServerHandle(app_mod.create_app(lab), lab, sock)
    srv.start()
    try:
        assert until(f.exists)
        d = json.loads(f.read_text())
        assert d["http"] == port and d["pid"] == os.getpid() and isinstance(d["version"], str)
        f.unlink()                       # another ArmLab that had replaced it stopped
        assert until(f.exists, 5)
    finally:
        assert srv.stop()
    assert not f.exists()


def test_server_json_of_another_armlab_is_left_alone(tmp_path):
    f = tmp_path / "server.json"
    mine = server_file.write(8150, None, f)
    assert server_file.read(f) == {"http": 8150, "pid": os.getpid(), "version": "dev"}
    f.write_text(json.dumps({"http": 8137, "pid": 1, "version": "x"}))
    server_file.remove(mine, f)
    assert server_file.read(f)["http"] == 8137
    f.write_text("{half")
    assert server_file.read(f) is None
