"""Update check: is a newer ArmLab build published, and install it when the user asks.

Every installed copy carries a VERSION file ("<date> <time> <short sha>", written by
tools/build_installer.py). GitHub Actions publishes each push to main as the release
tagged "latest", whose target_commitish is the full commit sha. If that sha does not
start with ours, a newer build exists. A git checkout (no VERSION file) never updates.

Nothing changes until the page calls apply(): it downloads the installer zip, extracts
it to a temporary folder and starts the normal installer in its own window pointed at
this install folder. The server then exits, the installer copies the new files (keeping
config roles, calibration and the user's tricks) and starts ArmLab again.
"""

from __future__ import annotations

import json
import os
import signal
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

from server.paths import RESOURCE_DIR

ROOT = RESOURCE_DIR
REPO = "HaiderAli3D/armlab"
RELEASE_API = f"https://api.github.com/repos/{REPO}/releases/tags/latest"
ZIP_URL = f"https://github.com/{REPO}/releases/download/latest/ArmLab-Installer.zip"
CHECK_EVERY_S = 6 * 3600
RETRY_S = 5 * 60            # after a check that could not reach GitHub
UA = "ArmLab-updater"


def read_version(root: Path = ROOT) -> str | None:
    """The VERSION text of this install, or None when there is none (a git checkout)."""
    try:
        v = (root / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return v or None


def version_sha(version: str | None) -> str | None:
    """The short commit sha in a VERSION string ("2026-12-06 10:00 abc1234 +changes")."""
    if not version:
        return None
    parts = version.split()
    if len(parts) < 3:
        return None
    sha = parts[2].lower()
    if len(sha) < 4 or any(c not in "0123456789abcdef" for c in sha):
        return None
    return sha


def is_newer(local_sha: str | None, remote_sha: str | None) -> bool:
    """A different published commit counts as newer (the release only ever moves forward)."""
    if not local_sha or not remote_sha:
        return False
    return not remote_sha.lower().startswith(local_sha.lower())


def tls_context() -> ssl.SSLContext:
    """Verify certificates the way the operating system does.

    Windows downloads many root certificates only when its own verifier first needs them.
    Python's default context just reads the ones already there, so on some computers every
    GitHub request failed with CERTIFICATE_VERIFY_FAILED. truststore asks the OS instead.
    """
    try:
        import truststore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except ImportError:         # a checkout without the package: still verified, by Python
        return ssl.create_default_context()


def fetch_release(timeout: float = 5.0) -> dict | None:
    """{"sha", "name"} of the latest release, or None when offline / anything goes wrong."""
    req = urllib.request.Request(RELEASE_API, headers={
        "User-Agent": UA, "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=tls_context()) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception as e:
        print(f"[armlab] Could not check for updates: {e}")
        return None
    sha = str(data.get("target_commitish") or "").strip().lower()
    if not sha or any(c not in "0123456789abcdef" for c in sha):
        return None
    name = str(data.get("name") or "")
    # "ArmLab installer (2026-12-06 10:00 abc1234)" -> "2026-12-06 10:00"
    label = name[name.find("(") + 1:name.rfind(")")] if "(" in name and ")" in name else ""
    label = " ".join(label.split()[:2]) or sha[:7]
    return {"sha": sha, "name": label}


class Updater:
    def __init__(self, root: Path = ROOT, fetch=fetch_release):
        self.root = root
        self.fetch = fetch
        self.version = read_version(root)
        self.sha = version_sha(self.version)
        self.remote: dict | None = None
        self.checked_at: float | None = None
        self.check_failed = False
        self.applying = False
        self.error: str | None = None
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.sha is not None

    def check(self) -> dict:
        if self.enabled:
            rel = self.fetch()
            with self._lock:
                if rel is not None:
                    self.remote = rel
                self.check_failed = rel is None
                self.checked_at = time.time()
        return self.status()

    def status(self) -> dict:
        with self._lock:
            rem = self.remote
            return {"enabled": self.enabled, "version": self.version,
                    "available": bool(rem and is_newer(self.sha, rem["sha"])),
                    "latest": rem["name"] if rem else None,
                    "check_failed": self.check_failed,
                    "applying": self.applying, "error": self.error}

    def next_check_s(self) -> float:
        return RETRY_S if self.check_failed else CHECK_EVERY_S

    def start_background(self):
        if not self.enabled:
            return

        def loop():
            while True:
                self.check()
                time.sleep(self.next_check_s())
        threading.Thread(target=loop, name="update-check", daemon=True).start()

    # ---------------------------------------------------------------- install
    def apply(self, exit_after_s: float = 1.5) -> dict:
        """Download + start the installer, then exit this server. Errors are returned."""
        with self._lock:
            if not self.enabled:
                return {"ok": False, "error": "This copy of ArmLab cannot update itself."}
            if self.applying:
                return {"ok": True}
            self.applying, self.error = True, None
        try:
            folder = Path(tempfile.mkdtemp(prefix="armlab-update-"))
            zpath = folder / "ArmLab-Installer.zip"
            req = urllib.request.Request(ZIP_URL, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60, context=tls_context()) as r, open(zpath, "wb") as f:
                while chunk := r.read(1 << 16):
                    f.write(chunk)
            with zipfile.ZipFile(zpath) as z:
                z.extractall(folder)
            installer = find_installer_dir(folder)
            # Only run the build we announced: its VERSION must name the release commit.
            with self._lock:
                want = (self.remote or {}).get("sha", "")
            got = version_sha(read_version(installer / "app"))
            if not got or not want or not want.startswith(got):
                raise RuntimeError("the download does not match the announced version")
            launch_installer(installer, self.root)
        except Exception as e:
            with self._lock:
                self.applying = False
                self.error = f"Update failed: {e}"
            return {"ok": False, "error": self.error}
        # Leave so the installer can replace the files; it restarts ArmLab when done.
        threading.Timer(exit_after_s, shutdown_gracefully).start()
        return {"ok": True}


def shutdown_gracefully(grace_s: float = 8.0):
    """Stop like Ctrl+C, so the server's shutdown (arms stopped, buses closed) runs; force
    the exit only if that hangs."""
    threading.Timer(grace_s, lambda: os._exit(0)).start()
    try:
        signal.raise_signal(signal.SIGINT)
    except Exception:
        os._exit(0)


def find_installer_dir(folder: Path) -> Path:
    for p in [folder, *folder.iterdir()]:
        if p.is_dir() and (p / "app" / "server" / "app.py").exists():
            return p
    raise RuntimeError("the downloaded installer is incomplete")


def launch_installer(installer: Path, install_dir: Path):
    env = dict(os.environ, ARMLAB_INSTALL_DIR=str(install_dir), ARMLAB_UPDATE="1")
    if sys.platform == "win32":
        bat = installer / "Install ArmLab - Windows.bat"
        subprocess.Popen(["cmd.exe", "/c", str(bat)], cwd=str(installer), env=env,
                         creationflags=subprocess.CREATE_NEW_CONSOLE
                         | subprocess.CREATE_NEW_PROCESS_GROUP, close_fds=True)
    elif sys.platform == "darwin":
        # A Terminal window shows the progress; `open` does not pass environment
        # variables, so a small wrapper sets the install folder.
        script = installer / "run-update.command"
        cmd = installer / "Install ArmLab - Mac.command"
        script.write_text("#!/bin/bash\n"
                          f"export ARMLAB_INSTALL_DIR={_sh(str(install_dir))}\n"
                          "export ARMLAB_UPDATE=1\n"
                          f"exec /bin/bash {_sh(str(cmd))}\n", encoding="utf-8")
        script.chmod(0o755)
        subprocess.Popen(["open", "-a", "Terminal", str(script)], close_fds=True)
    else:
        raise RuntimeError("automatic updates work on Windows and Mac only")


def _sh(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"
