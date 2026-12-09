"""Shared test setup."""
import pytest


@pytest.fixture(autouse=True)
def _own_server_file(tmp_path, monkeypatch):
    """A test that serves ArmLab for real (runner.ServerHandle) writes server.json: never the
    user's own ~/.armlab/server.json, which tells their scripts where their ArmLab is."""
    monkeypatch.setenv("ARMLAB_SERVER_FILE", str(tmp_path / "armlab-home" / "server.json"))
