"""Record a movement on a (simulated) arm and repeat it exactly (PROTOCOL.md "Recorded movements")."""
import pytest

from server import recorder
from server import tricks as tr
from server.arm import Arm, ArmError
from server.feetech import REG
from server.tests.test_teleop import CONFIG, lraw, make_rig

GOAL = REG["Goal_Position"][0]


class Rig:
    def __init__(self, cfg=None):
        self.fbus, self.lbus, self.arm, self.ld, self.clock, self._run, self.st = make_rig(cfg)
        self.goals = []                  # goal_sent of every cycle
        self.raws = []                   # and what the motors read

    def run(self, secs, dt=0.02, until=None):
        for _ in range(int(round(secs / dt))):
            self._run(dt, dt)
            self.goals.append(list(self.arm.goal_sent))
            self.raws.append(list(self.arm.raw))
            if until and until():
                return True
        return False

    def ready(self, pose=(0, -15, 15, 0, 0, 40)):
        self.arm.arm()
        self.arm.set_target(list(pose))
        self.run(4)
        assert self.arm.state == "HOLDING"
        return self

    def phase(self):
        return (self.arm.snapshot()["rec"] or {}).get("phase")

    def stop(self, tmp_path, name="m"):
        """Stop, and send the take through a file like the app does."""
        self.arm.rec_stop()
        (take,) = self.arm.takes()
        self.arm.take_done(take)
        tr.save_trick(tmp_path, {"kind": "recording", "id": name, "frames": take.rows(),
                                 "cal": take.cal}, tmp_path / "u")
        frames = {}
        tr.load_tricks(tmp_path, tmp_path / "u", frames)
        return take, frames[name]

    def raw_rows(self, rows):
        return [[round(self.arm.clamp_raw(k, self.arm.to_raw(k, v))) for k, v in enumerate(r[1:])]
                for r in rows]

    def replay(self, rows, loop=False):
        """Play, and return the goals sent while it repeats the rows (first row included)."""
        self.arm.play_recording(rows, "m", loop=loop)
        assert self.run(20, until=lambda: self.arm.player is None or self.arm.player.phase == "track")
        at = len(self.goals) - 2         # the settled first row, then row 1
        self.run(rows[-1][0] + 0.2, until=lambda: self.arm.player is None)
        return self.goals[at:at + len(rows)]


@pytest.fixture
def rig():
    return Rig()


# ------------------------------------------------------------------------------ what moves the arm
def slider(r):
    for i in range(30):                              # a drag: a new target every 50 ms
        r.arm.set_target([i * 1.5, None, None, None, None, None])
        r.run(0.06)
    r.arm.set_target([None, None, None, None, None, 5])
    r.run(1.5)


def ik(r):
    for i in range(25):
        r.arm.set_target([i, -15 - i, 15 + 1.3 * i, -i * 0.7, None, None])
        r.run(0.06)
    r.run(0.5)


def jog(r):
    for v in ([0.5, 0, -0.3, 0, 0, 0], [0, 0, 0, 1, 0.2, -1]):
        for _ in range(8):
            r.arm.jog(v)
            r.run(0.1)
    r.arm.jog([0] * 6)
    r.run(0.3)


def leader(r):
    r.arm.teleop_start(r.ld)
    r.run(6, until=lambda: r.arm.tele_phase == "follow")
    r.run(1)
    at = r.ld.frame()[0][0]
    for i in range(60):                              # a hand sweeping the leader
        r.lbus.push(1, lraw(r.ld, 0, at + i * 0.6))
        r.run(0.02)
    r.arm.teleop_stop()
    r.run(0.2)


@pytest.mark.parametrize("drive", [slider, ik, jog, leader])
@pytest.mark.parametrize("speed", [40, 100])
def test_a_recorded_movement_is_repeated_tick_for_tick(rig, tmp_path, drive, speed):
    rig.ready()
    rig.arm.set_speed(speed)
    rig.arm.rec_start()
    rig.run(1.0)
    assert rig.phase() == "waiting"
    drive(rig)
    assert rig.phase() == "recording"
    take, rows = rig.stop(tmp_path)
    sent = rig.goals[-len(rows):]                    # what the motors were really told
    assert rig.raw_rows(rows) == sent
    assert len({tuple(g) for g in sent}) > 20
    # from somewhere else, with the Speed slider low: the same goals in the same cycles
    rig.arm.set_target([-40, 10, -10, 20, 30, 90])
    rig.run(5)
    rig.arm.set_speed(30)
    assert rig.replay(rows) == sent
    assert rig.arm.state == "HOLDING"


def test_the_start_is_kept_when_the_arm_was_limp(rig, tmp_path):
    rig.ready()
    rig.arm.relax()
    rig.run(0.5)
    rig.arm.rec_start()
    rig.run(1)
    assert rig.phase() == "waiting" and not rig.arm.torque_on     # Record powers nothing
    was = rig.arm.pose()[0]
    rig.arm.set_target([was + 30, None, None, None, None, None])  # the first drag arms it
    rig.run(1.5)
    _, rows = rig.stop(tmp_path)
    assert rows[0][1] == pytest.approx(was, abs=0.2)
    steps = [b[1] - a[1] for a, b in zip(rows, rows[1:])]
    assert max(steps) <= CONFIG["max_joint_speed_dps"] * 0.02 + 0.1


def test_pushing_a_relaxed_arm_is_not_recorded(rig):
    rig.ready()
    rig.arm.relax()
    rig.arm.rec_start()
    for _ in range(50):
        rig.fbus.push(1, rig.arm.raw[0] + 10)
        rig.run(0.02)
    assert rig.phase() == "waiting"


def by_hand(rig, k=0, dps=40, secs=1.0):
    """Move joint k of the limp arm by hand: what the motors read is what is recorded."""
    v = dps * 4096 / 360 * 0.02
    for _ in range(round(secs / 0.02)):
        rig.fbus.push(k + 1, round(rig.arm.raw[k] + v))
        rig.run(0.02)


def test_moving_the_limp_arm_by_hand_in_teach_is_recorded_and_repeated(rig, tmp_path):
    rig.ready()
    rig.arm.teach_start()
    rig.arm.rec_start()
    rig.run(1)
    assert rig.phase() == "waiting"
    by_hand(rig, 0, 40, 1.0)
    by_hand(rig, 2, -30, 0.8)
    rig.run(0.5)
    assert rig.phase() == "recording" and rig.arm.state == "TEACH"
    raws = [list(r) for r in rig.raws[-len(rig.goals):]]
    take, rows = rig.stop(tmp_path)
    assert rig.arm.state == "TEACH"                     # Stop does not power the arm
    want = rig.raw_rows(rows)
    assert want == [[round(rig.arm.clamp_raw(k, v)) for k, v in enumerate(r)] for r in raws[-len(rows):]]
    assert want[-1][0] - want[0][0] > 400
    rig.arm.arm()
    rig.run(1)
    assert rig.replay(rows) == want


def test_teach_and_arming_do_not_end_a_take_relax_does(rig):
    rig.ready()
    rig.arm.rec_start()
    rig.arm.set_target([30, None, None, None, None, None])
    rig.run(0.5)
    rig.arm.teach_start()                               # Move by hand: the take goes on
    by_hand(rig, 0, 30, 0.5)
    rig.arm.set_target([0, None, None, None, None, None])   # a slider arms it again
    rig.run(1)
    assert rig.phase() == "recording" and rig.arm.takes() == []
    rig.arm.relax()
    rig.run(0.1)
    (take,) = rig.arm.takes()
    assert take.reason == "relax"


def test_arming_does_not_start_it(rig):
    """The simulated arm starts folded, outside its range: arming eases the joints back in."""
    rig.run(0.1)
    rig.arm.rec_start()
    rig.arm.arm()
    assert any(rig.arm._easing)
    rig.run(5)
    assert rig.phase() == "waiting"


def test_leader_catch_up_is_not_recorded(rig):
    rig.ready((60, -15, 15, 0, 0, 40))
    rig.arm.rec_start()
    rig.arm.teleop_start(rig.ld)
    while rig.arm.tele_phase == "catchup":
        rig.run(0.02)
        assert rig.phase() == "waiting"
    rig.run(2)
    assert rig.phase() == "waiting"                  # nor the arm settling after it
    rig.lbus.push(1, lraw(rig.ld, 0, rig.ld.frame()[0][0] + 20))
    rig.run(0.5)
    assert rig.phase() == "recording"


def test_home_pressed_first_sets_the_start_pose(rig):
    rig.ready((60, -15, 15, 0, 0, 40))
    rig.arm.rec_start()
    rig.arm.play([{"pose": [0, 0, 0, 0, 0], "grip": 30, "t": 1}], "home")
    rig.run(4)
    assert rig.arm.state == "HOLDING" and rig.phase() == "waiting"
    rig.arm.set_target([10, None, None, None, None, None])
    rig.run(0.5)
    assert rig.phase() == "recording"


def test_the_source_may_change_during_a_take(rig, tmp_path):
    rig.ready()
    rig.arm.rec_start()
    slider(rig)
    jog(rig)
    rig.arm.play([{"pose": [0, 0, 0, 0, 0], "grip": 30, "t": 1}], "home")
    rig.run(3)
    _, rows = rig.stop(tmp_path)
    sent = rig.goals[-len(rows):]
    assert rig.raw_rows(rows) == sent and rig.replay(rows) == sent


# ------------------------------------------------------------------------------ playback
def test_grip_below_the_trick_floor_is_repeated(rig, tmp_path):
    rig.ready()
    rig.arm.rec_start()
    rig.arm.set_target([None] * 5 + [5])
    rig.run(1.5)
    _, rows = rig.stop(tmp_path)
    assert rows[-1][6] == pytest.approx(5, abs=0.2)
    rig.arm.set_target([None] * 5 + [60])
    rig.run(2)
    rig.replay(rows)
    assert rig.arm.to_user(5, rig.arm.cmd[5]) == pytest.approx(5, abs=0.2)
    rig.arm.play([{"pose": None, "grip": 0, "t": 0.5}], "t")      # ordinary tricks keep the floor
    rig.run(3)
    assert rig.arm.to_user(5, rig.arm.cmd[5]) == pytest.approx(CONFIG["gripper_min_pct_tricks"], abs=0.2)


def test_repeat_is_the_same_every_round_until_stopped(rig, tmp_path):
    rig.ready()
    rig.arm.rec_start()
    ik(rig)
    _, rows = rig.stop(tmp_path)
    sent = rig.goals[-len(rows):]
    rig.arm.play_recording(rows, "m", loop=True)
    for _ in range(3):
        assert rig.run(20, until=lambda: rig.arm.player.phase == "track")
        at = len(rig.goals) - 2
        assert rig.run(20, until=lambda: rig.arm.player.phase == "end")
        assert rig.goals[at:at + len(rows)] == sent
    assert rig.arm.snapshot()["playing"]["loop"] is True
    rig.arm.stop_play()
    rig.run(1)
    assert rig.arm.state == "HOLDING" and rig.arm.player is None


def test_lowering_the_speed_slows_the_move_to_the_start(rig, tmp_path):
    rig.ready()
    rig.arm.rec_start()
    ik(rig)
    _, rows = rig.stop(tmp_path)
    sent = rig.goals[-len(rows):]
    rig.arm.set_target([-90, None, None, None, None, None])
    rig.run(3)
    rig.arm.play_recording(rows, "m")
    rig.run(0.3)
    rig.arm.set_speed(10)
    at = len(rig.goals)
    assert rig.run(60, until=lambda: rig.arm.player.phase == "track")
    lead = [g[0] for g in rig.goals[at:]]
    top = CONFIG["max_joint_speed_dps"] * 4096 / 360 * 0.1 * 0.02 * 1.1 + 1
    assert max(abs(b - a) for a, b in zip(lead, lead[1:])) <= top
    at = len(rig.goals) - 2
    rig.run(rows[-1][0] + 0.2)
    assert rig.goals[at:at + len(rows)] == sent


@pytest.mark.parametrize("phase", ["lead", "settle", "track", "end"])
def test_freeze_stops_a_replay_in_every_phase(rig, tmp_path, phase):
    rig.ready()
    rig.arm.rec_start()
    ik(rig)
    _, rows = rig.stop(tmp_path)
    rig.arm.play_recording(rows, "m", loop=True)
    assert rig.run(20, until=lambda: rig.arm.player.phase == phase)
    rig.arm.freeze()
    assert rig.arm.state == "HOLDING" and rig.arm.player is None
    at = len(rig.goals)
    rig.run(2)
    assert all(g == rig.goals[at] for g in rig.goals[at:])


def test_limits_still_hold_for_a_movement_made_elsewhere(rig):
    """Jumps and poses outside this arm's range: clamped, and never faster than the top speed."""
    rig.ready()
    rows = [(0.0, 0, 0, 0, 0, 0, 50)] + [
        (round(0.02 * i, 5), 300 if i % 40 < 20 else -300, 300, -300, 200, 0, 100 * (i % 2))
        for i in range(1, 200)]
    at = len(rig.goals)
    start = len(rig.fbus.write_log)
    rig.arm.play_recording([tuple(float(v) for v in r) for r in rows], "m")
    rig.run(12)
    for sid, addr, val, _ in rig.fbus.write_log[start:]:
        if addr == GOAL:
            lo, hi = rig.arm.soft_range(sid - 1)
            assert lo <= val <= hi
    for a, b in zip(rig.goals[at:], rig.goals[at + 1:]):
        for k in range(6):
            assert abs(b[k] - a[k]) <= rig.arm.max_rate(k) * 0.02 * 1.1 + 1


def test_a_coarse_or_uneven_loop_keeps_time_and_limits(rig, tmp_path):
    rig.ready()
    rig.arm.rec_start()
    ik(rig)
    _, rows = rig.stop(tmp_path)
    rig.arm.play_recording(rows, "m")
    rig.run(20, until=lambda: rig.arm.player.phase == "track")
    t0, i = rig.clock.t, 0
    while rig.arm.player is not None:
        prev = list(rig.arm.goal_sent)
        dt = (0.015625, 0.03125, 0.02)[i % 3]
        rig.run(dt, dt)
        assert all(abs(b - a) <= rig.arm.max_rate(k) * dt * 1.1 + 1
                   for k, (a, b) in enumerate(zip(prev, rig.arm.goal_sent)))
        i += 1
    assert rig.clock.t - t0 == pytest.approx(rows[-1][0], abs=0.07)
    assert rig.goals[-1] == rig.raw_rows(rows)[-1]


# ------------------------------------------------------------------------------ what ends a take
def moving(rig):
    rig.ready()
    rig.arm.rec_start()
    rig.arm.set_target([80, None, None, None, None, None])
    rig.run(0.24)
    assert rig.phase() == "recording" and rig.arm.state == "MOVING"


@pytest.mark.parametrize("what,reason", [
    ("freeze", "freeze"), ("relax", "relax"), ("detach", "lost"),
    ("reconnect", "lost"), ("calibrate", "relax"), ("unplug", "lost"), ("sleep", "sleep"),
    ("shutdown", "freeze"), ("setup", "lost")])
def test_interrupted_takes_are_kept(rig, what, reason):
    moving(rig)
    sent = list(rig.goals[-1])
    if what == "calibrate":
        rig.arm.set_calibrating(True)
    elif what == "unplug":
        rig.fbus.sync_read_bytes = lambda *a: (_ for _ in ()).throw(OSError("gone"))
    elif what == "sleep":
        rig.clock.t += 30
    elif what == "shutdown":
        rig.arm.stop()
    elif what == "setup":
        rig.arm.enter_motor_setup()
    else:
        getattr(rig.arm, what)()
    if what != "shutdown":
        rig.arm.tick()
    assert rig.arm.rec is None
    (take,) = rig.arm.takes()
    assert take.reason == reason and len(take.rows()) > 10
    last = take.rows()[-1]
    fresh = Rig().arm                                # same limits; the arm may have lost its own
    assert [round(fresh.to_raw(k, v)) for k, v in enumerate(last[1:])] == sent
    assert take.cal == [[*fresh.lim[k], fresh.offset[k]] for k in range(6)]


def test_waiting_is_cancelled_by_freeze_but_not_by_relax(rig):
    rig.ready()
    rig.arm.rec_start()
    rig.arm.relax()
    rig.run(0.1)
    assert rig.phase() == "waiting"
    rig.arm.freeze()
    rig.run(0.1)
    assert rig.arm.rec is None and rig.arm.takes() == []


def test_stop_while_waiting_saves_nothing(rig):
    rig.ready()
    assert rig.arm.rec_start() == {"phase": "waiting"}
    assert rig.arm.rec_stop() == {"saving": False}
    assert rig.arm.rec_stop() == {"saving": False}
    assert rig.arm.takes() == []


def test_cancelling_only_a_waiting_one_leaves_a_take_alone(rig):
    moving(rig)
    assert rig.arm.rec_start() == {"phase": "recording"}             # pressed twice: no restart
    assert rig.arm.rec_stop(only_waiting=True) == {"saving": False}
    assert rig.phase() == "recording"
    assert rig.arm.rec_stop()["saving"] is True


def test_a_lost_jog_does_not_end_the_take(rig):
    rig.ready()
    rig.arm.rec_start()
    rig.arm.jog([1, 0, 0, 0, 0, 0])
    rig.run(1)                                       # no more jog messages: the watchdog stops it
    assert rig.arm.state == "HOLDING" and rig.phase() == "recording"


def test_a_full_take_ends_by_itself(rig, monkeypatch):
    monkeypatch.setattr(recorder, "MAX_FRAMES", 50)
    rig.ready()
    rig.arm.rec_start()
    rig.arm.set_target([80, None, None, None, None, None])
    rig.run(2)
    (take,) = rig.arm.takes()
    assert take.reason == "full" and len(take.rows()) == 50 and rig.arm.rec is None


def test_refused_when_the_arm_cannot_move(rig):
    rig.arm.set_calibrating(True)
    with pytest.raises(ArmError):
        rig.arm.rec_start()
    rig.arm.set_calibrating(False)
    rig.arm.block_motion("Click ARM")
    with pytest.raises(ArmError, match="Click ARM"):
        rig.arm.rec_start()
    rig.arm.block_motion(None)
    rig.ready()
    rig.arm.play([{"pose": [0, 0, 0, 0, 0], "grip": 30, "t": 1}], "home")
    with pytest.raises(ArmError, match="Stop the movement"):
        rig.arm.rec_start()
    rig.arm.detach()
    with pytest.raises(ArmError, match="Plug in"):
        rig.arm.rec_start()


def test_recording_never_writes_to_the_leader(rig):
    n = len(rig.lbus.write_log)
    rig.ready()
    rig.arm.rec_start()
    leader(rig)
    rig.arm.rec_stop()
    assert rig.lbus.write_log[n:] == []


@pytest.mark.parametrize("dps", [30, 90])
def test_arming_while_the_limp_arm_is_pushed_does_not_start_it(rig, dps):
    rig.ready()
    rig.arm.relax()
    rig.arm.rec_start()
    for _ in range(20):
        rig.fbus.push(1, round(rig.arm.raw[0] + dps * 4096 / 360 * 0.02))
        rig.run(0.02)
    rig.fbus.push(1, round(rig.arm.raw[0] + dps * 4096 / 360 * 0.02))
    rig.arm.arm()
    rig.run(1)
    assert rig.phase() == "waiting"


def test_turning_the_limp_wrist_past_its_end_is_not_a_full_turn_back(rig, tmp_path):
    """Wrist roll turns all the way round; its reading wraps at 4095 -> 0. By hand it can go past
    its soft range: the take stops at the limit, it never jumps to the other end."""
    rig.ready()
    rig.arm.teach_start()
    rig.arm.rec_start()
    for _ in range(120):                                   # 225 degrees, over the seam
        rig.fbus.push(5, (rig.arm.raw[4] + 21) % 4096)
        rig.run(0.02)
    for _ in range(40):                                    # and a little way back
        rig.fbus.push(5, (rig.arm.raw[4] - 21) % 4096)
        rig.run(0.02)
    _, rows = rig.stop(tmp_path)
    steps = [abs(b[5] - a[5]) for a, b in zip(rows, rows[1:])]
    assert max(steps) <= CONFIG["max_joint_speed_dps"] * 0.02 + 0.1
    lo, hi = (rig.arm.to_user(4, v) for v in rig.arm.soft_range(4))
    assert max(r[5] for r in rows) == pytest.approx(hi, abs=0.1)


def test_letting_go_of_a_holding_arm_does_not_start_a_take(rig):
    """Holding, the goals are where the motors are told to be; limp, where the arm is. The
    difference (a loaded joint lags its goal) is no movement, nor is the arm settling."""
    rig.ready()
    rig.fbus.speed_override[2] = 0                         # a loaded shoulder: it lags its goal
    rig.arm.set_target([None, rig.arm.pose()[1] + 4, None, None, None, None])
    rig.run(1)
    assert rig.arm.goal_sent[1] - rig.arm.raw[1] >= 40
    rig.arm.rec_start()
    rig.run(0.3)
    rig.fbus.speed_override.pop(2)
    rig.arm.teach_start()
    for _ in range(10):
        rig.fbus.push(2, rig.arm.raw[1] - 1)               # it sinks a little
        rig.run(0.02)
    assert rig.phase() == "waiting"
