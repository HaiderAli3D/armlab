"""The package in the user's own Python (armlab_port): pyserial with ArmLab's virtual arm added.
Against a running lab (test_virtual_port.Live); other ports are a fake class, never a real one."""
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
import zipfile
from types import SimpleNamespace

import pytest
import serial

from armlab_port import _serial
from server import ports as portsel
from server.feetech import BROADCAST_ID, INST_PING, INST_SYNC_WRITE, REG, FeetechBus, make_packet, to_le
from server.sim import SEED
from server.tests.test_virtual_port import IDS, Live, frame, until, vbus
from tools import build_port_wheel

PING = make_packet(1, INST_PING)
Serial = serial.Serial if "armlab_port" in repr(serial.Serial.open) else _serial.make_serial(serial.Serial)


@pytest.fixture
def live(tmp_path, monkeypatch):
    r = Live(tmp_path, monkeypatch)
    monkeypatch.setenv("ARMLAB_PORT_FILE", str(r.file))
    yield r
    r.close()


@pytest.fixture
def port(live):
    live.virtual()
    with Serial("ARMLAB", 1_000_000, timeout=1) as p:
        yield p


# ============================================================================ serial.Serial
def test_read_write_and_waiting_bytes(port):
    assert port.is_open and port.name == "ARMLAB" and "ARMLAB" in repr(port)
    assert port.write(PING) == 6
    until(lambda: port.in_waiting == 6)
    assert port.read(2) == b"\xff\xff" and port.in_waiting == 4
    assert port.read_all() == b"\x01\x02\x00\xfc"
    assert port.write(list(PING)) == 6                 # the Feetech SDK sends lists of numbers
    assert len(port.read(6)) == 6
    port.write(PING)
    until(lambda: port.in_waiting)
    port.reset_input_buffer()
    assert port.in_waiting == 0
    port.flush()
    assert port.out_waiting == 0 and port.cts is False
    port.rts = port.dtr = False


def test_timeouts(port):
    for timeout in (0, 0.2):
        port.timeout = timeout
        t0 = time.perf_counter()
        assert port.read(10) == b""
        assert timeout <= time.perf_counter() - t0 + 0.02 < timeout + 0.5
    port.timeout = 0.3
    port.write(PING)
    assert len(port.read(50)) == 6                     # what there is, when the time is up
    port.timeout = None
    threading.Timer(0.2, port.write, (PING,)).start()
    assert len(port.read(6)) == 6
    threading.Timer(0.2, port.cancel_read).start()
    assert port.read(1) == b""
    port.inter_byte_timeout = 0.05
    port.write(PING)
    assert len(port.read(64)) == 6


def test_baud_rate_counts(port):
    port.timeout = 0.1
    port.baudrate = 500_000
    port.write(PING)
    assert port.read(6) == b""
    port.baudrate = 1_000_000
    port.write(PING)
    assert len(port.read(6)) == 6


def test_armlabs_own_driver_works_on_it(live):
    live.virtual()
    bus = FeetechBus("ARMLAB", serial_factory=lambda p, b, t: Serial(p, b, timeout=t))
    bus.open()
    assert bus.sync_read(IDS, *REG["Present_Position"]) == {i: SEED[i][0] for i in IDS}
    t0 = time.perf_counter()
    for _ in range(200):
        assert len(bus.sync_read(IDS, *REG["Present_Position"])) == 6
    assert time.perf_counter() - t0 < 4                # 50 Hz and more on the slowest computer
    bus.close()


def test_open_later_and_again(live):
    live.virtual()
    p = Serial()
    p.port, p.baudrate, p.timeout = "armlab", 1_000_000, 1
    for _ in range(5):
        p.open()
        p.write(PING)
        assert len(p.read(6)) == 6
        with pytest.raises(serial.SerialException, match="already open"):
            p.open()
        p.close()
        p.close()
        with pytest.raises(serial.SerialException):
            p.read(1)


def test_errors_say_what_to_do(live, monkeypatch):
    def why():
        with pytest.raises(serial.SerialException) as e:
            Serial("ARMLAB", 1_000_000)
        return str(e.value)
    assert "not virtual" in why()
    live.virtual()
    with Serial("ARMLAB", 1_000_000, timeout=1) as p:
        assert "another program" in why()
        live.do(cmd="program_disconnect")
        for call in (lambda: p.read(1), lambda: p.in_waiting, p.reset_input_buffer,
                     lambda: [p.write(PING) or time.sleep(0.05) for _ in range(20)]):
            with pytest.raises(serial.SerialException, match="disconnected in ArmLab"):
                call()
    assert "Let programs connect" in why()
    assert _serial.available() == ["ARMLAB"]         # or a search would find a real arm
    monkeypatch.setenv("ARMLAB_PORT_FILE", str(live.file) + ".none")
    assert "not running" in why()


def test_other_ports_are_pyserials_business(monkeypatch):
    calls = []

    class Real(serial.Serial):
        def open(self):
            calls.append(self._port)
    S = _serial.make_serial(Real)
    for name in ("COM15", "/dev/ttyACM0", "ARMLAB2", "COM-ARMLAB"):
        S(name)
    assert calls == ["COM15", "/dev/ttyACM0", "ARMLAB2", "COM-ARMLAB"]
    monkeypatch.setenv("ARMLAB_PORT_FILE", "does-not-exist")
    with pytest.raises(serial.SerialException):        # never a real port instead
        S("ARMLAB")
    assert len(calls) == 4


# ============================================================================ the port list
def test_the_virtual_arm_is_listed_first(live, monkeypatch):
    real = SimpleNamespace(device="COM15", vid=0x1A86, pid=0x55D3, serial_number="F1")
    comports = _serial.make_comports(lambda links=False: iter([real]))
    assert comports() == [real]
    live.virtual()
    p, other = comports()
    assert (p.device, p.vid, p.pid, p.serial_number) == ("ARMLAB", 0x1A86, 0x55D3, "ARMLAB-VIRTUAL")
    assert "1A86:55D3" in p.hwid and "ArmLab" in p.description and other is real
    assert frame(live)["program"]["driving"] is False
    from serial.tools import list_ports
    monkeypatch.setattr(list_ports, "comports", comports)
    assert [x.device for x in portsel.list_candidates({"usb_vids": ["1A86"]})] == ["COM15"]


def test_a_file_left_by_a_crash_lists_nothing(tmp_path, monkeypatch):
    f = tmp_path / "port.json"
    monkeypatch.setenv("ARMLAB_PORT_FILE", str(f))
    for text in ("", "{}", '{"tcp": 1, "secret": "x", "ports": ["ARMLAB"]}'):
        f.write_text(text)
        t0 = time.perf_counter()
        assert _serial.available() == []
        assert time.perf_counter() - t0 < 3


# ============================================================================ the installed package
def test_the_wheel_matches_the_source():
    name, content = build_port_wheel.build()
    files = list(build_port_wheel.OUT.glob("*.whl"))
    assert [f.name for f in files] == [name], "run: python tools/build_port_wheel.py"
    assert files[0].read_bytes() == content


def test_the_page_is_told_where_the_wheel_is(live):
    assert live.lab.hello()["port_wheel"] == "/port/" + build_port_wheel.build()[0]


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    """The wheel, installed by pip without internet."""
    if importlib.util.find_spec("pip") is None:
        pytest.skip("no pip")
    d = tmp_path_factory.mktemp("site")
    wheel = next(build_port_wheel.OUT.glob("*.whl"))
    subprocess.run([sys.executable, "-m", "pip", "install", "--no-deps", "--no-index", "--quiet",
                    "--disable-pip-version-check", "--target", str(d), str(wheel)], check=True)
    return d


def run(site, code, *args, **env):
    """A program in a fresh Python whose start-up reads the installed .pth file."""
    full = f"import site, sys; site.addsitedir({str(site)!r})\n{code}"
    return subprocess.run([sys.executable, "-c", full, *args], capture_output=True, text=True, timeout=60,
                          cwd=site, env={**os.environ, **env})


def test_an_ordinary_program_needs_no_change(live, site):
    live.virtual()
    r = run(site, """
assert 'serial' not in sys.modules and 'socket' not in sys.modules, 'start-up must stay light'
from importlib.util import find_spec
assert find_spec('serial')
from serial.tools import list_ports
import serial
port = next(p.device for p in list_ports.comports() if p.vid == 0x1A86)
for make in (serial.Serial, serial.serial_for_url):
    s = make(port, 1000000, timeout=1)
    s.write(bytes.fromhex('FFFF010201FB'))
    print(port, s.read(6).hex(), type(s).__name__, isinstance(s, serial.Serial))
    s.close()
""", ARMLAB_PORT_FILE=str(live.file))
    assert r.stderr == "" and r.stdout.splitlines() == ["ARMLAB ffff010200fc Serial True"] * 2


def test_python_starts_silently_whatever_happened(site, tmp_path):
    none = {"ARMLAB_PORT_FILE": str(tmp_path / "none")}
    r = run(site, "import serial; from serial.tools import list_ports; print('ok')", **none)
    assert (r.stdout.strip(), r.stderr) == ("ok", "")
    r = run(site, "import serial; print('_armlab_link' in vars(serial.Serial))", ARMLAB_PORT="0", **none)
    assert (r.stdout.strip(), r.stderr) == ("False", "")
    (tmp_path / "armlab_port.pth").write_bytes((site / "armlab_port.pth").read_bytes())
    r = run(tmp_path, "print('ok')", **none)           # the folder was deleted by hand
    assert (r.stdout.strip(), r.stderr) == ("ok", "")
    other = tmp_path / "other"
    other.mkdir()
    (other / "serial.py").write_text("x = 1")          # some other package with this name
    r = run(site, "sys.path.insert(0, sys.argv[1]); import serial; print(serial.x)", str(other), **none)
    assert (r.stdout.strip(), r.stderr) == ("1", "")


def test_the_commands(live, site, tmp_path):
    def cmd(*args):
        return run(site, "sys.argv[0] = 'x'; import runpy; runpy.run_module('armlab_port', "
                   "run_name='__main__')", *args, ARMLAB_PORT_FILE=str(live.file))
    r = cmd()
    assert r.returncode == 1 and "then Virtual" in r.stdout and "not running" not in r.stdout
    live.virtual()
    assert cmd().stdout.strip() == "Ready: port ARMLAB"
    live.do(cmd="program_disconnect")
    r = cmd()
    assert r.returncode == 1 and "Let programs connect" in r.stdout
    live.do(cmd="program_allow")
    r = cmd("lerobot-calibration", "--folder", str(tmp_path / "cal"))
    assert r.returncode == 0, r.stdout + r.stderr
    made = json.loads((tmp_path / "cal" / "armlab.json").read_text())
    assert made["shoulder_pan"] == {"id": 1, "drive_mode": 0, "homing_offset": -1805,
                                    "range_min": 569, "range_max": 3253}
    assert list(made) == ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"]
    r = cmd("lerobot-calibration", "--folder", str(tmp_path / "cal"))
    assert r.returncode == 1 and "was not changed" in r.stdout


def test_the_wheel_is_a_proper_one():
    with zipfile.ZipFile(next(build_port_wheel.OUT.glob("*.whl"))) as z:
        names = z.namelist()
        record = [n for n in names if n.endswith("/RECORD")]
        assert len(record) == 1 and z.read(record[0]).decode().count("\n") == len(names)
        assert "armlab_port.pth" in names and z.testzip() is None


# ============================================================================ the Feetech SDK
def test_the_feetech_sdk(live, monkeypatch):
    scs = pytest.importorskip("scservo_sdk")
    monkeypatch.setattr(serial, "Serial", Serial)
    live.virtual()
    ph = scs.PortHandler("ARMLAB")
    assert ph.openPort() and ph.setBaudRate(500_000) and ph.setBaudRate(1_000_000)
    pk = scs.PacketHandler(0)
    assert pk.ping(ph, 1)[0] == 777
    assert pk.write1ByteTxRx(ph, 1, 40, 1) == (0, 0)
    ph.ser.write(make_packet(BROADCAST_ID, INST_SYNC_WRITE, bytes([42, 2, 1]) + to_le(2200, 2)))
    until(lambda: pk.read2ByteTxRx(ph, 1, 56)[0] == 2200)
    ph.closePort()
    assert vbus(live).mem[1][40] == 1


# ============================================================================ as a real line behaves
def test_the_last_writes_before_close_arrive(live):
    live.virtual()
    addr = REG["Torque_Enable"][0]
    for how in range(12):
        on = 1 - how % 2
        pkts = [make_packet(i, 3, [addr, on]) for i in IDS]
        p = Serial("ARMLAB", 1_000_000)
        for b in ([b"".join(pkts)] if how % 3 == 0 else pkts):
            p.write(b)                                 # and never reads the replies
        p.close()
        assert [vbus(live).mem[i][addr] for i in IDS] == [on] * 6


def test_a_program_cannot_run_ahead_of_the_arm(live):
    """A real port's write() takes as long as the line does."""
    live.virtual()
    pkt = make_packet(BROADCAST_ID, INST_SYNC_WRITE, bytes([42, 2]) + b"".join(
        bytes([i]) + to_le(2000, 2) for i in IDS))
    behind = []
    for _ in range(3):                                 # and it can be opened again at once
        p = Serial("ARMLAB", 1_000_000, timeout=2)
        end = time.perf_counter() + 1.5
        while time.perf_counter() < end:
            p.write(pkt)
        t0 = time.perf_counter()
        p.write(PING)
        assert len(p.read(6)) == 6
        behind.append(time.perf_counter() - t0)
        p.close()
    assert min(behind) < 0.8, behind                   # 2 s every time without it; a busy computer: now and then


def test_subclasses_keep_their_own_attributes(live):
    live.virtual()

    class Mine(Serial):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self._write_lock, self._link, self._wake = threading.Lock(), "mine", "mine"

        def write(self, data):
            with self._write_lock:
                return super().write(data)
    with Mine("ARMLAB", 1_000_000, timeout=1) as p:
        p.write(PING)
        assert len(p.read(6)) == 6


def test_every_added_name_is_our_own():
    real = set(dir(Serial.__mro__[1]))
    assert [n for n in vars(Serial) if n not in real and not n.startswith("_armlab")] == []


def test_reopening_while_another_thread_still_closes(live, monkeypatch):
    live.virtual()
    p = Serial("ARMLAB", 1_000_000, timeout=1)
    real, waiting, go_on = _serial.select.select, threading.Event(), threading.Event()

    def slow(r, w, x, t=None):
        if threading.current_thread().name == "closer":
            waiting.set()
            go_on.wait(5)
        return real(r, w, x, t)
    monkeypatch.setattr(_serial, "select", SimpleNamespace(select=slow))
    t = threading.Thread(target=p.close, name="closer")
    t.start()
    assert waiting.wait(5)
    p.open()
    go_on.set()
    t.join(5)
    p.write(PING)
    assert len(p.read(6)) == 6
    p.close()


def test_the_file_is_being_replaced_while_we_read_it(live, monkeypatch):
    """Windows then says "permission denied" for a moment. The arm must not seem to be gone: a program
    that looks for one would take a real arm instead."""
    live.virtual()
    real, fails = open, []

    def busy(path, *a, **k):
        if str(path) == str(live.file) and len(fails) < 3:
            fails.append(1)
            raise PermissionError(13, "Permission denied")
        return real(path, *a, **k)
    monkeypatch.setattr(_serial, "open", busy, raising=False)
    for use in (_serial.available, lambda: _serial.status()[0],
                lambda: [Serial("ARMLAB", 1_000_000).close() or "ARMLAB"]):
        fails.clear()
        assert use() == ["ARMLAB"] and len(fails) == 3
