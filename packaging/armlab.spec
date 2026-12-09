# PyInstaller recipe for the desktop app. Run through packaging/build_desktop.py, which makes
# build/stage (VERSION and a clean config.json) first.
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).parent
STAGE = ROOT / "build" / "stage"
MAC = sys.platform == "darwin"
ICON = str(STAGE / "armlab.icns" if MAC else ROOT / "installer" / "setup" / "armlab.ico")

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
    hiddenimports=["desktop.window", "truststore", "desktop.native_mac" if MAC else "desktop.native_win",
                   "serial.tools.list_ports_osx" if MAC else "serial.tools.list_ports_windows",
                   *collect_submodules("uvicorn"), *collect_submodules("websockets"),
                   *(m for m in collect_submodules("server") if ".tests" not in m)],
    excludes=["tkinter", "numpy", "pytest", "httpx", "PIL", "IPython", "server.tests"],
)
pyz = PYZ(a.pure)
# Not "ArmLab.exe": the browser version's stop-armlab.ps1 force-closes anything with that name.
exe = EXE(pyz, a.scripts, exclude_binaries=True, name="ArmLabApp", console=False, upx=False,
          icon=ICON)
coll = COLLECT(exe, a.binaries, a.datas, name="ArmLabApp", upx=False)
if MAC:
    number = (STAGE / "VERSION").read_text(encoding="utf-8").split()[-1]
    app = BUNDLE(coll, name="ArmLab.app", icon=ICON, bundle_identifier="io.github.haiderali3d.armlab",
                 version=f"1.0.{number}", info_plist={
                     "CFBundleName": "ArmLab",
                     "CFBundleDisplayName": "ArmLab",
                     "CFBundleVersion": number,
                     # the page needs import maps (Safari 16.4)
                     "LSMinimumSystemVersion": "13.3",
                     "LSApplicationCategoryType": "public.app-category.education",
                     "NSHighResolutionCapable": True,
                     "NSCameraUsageDescription": "ArmLab shows the camera mounted on your arm.",
                     "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
                 })
