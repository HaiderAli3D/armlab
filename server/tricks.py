"""Trick storage and keyframe playback for ArmLab.

A trick is a list of keyframes ``{"pose": [pan, lift, elbow, wflex, wroll], "grip": pct, "t": secs}``
(see PROTOCOL.md "Trick JSON"). ``pose`` entries (or the whole pose) and ``grip`` may be null,
meaning "keep the previous value". ``t`` is the time from the previous keyframe at 100 % speed.

Built-in tricks live in ``tricks/builtin.json`` (a list); user tricks are one file each in
``tricks/user/<id>.json``.
"""

from __future__ import annotations

import bisect
import json
import math
import os
import re
from pathlib import Path

N_JOINTS = 5            # arm joints in a keyframe pose (gripper is separate)
LEAD_IN_DPS = 90.0      # max speed of the lead-in from the current pose to the first keyframe
LEAD_IN_MIN_S = 0.3     # minimum lead-in duration
MIN_SEG_S = 0.05        # guard against zero/negative segment durations
MAX_KEYFRAMES = 3000    # 5 min of leader recording at 10 Hz
INTERPS = ("cosine", "linear")
SOURCES = ("leader", "teach")
_RESERVED = re.compile(r"con|prn|aux|nul|com\d|lpt\d")
_ID_RE = re.compile(r"[^a-z0-9_-]+")


# --------------------------------------------------------------------------- storage

def _builtin_path(tricks_dir) -> Path:
    return Path(tricks_dir) / "builtin.json"


def _user_dir(tricks_dir) -> Path:
    return Path(tricks_dir) / "user"


def slugify(name: str) -> str:
    """Turn a display name into a safe file id (lowercase, a-z0-9_-)."""
    s = _ID_RE.sub("_", str(name).strip().lower()).strip("_")
    s = s[:40] or "trick"
    return f"{s}_trick" if _RESERVED.fullmatch(s) else s      # con.json cannot exist on Windows


def validate_trick(trick: dict) -> dict:
    """Validate and normalise a trick dict. Raises ValueError with a readable message."""
    if not isinstance(trick, dict):
        raise ValueError("trick must be an object")
    kfs = trick.get("keyframes")
    if not isinstance(kfs, list) or not kfs:
        raise ValueError("trick needs at least one keyframe")
    if len(kfs) > MAX_KEYFRAMES:
        raise ValueError(f"too many keyframes (max {MAX_KEYFRAMES})")
    out_kfs = []
    for i, kf in enumerate(kfs):
        if not isinstance(kf, dict):
            raise ValueError(f"keyframe {i} must be an object")
        pose = kf.get("pose")
        if pose is not None:
            if not isinstance(pose, list) or len(pose) != N_JOINTS:
                raise ValueError(f"keyframe {i}: pose must be {N_JOINTS} values or null")
            pose = [None if v is None else float(v) for v in pose]
            if any(v is not None and not math.isfinite(v) for v in pose):
                raise ValueError(f"keyframe {i}: pose values must be finite numbers")
        grip = kf.get("grip")
        if grip is not None:
            grip = float(grip)
            if not math.isfinite(grip):
                raise ValueError(f"keyframe {i}: grip must be a finite number")
            grip = min(100.0, max(0.0, grip))
        try:
            t = float(kf.get("t", 1.0))
        except (TypeError, ValueError):
            raise ValueError(f"keyframe {i}: t must be a number") from None
        if not math.isfinite(t) or t < 0 or t > 60:
            raise ValueError(f"keyframe {i}: t must be between 0 and 60 s")
        out = {"pose": pose, "grip": grip, "t": t}
        if kf.get("ease"):
            out["ease"] = True    # cosine-ease this segment even in a "linear" trick
        out_kfs.append(out)
    interp = trick.get("interp")
    interp = "cosine" if interp is None else interp
    if interp not in INTERPS:
        raise ValueError(f"interp must be one of {', '.join(INTERPS)}")
    source = trick.get("source")
    source = source if source in SOURCES else None
    name = str(trick.get("name") or trick.get("id") or "My trick")[:60]
    out_trick = {
        "id": slugify(trick.get("id") or name),
        "name": name,
        "icon": str(trick.get("icon") or "star")[:32],
        "desc": str(trick.get("desc") or "")[:200],
        "builtin": bool(trick.get("builtin", False)),
        "keyframes": out_kfs,
        "interp": interp,
        "source": source,
    }
    if trick.get("idle"):
        out_trick["idle"] = True      # a gentle looping animation (Tricks tab "Idle" group)
    return out_trick


def load_tricks(tricks_dir, user_dir=None) -> list[dict]:
    """Built-in tricks first (file order), then user tricks sorted by name. ``user_dir``: where
    the user's own are, when not in ``tricks_dir``/user (the desktop app).

    A broken user file is skipped (printed) rather than taking the app down.
    """
    tricks: list[dict] = []
    bp = _builtin_path(tricks_dir)
    if bp.exists():
        for t in json.loads(bp.read_text(encoding="utf-8")):
            t = dict(t)
            t["builtin"] = True
            tricks.append(t)
    builtin_ids = {t["id"] for t in tricks}
    user = []
    ud = Path(user_dir) if user_dir else _user_dir(tricks_dir)
    if ud.is_dir():
        for f in sorted(ud.glob("*.json")):
            try:
                t = validate_trick(json.loads(f.read_text(encoding="utf-8")))
            except (ValueError, TypeError, OverflowError, RecursionError, OSError) as e:
                print(f"[tricks] skipping {f.name}: {e}")
                continue
            t["builtin"] = False
            if t["id"] in builtin_ids:  # never shadow a builtin
                continue
            user.append(t)
    user.sort(key=lambda t: t["name"].lower())
    return tricks + user


def free_id(tid: str, tricks: list[dict]) -> str:
    """The id a user trick is stored under: a clash with a builtin gets a numeric suffix."""
    taken = {t["id"] for t in tricks if t.get("builtin")}
    out, n = tid, 2
    while out in taken:
        out, n = f"{tid}_{n}", n + 1
    return out


def save_trick(tricks_dir, trick: dict, user_dir=None) -> dict:
    """Validate and save a user trick to ``user/<id>.json``. Returns the stored trick.

    Builtin ids are reserved: a clash gets a numeric suffix.
    """
    t = validate_trick(trick)
    t["builtin"] = False
    t["id"] = free_id(t["id"], load_tricks(tricks_dir))
    ud = Path(user_dir) if user_dir else _user_dir(tricks_dir)
    ud.mkdir(parents=True, exist_ok=True)
    path = ud / f"{t['id']}.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(t, indent=2), encoding="utf-8")
    os.replace(tmp, path)  # atomic on the same volume
    return t


def delete_trick(tricks_dir, trick_id: str, user_dir=None) -> bool:
    """Delete a user trick. Builtins cannot be deleted. Returns True if a file was removed."""
    tid = slugify(trick_id)
    if tid != trick_id:
        return False
    path = (Path(user_dir) if user_dir else _user_dir(tricks_dir)) / f"{tid}.json"
    if path.exists():
        path.unlink()
        return True
    return False


def find_trick(tricks: list[dict], name: str) -> dict | None:
    for t in tricks:
        if t.get("id") == name:
            return t
    return None


# --------------------------------------------------------------------------- playback

def _ease(u: float) -> float:
    """Cosine ease-in-out on [0, 1] (zero velocity at both ends)."""
    u = min(1.0, max(0.0, u))
    return 0.5 - 0.5 * math.cos(math.pi * u)


class Player:
    """Time-parametrised target generator for a keyframe list.

    ``start_pose`` is the arm's current pose in user units (5 joint degrees + gripper %).
    Usage: call ``sample(dt)`` once per control cycle; it returns ``(pose6, progress)``, and
    ``(None, 1.0)`` once the trick is finished (the final pose is emitted exactly once first).

    Timing:
      * Lead-in (start pose -> first keyframe) lasts max(kf0.t, max_joint_delta / 90, 0.3) s,
        so it never exceeds 90 deg/s and never rushes the authored first segment.
      * Each later segment lasts its ``t``. Cosine easing inside every segment.
      * All durations are divided by speed_pct/100 (speed_pct clamped to 10..100), i.e. slower
        speeds stretch time; the 90 deg/s lead-in bound therefore always holds.
      * Gripper output is clamped to >= grip_floor (and <= 100).
      * With ``max_dps`` / ``max_grip_pps`` (the 100 % speed limits), every segment is stretched
        so the cosine ease's PEAK velocity (pi/2 x delta / t) stays within that limit, so after
        speed scaling playback never exceeds max speed x speed_pct, whatever ``t`` says.
      * ``loop=True`` (idle animations): after the lead-in the keyframes are a cycle that never
        ends. The last one goes straight to the first, in the first one's ``t``; progress is 0
        during the lead-in, then 0..1 per cycle.
      * ``ease_out=True``: a one-shot linear trick slows to rest over its last segment.
    """

    def __init__(self, keyframes, start_pose, speed_pct=100, grip_floor=0.0,
                 max_dps: float | None = None, max_grip_pps: float | None = None,
                 interp: str = "cosine", lead_in_dps: float | None = None,
                 lead_in_min_s: float = LEAD_IN_MIN_S, loop: bool = False, ease_out: bool = False):
        lead_in = float(lead_in_dps) if lead_in_dps and lead_in_dps > 0 else LEAD_IN_DPS
        if interp not in INTERPS:
            raise ValueError(f"unknown interp {interp!r}")
        self.interp = interp
        if not keyframes:
            raise ValueError("no keyframes")
        if start_pose is None or len(start_pose) != N_JOINTS + 1:
            raise ValueError("start_pose must have 6 values")
        self.grip_floor = float(grip_floor or 0.0)
        self.speed_pct = min(100.0, max(10.0, float(speed_pct or 100)))
        start = [float(v) if v is not None else 0.0 for v in start_pose]

        # Resolve nulls into full 6-vectors (each keyframe inherits from the previous one).
        poses: list[list[float]] = []
        durs: list[float] = []
        # Segment i is eased when the trick is cosine, it is the lead-in (i == 0), or its
        # keyframe asks for it ("ease": true: hand keyframes and joins in a recorded trick).
        self._eased: list[bool] = []
        prev = list(start)
        for kf in keyframes:
            cur = list(prev)
            pose = kf.get("pose")
            if pose is not None:
                for j in range(N_JOINTS):
                    if j < len(pose) and pose[j] is not None:
                        cur[j] = float(pose[j])
            if kf.get("grip") is not None:
                cur[N_JOINTS] = float(kf["grip"])
            cur[N_JOINTS] = self._clamp_grip(cur[N_JOINTS])
            poses.append(cur)
            durs.append(max(MIN_SEG_S, float(kf.get("t", 1.0) or 0.0)))
            self._eased.append(len(durs) == 1 or interp == "cosine" or bool(kf.get("ease")))
            prev = cur
        self.loop = bool(loop)
        if self.loop:
            # closing segment, last keyframe -> first (already resolved, so nulls can't drift)
            poses.append(list(poses[0]))
            durs.append(durs[0])
            self._eased.append(interp == "cosine" or bool(keyframes[0].get("ease")))

        # Lead-in limits joint (not gripper) speed to LEAD_IN_DPS.
        max_delta = max(abs(poses[0][j] - start[j]) for j in range(N_JOINTS))
        durs[0] = max(durs[0], max_delta / lead_in, lead_in_min_s)

        # Peak-velocity bound per segment (unscaled; the speed scaling below applies equally to
        # the durations and to the allowed speed, so it is enough to bound the 100 % timing).
        pts = [start] + poses
        for i in range(len(durs)):
            a, b = pts[i], pts[i + 1]
            # cosine ease peaks at pi/2 x the mean speed; a linear segment runs at its mean speed
            # (segment 0, the lead-in, is always eased)
            f = math.pi / 2 if self._eased[i] else 1.0
            need = 0.0
            if max_dps and max_dps > 0:
                need = max(abs(b[j] - a[j]) for j in range(N_JOINTS)) * f / max_dps
            if max_grip_pps and max_grip_pps > 0:
                need = max(need, abs(b[N_JOINTS] - a[N_JOINTS]) * f / max_grip_pps)
            durs[i] = max(durs[i], need)
        # Twice the time, decelerating evenly: starts at the linear speed and ends at rest.
        self._ease_out = bool(ease_out) and not self.loop and not self._eased[-1]
        if self._ease_out:
            durs[-1] *= 2

        scale = 100.0 / self.speed_pct
        self._points = [start] + poses          # segment i goes points[i] -> points[i+1]
        self._durs = [d * scale for d in durs]
        self._ends = []
        acc = 0.0
        for d in self._durs:
            acc += d
            self._ends.append(acc)
        self.duration = acc
        self.t = 0.0
        self._done = False

    def _clamp_grip(self, g: float) -> float:
        return min(100.0, max(self.grip_floor, g))

    def pose_at(self, t: float) -> list[float]:
        """Interpolated 6-value pose at absolute time t (clamped to [0, duration])."""
        t = min(max(t, 0.0), self.duration)
        i = min(bisect.bisect_left(self._ends, t), len(self._ends) - 1)
        seg_start = self._ends[i - 1] if i > 0 else 0.0
        a, b = self._points[i], self._points[i + 1]
        if self._durs[i] > 0:
            u = min(1.0, max(0.0, (t - seg_start) / self._durs[i]))
            if self._eased[i]:
                u = _ease(u)
            elif self._ease_out and i == len(self._durs) - 1:
                u = u * (2.0 - u)
        else:
            u = 1.0
        out = [a[j] + (b[j] - a[j]) * u for j in range(N_JOINTS + 1)]
        out[N_JOINTS] = self._clamp_grip(out[N_JOINTS])
        return out

    @property
    def done(self) -> bool:
        return self._done

    def sample(self, dt: float):
        """Advance by dt seconds. Returns (pose6, progress 0..1) or (None, 1.0) when done."""
        if self._done:
            return None, 1.0
        if self.loop:
            self.t += max(0.0, float(dt))
            lead = self._ends[0]
            if self.t < lead:
                return self.pose_at(self.t), 0.0
            cycle = self.duration - lead
            self.t = lead + (self.t - lead) % cycle
            return self.pose_at(self.t), (self.t - lead) / cycle
        if self.t >= self.duration:
            # Final pose was already emitted on the previous call.
            self._done = True
            return None, 1.0
        self.t = min(self.duration, self.t + max(0.0, float(dt)))
        progress = self.t / self.duration if self.duration > 0 else 1.0
        return self.pose_at(self.t), progress
