"""Build web/port/armlab_port-<version>-py3-none-any.whl from armlab_port/.

ArmLab serves it to the user's own Python (Arms menu, "Use it from your own Python program"). It is
committed, because everything in web/ ships with every kind of ArmLab without further work.

    python tools/build_port_wheel.py

The same source always gives the same bytes, and the version is made from the content: pip does
nothing when the version it is asked to install is already there. server/tests/test_armlab_port.py
fails when the wheel does not match the source.
"""
from __future__ import annotations

import base64
import hashlib
import io
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "armlab_port"
OUT = ROOT / "web" / "port"
# One line, because each line of a .pth is run by itself. Silent when the package was deleted by hand.
PTH = b"import os; exec('try:\\n import armlab_port._hook\\nexcept Exception:\\n pass')\n"


def build() -> tuple[str, bytes]:
    files = {f"armlab_port/{p.name}": p.read_bytes().replace(b"\r\n", b"\n")
             for p in sorted(SRC.glob("*.py"))}
    files["armlab_port.pth"] = PTH
    digest = hashlib.sha256(b"".join(n.encode() + b"\0" + d + b"\0" for n, d in files.items()))
    version = f"1.0.{int(digest.hexdigest()[:8], 16)}"
    info = f"armlab_port-{version}.dist-info"
    files[f"{info}/METADATA"] = (
        "Metadata-Version: 2.1\nName: armlab-port\n"
        f"Version: {version}\n"
        "Summary: Use ArmLab's virtual SO-101 arm like a real one\n"
        "License: MIT\nRequires-Python: >=3.8\nRequires-Dist: pyserial>=3.5\n").encode()
    files[f"{info}/WHEEL"] = (b"Wheel-Version: 1.0\nGenerator: armlab\n"
                              b"Root-Is-Purelib: true\nTag: py3-none-any\n")
    record = "".join(
        f"{n},sha256={base64.urlsafe_b64encode(hashlib.sha256(d).digest()).rstrip(b'=').decode()},{len(d)}\n"
        for n, d in files.items())
    files[f"{info}/RECORD"] = (record + f"{info}/RECORD,,\n").encode()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:      # stored: no zlib differences
        for name, content in files.items():
            zi = zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0))
            zi.create_system, zi.external_attr = 3, 0o644 << 16
            z.writestr(zi, content)
    return f"armlab_port-{version}-py3-none-any.whl", buf.getvalue()


def main() -> None:
    name, content = build()
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("*.whl"):
        old.unlink()
    (OUT / name).write_bytes(content)
    print(f"Wrote {OUT / name} ({len(content)} bytes)")


if __name__ == "__main__":
    main()
