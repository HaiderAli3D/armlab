"""Byte-level tests of the Feetech protocol-0 driver against a FakeSerial (no real port)."""
import json
from pathlib import Path

import pytest

from server.arm import Arm
from server.feetech import (
    FeetechBus, checksum, decode_sm, encode_sm, make_packet, INST_SYNC_READ,
)


CONFIG = json.loads((Path(__file__).resolve().parents[2] / "config.json").read_text())


class FakeSerial:
    """Records TX; `responder(tx_bytes, n_tx)` returns the bytes the 'servos' send back."""

    def __init__(self, responder=None):
        self.responder = responder or (lambda pkt, n: b"")
        self.tx: list[bytes] = []
        self.rx = bytearray()
        self.closed = False

    def write(self, data):
        self.tx.append(bytes(data))
        self.rx += self.responder(bytes(data), len(self.tx))
        return len(data)

    def read(self, n):
        out = bytes(self.rx[:n])
        del self.rx[:n]
        return out

    @property
    def in_waiting(self):
        return len(self.rx)

    def reset_input_buffer(self):
        self.rx.clear()

    def close(self):
        self.closed = True


def status(sid, params=b"", err=0):
    body = bytes([sid, len(params) + 2, err]) + bytes(params)
    return b"\xff\xff" + body + bytes([checksum(body)])


def make_bus(responder, retries=2):
    fake = FakeSerial(responder)
    bus = FeetechBus("FAKE", timeout=0.01, retries=retries, serial_factory=lambda p, b, t: fake)
    bus.open()
    return bus, fake


# ------------------------------------------------------------------------------ encoding
def test_packet_encoding_ping_and_read():
    assert make_packet(1, 0x01) == bytes.fromhex("FFFF010201FB")
    # READ id 1, addr 56, len 2: sum = 1+4+2+56+2 = 65 -> ~65 & 0xFF = 0xBE
    assert make_packet(1, 0x02, [56, 2]) == bytes.fromhex("FFFF0104023802BE")


def test_sign_magnitude():
    assert decode_sm(3853, 11) == -1805           # id 1 homing offset from the real arm
    assert encode_sm(-1805, 11) == 3853
    assert decode_sm(194, 11) == 194
    assert decode_sm(0x8000 | 100, 15) == -100
    assert encode_sm(-100, 15) == 0x8000 | 100
    assert decode_sm(1024 | 500, 10) == -500       # load: bit 10
    for bit in (10, 11, 15):
        for v in (-((1 << bit) - 1), -1, 0, 1, (1 << bit) - 1):
            assert decode_sm(encode_sm(v, bit), bit) == v
    with pytest.raises(ValueError):
        encode_sm(1 << 11, 11)


# ------------------------------------------------------------------------------ decoding
def test_read_decodes_little_endian():
    bus, fake = make_bus(lambda pkt, n: status(1, (1963).to_bytes(2, "little")))
    assert bus.read(1, 56, 2) == 1963
    assert fake.tx[0] == make_packet(1, 0x02, [56, 2])


def test_resync_on_garbage_and_bad_checksum():
    good = status(3, (3066).to_bytes(2, "little"))
    bad = bytearray(good)
    bad[-1] ^= 0x55                                 # corrupt checksum
    noise = b"\x00\x13\xff\x7f\xff"
    bus, _ = make_bus(lambda pkt, n: noise + bytes(bad) + b"\xff\xff\xff" + good)
    assert bus.read(3, 56, 2) == 3066
    assert bus.stats["bad_checksum"] >= 1


def test_absurd_length_is_skipped():
    good = status(2, b"\x4b\x03")
    bus, _ = make_bus(lambda pkt, n: b"\xff\xff\x02\xf0" + good)
    assert bus.read(2, 56, 2) == 0x034B


def test_echo_of_own_packet_is_ignored():
    # Some half-duplex adapters echo TX. The echo has a valid checksum and must be skipped.
    bus, _ = make_bus(lambda pkt, n: pkt + status(1, b"\x10\x00"))
    assert bus.read(1, 56, 2) == 16


def test_stray_reply_wrong_id_or_length_ignored():
    bus, _ = make_bus(lambda pkt, n: status(4, b"\x01\x00") + status(1, b"\x05") +
                      status(1, b"\x02\x00"))
    assert bus.read(1, 56, 2) == 2


def test_timeout_returns_none_after_retries():
    bus, fake = make_bus(lambda pkt, n: b"", retries=2)
    assert bus.read(1, 56, 2) is None
    assert len(fake.tx) == 3
    assert bus.ping(1) is False


def test_retry_succeeds_on_second_attempt():
    bus, fake = make_bus(lambda pkt, n: b"" if n == 1 else status(1))
    assert bus.ping(1) is True
    assert len(fake.tx) == 2


def test_write_waits_for_ack_and_encodes():
    bus, fake = make_bus(lambda pkt, n: status(2))
    assert bus.write(2, 42, 2047, 2) is True
    assert fake.tx[0] == make_packet(2, 0x03, [42, 0xFF, 0x07])
    bus2, _ = make_bus(lambda pkt, n: b"")
    assert bus2.write(2, 42, 2047, 2) is False


def test_status_error_byte_recorded():
    bus, _ = make_bus(lambda pkt, n: status(5, b"\x00\x00", err=0x20))
    assert bus.read(5, 56, 2) == 0
    assert bus.last_error[5] == 0x20


# ------------------------------------------------------------------------------ sync
def test_sync_read_request_and_partial_replies():
    def responder(pkt, n):
        # FF FF FE N+4 82 ADDR DLEN ids.. CHK
        assert pkt[2] == 0xFE and pkt[4] == INST_SYNC_READ
        ids = list(pkt[7:-1])
        assert pkt[3] == len(ids) + 4
        # id 2 does not answer; garbage between replies
        return status(1, b"\x0a\x00") + b"\x00\x00" + status(3, b"\x0c\x00")
    bus, fake = make_bus(responder)
    assert bus.sync_read([1, 2, 3], 56, 2) == {1: 10, 3: 12}
    assert fake.tx[0] == make_packet(0xFE, 0x82, [56, 2, 1, 2, 3])


def test_sync_read_bytes_block():
    block = bytes(range(15))
    bus, _ = make_bus(lambda pkt, n: status(1, block) + status(2, block))
    out = bus.sync_read_bytes([1, 2], 56, 15)
    assert out == {1: block, 2: block}


def test_sync_write_packet_no_reply():
    bus, fake = make_bus(lambda pkt, n: b"")
    bus.sync_write(42, 2, {1: 2048, 2: 1000})
    assert fake.tx == [make_packet(0xFE, 0x83, [42, 2, 1, 0x00, 0x08, 2, 0xE8, 0x03])]


def test_arm_sends_acceleration_goal_time_and_speed_as_one_packet():
    """Arm._send_goals on the wire: 7 bytes per servo from address 41, little-endian."""
    bus, fake = make_bus(lambda pkt, n: b"")
    arm = Arm(bus, CONFIG)
    arm._easing[1] = True                                # gentle: acceleration 10, 683 steps/s
    arm._send_goals([2048, 1000, 3, 4, 5, 6])
    acc = CONFIG["servo_accel"]
    assert fake.tx == [make_packet(0xFE, 0x83, [
        41, 7,
        1, acc, 0x00, 0x08, 0, 0, 0, 0,
        2, 10, 0xE8, 0x03, 0, 0, 0xAB, 0x02,
        3, acc, 3, 0, 0, 0, 0, 0,
        4, acc, 4, 0, 0, 0, 0, 0,
        5, acc, 5, 0, 0, 0, 0, 0,
        6, acc, 6, 0, 0, 0, 0, 0])]


# ------------------------------------------------------------------------------ safety
@pytest.mark.parametrize("value", [128, 3, 255])
def test_torque_enable_only_0_1_2(value):
    bus, fake = make_bus(lambda pkt, n: status(1))
    with pytest.raises(ValueError):
        bus.write(1, 40, value, 1)
    with pytest.raises(ValueError):
        bus.sync_write(40, 1, {1: value})
    with pytest.raises(ValueError):           # multi-byte write spanning address 40
        bus.write(1, 40, value | (10 << 8), 2)
    with pytest.raises(ValueError):
        bus.write(1, 39, value << 8, 2)
    assert fake.tx == []                      # nothing hit the wire
    for ok in (0, 1, 2):
        assert bus.write(1, 40, ok, 1)


def test_not_open_raises_oserror():
    bus = FeetechBus("FAKE", serial_factory=lambda p, b, t: FakeSerial())
    with pytest.raises(OSError):
        bus.ping(1)


def test_missing_reply_does_not_overrun_deadline():
    """A pyserial-like read blocks for the whole port timeout when no data comes; the bus must
    shrink that timeout to the time left so a transaction can't overrun by a full timeout."""
    import time as _t
    waits = []         # what was asked for: a busy computer sleeps longer than that

    class BlockingSerial(FakeSerial):
        timeout = 0.02

        def read(self, n):
            # bytes "trickle in" slowly; with nothing left the read blocks for the timeout
            waits.append(0.012 if self.rx else self.timeout)
            _t.sleep(waits[-1])
            return super().read(n)

    fake = BlockingSerial(lambda pkt, n: bytes([0xFF, 0xFF, 0x01]))   # a truncated reply
    bus = FeetechBus("FAKE", timeout=0.02, retries=0, serial_factory=lambda p, b, t: fake)
    bus.open()
    assert bus.read(1, 56, 2) is None
    # ~20 ms in total; before the fix the second read added a full extra timeout (~32 ms)
    assert sum(waits) < 0.028
