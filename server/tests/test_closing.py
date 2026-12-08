"""Closing the desktop app (desktop/closing.py + ArmLab "closing"): a real server thread, the
simulator's arms and a fake window."""
import threading
import time
from types import SimpleNamespace

import pytest

from desktop.closing import CloseFlow
from server import app as app_mod
from server.feetech import REG
from server.runner import ServerHandle, bind

TORQUE = REG["Torque_Enable"]


class FakeUI:
    def __init__(self):
        self.answers, self.asked, self.problems, self.texts = [], [], [], []
        self.on_ask = None
        self.anyway = False

    def ask(self, arms, purpose):
        self.asked.append((arms, purpose))
        if self.on_ask:
            self.on_ask()
        return self.answers.pop(0)

    def busy(self, text):
        self.texts.append(text)

    def problem(self, text):
        self.problems.append(text)

    def quit_anyway(self):
        return self.anyway


def wait_for(cond, secs=8.0):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setattr(app_mod, "CAL_DIR", tmp_path / "cal")
    monkeypatch.setattr(app_mod, "USER_TRICKS_DIR", tmp_path / "user")
    lab = app_mod.build_lab(app_mod.parse_args(["--sim", "--sim-arms", "all", "--no-browser"]))
    srv = ServerHandle(app_mod.create_app(lab), lab, bind([0]))
    srv.start()
    a, b = lab.pairs["A"].arm, lab.pairs["B"].arm
    assert wait_for(lambda: a.state == b.state == "RELAXED" and lab.pairs["B"].leader is not None)
    assert wait_for(lab.quiet)
    ui = FakeUI()
    yield SimpleNamespace(lab=lab, srv=srv, a=a, b=b, ui=ui, flow=CloseFlow(srv, ui, settle_s=1.0))
    srv.stop()


class Page:
    """A page's websocket as _handle sees it."""

    def __init__(self, lab, pair="A"):
        self.pair, self.sent, self.jogging, self.arm_fail_at = pair, [], False, -1e9
        self.lab = lab

    def send(self, msg, droppable=False):
        self.sent.append(msg)


def command(r, msg, pair="A"):
    page = Page(r.lab, pair)
    r.srv.call(r.lab._handle(page, {"req": 1, **msg}), 10)
    return page.sent[-1]


def motor_torque(arm):
    bus = arm.bus
    return [bus.read(s, *TORQUE) for s in arm.ids]


def test_relaxed_arms_close_without_a_question(rig, monkeypatch):
    monkeypatch.setattr("desktop.closing.SILENT_S", 20.0)      # however busy this computer is
    assert rig.flow.run() and not rig.ui.asked and rig.ui.texts == []


@pytest.mark.parametrize("pair", ["a", "b"])
def test_a_holding_arm_asks_and_cancel_keeps_working(rig, pair):
    arm = getattr(rig, pair)
    arm.arm()
    rig.ui.answers = ["cancel"]
    assert not rig.flow.run()
    assert rig.ui.asked == [([{"pair": pair.upper(), "status": "holding"}], "quit")]
    assert not rig.lab.closing and arm.state == "HOLDING"
    assert command(rig, {"cmd": "relax"}, pair.upper())["ok"]


def test_both_pairs_are_one_question_and_keep_leaves_them_on(rig):
    rig.a.arm()
    rig.b.arm()
    rig.ui.answers = ["keep"]
    assert rig.flow.run() and len(rig.ui.asked) == 1 and len(rig.ui.asked[0][0]) == 2
    assert rig.srv.stop()
    for arm in (rig.a, rig.b):
        arm.bus.open()
        assert motor_torque(arm) == [1] * 6


def test_relax_and_quit(rig):
    rig.a.arm()
    rig.b.arm()
    rig.ui.answers = ["relax"]
    assert rig.flow.run() and not rig.ui.problems
    assert rig.srv.stop()
    rig.a.bus.open()
    assert all(t in (0, 2) for t in motor_torque(rig.a))


def test_moving_arms_are_stopped_before_the_question(rig):
    assert command(rig, {"cmd": "idle_start"})["ok"]
    assert rig.a.state == "PLAYING"
    seen = []
    rig.ui.on_ask = lambda: seen.append(rig.a.state)
    rig.ui.answers = ["cancel"]
    assert not rig.flow.run()
    time.sleep(0.3)
    assert seen == ["HOLDING"] and rig.a.state == "HOLDING" and rig.lab.idle is None


def test_a_failed_relax_stays_open_and_names_the_joint(rig):
    rig.a.arm()
    bus, orig = rig.a.bus, rig.a.bus.write
    bus.write = lambda s, a, v, n: False if (s == 2 and a == TORQUE[0]) else orig(s, a, v, n)
    rig.ui.answers = ["relax"]
    assert not rig.flow.run()
    assert rig.a.names[1] in rig.ui.problems[0] and not rig.lab.closing
    rig.ui.answers = ["cancel"]
    rig.flow.run()
    assert rig.ui.asked[-1][0] == [{"pair": "A", "status": "unknown"}]


def test_nothing_new_starts_while_the_question_is_open(rig):
    rig.a.arm()
    replies = []

    def try_things():
        for m in ({"cmd": "jog", "vel": [1, 0, 0, 0, 0, 0]}, {"cmd": "pose", "name": "home"},
                  {"cmd": "arm"}):
            replies.append(command(rig, m, "B"))
        replies.append(command(rig, {"cmd": "freeze", "all": True}))
    rig.ui.on_ask = try_things
    rig.ui.answers = ["cancel"]
    rig.flow.run()
    assert [r["ok"] for r in replies] == [False, False, False, True]
    assert rig.b.state == "RELAXED"


def test_asks_again_when_the_arms_changed_meanwhile(rig):
    rig.a.arm()

    def change():
        rig.ui.on_ask = None
        rig.b.arm()                 # e.g. a faulted arm that was found holding
    rig.ui.on_ask = change
    rig.ui.answers = ["relax", "relax"]
    assert rig.flow.run()
    assert len(rig.ui.asked) == 2 and rig.b.state == rig.a.state == "RELAXED"


def test_unplugged_while_holding_is_not_forgotten(rig):
    rig.a.arm()
    command(rig, {"cmd": "sim_usb", "arm": "follower", "plugged": False})
    assert rig.a.state == "ABSENT"
    rig.ui.answers = ["cancel"]
    assert not rig.flow.run()
    assert rig.ui.asked[0][0] == [{"pair": "A", "status": "unknown"}]
    command(rig, {"cmd": "sim_usb", "arm": "follower", "plugged": True})
    assert wait_for(lambda: rig.a.state != "ABSENT")
    rig.a.relax()
    assert rig.lab.close_arms() == []


def test_waits_for_a_motor_write(rig):
    go, entered = threading.Event(), threading.Event()
    t = threading.Thread(target=lambda: rig.a.run_exclusive(
        lambda bus: (entered.set(), go.wait(20))))
    t.start()
    entered.wait(3)
    rig.ui.busy = lambda text: (rig.ui.texts.append(text), go.set())     # ends once it is announced
    assert rig.flow.run()
    assert go.is_set() and "Finishing" in rig.ui.texts[0] and not rig.ui.asked
    t.join()


def test_a_write_that_never_ends_lets_the_user_decide(rig):
    go, entered = threading.Event(), threading.Event()
    t = threading.Thread(target=lambda: rig.a.run_exclusive(
        lambda bus: (entered.set(), go.wait(20))))
    t.start()
    entered.wait(3)
    rig.ui.anyway = True
    assert rig.flow.run()
    go.set()
    t.join()


def test_an_unfinished_calibration_is_undone_without_a_question(rig):
    before = rig.a.lim[:]
    assert command(rig, {"cmd": "cal_begin"})["ok"] and command(rig, {"cmd": "cal_middle"})["ok"]
    assert rig.a.lim != before
    assert rig.flow.run() and not rig.ui.asked
    assert rig.srv.stop() and not rig.lab.exit_problems
    assert rig.a.lim == before


def test_only_one_close_at_a_time(rig):
    rig.a.arm()
    second = []
    rig.ui.on_ask = lambda: second.append(rig.flow.run())
    rig.ui.answers = ["cancel"]
    rig.flow.run()
    assert second == [False] and len(rig.ui.asked) == 1 and not rig.flow.running


def test_a_dead_server_never_blocks_closing(rig):
    rig.srv.stop()
    assert rig.flow.run()


def test_stop_jogs(rig):
    rig.a.arm()
    rig.a.jog([1, 0, 0, 0, 0, 0])
    rig.lab.stop_jogs()
    assert rig.a.jog_vel == [0.0] * 6


def test_the_port_is_free_again_at_once():
    """After an update ArmLab restarts within seconds; another port would lose the page's
    saved preferences."""
    import socket
    s = bind([0])
    port = s.getsockname()[1]
    c = socket.create_connection(("127.0.0.1", port))
    x, _ = s.accept()
    x.close()               # closed by our side first: that end keeps the port busy for a while
    c.close()
    s.close()
    again = bind([port])
    again.close()


def test_a_busy_port_is_found_before_any_arm_is_opened():
    s = bind([0])
    port = s.getsockname()[1]
    with pytest.raises(OSError):
        bind([port])
    other = bind([port, 0])
    assert other.getsockname()[1] != port
    s.close()
    other.close()
