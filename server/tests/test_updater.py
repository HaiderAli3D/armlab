"""Update check (server/updater.py): never touches the network or installs anything here."""
import io
import json
import ssl
import sys

import pytest

from server import updater as upd


def test_version_sha():
    assert upd.version_sha("2026-12-06 10:00 abc1234") == "abc1234"
    assert upd.version_sha("2026-12-06 10:00 ABC1234 +changes") == "abc1234"
    assert upd.version_sha("unknown") is None
    assert upd.version_sha(None) is None
    assert upd.version_sha("2026-12-06 10:00 zzzz") is None


def test_is_newer():
    full = "abc1234" + "0" * 33
    assert not upd.is_newer("abc1234", full)
    assert upd.is_newer("abc1234", "def5678" + "0" * 33)
    assert not upd.is_newer(None, full)
    assert not upd.is_newer("abc1234", None)


def test_git_checkout_never_updates(tmp_path):
    calls = []
    u = upd.Updater(root=tmp_path, fetch=lambda: calls.append(1) or {"sha": "f" * 40, "name": "x"})
    st = u.check()
    assert st["enabled"] is False and st["available"] is False
    assert calls == []
    assert u.apply()["ok"] is False


def test_update_available_and_offline(tmp_path):
    (tmp_path / "VERSION").write_text("2026-12-01 09:00 abc1234\n")
    rel = {"sha": "abc1234" + "0" * 33, "name": "2026-12-01 09:00"}
    u = upd.Updater(root=tmp_path, fetch=lambda: rel)
    assert u.check()["available"] is False
    rel = {"sha": "def5678" + "0" * 33, "name": "2026-12-06 10:00"}
    st = u.check()
    assert st["available"] is True and st["latest"] == "2026-12-06 10:00"
    assert st["version"] == "2026-12-01 09:00 abc1234"
    # Offline later: keep what we knew, no error.
    u.fetch = lambda: None
    assert u.check()["available"] is True


def test_fetch_release_parses_github(monkeypatch):
    body = json.dumps({"target_commitish": "DEF5678" + "0" * 33,
                       "name": "ArmLab installer (2026-12-06 10:00 def5678)"}).encode()

    monkeypatch.setattr(upd.urllib.request, "urlopen", lambda req, timeout, context: io.BytesIO(body))
    assert upd.fetch_release() == {"sha": "def5678" + "0" * 33, "name": "2026-12-06 10:00"}

    def boom(req, timeout, context):
        raise OSError("offline")
    monkeypatch.setattr(upd.urllib.request, "urlopen", boom)
    assert upd.fetch_release() is None


def test_failed_check_is_reported_and_retried_soon(tmp_path):
    (tmp_path / "VERSION").write_text("2026-12-01 09:00 abc1234\n")
    u = upd.Updater(root=tmp_path, fetch=lambda: None)
    st = u.check()
    assert st["check_failed"] is True and st["available"] is False
    assert u.next_check_s() == upd.RETRY_S
    u.fetch = lambda: {"sha": "def5678" + "0" * 33, "name": "2026-12-06 10:00"}
    st = u.check()
    assert st["check_failed"] is False and st["available"] is True
    assert u.next_check_s() == upd.CHECK_EVERY_S


def test_failed_check_says_why(monkeypatch, capsys):
    def boom(req, timeout, context):
        raise OSError("CERTIFICATE_VERIFY_FAILED")
    monkeypatch.setattr(upd.urllib.request, "urlopen", boom)
    assert upd.fetch_release() is None
    assert "CERTIFICATE_VERIFY_FAILED" in capsys.readouterr().out


def test_tls_uses_the_system_verifier_and_still_verifies(monkeypatch):
    truststore = pytest.importorskip("truststore")
    ctx = upd.tls_context()
    assert isinstance(ctx, truststore.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    monkeypatch.setitem(sys.modules, "truststore", None)    # not installed
    ctx = upd.tls_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
