"""Build the desktop app for the computer this runs on.

Windows (needs packaging/requirements.txt and Inno Setup 6):

    python packaging/build_desktop.py --build 12 [--iscc PATH] [--skip-webview2]

Makes, in dist/:
    ArmLab-Setup.exe            the normal download (fetches WebView2 only if it is missing)
    ArmLab-Setup-Offline.exe    the same with WebView2 included, for laptops without internet
    ArmLab-Update-12.exe        what the app's own updater installs (= ArmLab-Setup.exe)
    desktop.json                describes that update (see desktop/updater.py)

Mac (needs packaging/requirements-mac.txt), for the kind of processor it runs on:

    python packaging/build_desktop.py --build 12

    ArmLab-Mac-arm64.dmg        the download for people (Intel: x86_64)
    ArmLab-Mac-arm64-12.zip     what the app's own updater installs
    desktop-mac_arm64.json      its part of desktop.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import build_installer as bi  # noqa: E402

BUILD, DIST = ROOT / "build", ROOT / "dist"
APP = BUILD / "dist" / "ArmLabApp"
# Microsoft's "Evergreen Standalone Installer" x64
WEBVIEW2_URL = "https://go.microsoft.com/fwlink/?linkid=2124701"


def run(*cmd, **kw) -> None:
    print(">", *map(str, cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def write_manifest(path: Path, build: int, version: str, kind: str, file: Path) -> None:
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                         check=True).stdout.strip()
    path.write_text(json.dumps({
        "build": build, "sha": sha, "name": " ".join(version.split()[:2]),
        kind: {"file": file.name, "size": file.stat().st_size,
               "sha256": hashlib.sha256(file.read_bytes()).hexdigest()}}, indent=2) + "\n",
        encoding="utf-8")


def mac_icon() -> None:
    from PIL import Image
    Image.open(ROOT / "installer" / "setup" / "armlab.ico").convert("RGBA").resize(
        (1024, 1024), Image.LANCZOS).save(BUILD / "stage" / "armlab.icns")


def build_mac(args, version: str) -> None:
    arch = platform.machine()
    app = BUILD / "dist" / "ArmLab.app"
    run("/usr/bin/codesign", "--verify", "--deep", "--strict", app)
    DIST.mkdir(exist_ok=True)
    file = DIST / f"ArmLab-Mac-{arch}-{args.build}.zip"
    file.unlink(missing_ok=True)
    # ditto keeps the symbolic links and the signature
    run("/usr/bin/ditto", "-c", "-k", "--keepParent", app, file)
    # test what people get, not the build folder
    out = BUILD / "unpacked"
    shutil.rmtree(out, ignore_errors=True)
    run("/usr/bin/ditto", "-x", "-k", file, out)
    smoke_test(out / "ArmLab.app" / "Contents" / "MacOS" / "ArmLabApp")
    image = BUILD / "image"
    shutil.rmtree(image, ignore_errors=True)
    image.mkdir()
    run("/usr/bin/ditto", app, image / "ArmLab.app")
    (image / "Applications").symlink_to("/Applications")
    shutil.copy(ROOT / "packaging" / "READ ME FIRST (Mac).txt", image)
    run("/usr/bin/hdiutil", "create", "-volname", "ArmLab", "-srcfolder", image, "-ov",
        "-format", "UDZO", DIST / f"ArmLab-Mac-{arch}.dmg")
    kind = f"mac_{arch}"
    write_manifest(DIST / f"desktop-{kind}.json", args.build, version, kind, file)


def stage(build: int) -> str:
    d = BUILD / "stage"
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    (d / "config.json").write_bytes(bi.clean_config(bi.committed_config(ROOT / "config.json")))
    version = f"{bi.version()} build {build}"
    (d / "VERSION").write_text(version + "\n", encoding="utf-8")
    return version


def smoke_test(exe: Path) -> None:
    """Start the packaged app with simulated arms, wait for the page, close it."""
    result = BUILD / "smoke.json"
    result.unlink(missing_ok=True)
    code = subprocess.run([str(exe), "--smoke-test", str(result)], timeout=180).returncode
    text = result.read_text(encoding="utf-8") if result.exists() else "no result"
    print(text)
    if code != 0 or not json.loads(text)["ok"]:
        raise SystemExit(f"the packaged app does not work (exit {code})")


def webview2() -> Path:
    path = BUILD / "MicrosoftEdgeWebView2RuntimeInstallerX64.exe"
    if not path.exists():
        print("Downloading the WebView2 installer...", flush=True)
        tmp = path.with_suffix(".tmp")
        with urllib.request.urlopen(WEBVIEW2_URL, timeout=120) as r, open(tmp, "wb") as f:
            shutil.copyfileobj(r, f)
        tmp.replace(path)
    # we hand this program to other people: it must be Microsoft's
    # (without PSModulePath: started from PowerShell 7, as on GitHub, 5.1 finds the wrong modules)
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "$s = Get-AuthenticodeSignature -LiteralPath $env:FILE; "
         "\"$($s.Status)|$($s.SignerCertificate.Subject)\""],
        env={**env, "FILE": str(path)}, capture_output=True, text=True, check=True).stdout
    if not out.startswith("Valid|") or "O=Microsoft Corporation" not in out:
        path.unlink()
        raise SystemExit(f"the WebView2 installer is not signed by Microsoft: {out}")
    return path


def find_iscc(given: str | None) -> Path:
    for p in (given, shutil.which("iscc"),
              *(Path(os.environ.get(v, "")) / "Inno Setup 6" / "ISCC.exe"
                for v in ("ProgramFiles(x86)", "ProgramFiles"))):
        if p and Path(p).is_file():
            return Path(p)
    raise SystemExit("Inno Setup 6 (ISCC.exe) was not found")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", type=int, required=True, help="build number, higher than the last")
    ap.add_argument("--iscc", help="path of ISCC.exe")
    ap.add_argument("--skip-webview2", action="store_true", help="no offline setup program")
    args = ap.parse_args()
    mac = sys.platform == "darwin"
    iscc = None if mac else find_iscc(args.iscc)
    version = stage(args.build)
    if mac:
        mac_icon()
    print("Building", version)
    run(sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--distpath", BUILD / "dist",
        "--workpath", BUILD / "work", ROOT / "packaging" / "armlab.spec", cwd=ROOT)
    if mac:
        build_mac(args, version)
        return 0
    smoke_test(APP / "ArmLabApp.exe")

    DIST.mkdir(exist_ok=True)
    common = [iscc, "/Qp", f"/DAppVersion=1.0.{args.build}"]
    iss = ROOT / "packaging" / "armlab.iss"
    name = f"ArmLab-Update-{args.build}"
    run(*common, f"/DOutName={name}", iss)
    shutil.copyfile(DIST / f"{name}.exe", DIST / "ArmLab-Setup.exe")
    if not args.skip_webview2:
        run(*common, "/DOutName=ArmLab-Setup-Offline", f"/DWebView2={webview2()}", iss)
    write_manifest(DIST / "desktop.json", args.build, version, "update", DIST / f"{name}.exe")
    for f in sorted(DIST.glob("ArmLab-*.exe")):
        print(f"{f.name}: {f.stat().st_size / 1e6:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
