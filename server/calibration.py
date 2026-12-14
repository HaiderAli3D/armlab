"""Calibration read / backup / export and the re-calibration wizard steps.

Every function takes a ``bus`` (FeetechBus or SimBus). Callers must run them on the
controller thread via ``arm.run_exclusive(lambda bus: ...)`` (safety invariant 6).

EEPROM write sequence (PROTOCOL.md): Torque_Enable=0 first, Lock=0, write, Lock=1.
Torque_Enable is only ever written 0 here.

Units: Homing_Offset is sign-magnitude with the sign in bit 11; the servo reports
Present_Position = actual - Homing_Offset. LeRobot computes offset = p - 2047 with the
offset zeroed, which makes the current (middle) pose read ~2047.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path

from server.feetech import REG, decode_sm, encode_sm

IDS = [1, 2, 3, 4, 5, 6]
NAMES = ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"]
FULL_TURN_IDS = {5}          # wrist_roll: range fixed to 0..4095
RES_MAX = 4095
HALF_TURN = 2047             # LeRobot: int(4095 / 2)
OFFSET_BIT = 11
MAX_OFFSET = 2047            # magnitude limit of an 11-bit sign-magnitude field
MIN_SPAN = 100               # ticks; anything smaller means the joint wasn't swept


class CalibrationError(RuntimeError):
    pass


# --------------------------------------------------------------------------- low-level helpers

def _rd(bus, sid: int, name: str):
    addr, size = REG[name]
    return bus.read(sid, addr, size)


def _wr(bus, sid: int, name: str, value: int) -> bool:
    """Write a register; True if the servo acknowledged (the bus already retries)."""
    addr, size = REG[name]
    return bool(bus.write(sid, addr, int(value), size))


def _wr_checked(bus, sid: int, name: str, value: int) -> None:
    if not _wr(bus, sid, name, value):
        raise CalibrationError(f"servo {sid}: no reply writing {name} (check the cable)")


def _read_required(bus, sid: int, name: str, retries: int = 3) -> int:
    for _ in range(retries):
        v = _rd(bus, sid, name)
        if v is not None:
            return int(v)
    raise CalibrationError(f"servo {sid}: no reply reading {name}")


def _torque_off(bus, ids=IDS):
    for sid in ids:
        _wr(bus, sid, "Torque_Enable", 0)


def _eeprom_write(bus, writes: dict[int, list[tuple[str, int]]], strict: bool = True) -> list[str]:
    """Torque off, unlock, perform writes, re-lock, for each servo in ``writes``.

    Every write must be acknowledged (the bus already retries) and every written register is
    read back afterwards: an EEPROM write that lands while Lock=1 still shows up in RAM but is
    lost at power-off, so a missed unlock is checked explicitly too.

    strict=True: raises CalibrationError on the first problem.
    strict=False (the one-shot calibration commit): a problem on one servo is logged and
    returned as a warning string, the remaining servos are still written. Returns warnings.
    """
    warnings: list[str] = []
    for sid, items in writes.items():
        try:
            _wr_checked(bus, sid, "Torque_Enable", 0)
            _wr_checked(bus, sid, "Lock", 0)
            if _read_required(bus, sid, "Lock") != 0:
                raise CalibrationError(f"servo {sid}: could not unlock its EEPROM")
            for name, value in items:
                _wr_checked(bus, sid, name, value)
            _wr_checked(bus, sid, "Lock", 1)
            for name, value in items:
                got = _read_required(bus, sid, name)
                if got != int(value):
                    raise CalibrationError(f"servo {sid}: {name} reads {got}, expected {int(value)}")
        except CalibrationError as e:
            if strict:
                raise
            _wr(bus, sid, "Lock", 1)          # best effort: never leave EEPROM unlocked
            print(f"[armlab] calibration warning: {e}")
            warnings.append(str(e))
    return warnings


def _present_positions(bus) -> dict[int, int]:
    addr, size = REG["Present_Position"]
    raw = bus.sync_read(IDS, addr, size) or {}
    out = {}
    for sid, v in raw.items():
        # Present_Position is sign-magnitude bit 15; in practice always positive 0..4095.
        out[sid] = decode_sm(int(v), 15)
    return out


# --------------------------------------------------------------------------- read / backup / export

def read_calibration(bus) -> list[dict]:
    """Read offset and limits from every servo.

    Returns one dict per joint: id, name, homing_offset (signed ticks), range_min, range_max,
    drive_mode (always 0), full_turn, plus short aliases offset/min/max that match the
    state-frame field names.
    """
    cal = []
    for sid, name in zip(IDS, NAMES):
        off = decode_sm(_read_required(bus, sid, "Homing_Offset"), OFFSET_BIT)
        mn = _read_required(bus, sid, "Min_Position_Limit")
        mx = _read_required(bus, sid, "Max_Position_Limit")
        cal.append({
            "id": sid, "name": name, "homing_offset": off, "range_min": mn, "range_max": mx,
            "drive_mode": 0, "full_turn": sid in FULL_TURN_IDS,
            "offset": off, "min": mn, "max": mx,
        })
    return cal


def _norm_serial(s) -> str | None:
    if s is None:
        return None
    s = str(s).strip().upper()
    return s or None


def backup_serial(path) -> str | None:
    """The board USB serial a backup was taken from (None for untagged / unreadable files)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return _norm_serial(data.get("usb_serial")) if isinstance(data, dict) else None


def backup(bus, directory, usb_serial: str | None = None) -> str:
    """Save the current calibration to ``<dir>/backup-<YYYYmmdd-HHMMSS>.json``. Returns the path.
    ``usb_serial`` tags the backup with the board it came from, so a revert after Swap arms
    never writes one arm's offsets/limits into the other arm (see ``latest_backup``)."""
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    cal = read_calibration(bus)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = d / f"backup-{stamp}.json"
    n = 1
    while path.exists():  # two backups in the same second
        path = d / f"backup-{stamp}-{n}.json"
        n += 1
    data = {"created": stamp, "calibration": cal}
    if _norm_serial(usb_serial):
        data["usb_serial"] = _norm_serial(usb_serial)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return str(path)


def to_lerobot(cal: list[dict]) -> dict:
    """LeRobot so101_follower calibration dict."""
    return {
        c["name"]: {
            "id": int(c["id"]), "drive_mode": 0, "homing_offset": int(c["homing_offset"]),
            "range_min": int(c["range_min"]), "range_max": int(c["range_max"]),
        }
        for c in cal
    }


def export_lerobot(cal: list[dict], path) -> dict:
    """Write the LeRobot JSON to ``path`` and return the dict."""
    data = to_lerobot(cal)
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=4), encoding="utf-8")
    return data


def _backups(directory) -> list[Path]:
    return list(Path(directory).glob("backup-*.json")) if directory else []


def latest_backup(directory, usb_serial: str | None = None, also=()) -> str | None:
    """Newest backup to revert to.

    Without ``usb_serial``: the newest backup in ``directory`` (legacy behaviour, also used for
    the simulator). With it: the newest backup tagged with that serial in ``directory`` or any
    of ``also`` (the other arm's folder: after Swap arms a board's backups sit in the other
    role's folder); failing that, the newest UNTAGGED backup in ``directory``. A backup tagged
    with a different serial is never returned."""
    key = lambda f: f.stat().st_mtime  # noqa: E731
    want = _norm_serial(usb_serial)
    if want is None:
        files = sorted(_backups(directory), key=key)
        return str(files[-1]) if files else None
    seen, tagged = set(), []
    for d in (directory, *also):
        for f in _backups(d):
            if f.resolve() in seen:
                continue
            seen.add(f.resolve())
            if backup_serial(f) == want:
                tagged.append(f)
    if tagged:
        return str(max(tagged, key=key))
    untagged = [f for f in _backups(directory) if backup_serial(f) is None]
    return str(max(untagged, key=key)) if untagged else None


def tag_untagged_backups(directory, usb_serial: str | None) -> int:
    """Stamp untagged backups in ``directory`` with ``usb_serial`` (keeping their mtime).
    Called by swap_arms before the roles change, while it is still known which board those
    legacy backups came from. Returns how many files were tagged."""
    want = _norm_serial(usb_serial)
    if want is None:
        return 0
    n = 0
    for f in _backups(directory):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, list):
            data = {"calibration": data}
        if not isinstance(data, dict) or _norm_serial(data.get("usb_serial")):
            continue
        st = f.stat()
        data["usb_serial"] = want
        try:
            f.write_text(json.dumps(data, indent=2), encoding="utf-8")
            os.utime(f, (st.st_atime, st.st_mtime))
            n += 1
        except OSError:
            pass
    return n


# --------------------------------------------------------------------------- wizard

def begin(bus, directory, usb_serial: str | None = None, skip=()) -> str:
    """Wizard step 1: back up, torque off, unlock. Returns the backup path. ``skip``: servos
    left as they are through the whole wizard (a gripped gripper, PROTOCOL.md "Grip"): no
    torque change, no EEPROM write; they keep their calibration."""
    path = backup(bus, directory, usb_serial)
    for sid in _ids(skip):
        _wr_checked(bus, sid, "Torque_Enable", 0)
        _wr_checked(bus, sid, "Lock", 0)
    return path


def _ids(skip=()) -> list[int]:
    return [sid for sid in IDS if sid not in skip]


def set_middle(bus, skip=()) -> list[dict]:
    """Wizard step 2 (arm held by hand in the middle pose).

    For every joint (wrist_roll included): clear Homing_Offset and open the limits to 0..4095
    so Present_Position is the raw encoder reading p, then write offset = p - 2047
    (clamped to +-2047, sign-magnitude bit 11). Afterwards every joint reads ~2047.
    Returns [{id, raw, offset}] (not for the ``skip`` servos, see begin()).
    """
    ids = _ids(skip)
    _eeprom_write(bus, {sid: [("Homing_Offset", 0), ("Min_Position_Limit", 0),
                              ("Max_Position_Limit", RES_MAX)] for sid in ids})
    time.sleep(0.05)  # let the next position sample reflect the cleared offset
    pos = _present_positions(bus)
    missing = [sid for sid in ids if sid not in pos]
    if missing:
        raise CalibrationError(f"no position from servo(s) {missing}")
    result, writes = [], {}
    for sid in ids:
        p = pos[sid]
        off = max(-MAX_OFFSET, min(MAX_OFFSET, p - HALF_TURN))
        writes[sid] = [("Homing_Offset", encode_sm(off, OFFSET_BIT))]
        result.append({"id": sid, "raw": p, "offset": off})
    _eeprom_write(bus, writes)
    return result


def new_sweep() -> dict:
    """Accumulator for sweep_sample: per-joint min/max raw ticks (index = id-1)."""
    return {"min": [None] * 6, "max": [None] * 6, "samples": 0}


def sweep_update(acc: dict, positions: dict[int, int]) -> dict:
    """Fold one set of present positions {id: raw} into the sweep accumulator."""
    for sid, p in positions.items():
        if p is None or sid not in IDS:
            continue
        i = sid - 1
        if sid in FULL_TURN_IDS:
            acc["min"][i], acc["max"][i] = 0, RES_MAX
            continue
        acc["min"][i] = p if acc["min"][i] is None else min(acc["min"][i], p)
        acc["max"][i] = p if acc["max"][i] is None else max(acc["max"][i], p)
    acc["samples"] = acc.get("samples", 0) + 1
    return acc


def sweep_sample(bus, acc: dict) -> dict:
    """Wizard step 3 (call repeatedly while people move each joint end to end)."""
    return sweep_update(acc, _present_positions(bus))


def validate_sweep(acc: dict, skip=()) -> list[str]:
    """Joints that were not swept (empty list = every joint moved). Informational only:
    commit() keeps the old limits for these joints."""
    problems = []
    for i, (sid, name) in enumerate(zip(IDS, NAMES)):
        if sid in FULL_TURN_IDS:
            continue
        if sid in skip:
            problems.append(f"{name}: kept (gripping)")
            continue
        mn, mx = acc["min"][i], acc["max"][i]
        if mn is None or mx is None:
            problems.append(f"{name}: no data")
        elif mx - mn < MIN_SPAN:
            problems.append(f"{name}: not swept ({mx - mn} ticks)")
    return problems


def _kept_range(old: dict | None, new_offset: int | None) -> tuple[int, int]:
    """Old limits of an unswept joint, moved into the new homing frame.

    Present = (actual - Homing_Offset) mod 4096, so the same physical end stops read
    old_limit + d (mod 4096) with d = old_offset - new_offset after set_middle changed the
    offset. If the shifted range now crosses the 0/4095 seam, the larger piece that still lies
    inside the old physical range is kept (never the old numbers in the wrong frame, which would
    point at different physical positions). Never returns min >= max.
    """
    if not old:
        return 0, RES_MAX
    omn = int(old.get("range_min", old.get("min", 0)))
    omx = int(old.get("range_max", old.get("max", RES_MAX)))
    if new_offset is None:                 # offset unknown: frame unchanged as far as we know
        return (omn, omx) if omx > omn else (0, RES_MAX)
    d = (int(old.get("homing_offset", old.get("offset", 0))) - int(new_offset)) % 4096
    if d > 2047:
        d -= 4096                          # smallest shift, -2048..2047
    mn, mx = omn + d, omx + d
    if mn < 0:
        mn += 4096
        mx += 4096
    elif mn > RES_MAX:
        mn -= 4096
        mx -= 4096
    if mx <= RES_MAX:
        pieces = [(mn, mx)]
    else:                                  # wraps across the seam: [mn..4095] + [0..mx-4096]
        pieces = [(min(mn, RES_MAX), RES_MAX), (0, mx - 4096)]
    mn, mx = max(pieces, key=lambda p: p[1] - p[0])
    return (mn, mx) if mx > mn else (0, RES_MAX)


def commit(bus, acc: dict, old: list[dict] | None = None, warnings: list[str] | None = None,
           skip=()) -> list[dict]:
    """Wizard step 4: write Min/Max limits, lock. Returns the new calibration read back.

    One shot, never refuses: a joint swept less than MIN_SPAN ticks keeps its ``old`` limits
    (from the backup, shifted into the new offset frame); wrist_roll is always 0..4095.
    A servo whose write/readback fails is skipped with a warning (appended to ``warnings``)
    instead of aborting the whole commit. ``skip``: see begin() (nothing written).
    """
    old_by_id = {int(c["id"]): c for c in (old or [])}
    new_offsets = {}
    for sid in _ids(skip):
        try:
            new_offsets[sid] = decode_sm(_read_required(bus, sid, "Homing_Offset"), OFFSET_BIT)
        except CalibrationError:
            new_offsets[sid] = None
    writes = {}
    for i, sid in enumerate(IDS):
        if sid in skip:
            continue
        mn, mx = acc["min"][i], acc["max"][i]
        if sid in FULL_TURN_IDS:
            mn, mx = 0, RES_MAX
        elif mn is None or mx is None or int(mx) - int(mn) < MIN_SPAN:
            mn, mx = _kept_range(old_by_id.get(sid), new_offsets[sid])
        writes[sid] = [("Min_Position_Limit", int(mn)), ("Max_Position_Limit", int(mx))]
    problems = _eeprom_write(bus, writes, strict=False)
    if warnings is not None:
        warnings.extend(problems)
    return read_calibration(bus)


def revert(bus, backup_path, skip=()) -> list[dict]:
    """Restore offsets and limits from a backup file. Returns the calibration read back.
    ``skip``: servos left as they are (a gripped gripper keeps its calibration)."""
    data = json.loads(Path(backup_path).read_text(encoding="utf-8"))
    cal = data["calibration"] if isinstance(data, dict) else data
    writes = {}
    for c in cal:
        sid = int(c["id"])
        if sid not in IDS or sid in skip:
            continue
        off = max(-MAX_OFFSET, min(MAX_OFFSET, int(c["homing_offset"])))
        writes[sid] = [("Homing_Offset", encode_sm(off, OFFSET_BIT)),
                       ("Min_Position_Limit", int(c["range_min"])),
                       ("Max_Position_Limit", int(c["range_max"]))]
    _eeprom_write(bus, writes)
    return read_calibration(bus)


def finish_unlocked(bus, skip=()):
    """Re-lock every servo (used when the wizard is cancelled before set_middle)."""
    for sid in _ids(skip):
        _wr(bus, sid, "Torque_Enable", 0)
        _wr(bus, sid, "Lock", 1)
