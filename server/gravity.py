"""How hard gravity pulls on the arm's joints (shared by the simulator and the stall assist).

Torque (N.m) that holds each link up = kc*cos(a) + ks*sin(a), a = its angle (the sum of the joint
angles from joint 2 on). From the URDF masses, wrist roll 0 and gripper 30 % open; a joint also
carries the links after it. test_telemetry.py checks this against the model in kinematics.js.
"""
from __future__ import annotations

import math

GRAVITY = {2: (-0.0859, -0.4022), 3: (-0.3356, -0.0124), 4: (-0.1168, -0.0039)}   # by motor id


def hold_torques(angles: dict[int, float]) -> dict[int, float]:
    """{motor id 2, 3, 4: joint angle in radians} -> {id: torque in N.m that holds it up}, signed
    like the joint's position."""
    a, part = 0.0, {}
    for s, (kc, ks) in GRAVITY.items():
        a += angles[s]
        part[s] = kc * math.cos(a) + ks * math.sin(a)
    return {4: part[4], 3: part[3] + part[4], 2: part[2] + part[3] + part[4]}
