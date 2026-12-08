"""Files a user opens from the desktop app's File menu: check everything before it is used."""
from __future__ import annotations

import json
from pathlib import Path

from server import tricks as tr
from server.calibration import IDS, MAX_OFFSET, RES_MAX, _norm_serial

MAX_BYTES = 2_000_000


def read_file(path) -> dict:
    p = Path(path)
    if p.stat().st_size > MAX_BYTES:
        raise ValueError("That file is too big to be an ArmLab file")
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (ValueError, RecursionError):
        raise ValueError("That is not an ArmLab file") from None
    if not isinstance(data, dict):
        raise ValueError("That is not an ArmLab file")
    return data


def read_trick(path) -> dict:
    data = read_file(path)
    if "keyframes" not in data and not tr.is_recording(data):
        raise ValueError("That file does not contain a trick")
    try:
        t = tr.validate_trick(data)
    except (TypeError, OverflowError):
        raise ValueError("That trick file is damaged") from None
    t["builtin"] = False
    return t


def _whole(v, lo: int, hi: int) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ValueError
    return v


def read_calibration_backup(path, serial: str | None) -> dict:
    """An ArmLab calibration backup made from the board with this USB serial. These numbers go
    into the motors, so another arm's backup or a partial one is refused."""
    data = read_file(path)
    cal = data.get("calibration")
    if not isinstance(cal, list):
        raise ValueError("That is not an ArmLab calibration backup")
    try:
        rows = [{"id": _whole(c["id"], 1, 6),
                 "homing_offset": _whole(c["homing_offset"], -MAX_OFFSET, MAX_OFFSET),
                 "range_min": _whole(c["range_min"], 0, RES_MAX),
                 "range_max": _whole(c["range_max"], 0, RES_MAX)} for c in cal]
        if sorted(r["id"] for r in rows) != sorted(IDS) or any(
                r["range_min"] >= r["range_max"] for r in rows):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise ValueError("That calibration backup is damaged or incomplete") from None
    theirs, ours = _norm_serial(data.get("usb_serial")), _norm_serial(serial)
    if not theirs or not ours:
        raise ValueError("ArmLab cannot tell which arm that backup belongs to")
    if theirs != ours:
        raise ValueError("That backup belongs to another arm")
    return {"calibration": rows, "usb_serial": theirs}
