"""ProgramBus: a virtual follower driven by someone else's program, byte by byte, through the same
serial driver a real arm would get. No real port, no network."""
import random

import pytest

from server.feetech import (BROADCAST_ID, INST_PING, INST_READ, INST_SYNC_WRITE, INST_WRITE, REG,
                            FeetechBus, checksum, decode_sm, make_packet, to_le)
from server.program_bus import INST_ACTION, INST_REG_WRITE, ProgramBus, Session, seed_from
from server.sim import SEED, SimBus
from server.tests.test_feetech import FakeSerial

IDS = [1, 2, 3, 4, 5, 6]


class Rig:
    """A program's serial port (FeetechBus on a fake serial) wired to a ProgramBus."""

    def __init__(self, **kw):
        self.bus = ProgramBus(realtime=False, **kw)
        self.session = Session()
        self.bus.begin_program(self.session)
        self.fake = FakeSerial(lambda data, n: b"".join(
            self.bus.wire_packet(self.session, p) for p in self.session.packets(data)))
        self.port = FeetechBus("ARMLAB", timeout=0.01, retries=0, serial_factory=lambda p, b, t: self.fake)
        self.port.open()

    def raw(self, data):
        return b"".join(self.bus.wire_packet(self.session, p) for p in self.session.packets(data))

    def write(self, sid, name, value):
        addr, size = REG[name]
        pkt = make_packet(sid, INST_WRITE, bytes([addr]) + to_le(value, size))
        return self.raw(pkt)

    def read(self, sid, name):
        return self.port.read(sid, *REG[name])

    def run(self, secs):
        for _ in range(round(secs / 0.005)):
            self.bus.step(0.005)


@pytest.fixture
def rig():
    return Rig()


def ok(sid):
    body = bytes([sid, 2, 0])
    return b"\xff\xff" + body + bytes([checksum(body)])


# ---------------------------------------------------------------------------------- packets
def test_ping_read_write_and_sync(rig):
    p = rig.port
    assert all(p.ping(i) for i in IDS) and not p.ping(7)
    assert p.read(1, *REG["Model_Number"]) == 777
    assert (p.read(1, 0, 1), p.read(1, 1, 1)) == (3, 10)           # firmware
    assert p.write(1, *(REG["Torque_Limit"][0], 500, 2)) and rig.read(1, "Torque_Limit") == 500
    assert p.sync_read(IDS, *REG["Present_Position"]) == {i: SEED[i][0] for i in IDS}


def test_sync_read_answers_in_the_order_asked(rig):
    out = rig.raw(make_packet(BROADCAST_ID, 0x82, [56, 2, 6, 1, 9, 3]))
    assert [out[i + 2] for i in range(0, len(out), 8)] == [6, 1, 3]


def test_broadcast_ping_gets_one_clean_reply_per_motor(rig):
    assert rig.raw(make_packet(BROADCAST_ID, INST_PING)) == b"".join(ok(i) for i in IDS)


def test_motors_that_share_an_id_talk_over_each_other():
    r = Rig(fresh=True)
    assert r.port.ping_raw(1)[0] == "garbled" and r.port.ping_raw(2)[0] == "none"


def test_broadcast_writes_get_no_reply(rig):
    assert rig.write(BROADCAST_ID, "Torque_Enable", 1) == b""
    assert all(rig.read(i, "Torque_Enable") == 1 for i in IDS)


def test_id_and_baud_writes_are_acknowledged_as_they_were(rig):
    assert rig.write(1, "Lock", 0) == ok(1)
    assert rig.write(1, "ID", 9) == ok(1)
    assert rig.port.ping(9) and not rig.port.ping(1)
    assert rig.write(9, "Baud_Rate", 1) == ok(9)
    assert not rig.port.ping(9)
    rig.session.baud = 500_000
    assert rig.port.ping(9) and not rig.port.ping(2)
    assert rig.bus.baud == 1_000_000                               # ArmLab's own speed


def test_reg_write_waits_for_action(rig):
    data = bytes([REG["Torque_Limit"][0]]) + to_le(321, 2)
    assert rig.raw(make_packet(2, INST_REG_WRITE, data)) == ok(2)
    assert rig.read(2, "Torque_Limit") == 1000
    assert rig.raw(make_packet(BROADCAST_ID, INST_ACTION)) == b""
    assert rig.read(2, "Torque_Limit") == 321


def test_split_joined_and_broken_packets(rig):
    ping = make_packet(1, INST_PING)
    assert rig.raw(ping[:3]) == b"" and rig.raw(ping[3:]) == ok(1)
    assert rig.raw(ping + make_packet(2, INST_PING)) == ok(1) + ok(2)
    assert rig.raw(b"\x00\xff" + ping) == ok(1)
    assert rig.raw(ping[:-1] + b"\x00" + ping) == ok(1)            # bad checksum, then a good one


def test_half_a_packet_is_forgotten_after_a_pause():
    s = Session(clock=iter([0.0, 1.0]).__next__)
    assert list(s.packets(b"\xff\xff\x01\x20")) == []
    assert len(list(s.packets(make_packet(1, INST_PING)))) == 1


def test_measured_values_cannot_be_written(rig):
    before = rig.read(1, "Present_Position")
    rig.write(1, "Present_Position", 5)
    rig.write(1, "Model_Number", 5)
    assert rig.read(1, "Present_Position") == before and rig.read(1, "Model_Number") == 777


def test_random_bytes_never_break_it(rig):
    rnd = random.Random(1)
    for _ in range(4000):
        n = rnd.randrange(0, 12)
        body = bytes([rnd.choice(IDS + [BROADCAST_ID, 9]), n + 2,
                      rnd.choice([1, 2, 3, 4, 5, 6, 0x82, 0x83, 0x55])]) + rnd.randbytes(n)
        rig.raw(b"\xff\xff" + body + bytes([checksum(body)]))
        rig.raw(rnd.randbytes(rnd.randrange(0, 9)))
        rig.bus.step(0.005)
        assert all(len(m) == 256 for m in rig.bus.mem.values())
    rig.bus.observe()
    rig.bus.end_program()
    rig.bus.open()
    assert all(rig.bus.ping(i) for i in IDS)


# ---------------------------------------------------------------------------------- registers
def test_calibration_is_taken_with_lock_on(rig):
    """LeRobot writes a calibration file into the motors without unlocking them first."""
    assert rig.read(1, "Lock") == 1
    rig.write(1, "Min_Position_Limit", 700)
    assert rig.read(1, "Min_Position_Limit") == 700


def test_torque_128_makes_here_the_middle(rig):
    rig.write(1, "Torque_Enable", 128)
    assert rig.read(1, "Present_Position") == 2048
    assert rig.read(1, "Torque_Enable") in (0, 1, 2)
    with pytest.raises(ValueError):                                # ArmLab itself still never can
        rig.bus.write(1, REG["Torque_Enable"][0], 128, 1)


def test_separate_acknowledged_writes_all_count(rig):
    """No wait between them: over USB each takes about a millisecond, here almost nothing."""
    for sid in IDS:
        rig.write(sid, "Maximum_Acceleration", 254)
        rig.write(sid, "Acceleration", 254)
        rig.write(sid, "Goal_Speed", 400)
        rig.write(sid, "Torque_Enable", 1)
    for sid in IDS:
        assert rig.bus.in_use(sid)["accel"] == 254 and rig.bus.in_use(sid)["speed"] == 400


# ---------------------------------------------------------------------------------- motion
def goal(rig, sid, pos):
    rig.raw(make_packet(BROADCAST_ID, INST_SYNC_WRITE,
                        bytes([REG["Goal_Position"][0], 2, sid]) + to_le(pos, 2)))


def test_it_moves_to_a_goal_and_stays(rig):
    rig.write(1, "Torque_Enable", 1)
    goal(rig, 1, 2500)
    rig.run(0.05)
    assert SEED[1][0] < rig.read(1, "Present_Position") < 2500
    rig.run(2)
    assert rig.read(1, "Present_Position") == 2500 and rig.read(1, "Moving") == 0


def test_acceleration_shapes_the_move(rig):
    def after(accel):
        r = Rig()
        r.write(1, "Maximum_Acceleration", 254)
        r.write(1, "Acceleration", accel)
        r.write(1, "Torque_Enable", 1)
        goal(r, 1, 3000)
        r.run(0.3)
        return r.read(1, "Present_Position") - SEED[1][0]
    slow, fast = after(10), after(254)
    assert 20 < slow < 80                     # a/2 t^2 = 45 at 1000 steps/s^2
    assert fast > 10 * slow


def test_goal_behind_a_moving_joint_turns_it_round(rig):
    rig.write(1, "Torque_Enable", 1)
    goal(rig, 1, 3200)
    rig.run(0.25)
    goal(rig, 1, 1000)
    rig.run(3)
    assert rig.read(1, "Present_Position") == 1000


def test_goals_stop_at_the_limits(rig):
    rig.write(1, "Torque_Enable", 1)
    goal(rig, 1, 4000)
    rig.run(3)
    assert rig.read(1, "Present_Position") == SEED[1][2]


def test_other_operating_modes_keep_still(rig):
    rig.write(1, "Operating_Mode", 1)
    rig.write(1, "Torque_Enable", 1)
    rig.write(1, "Goal_Speed", 1000)
    goal(rig, 1, 3000)
    rig.run(1)
    assert rig.read(1, "Present_Position") == SEED[1][0]


def test_a_limp_arm_sinks_to_its_rest_pose(rig):
    for sid in IDS:
        rig.write(sid, "Torque_Enable", 1)
        goal(rig, sid, (SEED[sid][1] + SEED[sid][2]) // 2)
        rig.run(0.01)
    rig.run(3)
    held = {i: rig.read(i, "Present_Position") for i in IDS}
    rig.write(BROADCAST_ID, "Torque_Enable", 0)
    rig.run(4)
    now = {i: rig.read(i, "Present_Position") for i in IDS}
    assert [now[i] for i in (2, 3, 4)] == [SEED[i][0] for i in (2, 3, 4)]
    assert [now[i] for i in (1, 5, 6)] == [held[i] for i in (1, 5, 6)]


# ---------------------------------------------------------------------------------- hand-over
def test_only_the_session_that_has_the_arm_gets_through(rig):
    ping = make_packet(1, INST_PING)
    other = Session()
    assert rig.bus.wire_packet(other, next(other.packets(ping))) is None
    rig.bus.session = None
    n = len(rig.bus.write_log)
    addr, size = REG["Goal_Position"]
    p = next(rig.session.packets(make_packet(1, INST_WRITE, bytes([addr]) + to_le(2000, size))))
    assert rig.bus.wire_packet(rig.session, p) is None and len(rig.bus.write_log) == n


def test_a_program_starts_from_power_up_values(rig):
    b = ProgramBus(realtime=False)
    b.open()
    for sid in IDS:
        b.write(sid, 41, 10 | 2000 << 8 | 680 << 40, 7)            # ArmLab easing a joint
        b.write(sid, 40, 1, 1)
    b.step(0.01)
    b.close()
    pos = {i: round(b._present(i)) for i in IDS}
    b.begin_program(Session())
    for sid in IDS:
        assert b._get(sid, "Goal_Speed") == 0 and b._get(sid, "Torque_Enable") == 1
        assert b.in_use(sid)["speed"] == 0
    b.step(0.5)
    assert {i: round(b._present(i)) for i in IDS} == pos


def test_armlab_gets_back_an_arm_it_can_use(rig):
    rig.write(3, "Operating_Mode", 1)
    rig.write(2, "Torque_Enable", 1)                               # only one motor on
    rig.write(1, "Min_Position_Limit", 0)
    rig.write(1, "Max_Position_Limit", 4095)
    rig.write(4, "ID", 40)
    pos = {i: round(rig.bus._present(i)) for i in IDS}
    rig.bus.end_program()
    b = rig.bus
    assert b.session is None
    b.open()
    assert all(b.ping(i) for i in IDS)
    assert {b.read(i, 40, 1) for i in IDS} == {1}                  # holds, all of it
    assert {b.read(i, 33, 1) for i in IDS} == {0} and {b.read(i, 55, 1) for i in IDS} == {1}
    assert b.read(1, 9, 2) == SEED[1][1] and b.read(1, 11, 2) == SEED[1][2]
    b.step(0.5)
    assert {i: round(b._present(i)) for i in IDS} == pos


def test_a_usable_calibration_of_the_program_is_kept(rig):
    rig.write(1, "Min_Position_Limit", 700)
    rig.write(1, "Max_Position_Limit", 3300)
    rig.bus.end_program()
    assert rig.bus.calibration()[1][:2] == (700, 3300)


def test_seed_from_a_calibration_keeps_the_pose():
    cal = {i: (SEED[i][1], SEED[i][2], SEED[i][3]) for i in IDS}
    assert seed_from(cal) == SEED
    cal[2] = (1000, 2744, 100)                                     # 374 lower
    assert seed_from(cal)[2] == (843 - 374, 1000, 2744, 100)


def test_observe_reads_the_motors_whatever_their_id(rig):
    rig.write(1, "Torque_Enable", 1)
    rig.write(1, "ID", 77)
    o = rig.bus.observe()
    assert [s["slot"] for s in o] == IDS
    assert o[0]["raw"] == SEED[1][0] and o[0]["torque"] == 1 and o[0]["min"] == SEED[1][1]
    assert o[0]["offset"] == decode_sm(SEED[1][3], 11)


def test_sessions_need_a_program_bus():
    assert not hasattr(SimBus, "wire_packet") and not hasattr(FeetechBus, "wire_packet")


def test_logs_do_not_grow_for_ever(rig):
    for _ in range(12000):
        rig.write(1, "Torque_Limit", 500)
    assert len(rig.bus.write_log) <= 5000


@pytest.mark.parametrize("accel", [1, 20, 254])
def test_it_stops_at_the_goal_without_running_past_it(accel):
    r = Rig()
    r.write(1, "Maximum_Acceleration", 254)
    r.write(1, "Acceleration", accel)
    r.write(1, "Torque_Enable", 1)
    goal(r, 1, 2600)
    far = 0
    for _ in range(3000):
        r.bus.step(0.0043)
        far = max(far, r.bus._present(1))
    assert far <= 2600.5 and r.read(1, "Present_Position") == 2600


@pytest.mark.parametrize("wait", [0, 0.05, 1])
@pytest.mark.parametrize("acked", [True, False])
def test_a_goal_set_while_limp_counts_when_the_motors_come_on(wait, acked):
    """However long that takes: never a matter of milliseconds."""
    r = Rig()
    r.write(1, "Goal_Position", 2400) if acked else goal(r, 1, 2400)
    r.run(wait)
    assert r.read(1, "Present_Position") == SEED[1][0]
    r.write(1, "Torque_Enable", 1)
    r.run(3)
    assert r.read(1, "Present_Position") == 2400
    r.write(1, "Torque_Enable", 0)
    r.run(0.1)
    r.write(1, "Torque_Enable", 1)               # no new goal: it stays put
    r.run(1)
    assert r.read(1, "Present_Position") == 2400


def test_an_unrelated_write_does_not_cancel_a_goal(rig):
    rig.write(1, "Torque_Enable", 1)
    goal(rig, 1, 2400)
    rig.write(1, "P_Coefficient", 16)
    rig.run(3)
    assert rig.read(1, "Present_Position") == 2400


def test_here_is_the_middle_cancels_a_goal_that_was_on_its_way(rig):
    rig.write(1, "Torque_Enable", 1)
    goal(rig, 1, 2400)
    rig.write(1, "Torque_Enable", 128)
    rig.run(1)
    assert rig.read(1, "Present_Position") == 2048


def test_a_speed_packet_right_after_torque_on_does_not_lose_the_goal(rig):
    goal(rig, 1, 2400)
    rig.run(0.1)
    for name, value in (("Torque_Enable", 1), ("Goal_Speed", 2000)):
        addr, size = REG[name]
        rig.raw(make_packet(BROADCAST_ID, INST_SYNC_WRITE, bytes([addr, size, 1]) + to_le(value, size)))
    rig.run(3)
    assert rig.read(1, "Present_Position") == 2400
