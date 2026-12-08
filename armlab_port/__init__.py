"""Use ArmLab's virtual arm like a real SO-101: open port "ARMLAB" with pyserial, the Feetech SDK or
LeRobot. Installing the package is enough; nothing has to be imported.

    python -m armlab_port                       is the virtual arm ready?
    python -m armlab_port lerobot-calibration   make the calibration file LeRobot asks for
"""
from . import _hook  # noqa: F401  (for a copy of this folder that was not installed with pip)
