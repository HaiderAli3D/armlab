# PyInstaller recipe for the desktop app. Run through packaging/build_desktop.py, which makes
# build/stage (VERSION and a clean config.json) first.
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).parent
STAGE = ROOT / "build" / "stage"

a = Analysis(
    [str(ROOT / "desktop" / "main.py")],
    pathex=[str(ROOT)],
    datas=[
        (str(ROOT / "web"), "web"),
        (str(ROOT / "tricks" / "builtin.json"), "tricks"),
        (str(STAGE / "config.json"), "."),
        (str(STAGE / "VERSION"), "."),
        (str(ROOT / "LICENSE"), "."),
        (str(ROOT / "installer" / "setup" / "armlab.ico"), "."),
    ],
    hiddenimports=["desktop.window", "truststore", "serial.tools.list_ports_windows",
                   *collect_submodules("uvicorn"), *collect_submodules("websockets"),
                   *(m for m in collect_submodules("server") if ".tests" not in m)],
    excludes=["tkinter", "numpy", "pytest", "httpx", "PIL", "IPython", "server.tests"],
)
pyz = PYZ(a.pure)
# Not "ArmLab.exe": the browser version's stop-armlab.ps1 force-closes anything with that name.
exe = EXE(pyz, a.scripts, exclude_binaries=True, name="ArmLabApp", console=False, upx=False,
          icon=str(ROOT / "installer" / "setup" / "armlab.ico"))
coll = COLLECT(exe, a.binaries, a.datas, name="ArmLabApp", upx=False)
