"""The virtual serial port: how another Python program on this computer reaches a virtual follower.

The program's side is the armlab_port package, which makes pyserial's port "ARMLAB" a connection to
this server. PROTOCOL.md "Programs" has the messages. One accept thread, one thread per connection,
and one ticker that keeps the arms moving while a program does something else.

Only 127.0.0.1, whatever --host says, and only with the secret of the port file, so neither another
computer nor a web page can get in. A session only ever gets a ProgramBus: never a real arm.
"""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import select
import socket
import threading
import time
from pathlib import Path

from .arm import GRIPPER, STEPS_PER_DEG
from .program_bus import ProgramBus, Session
from .runner import bind

NAMES = {"A": "ARMLAB", "B": "ARMLAB-B"}
PAIR_OF = {name: pid for pid, name in NAMES.items()}
MAGIC = "ARMLAB-PORT/1"
HELLO_MAX, HELLO_S = 200, 1.0      # a connection says what it wants at once, or is closed
OPEN_S = 15.0                      # the arm may be busy (a watcher pass)
IO_S = 1.0
QUEUE = 4096                       # bytes a program can be ahead of the arm (socket buffer)
UNREAD = 65536                     # bytes of replies kept for a program that does not read them
PACE_S = 0.002                     # work this long at most, then let the others run
LINE_MAX = 1_000_000               # the fastest the motors can be
FILE_S = 1.0                       # how often the port file is looked after
TICK_S = 0.01
MAX_CONNECTIONS = 16


class Refused(Exception):
    """The port cannot be opened now; the text is shown to the program's user."""


def port_file() -> Path:
    return Path(os.environ.get("ARMLAB_PORT_FILE") or Path.home() / ".armlab" / "port.json")


def program_joints(arm, slots: list[dict]) -> list[dict]:
    """The `joints` of a state frame, read from the motors instead of by the Arm controller."""
    out = []
    for k, s in enumerate(slots):
        mn, mx = (s["min"], s["max"]) if s["max"] > s["min"] else (0, 4095)
        m = arm.margin * (mx - mn)
        lo, hi = int(round(mn + m)), int(round(mx - m))
        goal = s["goal"] if s["torque"] == 1 else s["raw"]
        if k == GRIPPER:
            pos, target = ((v - mn) / (mx - mn) * 100 for v in (s["raw"], goal))
            vel = s["vel"] / (mx - mn) * 100
        else:
            pos, target = ((v - (mn + mx) / 2) / STEPS_PER_DEG for v in (s["raw"], goal))
            vel = s["vel"] / STEPS_PER_DEG
        out.append({"id": arm.ids[k], "raw": s["raw"], "pos": round(pos, 2),
                    "target": round(target, 2), "goal_raw": goal, "min": mn, "max": mx,
                    "soft_min": lo, "soft_max": hi, "offset": s["offset"], "temp": s["temp"],
                    "load": s["load"], "volt": s["volt"], "current_ma": round(s["current_ma"]),
                    "vel": round(vel, 1), "moving": s["moving"],
                    "out_of_range": not lo <= s["raw"] <= hi, "warn": None})
    return out


class Link(Session):
    """A Session with its socket."""

    def __init__(self, sock: socket.socket, baud: int):
        super().__init__(baud)
        self.sock = sock
        self.given_up = False          # nobody waits for this open any more

    def hang_up(self) -> None:
        """The program sees an unplugged cable. (Its own thread closes the socket.)"""
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


class VirtualPort:
    """`lab` gives and takes the arms: `await program_open(pid, link) -> ProgramBus` (or Refused),
    `await program_closed(pid)`; both run on its event loop."""

    def __init__(self, lab, path: Path | None = None):
        self.lab = lab
        self.path = path or port_file()
        self.secret = secrets.token_hex(16)
        self.tcp: int | None = None
        self.names: list[str] = []
        self.paused: list[str] = []      # of these: programs are kept out (Disconnect program)
        self._file_lock = threading.Lock()
        self._file_error: str | None = None
        self._claim = False              # Virtual was chosen here last, and the file must say so
        self._sock: socket.socket | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._buses: set[ProgramBus] = set()
        self._places = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self._work = threading.Event()
        self._stopped = False

    # -- called by the lab, on its event loop
    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._sock = bind((0,))
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, QUEUE)     # accepted ones inherit it
        self.tcp = self._sock.getsockname()[1]
        self._keep_file()
        for target, name in ((self._accept, "port-accept"), (self._tick, "port-tick"),
                             (self._file_loop, "port-file")):
            threading.Thread(target=target, name=name, daemon=True).start()

    def stop(self) -> None:
        """Cut every program off. Never waits: a real arm may be waiting to be stopped."""
        self._stopped = True
        self._work.set()
        if self._sock is not None:
            self._sock.close()
        for bus in list(self._buses):
            self.cut(bus)
        self._buses.clear()
        with self._file_lock:
            if (self._read_file() or {}).get("secret") == self.secret:
                try:
                    self.path.unlink()
                except OSError:
                    pass

    def offer(self, names: list[str], paused: list[str]) -> None:
        """The ports of the virtual followers. Those in `paused` are listed, but refuse programs: if
        they were gone, a program that looks for an arm would find a real one instead."""
        if (names, paused) != (self.names, self.paused):
            self.names, self.paused = list(names), list(paused)
            if self.tcp is not None and not self._stopped:
                self._claim = bool(names)
                self._keep_file()

    def watch(self, bus: ProgramBus) -> None:
        self._buses.add(bus)
        self._work.set()

    def unwatch(self, bus: ProgramBus) -> None:
        self._buses.discard(bus)

    @staticmethod
    def cut(bus: ProgramBus) -> None:
        """From here on nothing of the connected program reaches the arm."""
        with bus.lock:
            link, bus.session = bus.session, None
        if isinstance(link, Link):
            link.hang_up()

    # -- the file through which programs find us
    def _read_file(self) -> dict | None:
        try:
            info = json.loads(self.path.read_text("utf-8"))
            return info if isinstance(info, dict) else None
        except (OSError, ValueError):
            return None

    def _keep_file(self) -> None:
        """Make the file say what is true. Another running ArmLab keeps it, unless the user has just
        chosen Virtual here (_claim), or only this one offers an arm."""
        with self._file_lock:
            want = {"tcp": self.tcp, "secret": self.secret, "ports": self.names, "paused": self.paused}
            have = self._read_file()
            if have == want or self._stopped:
                return
            if (not self._claim and have and have.get("secret") != self.secret
                    and (have.get("ports") or not self.names) and self._answers(have.get("tcp"))):
                return
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(want, f)
                os.replace(tmp, self.path)         # fails while a program reads it: _file_loop tries again
                self._file_error, self._claim = None, False
            except OSError as e:
                if str(e) != self._file_error:
                    self._file_error = str(e)
                    print(f"[armlab] programs cannot find the virtual arm yet: {e}")

    @staticmethod
    def _answers(tcp) -> bool:
        try:
            socket.create_connection(("127.0.0.1", int(tcp)), timeout=0.3).close()
            return True
        except (OSError, ValueError, TypeError, OverflowError):
            return False

    def _file_loop(self) -> None:
        while not self._stopped:
            time.sleep(FILE_S)
            self._keep_file()

    # -- threads
    def _tick(self) -> None:
        while not self._stopped:
            buses = list(self._buses)
            if not buses:
                self._work.clear()
                if not self._buses and not self._stopped:
                    self._work.wait(1.0)
                continue
            for bus in buses:
                try:
                    bus.catch_up()
                except Exception as e:             # one bad arm must not stop the other
                    print(f"[armlab] virtual arm: {e!r}")
                    self._buses.discard(bus)
                    self.cut(bus)
            time.sleep(TICK_S)

    def _accept(self) -> None:
        while not self._stopped:
            try:
                sock, _ = self._sock.accept()
            except OSError:
                if self._stopped:
                    return
                time.sleep(0.1)
                continue
            if not self._places.acquire(blocking=False):
                sock.close()
                continue
            threading.Thread(target=self._connection, args=(sock,), name="port-client",
                             daemon=True).start()

    def _connection(self, sock: socket.socket) -> None:
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            asked = self._handshake(sock)
            if asked is None:
                return
            verb, name, baud = asked
            if verb == "LIST":
                sock.sendall(" ".join(["OK", *self.names]).encode() + b"\n")
                return
            self._program(sock, name, baud)
        except OSError:
            pass
        except Exception as e:
            print(f"[armlab] virtual port: {e!r}")
        finally:
            try:
                sock.close()
            except OSError:
                pass
            self._places.release()

    def _handshake(self, sock: socket.socket):
        """One line: MAGIC secret LIST | MAGIC secret OPEN name baud. Anything else: no answer. The
        very first bytes must fit, so a web page cannot hide the line in a request."""
        want = f"{MAGIC} {self.secret} ".encode()
        end, line = time.monotonic() + HELLO_S, b""
        while not line.endswith(b"\n"):
            left = end - time.monotonic()
            if left <= 0 or len(line) >= HELLO_MAX:
                return None
            sock.settimeout(left)
            c = sock.recv(1)                        # never a byte of what follows the line
            if not c:
                return None
            line += c
            if line[:len(want)] != want[:len(line)]:
                return None
        parts = line[len(want):].decode("ascii", "replace").split()
        sock.settimeout(IO_S)
        if parts == ["LIST"]:
            return "LIST", None, 0
        if len(parts) == 3 and parts[0] == "OPEN" and parts[1] in PAIR_OF and parts[2].isdigit():
            return "OPEN", parts[1], int(parts[2])
        return None

    def _on_loop(self, coro, timeout: float):
        try:
            future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        except RuntimeError:                        # the loop has gone: ArmLab is stopping
            coro.close()
            raise Refused("ArmLab is closing") from None
        return future.result(timeout)

    def _program(self, sock: socket.socket, name: str, baud: int) -> None:
        pid, link = PAIR_OF[name], Link(sock, baud)
        try:
            try:
                bus = self._on_loop(self.lab.program_open(pid, link), OPEN_S)
            except Refused as e:
                sock.sendall(f"NO {e}\n".encode())
                return
            except Exception as e:
                link.given_up = True
                print(f"[armlab] opening {name}: {e!r}")
                sock.sendall(b"NO ArmLab did not answer in time\n")
                return
            if not isinstance(bus, ProgramBus):
                raise TypeError("a program only ever gets a virtual arm")
            sock.sendall(b"OK\n")
            self._serve(sock, bus, link)
        finally:
            link.given_up = True
            bus = self.lab.pairs[pid].program_bus
            if bus is not None:                     # at once: the program may open it again
                with bus.lock:
                    if bus.session is link:
                        bus.session = None
            if not self._stopped:
                done = self.lab.program_closed(pid)
                try:
                    asyncio.run_coroutine_threadsafe(done, self._loop)
                except RuntimeError:
                    done.close()

    def _serve(self, sock: socket.socket, bus: ProgramBus, link: Link) -> None:
        """Frames from the program: b"D" + length (2 bytes, big endian) + bytes for the motors, or
        b"B" + 0x0004 + baud rate. To the program: the motors' bytes as they are."""
        buf, out = bytearray(), bytearray()
        pace = Pace(link)
        listening = True                            # False: it has closed, but its last writes count

        def reply(answer: bytes) -> None:
            """Never waits. Like a real port's buffer, a full one loses what comes next."""
            nonlocal listening
            if len(out) + len(answer) <= UNREAD:
                out.extend(answer)
            try:
                while listening and out and select.select([], [sock], [], 0)[1]:
                    del out[:sock.send(out)]
            except (OSError, ValueError):
                listening = False

        while True:
            select.select([sock], [sock] if out and listening else [], [], IO_S)
            reply(b"")
            if not select.select([sock], [], [], 0)[0]:
                if bus.session is not link:         # cut off. On Windows shutdown() does not wake us
                    return
                continue
            data = sock.recv(256)
            if not data:
                return
            pace.start()
            buf += data
            while len(buf) >= 3:
                kind, n = buf[:1], int.from_bytes(buf[1:3], "big")
                if kind not in (b"D", b"B") or (kind == b"B" and n != 4):
                    return
                if len(buf) < 3 + n:
                    break
                payload = bytes(buf[3:3 + n])
                del buf[:3 + n]
                if kind == b"B":
                    link.baud = int.from_bytes(payload, "big")
                    continue
                used = 0
                for body in link.packets(payload):
                    answer = bus.wire_packet(link, body)
                    if answer is None:
                        return
                    if answer:
                        reply(answer)
                    used += len(body) + 3
                    pace.spend(len(body) + 3 + len(answer))
                pace.spend(max(0, n - used))        # bytes that were no packet


class Pace:
    """The line is as fast as a real one, and a program gets at most half of the processor time.
    Otherwise one that only writes could keep this process, and a real arm in it, from running."""

    def __init__(self, link: Link):
        self.link = link
        self.free = 0.0                             # when the line is free again
        self.since = 0.0                            # working without a break since

    def start(self) -> None:
        self.since = time.perf_counter()

    def spend(self, n: int) -> None:
        now = time.perf_counter()
        baud = min(max(self.link.baud, 1200), LINE_MAX)
        # A sleep that took too long is made up for: the program counts on the full line speed.
        self.free = max(self.free, now - 0.02) + n * 10.0 / baud
        worked = now - self.since
        wait = max(self.free - now, worked if worked > PACE_S else 0.0)
        if wait > PACE_S:
            time.sleep(min(wait, 1.0))
            self.since = time.perf_counter()
