"""Recorded movements as files, and TrackPlayer (PROTOCOL.md "Recorded movements")."""
import json

import pytest

from server import filesio
from server import tricks as tr

KF = [{"pose": [1, 2, 3, 4, 5], "grip": 50, "t": 1}]
CAL = [[1000, 3000, -5]] * 6


def rows(n=100, dt=0.02):
    return [[round(i * dt, 5), round(i % 500 * 0.37, 2), -40.1, 55.0, 10.02, 0.0, 8.5] for i in range(n)]


def rec(**kw):
    return {"kind": "recording", "id": "m1", "name": "Movement 1", "frames": rows(), "cal": CAL,
            "serial": "F1", **kw}


def test_round_trip_keeps_every_row(tmp_path):
    saved = tr.save_trick(tmp_path, rec(), tmp_path / "u")
    frames = {}
    got = tr.load_tricks(tmp_path, tmp_path / "u", frames)
    assert [t["id"] for t in got] == ["m1"]
    assert [list(r) for r in frames["m1"]] == rows() == [list(r) for r in saved["frames"]]
    assert got[0]["cal"] == CAL and got[0]["serial"] == "F1" and got[0]["builtin"] is False


def test_the_library_entry_is_small(tmp_path):
    big = rec(frames=rows(15000))
    tr.save_trick(tmp_path, big, tmp_path / "u")
    assert (tmp_path / "u" / "m1.json").stat().st_size < filesio.MAX_BYTES
    t = tr.load_tricks(tmp_path, tmp_path / "u")[0]
    assert "frames" not in t and t["duration"] == pytest.approx(299.98)
    assert 2 <= len(t["preview"]) <= 64 and len(json.dumps(t)) < 8000
    assert sum(k["t"] for k in t["preview"]) == pytest.approx(t["duration"], abs=0.1)
    assert t["preview"][-1]["pose"][0] == pytest.approx(rows(15000)[-1][1], abs=0.06)


@pytest.mark.parametrize("frames", [
    None, [], rows(1), rows(15001), [[0, 1, 2]], [[0, 0, 0, 0, 0, 0, 0], [0, 0, 0, 0, 0, 0, 0]],
    [[1, 0, 0, 0, 0, 0, 0], [2, 0, 0, 0, 0, 0, 0]], [[0, 0, 0, 0, 0, 0, 0], [400, 0, 0, 0, 0, 0, 0]],
    [[0, 0, 0, 0, 0, 0, 0], [1, 1e9, 0, 0, 0, 0, 0]], [[0, 0, 0, 0, 0, 0, 0], [1, "x", 0, 0, 0, 0, 0]],
    [[0, 0, 0, 0, 0, 0, 0], [1, float("nan"), 0, 0, 0, 0, 0]], [[0] * 7, None]])
def test_damaged_recordings_are_refused(tmp_path, frames):
    with pytest.raises(ValueError):
        tr.validate_trick(rec(frames=frames))
    p = tmp_path / "in.json"
    p.write_text(json.dumps(rec(frames=frames)), encoding="utf-8")
    with pytest.raises(ValueError) as e:
        filesio.read_trick(p)
    assert str(e.value)


def test_export_then_import_is_identical(tmp_path):
    full = tr.validate_trick(rec())
    tr.write_trick(tmp_path / "out.json", full)
    back = filesio.read_trick(tmp_path / "out.json")
    assert back["frames"] == full["frames"] and back["name"] == "Movement 1"


def test_library_list_order_and_changes():
    lib = [{"id": "home", "name": "Home", "builtin": True}]
    for i, n in (("b", "Beta"), ("a", "alpha")):
        lib = tr.with_trick(lib, {"id": i, "name": n, "builtin": False})
    assert [t["id"] for t in lib] == ["home", "a", "b"]
    lib = tr.with_trick(lib, {"id": "a", "name": "Zeta", "builtin": False})
    assert [t["id"] for t in lib] == ["home", "b", "a"]
    assert [t["id"] for t in tr.without_trick(lib, "b")] == ["home", "a"]


def test_next_movement_name():
    lib = [{"name": n} for n in ("Movement 2", "Movement 9 slow", "Wave", "Movement 4")]
    assert tr.next_movement_name(lib) == "Movement 5"
    assert tr.next_movement_name([]) == "Movement 1"


# ------------------------------------------------------------------------------ TrackPlayer
LIMITS = {"max_dps": 270, "max_grip_pps": 100, "lead_in_dps": 150}


def play(p, dt=0.02, secs=60):
    out = []
    for _ in range(int(secs / dt)):
        pose, prog = p.sample(dt)
        if pose is None:
            break
        out.append((p.phase, pose, prog))
    return out


def test_track_player_moves_to_the_start_settles_and_repeats_each_row():
    r = [tuple(x) for x in rows()]
    out = play(tr.TrackPlayer(r, [40, 0, 0, 0, 0, 60], 100, **LIMITS))
    phases = [p for p, _, _ in out]
    assert phases == sorted(phases, key=["lead", "settle", "track"].index)
    assert phases.count("settle") * 0.02 == pytest.approx(0.3, abs=0.03)
    lead = [p for ph, p, _ in out if ph == "lead"]
    assert all(abs(b[0] - a[0]) <= 150 * 1.6 * 0.02 for a, b in zip(lead, lead[1:]))
    track = [p for ph, p, _ in out if ph == "track"]
    assert len(track) == len(r) - 1                              # row 0 was the settled pose
    for got, want in zip(track, r[1:]):
        assert got == pytest.approx(want[1:], abs=1e-6)
    assert out[-1][2] == 1.0


@pytest.mark.parametrize("dt", [0.015625, 0.02, 0.031])
def test_track_keeps_its_time_whatever_the_cycle(dt):
    r = [tuple(x) for x in rows(200)]
    track = [p for ph, p, _ in play(tr.TrackPlayer(r, list(r[0][1:]), 10, **LIMITS), dt)
             if ph == "track"]
    assert len(track) * dt == pytest.approx(r[-1][0], abs=dt)
    for i, p in enumerate(track[:-1]):
        assert p[0] == pytest.approx((i + 1) * dt / 0.02 * 0.37, abs=0.02)
    assert track[-1] == pytest.approx(r[-1][1:])


def test_repeat_holds_the_end_goes_back_and_runs_the_same_again():
    r = [tuple(x) for x in rows(50)]
    p = tr.TrackPlayer(r, list(r[0][1:]), 100, loop=True, **LIMITS)
    out = play(p, secs=12)
    starts = [i for i in range(1, len(out)) if out[i][0] == "track" and out[i - 1][0] != "track"]
    assert len(starts) >= 3
    runs = [[q for _, q, _ in out[s:s + 49]] for s in starts[:3]]
    assert runs[0] == runs[1] == runs[2]
    after = out[starts[0] + 49: starts[0] + 49 + 14]
    assert all(ph == "end" and q == pytest.approx(r[-1][1:]) for ph, q, _ in after)
