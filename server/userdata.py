"""The desktop app's data folder: settings kept across updates, and a one-time copy of what an
older (browser) ArmLab saved. Nothing here ever changes the older install."""
from __future__ import annotations

import copy
import json
import os
import shutil
import time
from pathlib import Path

DONE = "migrated.json"
DEFAULTS = "config.defaults.json"     # the shipped settings config.json was made from
STAGING = ".import-tmp"


def _write(path: Path, data) -> None:
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path):
    """The parsed file, or None when it is missing or unreadable."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def carry_over(prev: dict, new: dict) -> dict:
    """``new`` settings plus what the user's ArmLab learned in ``prev`` (arm roles, pairs, idle
    delay). The same rules as installer/setup/keep_arm_roles.py, which must stand alone."""
    out = copy.deepcopy(new)
    if not isinstance(prev, dict):
        return out
    for role in ("follower", "leader"):
        old = prev.get(role)
        if isinstance(old, dict) and isinstance(out.setdefault(role, {}), dict):
            for key in ("usb_serial", "port"):
                if key in old:
                    out[role][key] = old[key]
    for key in ("known_boards", "board_pairs"):
        old = prev.get(key)
        if isinstance(old, dict) and old:
            cur = out.get(key)
            out[key] = {**(cur if isinstance(cur, dict) else {}), **old}
    if "idle_after_s" in prev:
        out["idle_after_s"] = prev["idle_after_s"]
    return out


def keep_edits(base, prev, new):
    """``new`` defaults, but every value the user changed (``prev`` differs from the ``base`` it
    was made from) stays."""
    if isinstance(base, dict) and isinstance(prev, dict) and isinstance(new, dict):
        out = copy.deepcopy(new)
        for k, v in prev.items():
            if k not in base or k not in new:
                if k not in base or v != base[k]:
                    out[k] = copy.deepcopy(v)
            else:
                out[k] = keep_edits(base[k], v, new[k])
        return out
    if (isinstance(base, list) and isinstance(prev, list) and isinstance(new, list)
            and len(base) == len(prev) == len(new)):
        return [keep_edits(b, p, n) for b, p, n in zip(base, prev, new)]
    return copy.deepcopy(new if prev == base else prev)


def documented_edits(prev: dict, new: dict) -> dict:
    """An older install's config.json, whose defaults are unknown: keep the settings the guide
    tells people to change by hand (motor and leader directions, load auto-freeze)."""
    out = copy.deepcopy(new)
    for key, kind in (("leader_map", list), ("load_autofreeze", bool)):
        if isinstance(prev.get(key), kind):
            out[key] = copy.deepcopy(prev[key])
    old, cur = prev.get("joints"), out.get("joints")
    if isinstance(old, list) and isinstance(cur, list):
        for o, c in zip(old, cur):
            if isinstance(o, dict) and isinstance(c, dict) and o.get("id") == c.get("id"):
                if o.get("dir") in (1, -1):
                    c["dir"] = o["dir"]
    return out


def prepare_config(resource: Path, data: Path) -> None:
    """data/config.json = this version's defaults + the user's saved values."""
    if resource == data:
        return
    data.mkdir(parents=True, exist_ok=True)
    path = data / "config.json"
    new = json.loads((resource / "config.json").read_text(encoding="utf-8"))
    prev = read_json(path)
    if not isinstance(prev, dict):
        if path.exists():
            print("[armlab] the saved settings were unreadable: kept as config.json.bad")
            os.replace(path, data / "config.json.bad")
        prev = {}
    base = read_json(data / DEFAULTS)
    merged = carry_over(prev, keep_edits(base, prev, new) if isinstance(base, dict) and prev
                        else documented_edits(prev, new))
    if merged != prev:
        _write(path, merged)
    if base != new:
        _write(data / DEFAULTS, new)


def is_old_install(folder: Path) -> bool:
    """A browser ArmLab made by the installer (never a git checkout)."""
    return ((folder / "VERSION").is_file() and (folder / "server" / "app.py").is_file()
            and not (folder / ".git").exists())


def _move_new(src: Path, dst: Path) -> int:
    """Move every file of src that dst does not have yet."""
    n = 0
    for f in sorted(p for p in src.rglob("*") if p.is_file()):
        target = dst / f.relative_to(src)
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(f, target)
            n += 1
    return n


def import_old_install(old: Path, data: Path) -> int | None:
    """First start: copy arm roles, calibration and saved tricks from ``old``. Returns how many
    files were copied, None when there was nothing to do. Safe to repeat after a crash."""
    if (data / DONE).exists() or old.resolve() == data.resolve() or not is_old_install(old):
        return None
    data.mkdir(parents=True, exist_ok=True)
    staging = data / STAGING
    shutil.rmtree(staging, ignore_errors=True)
    count = 0
    # first: if a file copy fails below, the app still starts with the right arm roles
    prev = read_json(old / "config.json")
    if isinstance(prev, dict) and not (data / "config.json").exists():
        _write(data / "config.json", prev)      # prepare_config then keeps only the user's values
    for rel in ("calibration", "tricks/user"):
        if (old / rel).is_dir():
            # copy2 keeps the modified times: "Revert" picks the newest backup by them
            shutil.copytree(old / rel, staging / rel, copy_function=shutil.copy2,
                            ignore=shutil.ignore_patterns("*.tmp", ".gitkeep"))
    for rel in ("calibration", "tricks/user"):
        if (staging / rel).is_dir():
            count += _move_new(staging / rel, data / rel)
    shutil.rmtree(staging, ignore_errors=True)
    _write(data / DONE, {"from": str(old), "files": count,
                         "at": time.strftime("%Y-%m-%d %H:%M:%S")})
    return count
