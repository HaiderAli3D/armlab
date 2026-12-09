"""~/.armlab/server.json: how programs on this computer find ArmLab's web server (PROTOCOL.md "Scripts").

Content: {"http": port, "pid": process id, "version": str}. ArmLab writes it once its server listens
and removes it when it stops, but only while the file is still its own: another ArmLab started
later has replaced it, and that one's stays. If the file goes missing while ArmLab runs (the other
ArmLab stopped), ArmLab writes it again. ARMLAB_SERVER_FILE moves the file (tests, a second copy).
"""
from __future__ import annotations

import json
import os
from pathlib import Path


def path() -> Path:
    return Path(os.environ.get("ARMLAB_SERVER_FILE") or Path.home() / ".armlab" / "server.json")


def read(p: Path | None = None) -> dict | None:
    """The file's content, or None if there is none (or it cannot be read now)."""
    try:
        d = json.loads((p or path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def write(port: int, version: str | None, p: Path | None = None) -> dict:
    """Say that this process serves ArmLab on ``port``. Atomic: a reader never sees half a file."""
    p = p or path()
    data = {"http": int(port), "pid": os.getpid(), "version": str(version or "dev")}
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, p)
    return data


def remove(mine: dict, p: Path | None = None) -> None:
    """Remove the file if it is still the one we wrote (``mine``)."""
    p = p or path()
    d = read(p)
    if d is not None and d.get("pid") == mine.get("pid") and d.get("http") == mine.get("http"):
        try:
            p.unlink()
        except OSError:
            pass
