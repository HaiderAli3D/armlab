"""Where ArmLab finds its program files and where it keeps the user's own.

A checkout and the browser install keep both in one folder. The desktop app sets
ARMLAB_DATA_DIR before it imports the server, because its program folder is replaced by every
update and must hold nothing of the user's.
"""
from __future__ import annotations

import os
from pathlib import Path

RESOURCE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("ARMLAB_DATA_DIR") or RESOURCE_DIR).resolve()
