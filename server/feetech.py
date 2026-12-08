"""Minimal Feetech STS/SMS (protocol 0) bus driver for the STS3215 servos of the SO-101.

Packet format (instruction):  FF FF ID LEN INSTR PARAMS... CHK
Packet format (status reply): FF FF ID LEN ERR   PARAMS... CHK
    LEN = len(PARAMS) + 2,  CHK = ~(ID + LEN + INSTR/ERR + sum(PARAMS)) & 0xFF
Multi-byte register values are little-endian. Some registers use sign-magnitude encoding
(see SIGN_BITS); the driver itself always reads/writes raw unsigned values, callers use
encode_sm()/decode_sm().

Thread-UNSAFE by design: only the Arm controller thread talks to the bus.
"""
from __future__ import annotations

import os
import math
import time

# ---------------------------------------------------------------------------------------------
# Register map (STS3215). name -> (address, size in bytes). Addresses < 40 are EEPROM, and so is
# 85: written while Lock is 1 it works until the motor loses power, without touching the EEPROM.
REG: dict[str, tuple[int, int]] = {
    "Model_Number": (3, 2),
    "ID": (5, 1),
    "Baud_Rate": (6, 1),
    "Return_Delay_Time": (7, 1),
    "Response_Status_Level": (8, 1),
    "Min_Position_Limit": (9, 2),
    "Max_Position_Limit": (11, 2),
    "Max_Temperature_Limit": (13, 1),
    "Max_Voltage_Limit": (14, 1),
    "Min_Voltage_Limit": (15, 1),
    "Max_Torque_Limit": (16, 2),
    "Phase": (18, 1),
    "Unloading_Condition": (19, 1),
    "LED_Alarm_Condition": (20, 1),
    "P_Coefficient": (21, 1),
    "D_Coefficient": (22, 1),
    "I_Coefficient": (23, 1),
    "Minimum_Startup_Force": (24, 2),
    "CW_Dead_Zone": (26, 1),
    "CCW_Dead_Zone": (27, 1),
    "Protection_Current": (28, 2),
    "Angular_Resolution": (30, 1),
    "Homing_Offset": (31, 2),
    "Operating_Mode": (33, 1),
    "Protective_Torque": (34, 1),
    "Protection_Time": (35, 1),
    "Overload_Torque": (36, 1),
    # --- RAM ---
    "Torque_Enable": (40, 1),
    "Acceleration": (41, 1),
    "Goal_Position": (42, 2),
    "Goal_Time": (44, 2),
    "Goal_Speed": (46, 2),
    "Torque_Limit": (48, 2),
    "Lock": (55, 1),
    "Present_Position": (56, 2),
    "Present_Velocity": (58, 2),
    "Present_Load": (60, 2),
    "Present_Voltage": (62, 1),
    "Present_Temperature": (63, 1),
    "Status": (65, 1),
    "Moving": (66, 1),
    "Present_Current": (69, 2),
    "Maximum_Acceleration": (85, 1),   # not in Feetech's table: caps Acceleration (factory 50)
}

# Sign-magnitude sign bit per register (value = magnitude | (1 << bit) when negative).
SIGN_BITS: dict[str, int] = {
    "Homing_Offset": 11,
    "Goal_Position": 15,
    "Present_Position": 15,
    "Goal_Speed": 15,
    "Present_Velocity": 15,
    "Present_Load": 10,
    "Present_Current": 15,
}

TORQUE_ENABLE_ADDR = REG["Torque_Enable"][0]
# 0 = off, 1 = on, 2 = damping. 128 recalibrates the current position to 2048 and would
# DESTROY the calibration, so it (and anything else) is rejected.
ALLOWED_TORQUE_VALUES = (0, 1, 2)

# Instructions
INST_PING = 0x01
INST_READ = 0x02
INST_WRITE = 0x03
INST_SYNC_READ = 0x82
INST_SYNC_WRITE = 0x83
BROADCAST_ID = 0xFE

# Baud_Rate register codes (STS3215). Shared with sim.py and motor_setup.py.
BAUD_CODES: dict[int, int] = {1_000_000: 0, 500_000: 1, 250_000: 2, 128_000: 3, 115_200: 4,
                              76_800: 5, 57_600: 6, 38_400: 7}
CODE_BAUDS: dict[int, int] = {v: k for k, v in BAUD_CODES.items()}


def scan_window(baud: int) -> float:
    """How long a raw (scan) transaction listens for replies, in seconds. Covers the factory
    Return_Delay_Time (500 us), a status packet at the given baud and USB-serial latency."""
    return 0.006 + 250.0 / float(baud)


def classify_status(raw: bytes, sid: int, nparams: int) -> tuple[str, bytes | None]:
    """Classify the bytes received for one raw transaction.

    "none": nothing arrived. "ok": exactly ONE valid status packet from `sid` carrying
    `nparams` params (returned). "garbled": anything else (bad checksum, partial packet, extra
    bytes, two packets, another id), which on a scan means several motors answered at once."""
    if not raw:
        return "none", None
    total = 6 + nparams
    if len(raw) != total or raw[0] != 0xFF or raw[1] != 0xFF:
        return "garbled", None
    if raw[2] != (sid & 0xFF) or raw[3] != nparams + 2 or checksum(raw[2:-1]) != raw[-1]:
        return "garbled", None
    return "ok", bytes(raw[5:-1])


# Largest LEN byte we accept in a status packet before treating the header as noise.
_MAX_STATUS_LEN = 64


class FeetechError(IOError):
    """Transport-level failure (port not open, etc.). Subclass of OSError on purpose so the
    controller treats it exactly like a serial exception (-> FAULT)."""


def encode_sm(v: int, bit: int) -> int:
    """Signed int -> sign-magnitude with the sign at `bit`."""
    v = int(v)
    mag = abs(v)
    if mag >= (1 << bit):
        raise ValueError(f"magnitude {mag} does not fit below sign bit {bit}")
    return mag | (1 << bit) if v < 0 else mag


def decode_sm(raw: int, bit: int) -> int:
    """Sign-magnitude with the sign at `bit` -> signed int."""
    raw = int(raw)
    mag = raw & ((1 << bit) - 1)
    return -mag if raw & (1 << bit) else mag


def checksum(body: bytes | bytearray) -> int:
    """Checksum over ID..last param (i.e. everything after FF FF, excluding CHK)."""
    return (~sum(body)) & 0xFF


def make_packet(sid: int, instr: int, params: bytes | bytearray | list[int] = b"") -> bytes:
    body = bytes([sid & 0xFF, len(params) + 2, instr & 0xFF]) + bytes(params)
    return b"\xff\xff" + body + bytes([checksum(body)])


def to_le(value: int, size: int) -> bytes:
    return int(value).to_bytes(size, "little", signed=False)


def check_write(addr: int, size: int, value: int) -> None:
    """Safety guard shared by every bus implementation: reject any write that would put a
    value other than 0/1/2 into Torque_Enable (directly or as part of a multi-byte write)."""
    value = int(value)
    if value < 0 or value >= (1 << (8 * size)):
        raise ValueError(f"value {value} does not fit in {size} byte(s)")
    if addr <= TORQUE_ENABLE_ADDR < addr + size:
        byte = (value >> (8 * (TORQUE_ENABLE_ADDR - addr))) & 0xFF
        if byte not in ALLOWED_TORQUE_VALUES:
            raise ValueError(f"refusing to write Torque_Enable={byte} (only 0, 1, 2 allowed)")


class FeetechBus:
    """Protocol-0 bus on a serial port.

    `serial_factory(port, baudrate, timeout)` may be injected (tests use a FakeSerial).
    `timeout` is the per-transaction reply timeout in seconds.
    """

    is_sim = False

    def __init__(self, port: str, baud: int = 1_000_000, timeout: float = 0.02,
                 retries: int = 2, serial_factory=None):
        self.port = port
        self.baud = baud
        self.timeout = timeout
        self.retries = retries
        self._factory = serial_factory
        self.ser = None
        self._rx = bytearray()
        self._read_timeout = timeout     # what ser.timeout is currently set to
        self._last_tx = b""
        self.last_error: dict[int, int] = {}   # id -> last status ERR byte (non-zero only)
        self.stats = {"tx": 0, "rx": 0, "timeouts": 0, "bad_checksum": 0}

    # -- lifecycle -----------------------------------------------------------------------------
    def open(self) -> None:
        if self.ser is not None:
            return
        if self._factory is not None:
            self.ser = self._factory(self.port, self.baud, self.timeout)
        else:
            import serial  # lazy: tests never need pyserial

            # Short read timeout: we always ask for exactly the bytes we still need, so reads
            # return as soon as data arrives; the timeout only bounds a missing reply.
            # A second ArmLab must not open the same arm. Windows sees to that itself; a Mac does
            # only when asked.
            only = {"exclusive": True} if os.name == "posix" else {}
            self.ser = serial.Serial(self.port, self.baud, timeout=self.timeout,
                                     write_timeout=0.1, **only)
            try:  # Windows only; bigger driver buffer avoids overruns on sync_read bursts
                self.ser.set_buffer_size(rx_size=4096, tx_size=4096)
            except Exception:
                pass
        self._read_timeout = self.timeout
        self._flush()

    def close(self) -> None:
        if self.ser is not None:
            try:
                self.ser.close()
            finally:
                self.ser = None

    @property
    def is_open(self) -> bool:
        return self.ser is not None

    # -- low level -----------------------------------------------------------------------------
    def _require(self):
        if self.ser is None:
            raise FeetechError("bus not open")
        return self.ser

    def _flush(self) -> None:
        self._rx.clear()
        ser = self._require()
        try:
            ser.reset_input_buffer()
        except AttributeError:
            pass

    def _send(self, pkt: bytes) -> None:
        ser = self._require()
        self._flush()  # drop stale bytes so they cannot be mistaken for this reply
        self._last_tx = pkt
        ser.write(pkt)
        self.stats["tx"] += 1

    def _fill(self, need: int, deadline: float) -> bool:
        """Ensure self._rx holds at least `need` bytes. False on timeout."""
        ser = self._require()
        while len(self._rx) < need:
            left = deadline - time.perf_counter()
            if left <= 0:
                return False
            want = need - len(self._rx)
            try:
                want = max(want, ser.in_waiting)
            except (AttributeError, TypeError):
                pass
            # A blocking read waits up to ser.timeout: bound it by the time left so a missing
            # reply never overruns the transaction deadline by a whole timeout.
            self._set_read_timeout(ser, left)
            chunk = ser.read(want)
            if chunk:
                self._rx += chunk
        return True

    def _set_read_timeout(self, ser, left: float) -> None:
        """Set the port read timeout to ``left`` seconds, rounded UP to whole milliseconds (the
        Windows driver's resolution) and only touched when it changes, since each change is a
        driver call. The first read of a transaction keeps the full timeout: no call at all."""
        t = min(self.timeout, math.ceil(left * 1000.0) / 1000.0)
        if t != self._read_timeout:
            try:
                ser.timeout = t
            except Exception:   # fake/limited serial objects: keep their own timeout
                pass
            self._read_timeout = t

    def _read_status(self, deadline: float):
        """Read the next valid status packet -> (id, err, params) or None on timeout.

        Resyncs on garbage: scans for FF FF, tolerates FF FF FF.., rejects absurd LEN and bad
        checksums (dropping one byte and scanning again), and skips an echo of our own TX.
        """
        buf = self._rx
        while True:
            # find header
            idx = buf.find(b"\xff\xff")
            if idx < 0:
                # keep a trailing FF, it may be the first half of a header
                keep = 1 if buf[-1:] == b"\xff" else 0
                del buf[: len(buf) - keep]
                if not self._fill(len(buf) + 1, deadline):
                    return None
                continue
            if idx:
                del buf[:idx]
            if not self._fill(4, deadline):
                return None
            sid, length = buf[2], buf[3]
            if sid == 0xFF:          # FF FF FF ...: slide by one
                del buf[0]
                continue
            if length < 2 or length > _MAX_STATUS_LEN:
                del buf[0]
                continue
            total = 4 + length
            if not self._fill(total, deadline):
                return None
            pkt = bytes(buf[:total])
            if checksum(pkt[2:-1]) != pkt[-1]:
                self.stats["bad_checksum"] += 1
                del buf[0]
                continue
            del buf[:total]
            if pkt == self._last_tx:  # half-duplex adapters that echo our own packet
                continue
            self.stats["rx"] += 1
            err = pkt[4]
            if err:
                self.last_error[sid] = err
            return sid, err, pkt[5:-1]

    def _transact(self, pkt: bytes, sid: int, expect_len: int | None):
        """Send pkt and wait for a status from `sid` (with `expect_len` params). Retries."""
        for _ in range(self.retries + 1):
            self._send(pkt)
            deadline = time.perf_counter() + self.timeout
            while True:
                st = self._read_status(deadline)
                if st is None:
                    self.stats["timeouts"] += 1
                    break
                rid, err, params = st
                if rid != sid or (expect_len is not None and len(params) != expect_len):
                    continue  # stray packet (late reply of an earlier transaction)
                return err, params
        return None

    # -- raw transactions (motor setup / bus scan) ---------------------------------------------
    def set_baud(self, baud: int) -> None:
        """Change the port speed in place (also while closed: used at the next open())."""
        self.baud = int(baud)
        if self.ser is not None:
            self.ser.baudrate = self.baud
            self._flush()

    def transact_raw(self, pkt: bytes, window: float, expect: int | None = None) -> bytes:
        """Send `pkt` once (no retries) and return EVERY byte that arrives within `window`
        seconds (a leading echo of `pkt` is stripped). With `expect` (bytes of one full reply),
        it returns early once that many bytes are in and the line has stayed quiet a little
        (trailing bytes of a collision still get collected)."""
        ser = self._require()
        self._send(pkt)
        buf = bytearray()
        start = time.perf_counter()
        deadline = start + window
        quiet = 0.0015
        last_rx = start
        extended = False
        # One fixed 2 ms read timeout for every raw transaction: changing ser.timeout is a driver
        # call on Windows (SetCommTimeouts), too slow to do twice inside a 6 ms reply window.
        self._set_read_timeout(ser, 0.002)
        while True:
            now = time.perf_counter()
            need = None
            if expect is not None:
                need = expect + (len(pkt) if bytes(buf[:len(pkt)]) == pkt else 0)
            if now >= deadline:
                # The thread may wake late (GIL / scheduler): take what already arrived.
                try:
                    n = ser.in_waiting
                except (AttributeError, TypeError):
                    n = 0
                if n:
                    buf += ser.read(n)
                    last_rx = time.perf_counter()
                    if need is not None:
                        need = expect + (len(pkt) if bytes(buf[:len(pkt)]) == pkt else 0)
                if need is not None and 0 < len(buf) - (need - expect) < expect and not extended:
                    extended = True                 # a reply is half in: one short grace
                    deadline = time.perf_counter() + 0.003
                    continue
                break
            if need is not None and len(buf) >= need and now - last_rx >= quiet:
                break
            try:
                want = max(1, ser.in_waiting)
            except (AttributeError, TypeError):
                want = 1
            chunk = ser.read(want)
            if chunk:
                buf += chunk
                last_rx = time.perf_counter()
        raw = bytes(buf)
        if pkt and raw.startswith(pkt):
            raw = raw[len(pkt):]
        if raw:
            self.stats["rx"] += 1
        return raw

    def ping_raw(self, sid: int, window: float | None = None) -> tuple[str, bytes]:
        w = scan_window(self.baud) if window is None else window
        raw = self.transact_raw(make_packet(sid, INST_PING), w, expect=6)
        return classify_status(raw, sid, 0)[0], raw

    def read_raw(self, sid: int, addr: int, size: int,
                 window: float | None = None) -> tuple[str, bytes, int | None]:
        w = scan_window(self.baud) if window is None else window
        raw = self.transact_raw(make_packet(sid, INST_READ, [addr, size]), w, expect=6 + size)
        st, params = classify_status(raw, sid, size)
        return st, raw, (int.from_bytes(params, "little") if st == "ok" else None)

    # -- public API ----------------------------------------------------------------------------
    def ping(self, sid: int) -> bool:
        return self._transact(make_packet(sid, INST_PING), sid, 0) is not None

    def read_bytes(self, sid: int, addr: int, size: int) -> bytes | None:
        r = self._transact(make_packet(sid, INST_READ, [addr, size]), sid, size)
        return None if r is None else bytes(r[1])

    def read(self, sid: int, addr: int, size: int) -> int | None:
        """Raw unsigned little-endian value or None if the servo did not answer."""
        data = self.read_bytes(sid, addr, size)
        return None if data is None else int.from_bytes(data, "little")

    def write(self, sid: int, addr: int, value: int, size: int) -> bool:
        """Write and wait for the status ack. Returns True if acked (broadcast: always True)."""
        check_write(addr, size, value)
        pkt = make_packet(sid, INST_WRITE, bytes([addr]) + to_le(value, size))
        if sid == BROADCAST_ID:
            self._send(pkt)
            return True
        return self._transact(pkt, sid, 0) is not None

    def sync_read_bytes(self, ids, addr: int, size: int) -> dict[int, bytes]:
        """SYNC_READ: one request, then one status packet per id. Missing ids are omitted."""
        ids = [int(i) for i in ids]
        if not ids:
            return {}
        pkt = make_packet(BROADCAST_ID, INST_SYNC_READ, bytes([addr, size] + ids))
        self._send(pkt)
        out: dict[int, bytes] = {}
        wanted = set(ids)
        # Replies arrive back to back; allow the base timeout plus ~1 ms per servo.
        deadline = time.perf_counter() + self.timeout + 0.001 * len(ids)
        while wanted - out.keys():
            st = self._read_status(deadline)
            if st is None:
                self.stats["timeouts"] += 1
                break
            rid, _err, params = st
            if rid in wanted and len(params) == size:
                out[rid] = bytes(params)
        return out

    def sync_read(self, ids, addr: int, size: int) -> dict[int, int]:
        return {i: int.from_bytes(b, "little")
                for i, b in self.sync_read_bytes(ids, addr, size).items()}

    def sync_write(self, addr: int, size: int, values: dict[int, int]) -> None:
        """SYNC_WRITE (broadcast, no reply)."""
        if not values:
            return
        params = bytearray([addr, size])
        for sid, v in values.items():
            check_write(addr, size, v)
            params.append(int(sid))
            params += to_le(v, size)
        self._send(make_packet(BROADCAST_ID, INST_SYNC_WRITE, params))
