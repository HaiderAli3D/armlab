"""Let the built Mac app update itself (run by the build workflow on a throwaway Mac: it uses the
normal data folder and port).

    python packaging/check_mac_update.py dist/ArmLab-Mac-arm64-12.zip
"""
import functools
import hashlib
import http.server
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from desktop import native_mac as nm  # noqa: E402

if os.environ.get("CI") != "true":
    raise SystemExit("This replaces and starts the normal ArmLab: only for the build machine.")
ZIP = Path(sys.argv[1]).resolve()
T = Path(tempfile.mkdtemp(prefix="armlab-upd-")).resolve()
SITE, APPS = T / "site", T / "My Apps"
SITE.mkdir()
APPS.mkdir()
APP = APPS / nm.APP
URL = "http://127.0.0.1:8137"
KIND = f"mac_{platform.machine()}"


def run(*cmd):
    subprocess.run([str(c) for c in cmd], check=True)


def version(app):
    return next(app.rglob("VERSION")).read_text(encoding="utf-8").strip()


def call(path, post=False):
    r = urllib.request.Request(URL + path, method="POST" if post else "GET",
                               headers={"Origin": "http://localhost:8137"})
    try:
        with urllib.request.urlopen(r, timeout=20) as f:
            return json.loads(f.read())
    except OSError:
        return None


def wait(cond, secs=90):
    end = time.time() + secs
    while time.time() < end:
        v = cond()
        if v:
            return v
        time.sleep(0.5)
    return None


def check(name, ok, extra=""):
    print("PASS" if ok else "FAIL", name, extra, flush=True)
    if not ok:
        for log in (nm.default_data_dir() / "logs").glob("*.log"):
            print(f"---- {log.name}\n{log.read_text(encoding='utf-8')[-4000:]}")
        subprocess.run(["/bin/sh", "-c", "ps axo pid,ppid,stat,command | grep -i armlab; "
                        "ls -la \"$1\"; lsof -nP -iTCP:8137-8139", "sh", str(APPS)])
        subprocess.run(["pkill", "-f", "ArmLabApp"])
        raise SystemExit(1)


def fails(fn):
    try:
        fn()
    except Exception as e:
        return str(e) or repr(e)
    return None


def copy_of(z, name):
    """prepare_update deletes the folder of the download."""
    d = T / name
    d.mkdir()
    return Path(shutil.copy(z, d))


run("/usr/bin/ditto", "-x", "-k", ZIP, APPS)
old = version(APP)
build = int(old.rsplit(" ", 1)[1])
# the "next version": the same app with a higher number, signed again
new = T / "next" / nm.APP
run("/usr/bin/ditto", APP, new)
for f in {p.resolve() for p in new.rglob("VERSION")}:
    f.write_text(old.rsplit(" ", 1)[0] + f" {build + 1}\n", encoding="utf-8")
broken = T / "broken.zip"
run("/usr/bin/ditto", "-c", "-k", "--keepParent", new, broken)      # changed, not signed again
run("/usr/bin/codesign", "--force", "--deep", "--sign", "-", new)
name = f"ArmLab-Mac-{platform.machine()}-{build + 1}.zip"
run("/usr/bin/ditto", "-c", "-k", "--keepParent", new, SITE / name)

err = fails(lambda: nm.prepare_update(copy_of(broken, "a"), APP))
check("an altered app is refused", err and version(APP) == old, err)
os.chmod(APPS, 0o555)
err = fails(lambda: nm.prepare_update(copy_of(SITE / name, "b"), APP))
os.chmod(APPS, 0o755)
check("a folder we may not change is noticed first", err and "may not change" in err, err)

data = (SITE / name).read_bytes()
(SITE / "desktop.json").write_text(json.dumps({
    "build": build + 1, "sha": "a" * 40, "name": "test",
    KIND: {"file": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}}))
web = http.server.ThreadingHTTPServer(
    ("127.0.0.1", 0), functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(SITE)))
threading.Thread(target=web.serve_forever, daemon=True).start()
app = subprocess.Popen([str(APP / "Contents" / "MacOS" / "ArmLabApp")], start_new_session=True, env={
    **os.environ, "ARMLAB_SIM": "1", "ARMLAB_UPDATE_BASE": f"http://127.0.0.1:{web.server_port}/"})
# collect it when it ends: a finished but uncollected process still counts as running
threading.Thread(target=app.wait, daemon=True).start()
check("starts", wait(lambda: (call("/api/update") or {}).get("version") == old), old)
time.sleep(5)
check("finds the new version", (call("/api/update/check", True) or {}).get("available"))
check("accepts the update", (call("/api/update", True) or {}).get("ok"))
check("comes back as the new version by itself", wait(
    lambda: (call("/api/update") or {}).get("version", "").endswith(f"build {build + 1}"), 120),
    (call("/api/update") or {}).get("error"))
check("on the same port", call("/api/update") is not None)
check("window size remembered", (nm.default_data_dir() / "window.json").exists())
check("nothing left behind", wait(lambda: [p.name for p in APPS.iterdir()] == [nm.APP], 20),
      [p.name for p in APPS.iterdir()])
subprocess.run(["pkill", "-f", "ArmLabApp"])
shutil.rmtree(T, ignore_errors=True)
