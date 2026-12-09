"""Recording through the app: commands, saving, the library (PROTOCOL.md "Recorded movements")."""
import asyncio
import json

import pytest

from server import app as app_mod
from server import tricks as tr
from server.arm import ArmError
from server.tests.test_app_leader import make_lab


class Client:
    def __init__(self, pair="A"):
        self.pair, self.sent, self.arm_fail_at, self.jogging = pair, [], -1e9, False

    def send(self, m, droppable=False):
        self.sent.append(json.loads(json.dumps(m)))      # (what the page gets)

    def events(self, kind="saved"):
        return [m for m in self.sent if m.get("type") == "event" and m["kind"] == kind]


class Rig:
    def __init__(self, tmp_path, monkeypatch):
        self.user = tmp_path / "user"
        monkeypatch.setattr(app_mod, "USER_TRICKS_DIR", self.user)
        self.lab, self.arm, self.ld, self.fbus, self.lbus = make_lab(tmp_path, monkeypatch)
        self.t = 100.0
        self.arm.clock = self.arm._gap_clock = lambda: self.t
        self.arm._last_cycle = self.arm._last_awake = None
        self.c = Client()
        self.lab.clients.add(self.c)

    def run(self, secs):
        for _ in range(round(secs / 0.02)):
            self.t += 0.02
            self.fbus.step(0.02)
            self.arm.tick()

    async def do(self, **msg):
        await self.lab._handle(self.c, {"req": "x", **msg})
        r = [m for m in self.c.sent if m.get("req") == "x"][-1]
        if not r["ok"]:
            raise ArmError(r["error"])
        return r["data"]

    async def settle(self):
        """What the broadcast loop does, until every take is saved."""
        for _ in range(200):
            self.lab.broadcast_once()
            await asyncio.sleep(0.005)
            if not self.arm.takes():
                break
        self.lab.broadcast_once()

    async def ready(self):
        await self.do(cmd="arm")
        await self.do(cmd="set_target", pose=[0, -15, 15, 0, 0, 40])
        self.run(4)

    async def take(self, deg=30):
        await self.do(cmd="rec_start")
        self.run(0.3)
        await self.do(cmd="set_target", pose=[deg, None, None, None, None, None])
        self.run(1)

    def files(self):
        return sorted(p.name for p in self.user.glob("*")) if self.user.is_dir() else []


@pytest.fixture
def rig(tmp_path, monkeypatch):
    return Rig(tmp_path, monkeypatch)


def flow(fn):
    """An async test body, run with the fixture rig."""
    def test(rig):
        asyncio.run(fn(rig))
    test.__name__, test.__doc__ = fn.__name__, fn.__doc__
    return test


@flow
async def test_stop_saves_it_and_tells_every_page(rig):
    other = Client("B")
    rig.lab.clients.add(other)
    await rig.ready()
    await rig.take()
    rig.lab.broadcast_once()
    st = [m for m in rig.c.sent if m["type"] == "state"][-1]
    assert st["rec"]["phase"] == "recording" and st["rec"]["t"] > 0.5
    assert st["arms"][0]["rec"] == "recording"
    assert await rig.do(cmd="rec_stop") == {"saving": True}
    await rig.settle()
    (ev,) = rig.c.events()
    assert len(other.events()) == 1
    t = ev["data"]["trick"]
    assert ev["data"]["recorded"] is True and ev["data"]["pair"] == "A" and ev["data"]["reason"] == "user"
    assert t["name"] == "Movement 1" and t["kind"] == "recording" and t["duration"] > 0.9
    assert rig.files() == [t["id"] + ".json"]
    for msg in (ev, rig.lab.hello()):                     # thousands of rows stay out of messages
        assert '"frames"' not in json.dumps(msg)
    # a restart finds it again
    frames = {}
    assert t["id"] in [x["id"] for x in tr.load_tricks(app_mod.TRICKS_DIR, rig.user, frames)]
    assert [tuple(r) for r in frames[t["id"]]] == rig.lab.rec_frames[t["id"]]


@flow
async def test_play_repeat_rename_delete(rig):
    await rig.ready()
    await rig.take()
    await rig.do(cmd="rec_stop")
    await rig.settle()
    tid = rig.c.events()[0]["data"]["trick"]["id"]
    assert (await rig.do(cmd="play", name=tid))["note"] is None
    rig.lab.broadcast_once()
    pl = [m for m in rig.c.sent if m["type"] == "state"][-1]["playing"]
    assert pl["name"] == tid and pl["title"] == "Movement 1" and pl["phase"] == "lead" and not pl["loop"]
    await rig.do(cmd="stop")
    await rig.do(cmd="play", name=tid, loop=True)
    rig.run(20)
    assert rig.arm.snapshot()["playing"]["loop"] is True
    await rig.do(cmd="stop")
    rows = list(rig.lab.rec_frames[tid])
    r = await rig.do(cmd="rename_trick", id=tid, name="  Pour the tea ")
    assert r["trick"]["id"] == tid and r["trick"]["name"] == "Pour the tea"
    frames = {}
    assert "Pour the tea" in [t["name"] for t in tr.load_tricks(app_mod.TRICKS_DIR, rig.user, frames)]
    assert frames[tid] == rows == rig.lab.rec_frames[tid]
    for bad in ({"id": tid, "name": "  "}, {"id": "wave", "name": "x"}, {"id": "nope", "name": "x"}):
        with pytest.raises(ArmError):
            await rig.do(cmd="rename_trick", **bad)
    await rig.do(cmd="delete_trick", id=tid)
    assert rig.files() == [] and tid not in rig.lab.rec_frames
    assert "Pour the tea" in rig.c.events()[-1]["msg"]
    with pytest.raises(ArmError):
        await rig.do(cmd="play", name=tid)


@flow
async def test_freeze_saves_the_take_without_a_page(rig):
    await rig.ready()
    await rig.take()
    await rig.do(cmd="freeze")
    rig.lab.clients.clear()
    await rig.settle()
    assert len(rig.files()) == 1


@flow
async def test_closing_saves_the_take(rig):
    await rig.ready()
    await rig.take()
    await rig.lab.shutdown()
    assert len(rig.files()) == 1


@flow
async def test_a_failed_write_is_reported_once_and_tried_again(rig):
    await rig.ready()
    await rig.take()
    real, calls = tr.save_trick, []

    def broken(*a):
        calls.append(1)
        raise OSError("disk full")
    tr.save_trick = broken
    try:
        await rig.do(cmd="rec_stop")
        assert rig.lab._working()                          # closing waits for it
        for _ in range(20):
            rig.lab.broadcast_once()
            await asyncio.sleep(0.005)
        assert len(calls) == 1 and len(rig.arm.takes()) == 1 and not rig.lab._working()
        (ev,) = rig.c.events("record")
        assert "disk full" in ev["msg"]
        rig.lab.pairs["A"].save_retry_at = 0.0
        for _ in range(20):
            rig.lab.broadcast_once()
            await asyncio.sleep(0.005)
        assert len(calls) == 2 and len(rig.c.events("record")) == 1
    finally:
        tr.save_trick = real
    rig.lab.pairs["A"].save_retry_at = 0.0
    await rig.settle()
    assert len(rig.files()) == 1 and len(rig.c.events()) == 1


@flow
async def test_takes_made_in_the_same_second_are_both_kept(rig):
    await rig.ready()
    for deg in (30, -30):
        await rig.take(deg)
        await rig.do(cmd="rec_stop")
        await rig.settle()
    assert len(rig.files()) == 2
    assert [e["data"]["trick"]["name"] for e in rig.c.events()] == ["Movement 1", "Movement 2"]


@flow
async def test_the_arm_never_idles_by_itself_while_recording(rig):
    rig.lab.cfg["idle_after_s"] = 1
    await rig.ready()
    await rig.do(cmd="rec_start")
    rig.lab.last_active = -1e9
    rig.lab.broadcast_once()
    await asyncio.sleep(0.02)
    assert rig.lab.idle is None and rig.arm.state == "HOLDING"
    with pytest.raises(ArmError, match="recording"):
        await rig.do(cmd="idle_start")


@flow
async def test_record_ends_an_idle_animation(rig):
    await rig.ready()
    await rig.do(cmd="idle_start")
    assert await rig.do(cmd="rec_start") == {"phase": "waiting"}
    assert rig.lab.idle is None and rig.arm.state == "HOLDING"


@flow
async def test_another_calibration_is_pointed_out(rig):
    await rig.ready()
    await rig.take()
    await rig.do(cmd="rec_stop")
    await rig.settle()
    tid = rig.c.events()[0]["data"]["trick"]["id"]
    mn, mx = rig.arm.lim[0]
    rig.arm.lim[0] = (mn + 40, mx)
    assert "different calibration" in (await rig.do(cmd="play", name=tid))["note"]
    assert rig.arm.state == "PLAYING"


@flow
async def test_import_replaces_and_export_is_complete(rig):
    rows = [[0, 1, 2, 3, 4, 5, 6], [0.5, 2, 2, 3, 4, 5, 6]]
    await rig.lab.import_trick(tr.validate_trick(
        {"kind": "recording", "id": "given", "name": "Given", "frames": rows}))
    t = tr.find_trick(rig.lab.tricks, "given")
    assert "frames" not in t
    full = rig.lab.full_trick(t)
    assert [list(r) for r in full["frames"]] == rows and "preview" not in full
    wave = tr.find_trick(rig.lab.tricks, "wave")
    assert rig.lab.full_trick(wave) == wave
    with pytest.raises(ArmError):                           # it has no keyframes to idle with
        await rig.do(cmd="idle_start", name="given")
    await rig.lab.cmd_save_trick({"trick": {"id": "given", "name": "Now keys", "keyframes": [
        {"pose": [0] * 5, "grip": 50, "t": 1}]}})
    assert "given" not in rig.lab.rec_frames


@flow
async def test_closing_keeps_trying_while_a_file_is_locked(rig):
    """An antivirus or sync tool can lock a new file for a moment."""
    await rig.ready()
    await rig.take()
    real, until = tr.save_trick, asyncio.get_running_loop().time() + 0.7

    def locked(*a):
        if loop.time() < until:
            raise PermissionError("in use")
        return real(*a)
    loop = asyncio.get_running_loop()
    tr.save_trick = locked
    try:
        await rig.lab.shutdown()
    finally:
        tr.save_trick = real
    assert len(rig.files()) == 1 and rig.lab.exit_problems == []


@flow
async def test_a_page_showing_the_other_arm_hears_of_a_failed_save(rig):
    other = Client("B")
    rig.lab.clients.add(other)
    await rig.ready()
    await rig.take()
    real = tr.save_trick
    tr.save_trick = lambda *a: (_ for _ in ()).throw(OSError("disk full"))
    try:
        await rig.do(cmd="rec_stop")
        await rig.lab._save_takes(rig.lab.pairs["A"])
    finally:
        tr.save_trick = real
    (ev,) = other.events("record")
    assert "arm A" in ev["msg"]
