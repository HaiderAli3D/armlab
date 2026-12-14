"""Inverse kinematics for the "ik_target" command (PROTOCOL.md "ik_target").

Pure Python (no numpy: the installer ships only pyserial, fastapi, uvicorn, truststore and
websockets). A port of armkit's kinematics (model.py, ik.py), which is itself a port of
web/js/kinematics.js, so all three give the same numbers. The geometry comes from the URDF the 3D
view uses (web/vendor/so101/so101_new_calib.urdf).

Base frame = base_link: x forward (shoulder_pan 0), y left, z up, metres. Poses are in ArmLab user
units: degrees for joints 0..4, gripper % open.

Damped least squares (the 3D view's defaults, web/js/kinematics.js IK_DEFAULTS):
    e = target - tip, J = position Jacobian of joints 0..3 (3 x 4, m/rad)
    dq = J^T (J J^T + lambda^2 I)^-1 e, each step at most 8 degrees, kept inside the limits
40 steps (always an even count: out of reach the solver bounces between two poses, and an odd
count would hand back the other one every frame, so the arm would shake), stop at 0.5 mm.
With a pitch, one more row aims the gripper (PITCH_WEIGHT metres per radian of pitch error).
wrist_roll does not move the tip: it is set straight from "roll".
"""

from __future__ import annotations

import math
import re
from functools import lru_cache
from pathlib import Path

URDF_PATH = Path(__file__).resolve().parent.parent / "web" / "vendor" / "so101" / "so101_new_calib.urdf"
JOINTS = ("shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper")
TIP_JOINT = "gripper_frame_joint"
ROOT = "base_link"

LAMBDA = 0.05
ITERS = 40
TOL_M = 0.0005
MAX_STEP_DEG = 8.0
PITCH_WEIGHT = 0.1        # metres per radian of pitch error (1 degree counts like ~1.7 mm)
OK_MM = 5.0               # ok: the tip ends this close to the target (the 3D view's red threshold)
OK_PITCH_DEG = 5.0        # ... and, with a pitch, the gripper points this close to it

I3 = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))


# ---------------------------------------------------------------- 3-vectors and 3x3 matrices
def _mm(A, B):
    return tuple(tuple(sum(A[i][k] * B[k][j] for k in range(3)) for j in range(3)) for i in range(3))


def _mv(A, v):
    return (A[0][0] * v[0] + A[0][1] * v[1] + A[0][2] * v[2],
            A[1][0] * v[0] + A[1][1] * v[1] + A[1][2] * v[2],
            A[2][0] * v[0] + A[2][1] * v[1] + A[2][2] * v[2])


def _add(a, b):
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _norm(v):
    return math.sqrt(sum(x * x for x in v))


def rpy_to_matrix(r, p, y):
    """URDF rpy = fixed-axis roll, pitch, yaw: R = Rz(yaw) Ry(pitch) Rx(roll)."""
    cr, sr, cp, sp, cy, sy = math.cos(r), math.sin(r), math.cos(p), math.sin(p), math.cos(y), math.sin(y)
    return ((cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr),
            (sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr),
            (-sp, cp * sr, cp * cr))


def axis_angle(axis, q):
    """Rotation by q radians about a unit axis (Rodrigues)."""
    x, y, z = axis
    c, s = math.cos(q), math.sin(q)
    t = 1.0 - c
    return ((t * x * x + c, t * x * y - s * z, t * x * z + s * y),
            (t * x * y + s * z, t * y * y + c, t * y * z - s * x),
            (t * x * z - s * y, t * y * z + s * x, t * z * z + c))


def solve(A, b):
    """A x = b for a small square system (Gaussian elimination, partial pivoting). None if singular."""
    n = len(b)
    M = [list(A[i]) + [b[i]] for i in range(n)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(M[r][c]))
        if abs(M[p][c]) < 1e-15:
            return None
        M[c], M[p] = M[p], M[c]
        for r in range(c + 1, n):
            f = M[r][c] / M[c][c]
            if f:
                for k in range(c, n + 1):
                    M[r][k] -= f * M[c][k]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        x[r] = (M[r][n] - sum(M[r][k] * x[k] for k in range(r + 1, n))) / M[r][r]
    return x


# ---------------------------------------------------------------- URDF
def _attrs(xml, tag):
    m = re.search("<" + tag + r"(?=[ />])[^>]*", xml)
    return dict(re.findall(r'([a-z_]+)="([^"]*)"', m.group(0))) if m else {}


def _vec(s):
    return tuple(float(v) for v in s.split()) if s and s.strip() else (0.0, 0.0, 0.0)


class Joint:
    __slots__ = ("name", "parent", "child", "R", "p", "axis", "lower", "upper")


@lru_cache(maxsize=8)
def model(dirs=(1, 1, 1, 1, 1, 1)):
    """(6 motor joints, tip joint). A joint whose config dir is -1 gets its axis flipped, so every
    angle is in the direction the user sees (like kinematics.js parseUrdf)."""
    text = URDF_PATH.read_text(encoding="utf-8")
    xml = re.sub(r"<!--[\s\S]*?-->", "", text)
    xml = re.sub(r"<transmission\b[\s\S]*?</transmission>", "", xml)
    by_name = {}
    for head, body in re.findall(r"<joint\s([^>]*)>([\s\S]*?)</joint>", xml):
        a = _attrs("<joint " + head + ">", "joint")
        if "type" not in a:
            continue
        o, lim = _attrs(body, "origin"), _attrs(body, "limit")
        j = Joint()
        j.name, j.parent, j.child = a["name"], _attrs(body, "parent").get("link"), _attrs(body, "child").get("link")
        j.R, j.p = rpy_to_matrix(*_vec(o.get("rpy"))), _vec(o.get("xyz"))
        j.axis = _vec(_attrs(body, "axis").get("xyz"))
        j.lower, j.upper = float(lim.get("lower", 0)), float(lim.get("upper", 0))
        by_name[j.name] = j
    joints = [by_name.get(n) for n in JOINTS]
    tip = by_name.get(TIP_JOINT)
    if any(j is None for j in joints) or tip is None:
        raise ValueError("URDF: joint missing")
    for i, j in enumerate(joints):
        if i < len(dirs) and dirs[i] == -1:
            j.axis = tuple(-v for v in j.axis)
            j.lower, j.upper = -j.upper, -j.lower
    return tuple(joints), tip


def forward(q_deg, dirs=(1, 1, 1, 1, 1, 1)):
    """FK of joints 0..4 (degrees). Returns (joint_p, joint_z, tip_R, tip_p), base frame, metres."""
    joints, tip = model(tuple(dirs))
    frames = {ROOT: (I3, (0.0, 0.0, 0.0))}
    joint_p, joint_z = [], []
    for i, j in enumerate(joints[:5]):
        Rp, pp = frames[j.parent]
        A_R, A_p = _mm(Rp, j.R), _add(pp, _mv(Rp, j.p))
        frames[j.child] = (_mm(A_R, axis_angle(j.axis, math.radians(q_deg[i]))), A_p)
        joint_p.append(A_p)
        joint_z.append(_mv(A_R, j.axis))
    Rp, pp = frames[tip.parent]
    return joint_p, joint_z, _mm(Rp, tip.R), _add(pp, _mv(Rp, tip.p))


def tip_xyz(pose, dirs=(1, 1, 1, 1, 1, 1)):
    """Where the gripper tip is (metres, base frame) for a pose (5 or 6 user values)."""
    return forward([float(v or 0.0) for v in list(pose)[:5]] + [0.0] * (5 - len(pose)), dirs)[3]


def _forward_dir(joint_z, pan_rad):
    return _mv(axis_angle(joint_z[0], pan_rad), (1.0, 0.0, 0.0))


def _pitch(tip_R, fwd):
    a = (tip_R[0][2], tip_R[1][2], tip_R[2][2])
    return math.atan2(a[2], _dot(a, fwd))


def _pitch_row(joint_z, tip_R, fwd):
    a = (tip_R[0][2], tip_R[1][2], tip_R[2][2])
    s, c = a[2], _dot(a, fwd)
    row = []
    for k in range(4):
        w = joint_z[k]
        da = _cross(w, a)
        dfwd = _cross(w, fwd) if k == 0 else (0.0, 0.0, 0.0)
        ds, dc = da[2], _dot(da, fwd) + _dot(a, dfwd)
        row.append((c * ds - s * dc) / (c * c + s * s))
    return row


def _wrap(a):
    return (a + math.pi) % (2 * math.pi) - math.pi


def solve_ik(xyz, seed, limits, pitch_deg=None, dirs=(1, 1, 1, 1, 1, 1),
             lam=LAMBDA, iters=ITERS, tol=TOL_M, max_step_deg=MAX_STEP_DEG, fixed=()):
    """Joints 0..3 that put the tip at xyz (metres), starting from seed (5 user degrees; seed[4] =
    wrist_roll stays as it is). limits: 5 (lo, hi) pairs in degrees. Always gives its best try.
    fixed: joints (0..3) that are locked: they stay at their seed and the others solve without them.
    Returns (5 degrees, position error in metres, pitch error in degrees or None)."""
    free = [k for k in range(4) if k not in set(fixed)]
    target = tuple(float(v) for v in xyz)
    q = [float(v) for v in seed[:5]]
    lims = [(min(lo, hi), max(lo, hi)) for lo, hi in limits[:5]]
    for k in range(4):
        q[k] = min(max(q[k], lims[k][0]), lims[k][1])
    want = None if pitch_deg is None else math.radians(pitch_deg)
    iters = max(2, int(iters) + int(iters) % 2)
    lam2 = lam * lam
    for _ in range(iters):
        jp, jz, tR, tp = forward(q, dirs)
        e = list(_sub(target, tp))
        J = [[0.0] * 4 for _ in range(3)]
        for k in range(4):
            c = _cross(jz[k], _sub(tp, jp[k]))
            if k in free:
                J[0][k], J[1][k], J[2][k] = c
        if want is not None:
            fwd = _forward_dir(jz, math.radians(q[0]))
            e.append(PITCH_WEIGHT * _wrap(want - _pitch(tR, fwd)))
            J.append([PITCH_WEIGHT * v if k in free else 0.0
                      for k, v in enumerate(_pitch_row(jz, tR, fwd))])
        if _norm(e) < tol:
            break
        n = len(e)
        A = [[sum(J[r][k] * J[s][k] for k in range(4)) + (lam2 if r == s else 0.0) for s in range(n)]
             for r in range(n)]
        y = solve(A, e)
        if y is None:
            break
        dq = [math.degrees(sum(J[r][k] * y[r] for r in range(n))) for k in range(4)]
        if not all(math.isfinite(d) for d in dq):
            break
        big = max(abs(d) for d in dq)
        scale = max_step_deg / big if big > max_step_deg else 1.0
        for k in free:
            q[k] = min(max(q[k] + dq[k] * scale, lims[k][0]), lims[k][1])
    jp, jz, tR, tp = forward(q, dirs)
    err = _norm(_sub(target, tp))
    perr = None
    if want is not None:
        perr = abs(math.degrees(_wrap(want - _pitch(tR, _forward_dir(jz, math.radians(q[0]))))))
    return q, err, perr
