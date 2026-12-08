"""serial.Serial and comports() that also know ArmLab's virtual arm. All other ports are left to
pyserial. The messages to ArmLab are described in its PROTOCOL.md, "Programs"."""
import json
import os
import select
import socket
import threading
import time

NAMES = ("ARMLAB", "ARMLAB-B")
MAGIC = "ARMLAB-PORT/1"
VID, PID = 0x1A86, 0x55D3           # the USB chip of a real SO-101 servo board
NOT_RUNNING = "ArmLab is not running. Start ArmLab, click Follower at the top, then Virtual."
NOT_VIRTUAL = "ArmLab is running, but its follower is not virtual. Click Follower at the top, then Virtual."
KEPT_OUT = "programs were disconnected. In ArmLab click Follower at the top, then Let programs connect."
GONE = "the virtual arm was disconnected in ArmLab, or ArmLab was closed"


def virtual_name(port):
    """"ARMLAB" / "ARMLAB-B", or None for a port that is none of our business."""
    name = port.strip().upper() if isinstance(port, str) else None
    return name if name in NAMES else None


def _port_file():
    return os.environ.get("ARMLAB_PORT_FILE") or os.path.join(
        os.path.expanduser("~"), ".armlab", "port.json")


def _read_port_file():
    """What ArmLab wrote there. While it replaces the file, Windows refuses to open it for a moment."""
    for last in (False,) * 20 + (True,):
        try:
            with open(_port_file(), encoding="utf-8") as f:
                return json.load(f)
        except PermissionError:
            if last:
                raise
            time.sleep(0.01)


def _ask(what, connect_s, answer_s):
    """Send one request to ArmLab -> (socket, its answer). OSError / ValueError / KeyError: no ArmLab."""
    info = _read_port_file()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.settimeout(connect_s)
        sock.connect(("127.0.0.1", int(info["tcp"])))
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.settimeout(answer_s)
        sock.sendall(("%s %s %s\n" % (MAGIC, info["secret"], what)).encode("ascii"))
        line = b""
        while not line.endswith(b"\n"):
            c = sock.recv(1)                 # never a byte of what the motors send after it
            if not c:
                raise ConnectionError("no answer")
            line += c
        return sock, line.decode("utf-8", "replace").strip()
    except BaseException:
        sock.close()
        raise


def available():
    """The virtual arms a program can open now. Quick, and never an error."""
    try:
        if not _read_port_file()["ports"]:
            return []
        sock, answer = _ask("LIST", 0.3, 0.5)     # ArmLab may have crashed and left its file
        sock.close()
        return [n for n in answer.split()[1:] if n in NAMES]
    except Exception:
        return []


def status():
    """(the ports that can be opened now, what to do if there are none)"""
    try:
        paused = _read_port_file().get("paused", [])
        sock, answer = _ask("LIST", 1.0, 1.0)
        sock.close()
    except Exception:
        return [], NOT_RUNNING
    names = answer.split()[1:]
    ready = [n for n in names if n not in paused]
    return ready, None if ready else "Port %s: %s" % (names[0], KEPT_OUT) if names else NOT_VIRTUAL


def patch(module):
    if getattr(module, "_armlab_port", False):
        return
    if module.__name__ == "serial":
        module.Serial = make_serial(module.Serial)
    else:
        module.comports = make_comports(module.comports)
    module._armlab_port = True


def make_comports(real):
    from serial.tools.list_ports_common import ListPortInfo

    def comports(include_links=False):
        """pyserial's list, with ArmLab's virtual arm first: a program that takes the first servo
        board it finds then never gets a real arm by mistake."""
        ours = []
        for name in available():
            p = ListPortInfo(name, skip_link_detection=True)
            p.vid, p.pid = VID, PID
            p.serial_number = name + "-VIRTUAL"
            p.manufacturer, p.product = "ArmLab", "ArmLab virtual arm"
            p.apply_usb_info()
            ours.append(p)
        return ours + list(real(include_links))
    return comports


def make_serial(Base):
    from serial.serialutil import (PortNotOpenError, SerialException, SerialTimeoutException, Timeout,
                                   to_bytes)

    class Serial(Base):
        # Class attributes: pyserial's constructor already opens the port.
        _armlab_link = None                # socket to ArmLab while a virtual port is open
        _armlab_wake = None                # socket pair: cancel_read() ends a waiting read()
        _armlab_baud = None
        _armlab_lock = None
        _armlab_free = 0.0          # when the line has sent everything

        # ------------------------------------------------------------------ open, close, settings
        def open(self):
            name = virtual_name(self._port)
            if name is None:
                return super().open()
            if self.is_open:
                raise SerialException("Port is already open.")
            say = "could not open port %r: " % (self._port,)
            try:
                link, answer = _ask("OPEN %s %d" % (name, self._baudrate), 3.0, 20.0)
            except Exception:
                raise SerialException(say + NOT_RUNNING) from None
            if answer != "OK":
                link.close()
                raise SerialException(say + (answer[3:] or "ArmLab refused it"))
            link.setblocking(False)
            self._armlab_wake = socket.socketpair()
            self._armlab_lock = threading.Lock()
            self._armlab_baud = self._baudrate
            self._armlab_link = link
            self.is_open = True

        def close(self):
            if self._armlab_link is None:
                return super().close()
            link, wake = self._armlab_link, self._armlab_wake     # it may be opened again meanwhile
            self._armlab_link = None
            self.is_open = False
            try:
                # What was written last still counts. ArmLab hangs up when it has dealt with it, and
                # from then on the port can be opened again.
                wake[1].send(b"x")
                link.shutdown(socket.SHUT_WR)
                end = time.monotonic() + 1.0
                while select.select([link], [], [], max(0.0, end - time.monotonic()))[0]:
                    if not link.recv(65536):
                        break
            except (OSError, ValueError):
                pass
            for s in (link,) + wake:
                s.close()

        def _reconfigure_port(self, *args, **kwargs):
            if self._armlab_link is None:
                return super()._reconfigure_port(*args, **kwargs)
            if self._baudrate != self._armlab_baud:       # the other settings do not matter here
                self._armlab_baud = self._baudrate
                self._armlab_frame(b"B", int(self._baudrate).to_bytes(4, "big"), None)

        def _armlab_open(self):
            if not self.is_open or self._armlab_link is None:
                raise PortNotOpenError()
            return self._armlab_link

        # ------------------------------------------------------------------ reading
        @property
        def in_waiting(self):
            if self._armlab_link is None:
                return super().in_waiting
            try:
                n = len(self._armlab_link.recv(65536, socket.MSG_PEEK))
            except BlockingIOError:
                return 0
            except OSError as e:
                raise SerialException("%s (%s)" % (GONE, e)) from None
            if n == 0:
                raise SerialException(GONE)
            return n

        def read(self, size=1):
            if self._armlab_link is None:
                return super().read(size)
            link, timeout, out = self._armlab_open(), Timeout(self._timeout), bytearray()
            while len(out) < size:
                try:
                    chunk = link.recv(size - len(out))
                    if not chunk:
                        raise ConnectionError("closed")
                    out += chunk
                    continue
                except BlockingIOError:
                    pass
                except (OSError, ValueError) as e:
                    if out:
                        break                           # these first; the next read says it
                    if self._armlab_link is None:
                        raise PortNotOpenError() from None
                    raise SerialException("%s (%s)" % (GONE, e)) from None
                if timeout.expired():
                    break
                left, gap = timeout.time_left(), self._inter_byte_timeout
                if out and gap is not None and (left is None or gap < left):
                    left = gap
                try:
                    ready = select.select([link, self._armlab_wake[0]], [], [], left)[0]
                except (OSError, ValueError):           # closed by another thread
                    raise PortNotOpenError() from None
                if self._armlab_wake[0] in ready:
                    if self._armlab_link is None:       # closed by another thread
                        raise PortNotOpenError()
                    self._armlab_wake[0].recv(64)
                    break
                if not ready and out and left is gap:
                    break                               # inter_byte_timeout
            return bytes(out)

        def cancel_read(self):
            if self._armlab_link is None:
                return super().cancel_read()
            self._armlab_wake[1].send(b"x")

        def reset_input_buffer(self):
            if self._armlab_link is None:
                return super().reset_input_buffer()
            try:
                while self._armlab_link.recv(65536):
                    pass
            except BlockingIOError:
                return
            except OSError:
                pass
            raise SerialException(GONE)

        # ------------------------------------------------------------------ writing
        def write(self, data):
            if self._armlab_link is None:
                return super().write(data)
            self._armlab_open()
            data = to_bytes(data)
            for i in range(0, len(data), 0xFFFF):
                self._armlab_frame(b"D", data[i:i + 0xFFFF], self._write_timeout)
            # A real port's write() takes as long as the line does. Without that a program that only
            # writes would be seconds ahead of the arm.
            now = time.perf_counter()
            self._armlab_free = max(self._armlab_free, now) + len(data) * 10.0 / self._baudrate
            if self._armlab_free - now > 0.001:
                time.sleep(self._armlab_free - now)
            return len(data)

        def _armlab_frame(self, kind, payload, timeout):
            frame = memoryview(kind + len(payload).to_bytes(2, "big") + payload)
            end = None if timeout is None else time.monotonic() + max(timeout, 0.05)
            with self._armlab_lock:
                begun = False
                while frame:
                    try:
                        frame = frame[self._armlab_link.send(frame):]
                        begun = True
                        continue
                    except BlockingIOError:
                        pass
                    except (OSError, AttributeError) as e:
                        raise SerialException("%s (%s)" % (GONE, e)) from None
                    left = None if end is None else end - time.monotonic()
                    if left is not None and left <= 0:
                        if begun:                       # half a frame would garble all that follows
                            self.close()
                        raise SerialTimeoutException("Write timeout")
                    select.select([], [self._armlab_link], [], left)

        def flush(self):
            if self._armlab_link is None:
                return super().flush()                  # ours is sent when write() returns

        def reset_output_buffer(self):
            if self._armlab_link is None:
                return super().reset_output_buffer()

        def cancel_write(self):
            if self._armlab_link is None:
                return super().cancel_write()

        @property
        def out_waiting(self):
            return super().out_waiting if self._armlab_link is None else 0

        # ------------------------------------------------------------------ lines an arm does not use
        def _update_break_state(self):
            if self._armlab_link is None:
                return super()._update_break_state()

        def _update_rts_state(self):
            if self._armlab_link is None:
                return super()._update_rts_state()

        def _update_dtr_state(self):
            if self._armlab_link is None:
                return super()._update_dtr_state()

        @property
        def cts(self):
            return super().cts if self._armlab_link is None else False

        @property
        def dsr(self):
            return super().dsr if self._armlab_link is None else False

        @property
        def ri(self):
            return super().ri if self._armlab_link is None else False

        @property
        def cd(self):
            return super().cd if self._armlab_link is None else False

        def fileno(self):
            return super().fileno() if self._armlab_link is None or os.name == "nt" else self._armlab_link.fileno()

    def ignored(name):
        real = getattr(Base, name)

        def call(self, *args, **kwargs):
            if self._armlab_link is None:
                return real(self, *args, **kwargs)
        call.__name__ = name
        return call

    # Only where this system's pyserial has them, so hasattr() says what it says for a real port.
    for name in ("set_buffer_size", "set_output_flow_control", "set_input_flow_control", "send_break",
                 "set_low_latency_mode", "_reset_input_buffer", "_set_rs485_mode"):
        if hasattr(Base, name):
            setattr(Serial, name, ignored(name))
    Serial.__module__, Serial.__qualname__, Serial.__doc__ = Base.__module__, "Serial", Base.__doc__
    return Serial
