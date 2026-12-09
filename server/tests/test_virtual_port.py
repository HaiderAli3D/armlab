"""A program drives the virtual follower over the virtual port (PROTOCOL.md "Programs"): real sockets
on 127.0.0.1, a running event loop, running controllers. "Real" boards are FakeReal SimBuses behind a
fake port list; never a real serial port."""
import asyncio
import json
import socket
import threading
import time
from types import SimpleNamespace

import pytest

from server import app as app_mod
from server.arm import ArmError
from server.feetech import BROADCAST_ID, INST_PING, INST_READ, INST_SYNC_WRITE, REG, FeetechBus, make_packet, to_le
from server.program_bus import ProgramBus
from server.sim import SEED
from server.tests.test_boards import Rig
from server.tests.test_virtual_arms import FakeClient, frame
from server.virtual_port import MAGIC, MAKE_UP_S, Pace, VirtualPort

GOAL, TORQUE = REG["Goal_Position"][0], REG["Torque_Enable"][0]
IDS = [1, 2, 3, 4, 5, 6]


def until(what, timeout=20.0):
    end = time.monotonic() + timeout
    while not what():
        assert time.monotonic() < end, "waited too long"
        time.sleep(0.01)


class Live(Rig):
    """A Rig whose lab runs: event loop, controllers, virtual port. The watcher runs on poll()."""

    def __init__(self, tmp_path, monkeypatch):
        super().__init__(tmp_path, monkeypatch)
        monkeypatch.setattr(app_mod, "WATCH_S", 1e6)
        self.file = tmp_path / "home" / "port.json"
        self.lab.vport = VirtualPort(self.lab, self.file)
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.on_loop(self.lab.startup())
        self.poll()

    def on_loop(self, coro, timeout=20):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def poll(self):
        return self.on_loop(self.lab.poll_boards())

    def do(self, **msg):
        c = FakeClient()
        self.on_loop(self.lab._handle(c, {"req": 1, **msg}))
        r = next(m for m in c.sent if m.get("type") == "reply")
        if not r["ok"]:
            raise ArmError(r["error"])
        return r["data"]

    def virtual(self, on=True, **kw):
        return self.do(cmd="virtual_arm", arm="follower", on=on, **kw)

    def info(self):
        for _ in range(50):
            try:
                return json.loads(self.file.read_text())
            except PermissionError:                  # Windows, while it is being replaced
                time.sleep(0.01)
        raise AssertionError("the port file cannot be read")

    def connect(self):
        s = socket.create_connection(("127.0.0.1", self.info()["tcp"]), timeout=5)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return s

    def ask(self, what):
        s = self.connect()
        s.sendall(f"{MAGIC} {self.info()['secret']} {what}\n".encode())
        return s, line(s)

    def open(self, name="ARMLAB", baud=1_000_000):
        s, answer = self.ask(f"OPEN {name} {baud}")
        assert answer == "OK", answer
        return s

    def close(self):
        async def stop():
            await self.lab.shutdown()
            rest = asyncio.all_tasks() - {asyncio.current_task()}
            for t in rest:
                t.cancel()
            await asyncio.gather(*rest, return_exceptions=True)
        self.on_loop(stop())
        self.loop.call_soon_threadsafe(self.loop.stop)
        super().close()


def line(s):
    out = b""
    while not out.endswith(b"\n"):
        c = s.recv(1)
        if not c:
            break
        out += c
    return out.decode().strip()


def data(b):
    return b"D" + len(b).to_bytes(2, "big") + b


def talk(s, pkt, n):
    s.sendall(data(pkt))
    out = b""
    while len(out) < n:
        c = s.recv(n - len(out))
        assert c, "cut off"
        out += c
    return out


def gone(s):
    """Has ArmLab hung up?"""
    s.settimeout(5)
    try:
        while s.recv(4096):
            pass
        return True
    except ConnectionError:
        return True
    except TimeoutError:
        return False


class SocketSerial:
    """Enough of a serial port for FeetechBus."""

    def __init__(self, sock):
        self.s, self.timeout = sock, 0.1

    def write(self, b):
        self.s.sendall(data(bytes(b)))
        return len(b)

    def read(self, n):
        self.s.settimeout(0.2)
        try:
            return self.s.recv(n)
        except TimeoutError:
            return b""

    def reset_input_buffer(self):
        pass

    def close(self):
        self.s.close()


def driver(sock):
    b = FeetechBus("ARMLAB", timeout=0.5, retries=0, serial_factory=lambda p, baud, t: SocketSerial(sock))
    b.open()
    return b


@pytest.fixture
def live(tmp_path, monkeypatch):
    r = Live(tmp_path, monkeypatch)
    yield r
    r.close()


def vbus(live, pid="A"):
    return live.lab._virtual_bus["PORT:" + {"A": "ARMLAB", "B": "ARMLAB-B"}[pid]]


# ============================================================================ the normal way
def test_a_program_drives_the_arm_and_armlab_shows_it(live):
    live.virtual()
    assert live.info()["ports"] == ["ARMLAB"]
    s = live.open()
    d = driver(s)
    assert all(d.ping(i) for i in IDS)
    for i in IDS:
        assert d.write(i, TORQUE, 1, 1)
    d.sync_write(GOAL, 2, {1: 2400})
    time.sleep(1.5)                                  # the program does nothing: the arm still moves
    assert d.read(1, *REG["Present_Position"]) == 2400
    st = frame(live)
    assert st["program"] == {"port": "ARMLAB", "driving": True, "connected": True, "allowed": True}
    assert st["state"] == "ABSENT" and st["torque"] is True and st["joints"][0]["raw"] == 2400
    assert st["joints"][0]["pos"] == pytest.approx((2400 - 1911) * 360 / 4096, abs=0.1)
    a = live.lab.arms_frame()[0]
    assert a["present"] and a["program"] and a["joints"][0] == st["joints"][0]["pos"]


def test_armlab_keeps_off_while_a_program_drives(live):
    live.virtual()
    live.do(cmd="arm")
    s = live.open()
    n = len(vbus(live).write_log)
    for cmd in ({"cmd": "arm"}, {"cmd": "play", "name": "wave"}, {"cmd": "set_target", "pose": [0] * 6},
                {"cmd": "teach_start"}):
        with pytest.raises(ArmError, match="program is driving"):
            live.do(**cmd)
    live.do(cmd="jog", vel=[1, 0, 0, 0, 0, 0])
    live.do(cmd="freeze", all=True)
    live.do(cmd="relax")
    live.do(cmd="recheck_arms")
    time.sleep(0.2)
    assert len(vbus(live).write_log) == n and frame(live)["program"]["connected"]
    assert vbus(live).mem[1][TORQUE] == 1            # it stays powered, like a real one
    s.close()


def test_the_arm_comes_back_after_the_program(live, monkeypatch):
    monkeypatch.setattr(app_mod, "PROGRAM_BACK_S", 0.3)
    live.virtual()
    s = live.open()
    d = driver(s)
    d.write(1, TORQUE, 1, 1)
    d.sync_write(GOAL, 2, {1: 3200})                 # closes the port in the middle of its last move
    d.close()
    until(lambda: frame(live)["state"] == "HOLDING")
    st = frame(live)
    assert st["program"] == {"port": "ARMLAB", "driving": False, "connected": False, "allowed": True}
    assert abs(st["joints"][0]["raw"] - 3172) < 40   # ArmLab eases it into its own soft range
    live.do(cmd="play", name="wave")
    assert frame(live)["state"] == "PLAYING"
    live.open().close()                              # and it can have it again, in the middle of that
    assert frame(live)["program"]["driving"]


def test_closing_and_opening_at_once_keeps_the_arm(live, monkeypatch):
    """The Feetech SDK does this for every change of baud rate."""
    monkeypatch.setattr(app_mod, "PROGRAM_BACK_S", 0.3)
    live.virtual()
    for baud in (1_000_000, 500_000, 1_000_000):
        s = live.open(baud=baud)
        d = driver(s)
        assert d.ping(1) is (baud == 1_000_000)
        s.close()
    s = live.open()
    time.sleep(0.8)
    assert driver(s).ping(1) and frame(live)["program"]["connected"]


def test_baud_frames(live):
    live.virtual()
    s = live.open()
    d = driver(s)
    s.sendall(b"B\x00\x04" + (500_000).to_bytes(4, "big"))
    assert not d.ping(1)
    s.sendall(b"B\x00\x04" + (1_000_000).to_bytes(4, "big"))
    assert d.ping(1)


def test_pair_b_has_its_own_port(live):
    live.virtual(pair="B")
    assert live.info()["ports"] == ["ARMLAB-B"]
    _, no = live.ask("OPEN ARMLAB 1000000")
    assert no.startswith("NO ") and "Virtual" in no
    d = driver(live.open("ARMLAB-B"))
    assert d.ping(1)
    assert frame(live, "B")["program"]["driving"] and frame(live, "A")["program"] is None
    with pytest.raises(ArmError, match="Plug in"):
        live.do(cmd="arm")


# ============================================================================ refusals
def test_one_program_at_a_time(live):
    live.virtual()
    s = live.open()
    _, no = live.ask("OPEN ARMLAB 1000000")
    assert no == "NO another program is using it"
    assert driver(s).ping(1)


def test_disconnect_and_allow(live):
    live.virtual()
    s = live.open()
    live.do(cmd="program_disconnect")
    assert gone(s)
    # Still listed: a program that looks for an arm must be refused, not find a real one instead.
    assert live.info()["ports"] == ["ARMLAB"] and live.info()["paused"] == ["ARMLAB"]
    assert frame(live)["state"] == "RELAXED" and frame(live)["program"]["allowed"] is False
    _, no = live.ask("OPEN ARMLAB 1000000")
    assert "Let programs connect" in no
    live.do(cmd="program_allow")
    assert live.info()["paused"] == []
    assert driver(live.open()).ping(1)


def test_the_commands_need_a_virtual_follower(live):
    for cmd in ("program_disconnect", "program_allow"):
        with pytest.raises(ArmError, match="virtual"):
            live.do(cmd=cmd)


def test_list_does_not_take_the_arm(live):
    assert live.ask("LIST")[1] == "OK"
    live.virtual()
    assert live.ask("LIST")[1] == "OK ARMLAB"
    assert frame(live)["program"]["driving"] is False


@pytest.mark.parametrize("first", [
    b"GET / HTTP/1.1\r\n\r\n",
    b"POST / HTTP/1.1\r\n\r\n{good}OPEN ARMLAB 1000000\n",
    b"ARMLAB-PORT/1 wrong OPEN ARMLAB 1000000\n",
    b"{good}OPEN COM15 1000000\n",
    b"{good}OPEN ARMLAB\n",
    b"\n",
    b"{good}" + b"x" * 500,
])
def test_strangers_get_no_answer(live, first):
    live.virtual()
    s = live.connect()
    s.sendall(first.replace(b"{good}", f"{MAGIC} {live.info()['secret']} ".encode()))
    try:
        assert s.recv(100) == b""
    except ConnectionError:
        pass
    assert frame(live)["program"]["driving"] is False


def test_silent_connections_do_not_keep_a_program_out(live):
    live.virtual()
    quiet = [live.connect() for _ in range(5)]
    assert driver(live.open()).ping(1)
    assert all(gone(q) for q in quiet)


# ============================================================================ a real arm
def test_a_real_follower_is_left_alone_while_a_program_drives(live):
    live.virtual()
    s = live.open()
    live.plug("COM15", "F1", 12.2)
    live.poll()
    b = live.boards_by_port()["COM15"]
    assert b["aside"] and b["how"] == "aside"
    assert driver(s).ping(1) and frame(live)["program"]["connected"]
    assert all(x.write_log == [] for x in live.made)          # only asked for its voltage
    assert not any(x.is_open for x in live.made)              # the program can open COM15 itself
    assert frame(live, "B")["state"] == "ABSENT"
    assert any("leaves the real one alone" in e[1] for e in live.events)
    live.virtual(False)                                       # Real: cuts the program, uses the arm
    assert gone(s) and frame(live)["virtual"] is False and frame(live)["program"] is None
    assert live.arm.bus in live.made


def test_without_a_program_a_real_follower_still_takes_over(live):
    live.virtual()
    live.plug("COM15", "F1", 12.2)
    live.poll()
    assert frame(live)["virtual"] is False and live.info()["ports"] == []
    _, no = live.ask("OPEN ARMLAB 1000000")
    assert no.startswith("NO ")
    assert not isinstance(live.arm.bus, ProgramBus)


def test_nothing_of_a_program_reaches_a_real_arm(live, monkeypatch):
    """Opening, closing, disconnecting and going back to the real arm, all at the same time."""
    monkeypatch.setattr(app_mod, "PROGRAM_BACK_S", 0.0)
    live.plug("COM15", "F1", 12.2)
    live.poll()
    stop = threading.Event()
    marker = 2345                                             # a goal only the program ever sends

    def program():
        while not stop.is_set():
            try:
                s, answer = live.ask("OPEN ARMLAB 1000000")
                if answer == "OK":
                    for i in IDS:
                        s.sendall(data(make_packet(BROADCAST_ID, INST_SYNC_WRITE,
                                                   bytes([GOAL, 2, i]) + to_le(marker, 2))))
                s.close()
            except (OSError, ValueError):
                pass
    t = threading.Thread(target=program)
    t.start()
    try:
        for _ in range(8):
            live.virtual()
            time.sleep(0.15)
            live.virtual(False)
            assert not isinstance(live.arm.bus, ProgramBus)
    finally:
        stop.set()
        t.join()
    assert live.lab.pairs["A"].program_bus is None
    for b in live.made:
        assert not [w for w in b.write_log if w[1] == GOAL and w[2] == marker]
        assert not hasattr(b, "wire_packet")


# ============================================================================ bad programs
def test_nothing_arrives_after_the_cut(live):
    live.virtual()
    s = live.open()
    bus = vbus(live)
    pkt = make_packet(BROADCAST_ID, INST_SYNC_WRITE, bytes([GOAL, 2, 1]) + to_le(2000, 2))

    def flood():
        try:
            s.sendall(data(pkt) * 20000)
        except OSError:
            pass
    t = threading.Thread(target=flood)
    t.start()
    until(lambda: len(bus.write_log) > 50)
    live.lab.vport.cut(bus)
    n = [w for w in bus.write_log if w[2] == 2000]
    time.sleep(0.3)
    assert [w for w in bus.write_log if w[2] == 2000] == n
    t.join(5)


def test_a_flood_is_slowed_to_the_speed_of_the_line(live):
    live.virtual()
    s = live.open()
    pkt = make_packet(BROADCAST_ID, INST_SYNC_WRITE, bytes([GOAL, 2, 1]) + to_le(2000, 2))
    t0 = time.monotonic()
    s.sendall(data(pkt) * 10000)                              # 11 bytes each: 1.1 s at 1 Mbaud
    assert talk(s, make_packet(1, INST_PING), 6)
    assert time.monotonic() - t0 > 0.8                        # MAKE_UP_S less


def test_a_program_that_never_reads_holds_nobody_up(live):
    live.virtual()
    s = live.open()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
    s.settimeout(0.2)
    end = time.monotonic() + 3
    worst = 0.0
    while time.monotonic() < end:
        try:
            s.sendall(data(make_packet(1, INST_READ, [0, 200])) * 50)
        except OSError:
            pass
        t0 = time.monotonic()
        frame(live)
        worst = max(worst, time.monotonic() - t0)
    assert worst < 1.5 and frame(live)["program"]["connected"]     # a real port does not close either
    live.do(cmd="program_disconnect")
    assert frame(live)["state"] == "RELAXED"


def test_garbage_frames_end_the_connection(live):
    live.virtual()
    s = live.open()
    s.sendall(b"X\x00\x01a")
    assert gone(s)


# ============================================================================ calibration, the end
def limits(bus, sid, mn, mx):
    bus.write(sid, REG["Min_Position_Limit"][0], mn, 2)
    bus.write(sid, REG["Max_Position_Limit"][0], mx, 2)


def test_the_virtual_arm_remembers_its_calibration(live, monkeypatch):
    live.virtual()
    d = driver(live.open())
    limits(d, 1, 700, 3300)
    live.virtual(False)
    live.virtual()
    assert vbus(live).calibration()[1][:2] == (700, 3300)
    d = driver(live.open())
    limits(d, 1, 0, 4095)                                     # a calibration that was never finished
    live.do(cmd="program_disconnect")
    live.virtual(False)
    live.virtual()
    assert vbus(live).calibration()[1][:2] == (700, 3300)
    assert not (app_mod.CAL_DIR / "lerobot_so101_follower.json").exists()


def test_it_starts_with_the_calibration_of_the_arm_it_stands_in_for(live):
    live.plug("COM15", "F1", 12.2)
    live.poll()
    until(lambda: live.lab.calibration)
    live.lab.pairs["A"].calibration[0].update(min=600, max=3000)
    live.virtual()
    assert vbus(live).calibration()[1] == (600, 3000, SEED[1][3])


def test_a_damaged_calibration_file_is_ignored(live):
    p = app_mod.CAL_DIR / "virtual" / "follower_a.json"
    p.parent.mkdir(parents=True)
    for text in ("", "[]", '{"a": {"id": 1}}', '{"a": 5}'):
        p.write_text(text)
        live.virtual()
        assert vbus(live).calibration()[1] == SEED[1][1:]
        live.virtual(False)


def test_update_waits_for_the_program(live):
    live.virtual()
    s = live.open()
    route = next(r for r in app_mod.create_app(live.lab).routes
                 if getattr(r, "path", "") == "/api/update" and "POST" in r.methods)

    class Req:
        headers = {"origin": "http://localhost"}
    assert live.on_loop(route.endpoint(Req())).status_code == 409
    s.close()


def test_stopping_armlab_cuts_the_program_and_removes_the_file(tmp_path, monkeypatch):
    r = Live(tmp_path, monkeypatch)
    r.virtual()
    s = r.open()
    r.close()
    assert gone(s) and not r.file.exists()


def test_closing_refuses_new_programs(live):
    live.virtual()
    live.on_loop(live.lab.begin_close())
    assert live.ask("OPEN ARMLAB 1000000")[1] == "NO ArmLab is closing"
    live.on_loop(live.lab.cancel_close())
    live.open()


def test_another_armlabs_file_is_left_alone(live):
    live.file.write_text(json.dumps({"tcp": 1, "secret": "other", "ports": []}))
    live.lab.vport.stop()
    assert live.info()["secret"] == "other"


def test_two_real_followers_at_once_do_not_cut_a_program(live):
    live.virtual(pair="B")
    s = live.open("ARMLAB-B")
    live.plug("COM15", "F1", 12.2)
    live.plug("COM16", "F2", 12.2)
    live.poll()
    assert driver(s).ping(1) and frame(live, "B")["program"]["connected"]
    boards = live.boards_by_port()
    assert sorted(b["how"] == "aside" for p, b in boards.items() if p.startswith("COM")) == [False, True]
    assert frame(live, "A")["state"] == "RELAXED"


def test_a_second_armlab_does_not_hide_the_arm(live):
    live.virtual()
    mine = live.info()
    other = VirtualPort(live.lab, live.file)
    other.start(live.loop)                           # offers nothing: leaves the file alone
    assert live.info() == mine
    other.stop()
    live.file.unlink()
    until(lambda: live.file.exists() and live.info() == mine)
    live.file.write_text(json.dumps({"tcp": 1, "secret": "dead", "ports": ["ARMLAB"], "paused": []}))
    until(lambda: live.info() == mine)


def test_the_file_is_written_again_when_it_was_in_use(live, monkeypatch):
    real, fail = app_mod.os.replace, [True]

    def replace(a, b):
        if fail[0] and str(b) == str(live.file):
            raise PermissionError(5, "in use")
        return real(a, b)
    monkeypatch.setattr("server.virtual_port.os.replace", replace)
    live.virtual()
    assert live.info()["ports"] == []
    fail[0] = False
    until(lambda: live.info()["ports"] == ["ARMLAB"])


def cycle_time():
    """How long the work of a real arm's control cycle usually takes: several reads and writes, each of
    which lets go of the interpreter and has to get it back."""
    took, end = [], time.monotonic() + 1.5
    while time.monotonic() < end:
        time.sleep(0.005)
        t0 = time.perf_counter()
        for _ in range(10):
            time.sleep(0.0005)
        took.append(time.perf_counter() - t0)
    return sorted(took)[len(took) // 2]


@pytest.mark.parametrize("baud", [1_000_000, 4_000_000_000])
def test_one_huge_frame_does_not_keep_the_others_waiting(live, baud):
    live.virtual()
    s = live.open(baud=1_000_000)
    s.sendall(b"B\x00\x04" + baud.to_bytes(4, "big"))
    pkt = make_packet(BROADCAST_ID, INST_SYNC_WRITE, bytes([GOAL, 2, 1]) + to_le(2000, 2))
    one = b"D" + (len(pkt) * 5000).to_bytes(2, "big") + pkt * 5000

    def flood():
        try:
            while True:
                s.sendall(one)
        except OSError:
            pass
    extra = []
    quiet = cycle_time()
    t = threading.Thread(target=flood)
    t.start()
    for _ in range(3):                               # without the pacing 40 ms and more, every time
        extra.append(cycle_time() - quiet)
        if extra[-1] < 0.02:
            break
    live.lab.vport.cut(vbus(live))
    t.join(5)
    assert min(extra) < 0.02, (quiet, extra)


def test_a_disconnected_program_that_does_nothing_takes_no_place(live):
    """A notebook that keeps its dead port object, say."""
    live.virtual()
    kept = []
    for _ in range(3):
        kept.append(live.open())
        live.do(cmd="program_disconnect")
        live.do(cmd="program_allow")
    until(lambda: not [t for t in threading.enumerate() if t.name == "port-client"])


def test_choosing_virtual_here_wins_even_if_the_file_was_in_use(live, monkeypatch):
    other = VirtualPort(live.lab, live.file)
    other.start(live.loop)
    other.offer(["ARMLAB"], [])
    assert live.info()["secret"] == other.secret
    real, fail = app_mod.os.replace, [2]

    def replace(a, b):
        if fail[0] and str(b) == str(live.file):
            fail[0] -= 1
            raise PermissionError(5, "in use")
        return real(a, b)
    monkeypatch.setattr("server.virtual_port.os.replace", replace)
    live.virtual()
    until(lambda: live.info()["secret"] == live.lab.vport.secret)
    other.stop()


def test_two_armlabs_without_a_virtual_arm_leave_the_file_alone(live):
    first = live.info()
    other = VirtualPort(live.lab, live.file)
    other.start(live.loop)
    for _ in range(25):
        time.sleep(0.1)
        assert live.info() == first
    other.stop()


@pytest.mark.parametrize("too_long", [0, 0.012, 0.03])
def test_the_line_keeps_its_speed_when_sleeps_take_too_long(monkeypatch, too_long):
    """Macs let a program sleep much longer than it asked for. A made-up clock: how fast this computer
    is does not matter."""
    now = [100.0]
    monkeypatch.setattr("server.virtual_port.time", SimpleNamespace(
        perf_counter=lambda: now[0], sleep=lambda secs: now.__setitem__(0, now[0] + secs + too_long)))
    pace = Pace(SimpleNamespace(baud=1_000_000))
    pace.start()
    for _ in range(10_000):                                   # 260 kB: 2.6 s on the line
        pace.spend(26)
    assert 2.6 - MAKE_UP_S - 0.05 < now[0] - 100 < 2.65


def test_a_program_that_takes_the_arm_ends_a_recording_which_is_kept(live, tmp_path, monkeypatch):
    monkeypatch.setattr(app_mod, "USER_TRICKS_DIR", tmp_path / "user")
    live.virtual()
    arm = live.lab.pairs["A"].arm
    until(lambda: arm.state == "RELAXED")
    live.do(cmd="rec_start")
    live.do(cmd="set_target", pose=[40, None, None, None, None, None])
    until(lambda: (arm.snapshot()["rec"] or {}).get("phase") == "recording")
    s = live.open()
    until(lambda: list((tmp_path / "user").glob("movement_*.json")))
    assert arm.rec is None
    with pytest.raises(ArmError, match="program is driving"):
        live.do(cmd="rec_start")
    s.close()
