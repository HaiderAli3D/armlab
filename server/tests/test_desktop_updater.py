"""The desktop app's updater against a local web server."""
import functools
import hashlib
import http.server
import json
import threading
import time

import pytest

from desktop.updater import KIND, DesktopUpdater, build_number, parse_manifest
from server.updater import version_sha

EXE = b"MZ" + b"x" * 200_000


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


@pytest.fixture
def site(tmp_path):
    d = tmp_path / "site"
    d.mkdir()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0),
                                          functools.partial(Quiet, directory=str(d)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def file(build):
        return d / (f"ArmLab-Update-{build}.exe" if KIND == "update"
                    else f"ArmLab-Mac-{KIND[4:]}-{build}.zip")

    def publish(build, **over):
        file(build).write_bytes(EXE)
        up = {"file": file(build).name, "size": len(EXE),
              "sha256": hashlib.sha256(EXE).hexdigest(), **over}
        (d / "desktop.json").write_text(json.dumps(
            {"build": build, "sha": "a" * 40, "name": "2026-12-08 10:00", KIND: up}))
    publish.file = file
    publish.url = f"http://127.0.0.1:{srv.server_address[1]}/"
    publish.dir = d
    yield publish
    srv.shutdown()


@pytest.fixture
def updater(tmp_path, site):
    (tmp_path / "VERSION").write_text("2026-12-08 09:00 abc1234 build 5\n")
    u = DesktopUpdater(tmp_path, site.url)
    u.started = []
    u.install = lambda p: u.started.append(p.read_bytes()) or True
    return u


def wait_for(cond):
    end = time.monotonic() + 5
    while time.monotonic() < end and not cond():
        time.sleep(0.02)
    return cond()


def test_version_text():
    assert build_number("2026-12-08 10:00 abc1234 build 12") == 12
    assert build_number("2026-12-08 10:00 abc1234") is None and build_number(None) is None
    assert version_sha("2026-12-08 10:00 abc1234 build 12") == "abc1234"


@pytest.mark.parametrize("build,offered", [(4, False), (5, False), (6, True)])
def test_only_a_higher_build_is_offered(updater, site, build, offered):
    site(build)
    assert updater.check()["available"] is offered
    if not offered:
        assert not updater.apply()["ok"] and not updater.started


def test_update_is_downloaded_checked_and_started(updater, site):
    site(6)
    updater.check()
    assert updater.apply(0)["ok"]
    assert wait_for(lambda: updater.started == [EXE])


@pytest.mark.parametrize("over", [{"sha256": "0" * 64}, {"size": len(EXE) - 1},
                                  {"size": len(EXE) + 1}])
def test_a_damaged_download_is_never_started(updater, site, over):
    site(6, **over)
    updater.check()
    assert updater.apply(0)["ok"]
    assert wait_for(lambda: "damaged" in (updater.status()["error"] or ""))
    assert not updater.started and not updater.status()["applying"]


def test_lost_connection_then_again(updater, site):
    site(6)
    updater.check()
    site.file(6).rename(site.dir / "gone")
    updater.apply(0)
    assert wait_for(lambda: updater.status()["error"])
    (site.dir / "gone").rename(site.file(6))
    assert updater.apply(0)["ok"] and wait_for(lambda: updater.started)


def test_staying_in_armlab_cancels_the_update(updater, site):
    site(6)
    updater.check()
    updater.install = lambda p: False
    assert updater.apply(0)["ok"]
    assert wait_for(lambda: not updater.status()["applying"])
    assert "cancelled" in updater.status()["error"] and updater.status()["available"]


def test_a_replaced_build_is_looked_up_again(updater, site):
    site(6)
    updater.check()
    site.file(6).unlink()
    site(8)
    updater.apply(0)
    assert wait_for(lambda: updater.started == [EXE])


def test_quitting_stops_a_download(updater, site, monkeypatch):
    site(6)
    updater.check()
    real = updater._download
    monkeypatch.setattr(updater, "_download", lambda rel: (updater.cancel(), real(rel))[1])
    t = time.monotonic()
    assert updater.apply(5)["ok"] and time.monotonic() - t < 1
    assert wait_for(lambda: not updater.status()["applying"])
    assert not updater.started


def test_offline_and_development_copies(updater, tmp_path, site):
    assert updater.check()["check_failed"]            # nothing published
    site(6)
    (tmp_path / "VERSION").unlink()
    u = DesktopUpdater(tmp_path, site.url)
    assert not u.enabled and not u.check()["available"] and not u.apply()["ok"]


@pytest.mark.parametrize("change", [
    {"build": "6"}, {"build": True}, {"update": {}}, {"update": None},
    {"update": {"file": "../evil.exe", "size": 1, "sha256": "0" * 64}},
    {"update": {"file": "ArmLab-Update-6.exe", "size": 1, "sha256": "xyz"}},
    {"update": {"file": "ArmLab-Update-6.exe", "size": 10**12, "sha256": "0" * 64}}])
def test_a_bad_manifest_is_refused(change):
    good = {"build": 6, "sha": "a", "name": "n",
            "update": {"file": "ArmLab-Update-6.exe", "size": 1, "sha256": "0" * 64}}
    assert parse_manifest(good, "update")["build"] == 6
    with pytest.raises((ValueError, KeyError, TypeError)):
        parse_manifest({**good, **change}, "update")


def test_every_computer_gets_its_own_file():
    def part(f):
        return {"file": f, "size": 1, "sha256": "0" * 64}
    m = {"build": 6, "sha": "a", "name": "n", "update": part("ArmLab-Update-6.exe"),
         "mac_arm64": part("ArmLab-Mac-arm64-6.zip"), "mac_x86_64": part("ArmLab-Mac-arm64-6.zip")}
    assert parse_manifest(m, "mac_arm64")["file"] == "ArmLab-Mac-arm64-6.zip"
    with pytest.raises(ValueError):
        parse_manifest(m, "mac_x86_64")          # the other Mac's file
    with pytest.raises(KeyError):
        parse_manifest(m, "mac_other")
