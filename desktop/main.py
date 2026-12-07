"""ArmLab as a desktop app: one window, no console (python -m desktop.main [--sim]).

    main thread     the window (pywebview / WebView2)
    server thread   the same FastAPI server as the browser version
    worker threads  closing, file dialogs, updates

Extra options over `python -m server.app`:
    --smoke-test RESULT.json   used by the build
    --update-failed            used by the setup program
ARMLAB_DATA_DIR and ARMLAB_SIM=1 (environment) keep a test away from the user's data and arms.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import sys
import tempfile
import time
import traceback
import urllib.request
from pathlib import Path

APP_NAME = "ArmLab"
APP_ID = "ArmLab.Desktop"
PORTS = (8137, 8138, 8139)       # fixed: the page's saved preferences belong to the address
OLD_PORT = 8000                  # the browser version's
MUTEX = "ArmLabDesktopMutex"     # packaging/armlab.iss waits for this one
SHOW = "ArmLabDesktopShow"
MB_ERROR, MB_WARN, MB_RETRYCANCEL, IDRETRY = 0x10, 0x30, 0x5, 4
WEBVIEW2 = r"Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"


def message(text: str, flags: int = MB_ERROR) -> int:
    return ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, flags | 0x10000)


def local_appdata() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")


def default_data_dir() -> Path:
    return (local_appdata() / "ArmLabData").resolve()


def start_log(data: Path) -> Path:
    """A windowed program has no console: everything printed goes to a file."""
    path = data / "logs" / "armlab.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if path.stat().st_size > 1_000_000:
            os.replace(path, path.with_suffix(".old.log"))
    except OSError:
        pass
    sys.stdout = sys.stderr = open(path, "a", encoding="utf-8", errors="replace", buffering=1)
    print(f"\n==== {time.strftime('%Y-%m-%d %H:%M:%S')} ArmLab desktop, "
          f"Python {sys.version.split()[0]}")
    return path


class OneInstance:
    """A named mutex; a second start asks the first to show its window."""

    def __init__(self, suffix: str = ""):
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        for f in (self.k32.CreateMutexW, self.k32.CreateEventW):
            f.restype = ctypes.c_void_p
        self.name = MUTEX + suffix
        self.mutex = self.k32.CreateMutexW(None, False, self.name)
        self.first = ctypes.get_last_error() != 183          # ERROR_ALREADY_EXISTS
        self.event = self.k32.CreateEventW(None, False, False, SHOW + suffix)

    def show_first(self) -> None:
        ctypes.windll.user32.AllowSetForegroundWindow(-1)
        self.k32.SetEvent(ctypes.c_void_p(self.event))

    def wait_show(self) -> None:
        self.k32.WaitForSingleObject(ctypes.c_void_p(self.event), 0xFFFFFFFF)


def webview2_version() -> str | None:
    import winreg
    for root, key in ((winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\WOW6432Node\\" + WEBVIEW2),
                      (winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\" + WEBVIEW2),
                      (winreg.HKEY_CURRENT_USER, "Software\\" + WEBVIEW2)):
        try:
            with winreg.OpenKey(root, key) as k:
                v = winreg.QueryValueEx(k, "pv")[0]
        except OSError:
            continue
        if v and v != "0.0.0.0":
            return v
    return None


def old_armlab_running(port: int = OLD_PORT) -> bool:
    """Is the browser version answering? It would hold the arms' USB ports."""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/api/config", timeout=2) as r:
            d = json.loads(r.read(5_000_000))
        return isinstance(d, dict) and "joints" in d and "tricks" in d
    except Exception:
        return False


def prepare_data(resource: Path, data: Path) -> None:
    from server import userdata
    if data == default_data_dir():
        old = local_appdata() / "ArmLab"
        try:
            n = userdata.import_old_install(old, data)
            if n is not None:
                print(f"[armlab] copied {n} files (calibration, tricks) from {old}")
        except OSError as e:
            print(f"[armlab] could not copy from the old ArmLab, trying again next time: {e}")
    userdata.prepare_config(resource, data)


def run(argv: list[str]) -> int:
    smoke = None
    if "--smoke-test" in argv:
        i = argv.index("--smoke-test")
        smoke = Path(argv[i + 1]).resolve()
        argv = argv[:i] + argv[i + 2:] + ["--sim", "--sim-arms", "all"]
        os.environ["ARMLAB_DATA_DIR"] = tempfile.mkdtemp(prefix="armlab-smoke-")
    update_failed = "--update-failed" in argv
    argv = [a for a in argv if a != "--update-failed"]
    if os.environ.get("ARMLAB_SIM") == "1" and "--sim" not in argv:
        argv.append("--sim")
    data = Path(os.environ.get("ARMLAB_DATA_DIR") or default_data_dir()).resolve()
    os.environ["ARMLAB_DATA_DIR"] = str(data)          # before anything imports server.paths
    own = data != default_data_dir()                   # tests never meet the user's ArmLab
    one = OneInstance("-" + hashlib.sha1(str(data).lower().encode()).hexdigest()[:8] if own else "")
    if not one.first:
        one.show_first()
        return 0
    log = start_log(data)
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    if not webview2_version():
        # without it pywebview would fall back to Internet Explorer, which cannot show the page
        raise RuntimeError("The Microsoft Edge WebView2 Runtime is missing on this computer. "
                           "Connect to the internet and run ArmLab-Setup again, or use "
                           "ArmLab-Setup-Offline, which includes it.")

    from desktop.updater import DesktopUpdater
    from server import app as server_app
    from server.paths import RESOURCE_DIR
    from server.runner import ServerHandle, bind
    args = server_app.parse_args(argv)
    while not args.sim and old_armlab_running():
        if message("The browser version of ArmLab is running. Only one ArmLab can use the arms.\n\n"
                   "Close its window, then press Retry.", MB_WARN | MB_RETRYCANCEL) != IDRETRY:
            return 0
    prepare_data(RESOURCE_DIR, data)
    sock = bind((0,) if own else PORTS)
    args.http_port = sock.getsockname()[1]
    lab = server_app.build_lab(args)
    lab.open_browser_url = None
    lab.updater = DesktopUpdater(RESOURCE_DIR)
    server = ServerHandle(server_app.create_app(lab), lab, sock)
    server.start()
    if not smoke:
        lab.updater.start_background()
    try:
        from desktop.window import Desktop
        return Desktop(server, data, RESOURCE_DIR, log, one, smoke, update_failed).run()
    finally:
        if server.alive:            # the window went away without asking (session end, GUI error)
            server.stop()


def main() -> int:
    argv = sys.argv[1:]
    try:
        return run(argv)
    except SystemExit as e:
        return int(e.code or 0)
    except BaseException as e:
        text = traceback.format_exc()
        if sys.stdout is not None:
            print(text)
        if "--smoke-test" in argv:
            Path(argv[argv.index("--smoke-test") + 1]).write_text(
                json.dumps({"ok": False, "error": text}), encoding="utf-8")
        else:
            message(f"ArmLab could not start.\n\n{e}\n\nDetails are in the log file:\n"
                    f"{os.environ.get('ARMLAB_DATA_DIR')}\\logs\\armlab.log")
        return 1


if __name__ == "__main__":
    code = main()
    try:
        sys.stdout.flush()
    except Exception:
        pass
    os._exit(code)        # .NET and WebView2 threads must not keep a closed app alive
