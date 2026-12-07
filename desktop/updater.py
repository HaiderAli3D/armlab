"""Updates of the desktop app (the browser version has its own, server/updater.py).

The GitHub release tagged "desktop" holds desktop.json and a setup program without WebView2:

    {"build": 12, "sha": "<commit>", "name": "2026-12-08 10:00",
     "update": {"file": "ArmLab-Update-12.exe", "size": 31000000, "sha256": "..."}}

Only a higher build number is offered. Nothing is downloaded until the user clicks Update now;
the file is checked, then ArmLab closes the usual way (asking about a holding arm) and the
setup program replaces it and starts it again.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
import urllib.request
from pathlib import Path

from server.updater import UA, Updater, tls_context

BASE_URL = "https://github.com/HaiderAli3D/armlab/releases/download/desktop/"
MAX_SIZE = 500_000_000


def build_number(version: str | None) -> int | None:
    """12 for "2026-12-08 10:00 abc1234 build 12"."""
    m = re.search(r"\bbuild (\d+)\b", version or "")
    return int(m.group(1)) if m else None


def parse_manifest(data) -> dict:
    """The checked manifest. Raises ValueError / KeyError / TypeError."""
    up = data["update"]
    if not isinstance(data["build"], int) or isinstance(data["build"], bool):
        raise ValueError("build")
    if not re.fullmatch(r"ArmLab-Update-\d+\.exe", up["file"]):
        raise ValueError("file")
    if not re.fullmatch(r"[0-9a-f]{64}", up["sha256"]) or not 0 < up["size"] < MAX_SIZE:
        raise ValueError("sha256 / size")
    return {"build": data["build"], "sha": str(data["sha"]), "name": str(data["name"])[:40],
            "file": up["file"], "size": up["size"], "sha256": up["sha256"]}


def _open(url: str, timeout: float):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Cache-Control": "no-cache"})
    ctx = tls_context() if url.startswith("https:") else None
    return urllib.request.urlopen(req, timeout=timeout, context=ctx)


class DesktopUpdater(Updater):
    """Same interface as Updater (used by /api/update). ``install(path)``: set by the window;
    closes ArmLab and starts the setup program, False when the user stayed."""

    def __init__(self, root: Path, base_url: str | None = None):
        self.base = base_url or os.environ.get("ARMLAB_UPDATE_BASE") or BASE_URL
        self.install = None
        self.progress: int | None = None
        self._stop = threading.Event()
        super().__init__(root, fetch=self._fetch)
        self.build = build_number(self.version)

    @property
    def enabled(self) -> bool:
        return getattr(self, "build", None) is not None

    def _fetch(self) -> dict | None:
        try:
            with _open(self.base + "desktop.json", 10) as r:
                return parse_manifest(json.loads(r.read(100_000)))
        except Exception as e:
            print(f"[armlab] Could not check for updates: {e!r}")
            return None

    def status(self) -> dict:
        st = super().status()
        with self._lock:
            st["available"] = bool(self.enabled and self.remote
                                   and self.remote["build"] > self.build)
            st["desktop"], st["progress"] = True, self.progress
        return st

    def apply(self, exit_after_s: float = 0.5) -> dict:
        with self._lock:
            rel = self.remote
            if not self.enabled or not rel or rel["build"] <= self.build or self.install is None:
                return {"ok": False, "error": "There is no update to install."}
            if self.applying:
                return {"ok": True}
            self.applying, self.error, self.progress = True, None, 0
            self._stop.clear()
        # A daemon thread of its own: the server waits for its worker threads when it stops, and
        # quitting must not wait for a download. The page follows status().
        threading.Thread(target=self._run, args=(exit_after_s,), name="update", daemon=True).start()
        return {"ok": True}

    def cancel(self) -> None:
        """ArmLab is closing for another reason."""
        self._stop.set()

    def _run(self, exit_after_s: float) -> None:
        try:
            self.check()                 # the build we know of may have been replaced since
            rel = self.remote
            if rel["build"] <= self.build:
                raise RuntimeError("there is no newer version any more")
            path = self._download(rel)
        except Exception as e:
            self._finish(f"Update failed: {e}")
            return
        if self._stop.wait(exit_after_s):
            self._finish("The update was cancelled.")
            return
        self._install(path)

    def _finish(self, error: str | None) -> None:
        with self._lock:
            self.applying, self.progress, self.error = False, None, error

    def _install(self, path: Path) -> None:
        try:
            if not self.install(path):
                self._finish("The update was cancelled.")
        except Exception as e:
            self._finish(f"Update failed: {e}")

    def _download(self, rel: dict) -> Path:
        path = Path(tempfile.mkdtemp(prefix="armlab-update-")) / rel["file"]
        digest, got = hashlib.sha256(), 0
        with _open(self.base + rel["file"], 60) as r, open(path, "wb") as f:
            while chunk := r.read(1 << 16):
                if self._stop.is_set():
                    raise RuntimeError("cancelled")
                got += len(chunk)
                if got > rel["size"]:
                    break
                digest.update(chunk)
                f.write(chunk)
                self.progress = got * 100 // rel["size"]
        if got != rel["size"] or digest.hexdigest() != rel["sha256"]:
            path.unlink(missing_ok=True)
            raise RuntimeError("the download is incomplete or damaged")
        return path


def start_setup(path: Path, mutex: str) -> None:
    """The setup program waits until this ArmLab is gone (its mutex), installs and starts it."""
    subprocess.Popen([str(path), "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/UPDATE=1",
                      f"/MUTEX={mutex}"], cwd=str(path.parent), close_fds=True,
                     creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
