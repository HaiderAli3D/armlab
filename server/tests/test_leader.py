"""Leader arm: read-only (L1), units, FAULT/retry, calibration through run_exclusive, sim drift."""
import json
from pathlib import Path

import pytest

from server import calibration as cal
from server.arm import ArmError
from server.feetech import REG
from server.leader import Leader, LeaderBusGuard, LeaderWriteRefused
from server.sim import LEADER_SEED, SEED, SimBus

CONFIG = json.loads((Path(__file__).resolve().parents[2] / "config.json").read_text())
TORQUE = REG["Torque_Enable"]
CAL_ADDRS = {REG[n][0] for n in ("Lock", "Homing_Offset", "Min_Position_Limit", "Max_Position_Limit")}


class Clock:
    def __init__(self):
        self.t = 50.0

    def __call__(self):
        return self.t


class SpyBus(SimBus):
    """Records every write and sync_write that reaches the (simulated) wire."""
    def __init__(self, **kw):
        super().__init__(**kw)
        self.writes = []
        self.sync_writes = []

    def write(self, sid, addr, value, size):
        self.writes.append((sid, addr, int(value), size))
        return super().write(sid, addr, value, size)

    def sync_write(self, addr, size, values):
        self.sync_writes.append((addr, size, dict(values)))
        return super().sync_write(addr, size, values)


@pytest.fixture
def rig():
    bus = SpyBus(port="SIM-LEADER", realtime=False, seed=LEADER_SEED)
    clock = Clock()
    ld = Leader(bus, CONFIG, clock=clock)
    ld.connect()

    def run(secs, dt=0.01):
        for _ in range(int(round(secs / dt))):
            clock.t += dt
            bus.step(dt)
            ld.tick()
    return bus, ld, clock, run


def assert_read_only(bus, allow_cal=False):
    for sid, addr, value, size in bus.writes:
        if (addr, size) == TORQUE:
            assert value == 0, (sid, addr, value)
        else:
            assert allow_cal and addr in CAL_ADDRS, (sid, addr, value)
    assert bus.sync_writes == []


def test_connect_writes_only_torque_zero(rig):
    bus, ld, _, run = rig
    run(0.5)
    assert ld.state == "LIVE"
    assert bus.writes and all((a, s) == TORQUE and v == 0 for _sid, a, v, s in bus.writes)
    assert sorted({w[0] for w in bus.writes}) == [1, 2, 3, 4, 5, 6]
    assert_read_only(bus)
    assert all(bus._get(i, "Torque_Enable") == 0 for i in range(1, 7))


def test_guard_refuses_goals_speed_torque_on():
    bus = SpyBus(realtime=False)
    bus.open()
    g = LeaderBusGuard(bus)
    for name, val in (("Goal_Position", 2048), ("Goal_Speed", 0), ("Acceleration", 10),
                      ("Torque_Limit", 500), ("P_Coefficient", 16)):
        a, s = REG[name]
        with pytest.raises(LeaderWriteRefused):
            g.write(1, a, val, s)
    for v in (1, 2):
        with pytest.raises(LeaderWriteRefused):
            g.write(1, TORQUE[0], v, TORQUE[1])
    with pytest.raises(LeaderWriteRefused):
        g.sync_write(REG["Goal_Position"][0], 2, {1: 2048})
    # calibration registers only inside run_exclusive
    with pytest.raises(LeaderWriteRefused):
        g.write(1, REG["Lock"][0], 0, 1)
    g.write(1, TORQUE[0], 0, 1)
    assert bus.writes == [(1, TORQUE[0], 0, 1)] and bus.sync_writes == []


def test_units_match_follower_convention(rig):
    bus, ld, _, run = rig
    run(0.05)
    pose, age = ld.frame()
    assert age == pytest.approx(0.0, abs=0.02)
    # LEADER_SEED starts mid-range: joints ~0 deg, gripper ~30 %
    for k in range(5):
        assert abs(pose[k]) < 0.2
    assert pose[5] == pytest.approx(30.0, abs=0.2)
    _p, mn, mx, _o = SEED[2]
    bus.push(2, mn + 300)
    run(0.02)
    assert ld.frame()[0][1] == pytest.approx((mn + 300 - (mn + mx) / 2) * 360 / 4096, abs=0.01)
    snap = ld.snapshot()
    assert snap["state"] == "LIVE" and snap["connected"] and snap["port"] == "SIM-LEADER"
    j = snap["joints"][1]
    assert j["raw"] == mn + 300 and j["mapped"] == j["pos"] and j["min"] == mn and j["max"] == mx
    assert snap["uncalibrated"] is False and snap["sim"] is True


def test_frame_age_and_none_when_not_live(rig):
    bus, ld, clock, run = rig
    run(0.05)
    clock.t += 0.4             # no reads for 0.4 s
    assert ld.frame()[1] == pytest.approx(0.4, abs=0.01)
    ld.set_calibrating(True)
    assert ld.state == "CALIBRATING" and ld.frame() is None
    run(0.05)                  # positions keep being read while calibrating
    assert ld.snapshot()["age_ms"] < 20
    ld.set_calibrating(False)
    assert ld.state == "LIVE" and ld.frame() is not None


def test_silent_servo_stale_then_fault_then_retry(rig):
    bus, ld, clock, run = rig
    run(0.05)
    events = ld.drain_events()
    bus.offline.add(3)
    run(0.04)
    assert ld.frame()[0][2] is None            # stale slot
    run(0.2)
    assert ld.state == "FAULT" and ld.frame() is None
    ev = ld.drain_events()
    assert len(ev) == 1 and ev[0]["kind"] == "leader" and ev[0]["data"]["connected"] is False
    run(3.0)                                   # retries every 2 s, no event per failed retry
    assert ld.state == "FAULT" and ld.drain_events() == []
    bus.offline.clear()
    run(2.1)
    assert ld.state == "LIVE"
    ev = ld.drain_events()
    assert ev and ev[-1]["data"]["connected"] is True
    assert_read_only(bus)
    del events


def test_serial_failure_faults_and_recovers(rig):
    bus, ld, clock, run = rig
    bus.fail = True
    run(0.05)
    assert ld.state == "FAULT" and "simulated" in ld.snapshot()["fault"]
    bus.fail = False
    run(2.1)
    assert ld.state == "LIVE"


def test_calibration_runs_on_leader_and_only_cal_writes(rig, tmp_path):
    bus, ld, clock, run = rig
    ld.set_calibrating(True)
    old = ld.run_exclusive(cal.read_calibration)
    backup = ld.run_exclusive(lambda b: cal.begin(b, tmp_path))
    ld.run_exclusive(cal.set_middle)
    assert ld.lim[1] == (0, 4095)
    acc = cal.new_sweep()
    for raw in (900, 3100):
        bus.push(2, raw)
        run(0.02)
        cal.sweep_update(acc, {j["id"]: j["raw"] for j in ld.snapshot()["joints"]})
    new = ld.run_exclusive(lambda b: cal.commit(b, acc, old, []))
    ld.set_calibrating(False)
    by = {c["id"]: c for c in new}
    assert (by[2]["range_min"], by[2]["range_max"]) == (900, 3100)
    assert ld.lim[1] == (900, 3100)
    ld.set_calibrating(True)
    ld.run_exclusive(lambda b: cal.revert(b, backup))
    ld.set_calibrating(False)
    assert ld.lim[1] == (SEED[2][1], SEED[2][2])
    assert_read_only(bus, allow_cal=True)
    assert bus.eeprom_violations == []
    # outside run_exclusive the calibration registers are refused again
    with pytest.raises(LeaderWriteRefused):
        ld._g.write(1, REG["Lock"][0], 0, 1)


def test_set_calibrating_requires_live():
    bus = SpyBus(realtime=False)
    bus.fail = True
    ld = Leader(bus, CONFIG, clock=Clock())
    with pytest.raises(ArmError):
        ld.connect()
    assert ld.state == "FAULT"
    with pytest.raises(ArmError):
        ld.set_calibrating(True)


def test_uncalibrated_flag():
    seed = {sid: (2048, 0, 4095, 0) for sid in range(1, 7)}
    bus = SpyBus(realtime=False, seed=seed)
    ld = Leader(bus, CONFIG, clock=Clock())
    ld.connect()
    assert ld.snapshot()["uncalibrated"] is True


def test_switch_bus_and_stop_write_nothing(rig):
    bus, ld, clock, run = rig
    other = SpyBus(port="SIM-B", realtime=False, seed=LEADER_SEED)
    ld.switch_bus(other)
    assert ld.port == "SIM-B" and ld.state == "LIVE" and not bus.is_open
    run(0.05)
    ld.stop()
    assert_read_only(bus)
    assert_read_only(other)


def test_threaded_leader_smoke():
    bus = SpyBus(port="SIM-LEADER", seed=LEADER_SEED, drift=True)
    ld = Leader(bus, CONFIG)
    ld.start()
    import time
    t0 = time.monotonic()
    while ld.state != "LIVE" and time.monotonic() - t0 < 2:
        time.sleep(0.02)
    time.sleep(0.6)
    fr = ld.frame()
    assert fr is not None and fr[1] < 0.05
    p0 = list(fr[0])
    time.sleep(0.5)
    p1 = ld.frame()[0]
    assert any(abs(a - b) > 0.5 for a, b in zip(p0, p1))      # the sim leader drifts
    ld.stop()
    assert_read_only(bus)


def test_sim_drift_and_push_pause():
    bus = SimBus(realtime=False, seed=LEADER_SEED, drift=True)
    bus.open()
    a = REG["Present_Position"][0]
    start = bus.read(1, a, 2)
    for _ in range(100):
        bus.step(0.02)
    moved = bus.read(1, a, 2)
    assert moved != start
    bus.push(1, 1000)
    for _ in range(100):           # 2 s < 3 s pause
        bus.step(0.02)
    assert bus.read(1, a, 2) == 1000
    for _ in range(100):
        bus.step(0.02)
    assert bus.read(1, a, 2) != 1000
    # drift=False (default) never moves a limp servo
    still = SimBus(realtime=False)
    still.open()
    p = still.read(1, a, 2)
    for _ in range(50):
        still.step(0.02)
    assert still.read(1, a, 2) == p
