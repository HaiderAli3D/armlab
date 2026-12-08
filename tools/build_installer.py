"""Build dist/ArmLab-Installer.zip, the one-click ArmLab installer for workshop attendees.

    python tools/build_installer.py        (from the armlab folder; any folder works)

It runs by itself after every commit (.githooks/post-commit) and on every push to GitHub
(.github/workflows/installer.yml, which publishes the zip as the "latest" release).

The zip contains:
    ArmLab-Installer/
        Install ArmLab - Windows.bat
        Install ArmLab - Mac.command      (executable bit set, LF line endings)
        READ ME FIRST.txt
        setup/install-windows.ps1, stop-armlab.ps1, keep_arm_roles.py, armlab.ico
        app/                              (clean copy of the app, plus app/VERSION)

The zip is written with zipfile directly so the Mac installer keeps its
executable bit even though the zip is built on Windows.
"""
from __future__ import annotations

import subprocess
import sys
import zipfile
from pathlib import Path, PurePosixPath

ARMLAB = Path(__file__).resolve().parent.parent     # the armlab folder = the git repo
INSTALLER = ARMLAB / "installer"
OUT = ARMLAB / "dist" / "ArmLab-Installer.zip"
TOP = "ArmLab-Installer"

# Never ship these from armlab/ (relative POSIX paths / name patterns).
SKIP_DIR_NAMES = {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".venv", ".git"}
# docs = README screenshots; installer/tools/dist/.github/.githooks = how the zip is made
# armlab_port: what users need of it is the wheel in web/port.
SKIP_DIRS = {"server/tests", "desktop", "packaging", "build", "docs", "installer", "tools", "dist", ".github", ".githooks",
             "armlab_port"}
# Dev launchers: start.bat needs a system Python; ArmLab.exe (built from launcher.py)
# is a 36 MB Windows-only bundle. The installer makes its own launchers instead.
SKIP_FILES = {"start.bat", "ArmLab.exe", "launcher.py", ".gitignore", ".gitattributes",
              "CLAUDE.md"}
# Folders whose contents belong to the user: ship them empty.
EMPTY_DIRS = ["calibration", "tricks/user"]

INSTALLER_FILES = [  # (source in installer/, line ending, executable)
    ("Install ArmLab - Windows.bat", "\r\n", False),
    ("Install ArmLab - Mac.command", "\n", True),
    ("READ ME FIRST.txt", "\r\n", False),
    ("setup/install-windows.ps1", "\r\n", False),
    ("setup/keep_arm_roles.py", "\n", False),
    ("setup/stop-armlab.ps1", "\r\n", False),
    ("setup/armlab.ico", None, False),          # binary: copied as it is
]

FILE_MODE = 0o100644 << 16
EXEC_MODE = 0o100755 << 16
DIR_MODE = (0o040755 << 16) | 0x10  # unix dir + MS-DOS directory flag


def app_files():
    for p in sorted(ARMLAB.rglob("*")):
        rel = p.relative_to(ARMLAB).as_posix()
        parts = rel.split("/")
        if any(part in SKIP_DIR_NAMES for part in parts):
            continue
        if any(rel == d or rel.startswith(d + "/") for d in SKIP_DIRS):
            continue
        if any(rel.startswith(d + "/") for d in EMPTY_DIRS):
            continue
        if p.is_file() and rel not in SKIP_FILES and not rel.endswith(".pyc"):
            yield p, rel


def version() -> str:
    """What this build is: "<commit date> <short hash>" (plus "+changes" for an unsaved tree)."""
    def git(*args):
        return subprocess.run(["git", *args], cwd=ARMLAB, capture_output=True, text=True,
                              check=True).stdout.strip()
    try:
        v = git("log", "-1", "--format=%cd %h", "--date=format:%Y-%m-%d %H:%M")
        # config.json is left out of this check because the zip never takes it from the
        # working folder: committed_config() ships the committed one (the app rewrites the
        # working copy by itself to remember this computer's boards)
        if git("status", "--porcelain", "--", ".", ":!config.json"):
            v += " +changes"
        return v
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def committed_config(path: Path) -> bytes:
    """config.json exactly as committed (so the zip matches its version stamp); the working
    file only when this is not a git checkout."""
    try:
        return subprocess.run(["git", "show", "HEAD:config.json"], cwd=ARMLAB,
                              capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return path.read_bytes()


def clean_config(data: bytes) -> bytes:
    """config.json as shipped: without what THIS computer learned about its own arm boards
    (their USB serials, roles and pairs) and its personal settings."""
    import json
    cfg = json.loads(data.decode("utf-8"))
    cfg["known_boards"] = {}
    cfg.pop("board_pairs", None)
    cfg.pop("idle_after_s", None)
    for role in ("follower", "leader"):
        if isinstance(cfg.get(role), dict):
            cfg[role].pop("usb_serial", None)
            cfg[role]["port"] = "auto"
    cfg["port"] = "auto"
    return (json.dumps(cfg, indent=2) + chr(10)).encode("utf-8")


def normalise(data: bytes, eol: str | None) -> bytes:
    if eol is None:
        return data
    text = data.decode("utf-8").replace("\r\n", "\n")
    return text.replace("\n", eol).encode("utf-8")


def add_bytes(z: zipfile.ZipFile, arcname: str, data: bytes, mode: int):
    info = zipfile.ZipInfo(arcname, date_time=(2026, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3  # unix, so macOS honours external_attr permissions
    info.external_attr = mode
    z.writestr(info, data)


def add_dir(z: zipfile.ZipFile, arcname: str):
    info = zipfile.ZipInfo(arcname.rstrip("/") + "/", date_time=(2026, 1, 1, 0, 0, 0))
    info.create_system = 3
    info.external_attr = DIR_MODE
    z.writestr(info, b"")


def main() -> int:
    if not (ARMLAB / "server" / "app.py").is_file():
        print("armlab/server/app.py not found", file=sys.stderr)
        return 1
    if not (ARMLAB / "requirements-runtime.txt").is_file():
        print("armlab/requirements-runtime.txt not found", file=sys.stderr)
        return 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".zip.tmp")
    count = 0
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        add_dir(z, TOP)
        for name, eol, executable in INSTALLER_FILES:
            data = normalise((INSTALLER / name).read_bytes(), eol)
            add_bytes(z, f"{TOP}/{name}", data, EXEC_MODE if executable else FILE_MODE)
            count += 1
        for d in EMPTY_DIRS:
            add_dir(z, f"{TOP}/app/{d}")
        for path, rel in app_files():
            data = clean_config(committed_config(path)) if rel == "config.json" else path.read_bytes()
            add_bytes(z, str(PurePosixPath(TOP, "app", rel)), data, FILE_MODE)
            count += 1
        ver = version()
        add_bytes(z, f"{TOP}/app/VERSION", (ver + "\n").encode("utf-8"), FILE_MODE)
    tmp.replace(OUT)
    size = OUT.stat().st_size / 1e6
    print(f"Wrote {OUT} ({count} files, {size:.1f} MB, version {ver})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
