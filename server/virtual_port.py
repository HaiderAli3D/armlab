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
SEND_S = 1.0                       # a program that does not read its replies is cut off
PACE_S = 0.002                     # how far a program may run ahead of the line speed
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
        for step in (lambda: self.sock.shutdown(socket.SHUT_RDWR), self.sock.close):
            try:
                step()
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
        self.tcp = self._sock.getsockname()[1]
        self._write_file()
        for target, name in ((self._accept, "port-accept"), (self._tick, "port-tick")):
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
        try:
            if json.loads(self.path.read_text("utf-8")).get("secret") == self.secret:
                self.path.unlink()
        except (OSError, ValueError, AttributeError):
            pass

    def offer(self, names: list[str]) -> None:
        """The ports programs can see and open now."""
        if names != self.names:
            self.names = list(names)
            if self.tcp is not None and not self._stopped:
                self._write_file()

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

    def _write_file(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"tcp": self.tcp, "secret": self.secret, "ports": self.names}, f)
            os.replace(tmp, self.path)
        except OSError as e:
            print(f"[armlab] programs cannot find the virtual arm ({self.path}): {e}")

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
        sock.settimeout(SEND_S)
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
        buf, line_free = bytearray(), 0.0
        while True:
            try:
                data = sock.recv(256)               # small: a flood waits in the program, not here
            except socket.timeout:
                continue
            if not data:
                return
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
                replied = 0
                for body in link.packets(payload):
                    answer = bus.wire_packet(link, body)
                    if answer is None:
                        return
                    if answer:
                        sock.sendall(answer)
                        replied += len(answer)
                # The line is as fast as a real one. Without this a program that only writes could
                # keep this process, and a real arm in it, from running.
                now = time.perf_counter()
                line_free = max(line_free, now) + (n + replied) * 10.0 / max(link.baud, 1200)
                if line_free - now > PACE_S:
                    time.sleep(min(line_free - now, 1.0))
