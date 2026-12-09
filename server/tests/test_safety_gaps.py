"""Commands that time out, relax that is really confirmed, calibration interrupted by a crash,
and a laptop that slept (PROTOCOL.md "Safety invariants" 11-14). Simulator only."""
import asyncio
import json
import threading
import time

import pytest

from server import app as app_mod
from server import tricks as tr
from server.arm import Arm, ArmError, awake_clock
from server.feetech import REG
from server.leader import Leader
from server.sim import LEADER_SEED, SimBus
from server.tests.test_arm import CONFIG, rig  # noqa: F401  (fixture)
from server.tests.test_boards import Rig

TORQUE = REG["Torque_Enable"][0]


def wait_for(cond, secs=3.0):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def live():
    arm = Arm(SimBus(), CONFIG)
    arm.start()
    assert wait_for(lambda: arm.snapshot().get("state") == "RELAXED")
    yield arm
    arm.stop()


def block(ctl):
    """Keep the controller thread busy until the returned event is set."""
    go, entered = threading.Event(), threading.Event()

    def job():
        entered.set()
        go.wait(10)
    ctl._q.put((job, None))
    assert entered.wait(3)
    return go


# ------------------------------------------------------------------ timed-out commands
def test_a_relax_that_timed_out_never_runs_later(live):
    live.arm()
    go = block(live)
    with pytest.raises(TimeoutError):
        live._submit(live._do_relax, timeout=0.05)
    go.set()
    live._submit(lambda: None)
    assert live.snapshot()["state"] == "HOLDING"


def test_a_freeze_that_timed_out_still_runs(live):
    live.arm()
    go = block(live)
    live.set_speed(50)
    t = threading.Thread(target=live.freeze)
    ran = []
    orig = live._do_freeze
    live._do_freeze = lambda *a, **k: (ran.append(1), orig(*a, **k))
    t.start()
    t.join(5)                       # freeze() gave up waiting (2 s) ...
    assert not t.is_alive() and not ran
    go.set()
    assert wait_for(lambda: ran)    # ... but the stop itself is never dropped


@pytest.mark.parametrize("make", [lambda: Arm(SimBus(), CONFIG),
                                  lambda: Leader(SimBus(seed=LEADER_SEED, volt=5.0), CONFIG)])
def test_busy_while_a_command_is_queued_or_running(make):
    ctl = make()
    ctl.start()
    try:
        ctl._submit(lambda: None)
        assert wait_for(lambda: not ctl.busy)
        go, entered = threading.Event(), threading.Event()
        with pytest.raises(TimeoutError):      # the caller gave up, the write is still running
            ctl.run_exclusive(lambda bus: (entered.set(), go.wait(10)), timeout=0.2)
        assert entered.is_set() and ctl.busy
        with pytest.raises(TimeoutError):
            ctl._submit(lambda: None, timeout=0.05)
        go.set()
        assert wait_for(lambda: not ctl.busy)
    finally:
        go.set()
        ctl.stop()


# ------------------------------------------------------------------ confirmed relax
def deaf(sim, sid):
    """Servo ``sid`` never takes a torque write."""
    orig = sim.write

    def write(s, addr, value, size):
        if s == sid and addr == TORQUE:
            return False
        return orig(s, addr, value, size)
    sim.write = write


def test_confirmed_relax_names_the_joint_that_stayed_on(rig):  # noqa: F811
    sim, arm, clock, run = rig
    arm.arm()
    deaf(sim, 3)
    with pytest.raises(ArmError, match=arm.names[2]):
        arm.relax_confirmed()
    assert arm.maybe_powered


def test_confirmed_relax_does_not_trust_silence(rig):  # noqa: F811
    sim, arm, clock, run = rig
    arm.arm()
    orig = sim.read
    sim.read = lambda s, a, n: None if (s == 5 and a == TORQUE) else orig(s, a, n)
    with pytest.raises(ArmError, match=arm.names[4]):
        arm.relax_confirmed()


def test_confirmed_relax_ok(rig):  # noqa: F811
    sim, arm, clock, run = rig
    arm.arm()
    assert arm.maybe_powered
    arm.relax_confirmed()
    assert not arm.maybe_powered and arm.snapshot()["state"] == "RELAXED"


def test_an_ordinary_relax_does_not_trust_a_silent_motor(rig):  # noqa: F811
    sim, arm, clock, run = rig
    arm.arm()
    sim.offline = {2}
    arm.relax()
    assert arm.maybe_powered
    sim.offline = set()
    arm.relax()
    assert not arm.maybe_powered


def test_losing_contact_or_the_cable_while_holding_is_remembered(rig):  # noqa: F811
    sim, arm, clock, run = rig
    arm.arm()
    sim.fail = True
    run(0.1)
    assert arm.state == "FAULT" and arm.maybe_powered
    arm.detach()
    assert arm.state == "ABSENT" and arm.maybe_powered


# ------------------------------------------------------------------ the laptop slept
def test_motion_stops_after_a_long_gap(rig):  # noqa: F811
    sim, arm, clock, run = rig
    arm.arm()
    arm.set_speed(10)
    arm.set_target([20, None, None, None, None, None])
    run(0.1)
    assert arm.state == "MOVING"
    clock.t += 30.0
    arm.tick()
    assert arm.state == "HOLDING" and arm.alerts


def test_after_a_gap_the_arm_holds_where_it_is_now(rig):  # noqa: F811
    sim, arm, clock, run = rig
    arm.arm()
    arm.set_target([60, None, None, None, None, None])
    run(0.2)
    before = arm.raw[0]
    for _ in range(500):                     # asleep: the motors still finish their last goal
        clock.t += 0.02
        sim.step(0.02)
    now = sim.read(1, *REG["Present_Position"])
    assert abs(now - before) > 20
    arm.tick()
    assert arm.state == "HOLDING" and abs(arm.goal_sent[0] - now) <= 2


def test_a_long_job_is_not_a_gap(rig):  # noqa: F811
    sim, arm, clock, run = rig
    arm.arm()
    arm.set_speed(10)
    arm.set_target([20, None, None, None, None, None])
    run(0.1)
    arm._q.put((lambda: setattr(clock, "t", clock.t + 5.0), None))
    arm.tick()
    run(0.04)
    assert arm.state == "MOVING"


def test_auto_idle_waits_again_after_sleep(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch)
    r.plug("COM15", "F1", 12.2)
    r.poll()
    r.arm.arm()
    r.lab.cfg["idle_after_s"] = 30
    r.lab.last_active = time.monotonic() - 60
    r.lab._last_bcast = awake_clock() - 60
    r.lab.broadcast_once()
    assert r.lab.idle is None and time.monotonic() - r.lab.last_active < 5
    r.close()


# ------------------------------------------------------------------ calibration + crash
class Crash:
    """The same motors seen by one ArmLab after another (each = a fresh process)."""

    def __init__(self, tmp_path, monkeypatch):
        self.tmp, self.mp, self.buses = tmp_path, monkeypatch, {}

    def start(self, port="COM15", serial="F1", volt=12.2):
        r = Rig(self.tmp, self.mp)

        def keep(p):
            if p not in self.buses:
                self.buses[p] = Rig.factory(r, p)
            return self.buses[p]
        r.lab._bus_factory = keep
        r.plug(port, serial, volt)
        return r


async def settle(lab, n=3):
    for _ in range(n):
        await lab.poll_boards()
        await asyncio.sleep(0.05)


def test_limits_come_back_after_a_crash_mid_calibration(tmp_path, monkeypatch):
    c = Crash(tmp_path, monkeypatch)
    r = c.start()
    r.poll()
    before = r.arm.lim[:]

    async def crash():
        await r.lab.cmd_cal_begin({})
        await r.lab.cmd_cal_middle({})
    asyncio.run(crash())
    assert r.arm.lim == [(0, 4095)] * 6             # killed here: no shutdown, no revert

    r2 = c.start()
    assert "F1" in r2.lab._pending_revert
    asyncio.run(settle(r2.lab))
    assert r2.arm.lim == before
    r2.arm.arm()
    r3 = c.start()
    assert not r3.lab._pending_revert                # done: the record is gone


def test_arm_is_refused_until_the_limits_are_back(tmp_path, monkeypatch):
    c = Crash(tmp_path, monkeypatch)
    r = c.start()
    r.poll()

    async def crash():
        await r.lab.cmd_cal_begin({})
        await r.lab.cmd_cal_middle({})
    asyncio.run(crash())
    r2 = c.start()
    real, broken = app_mod.calib.revert, [True]

    def revert(bus, path):
        if broken[0]:
            raise app_mod.calib.CalibrationError("no answer")
        return real(bus, path)
    monkeypatch.setattr(app_mod.calib, "revert", revert)
    asyncio.run(settle(r2.lab))
    for move in (r2.arm.arm, r2.arm.ensure_armed, lambda: r2.arm.set_target([1] + [None] * 5)):
        with pytest.raises(ArmError, match="alibration"):
            move()
    with pytest.raises(ArmError, match="alibration"):
        asyncio.run(r2.lab.cmd_cal_begin({}))        # would back up the open limits
    assert "F1" in c.start().lab._pending_revert      # still on disk
    broken[0] = False
    asyncio.run(r2.lab.cmd_cal_revert({}))            # the Revert button clears it too
    r2.arm.arm()
    assert not c.start().lab._pending_revert


@pytest.mark.parametrize("how", ["power blip", "failed revert"])
def test_no_torque_with_open_limits_inside_the_wizard(tmp_path, monkeypatch, how):
    r = Crash(tmp_path, monkeypatch).start()
    r.poll()
    before, real = r.arm.lim[:], app_mod.calib.revert

    def broken(bus, path):
        raise app_mod.calib.CalibrationError("no answer")

    async def go():
        await r.lab.cmd_cal_begin({})
        await r.lab.cmd_cal_middle({})
        if how == "power blip":
            r.arm.reconnect()
        else:
            monkeypatch.setattr(app_mod.calib, "revert", broken)
            with pytest.raises(app_mod.calib.CalibrationError):
                await r.lab.cmd_cal_revert({})
            monkeypatch.setattr(app_mod.calib, "revert", real)
        assert r.arm.state == "RELAXED"
        with pytest.raises(ArmError, match="alibration"):
            r.arm.arm()
        await r.lab.cmd_cal_revert({})
    asyncio.run(go())
    assert r.arm.lim == before
    r.arm.arm()


@pytest.mark.parametrize("end", ["cmd_cal_cancel", "cmd_cal_revert", "cmd_cal_done", "shutdown"])
def test_the_crash_record_goes_when_the_wizard_ends(tmp_path, monkeypatch, end):
    c = Crash(tmp_path, monkeypatch)
    r = c.start()
    r.poll()

    async def go():
        await r.lab.cmd_cal_begin({})
        await r.lab.cmd_cal_middle({})
        assert json.loads(r.lab._interrupted_path().read_text())
        await (r.lab.shutdown() if end == "shutdown" else getattr(r.lab, end)({}))
    asyncio.run(go())
    assert not c.start().lab._pending_revert


def test_calibration_writes_nothing_if_the_crash_record_cannot_be_saved(tmp_path, monkeypatch):
    r = Crash(tmp_path, monkeypatch).start()
    r.poll()
    before = r.arm.lim[:]

    def full(*a, **k):
        raise OSError("disk full")

    async def go():
        await r.lab.cmd_cal_begin({})
        monkeypatch.setattr(app_mod, "write_config_atomic", full)
        with pytest.raises(OSError):
            await r.lab.cmd_cal_middle({})
    asyncio.run(go())
    assert r.arm.lim == before


def test_a_broken_crash_record_does_not_stop_the_start(tmp_path, monkeypatch):
    (tmp_path / "cal").mkdir()
    for text in ("not json", "[]", '{"F1": 3}', '{"F1": {"backup": "gone.json"}}'):
        (tmp_path / "cal" / "interrupted.json").write_text(text)
        assert Rig(tmp_path, monkeypatch).lab._pending_revert == {}


# ------------------------------------------------------------------ bad trick files
@pytest.mark.parametrize("text", [
    "nope", "[]", "{}", '{"keyframes": [{"pose": [[1], 2, 3, 4, 5]}]}',
    '{"keyframes": [{"pose": null, "grip": {}}]}', '"\\ud800'])
def test_a_bad_user_trick_is_skipped(tmp_path, text):
    (tmp_path / "user").mkdir()
    (tmp_path / "user" / "bad.json").write_text(text)
    (tmp_path / "user" / "latin.json").write_bytes(b'{"name": "\xe9"}')
    tr.save_trick(tmp_path, {"name": "Good", "keyframes": [{"pose": None, "grip": 50, "t": 1}]})
    assert [t["id"] for t in tr.load_tricks(tmp_path)] == ["good"]


def test_the_control_loop_uses_a_fine_clock():
    """time.monotonic moves in ~15.6 ms steps on Windows before Python 3.13 (the published app is
    built with 3.12): useless for 20 ms cycles. Sleep is still noticed with its own clock."""
    import time

    from server.sim import SimBus
    arm = Arm(SimBus(realtime=False), {"joints": [{"id": i} for i in range(1, 7)]})
    assert arm.clock is time.perf_counter
    assert arm._gap_clock is awake_clock
