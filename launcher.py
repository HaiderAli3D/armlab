"""ArmLab.exe launcher.

Double-click: stops any ArmLab already running (an older ArmLab.exe, start.bat or
`python -m server.app`), then starts the app fresh and opens the browser.

The exe bundles Python + the libraries (fastapi, uvicorn, pyserial, ...). The app code itself
(server/, web/, config.json, tricks/, calibration/) is loaded from the folder the exe sits in,
so updating the app never needs a rebuild. Keep ArmLab.exe inside the armlab folder.
"""
from __future__ import annotations

import ctypes
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

HTTP_PORT = 8000


def app_dir() -> Path:
    here = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
    for d in (here, here.parent):
        if (d / "server" / "app.py").exists() and (d / "web").is_dir():
            return d
    return here


def other_instances() -> list[int]:
    """PIDs of other running ArmLab instances (never this process)."""
    me = os.getpid()
    ps = ("Get-CimInstance Win32_Process | Where-Object { "
          "($_.Name -ieq 'ArmLab.exe') -or "
          "(($_.Name -like 'python*') -and ($_.CommandLine -match 'server\\.app')) } | "
          "ForEach-Object { \"$($_.ProcessId) $($_.ParentProcessId)\" }")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True,
                             text=True, timeout=20,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except Exception:
        return []
    pids = []
    for line in out.split("\n"):
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit():
            pid, ppid = int(parts[0]), int(parts[1])
            # skip ourselves and the PyInstaller bootloader parent/child of this exe
            if pid != me and pid != os.getppid() and ppid != me:
                pids.append(pid)
    return pids


def port_busy(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def stop_others() -> None:
    pids = other_instances()
    if not pids:
        return
    print(f"Another ArmLab is running (PID {', '.join(map(str, pids))}): restarting it...")
    for pid in pids:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    # wait for the web port (and with it the USB ports) to be released
    for _ in range(50):
        if not port_busy(HTTP_PORT):
            break
        time.sleep(0.2)
    time.sleep(0.8)  # give Windows a moment to release the COM handles


def main() -> int:
    try:
        ctypes.windll.kernel32.SetConsoleTitleW("ArmLab - close this window to stop")
    except Exception:
        pass
    root = app_dir()
    if not (root / "server" / "app.py").exists():
        print(f"Can't find the ArmLab app next to this exe ({root}).\n"
              "Keep ArmLab.exe inside the armlab folder.")
        input("Press Enter to close...")
        return 1
    stop_others()
    os.chdir(root)
    sys.path.insert(0, str(root))
    print("Starting ArmLab... (close this window to stop it)")
    try:
        from server.app import main as app_main
        return app_main(["--http-port", str(HTTP_PORT)] + sys.argv[1:]) or 0
    except SystemExit as e:
        return int(e.code or 0)
    except Exception:
        import traceback
        traceback.print_exc()
        input("\nArmLab crashed. Press Enter to close...")
        return 1


if __name__ == "__main__":
    sys.exit(main())
