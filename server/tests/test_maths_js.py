"""Runs the Maths tab's JavaScript tests (kinematics.test.mjs) when node is installed."""
import shutil
import subprocess
from pathlib import Path

import pytest


def test_kinematics_js():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    r = subprocess.run([node, "--test", str(Path(__file__).with_name("kinematics.test.mjs"))],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
