"""ArmLab as a desktop app: one window, no console (python -m desktop.main [--sim]).

    main thread     the window (pywebview: WebView2 on Windows, WKWebView on a Mac)
    server thread   the same FastAPI server as the browser version
    worker threads  closing, file dialogs, updates

Extra options over `python -m server.app`:
    --smoke-test RESULT.json   used by the build
    --update-failed            used by the setup program
ARMLAB_DATA_DIR and ARMLAB_SIM=1 (environment) keep a test away from the user's data and arms.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import time
import traceback
import urllib.request
from pathlib import Path

if sys.platform == "darwin":
    from desktop import native_mac as native
else:
    from desktop import native_win as native

PORTS = (8137, 8138, 8139)       # fixed: the page's saved preferences belong to the address
OLD_PORT = 8000                  # the browser version's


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
    if data == native.default_data_dir():
        old = native.old_install_dir()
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
    data = Path(os.environ.get("ARMLAB_DATA_DIR") or native.default_data_dir()).resolve()
    os.environ["ARMLAB_DATA_DIR"] = str(data)          # before anything imports server.paths
    own = data != native.default_data_dir()                   # tests never meet the user's ArmLab
    if own:                     # ...nor the user's scripts (~/.armlab/server.json, "Scripts")
        os.environ.setdefault("ARMLAB_SERVER_FILE", str(data / "server.json"))
    one = native.OneInstance(
        data, "-" + hashlib.sha1(str(data).lower().encode()).hexdigest()[:8] if own else "")
    if not one.first:
        one.show_first()
        return 0
    log = start_log(data)
    problem = native.start_problem()
    if problem:
        raise RuntimeError(problem)

    from desktop.updater import DesktopUpdater
    from server import app as server_app
    from server.paths import RESOURCE_DIR
    from server.runner import ServerHandle, bind
    args = server_app.parse_args(argv)
    while not args.sim and old_armlab_running():
        if not native.message("The browser version of ArmLab is running. Only one ArmLab can use the arms.\n\n"
                   "Close its window, then press Retry.", retry=True):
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
            log = Path(os.environ.get("ARMLAB_DATA_DIR") or ".") / "logs" / "armlab.log"
            native.message(f"ArmLab could not start.\n\n{e}\n\nDetails are in the log file:\n{log}")
        return 1


if __name__ == "__main__":
    code = main()
    try:
        sys.stdout.flush()
    except Exception:
        pass
    os._exit(code)        # the web engine's threads must not keep a closed app alive
