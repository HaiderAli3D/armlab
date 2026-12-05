"""Motor setup: scan a servo bus, find shared / wrong-baud IDs and (re)number motors.

PROTOCOL.md "Motor setup". Pure functions that take a bus (FeetechBus | SimBus | LeaderBusGuard)
plus ``SetupSession``, the wizard state machine. The bus functions are called by app.py inside
the arm's / leader's ``run_exclusive`` (that controller thread owns the bus); the session's
state-only methods are lock-free and called from the asyncio thread.

Facts this relies on: STS3215 ships as ID 1 @ 1 Mbaud. There is no per-motor addressing: every
motor on ID N executes a packet sent to N and they all reply at once, so an ID or baud is only
ever written when the last probe of that ID classified it "ok" (exactly one motor).
"""
from __future__ import annotations

import json
import os
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from .feetech import BAUD_CODES, BROADCAST_ID, REG, decode_sm

JOINT_IDS = (1, 2, 3, 4, 5, 6)
PARK_BASE = 10
SCAN_IDS = range(0, 253)
SWEEP_BAUDS = (1_000_000, 500_000, 250_000, 128_000, 115_200, 57_600)
TARGET_BAUD = 1_000_000
LOOSE_ORDER = (6, 5, 4, 3, 2, 1)
WIGGLE_MOVING_TICKS = 12
WIGGLE_FOUND_TICKS = 120
WIGGLE_HELP_S = 8.0
TOTAL = 6
STEPS_PER_DEG = 4096.0 / 360.0

_TORQUE = REG["Torque_Enable"]
_LOCK = REG["Lock"]
_ID = REG["ID"]
_BAUD = REG["Baud_Rate"]
_POS = REG["Present_Position"]
_MODEL = REG["Model_Number"]

# English fallback texts (the frontend renders its own friendly text per key).
TEXTS = {
    "all_good": "All 6 motors answer, each with its own number.",
    "no_motors": "I can't hear any motors. Is the power plugged in and the cable connected?",
    "duplicates": "Several motors share number {ids}, so they talk over each other. "
                  "Let's give each one its own number.",
    "missing": "I can't hear motor {ids}. Check its cable.",
    "missing_many": "I can't hear motors {ids}. Check their cables.",
    "wrong_baud": "Motor {id} talks at the wrong speed.",
    "unexpected": "Some motors have unusual numbers ({ids}).",
    "already_good": "Good news: every motor already has its own number!",
    "chain_step_1": "Start with no motor cables plugged in. Plug ONE cable from the board "
                    "into the first motor (the base).",
    "chain_step": "Plug ONE more cable: from the last motor you connected into the next "
                  "motor (motor {k}).",
    "chain_step_last": "Plug in the last cable: into the gripper motor. Now everything is "
                       "plugged in.",
    "parked_missing": "I lost a motor I already numbered. Are all the cables you plugged in "
                      "pushed in all the way?",
    "parked_collision": "Two motors answer to number {id}. Choose 'Loose motors' and number "
                        "them one by one.",
    "none_new": "I can't hear a new motor. Is the cable pushed in all the way?",
    "none_new_power": "I can't hear a new motor. Is the cable pushed in all the way, and is "
                      "the power on?",
    "none_new_loose": "I can't hear a motor. Is it plugged in and is the power on?",
    "too_many": "I can hear {n} new motors. Unplug the last cable and add motors one at a time.",
    "too_many_shared": "Two new motors popped up at once. Unplug the last cable and add "
                       "motors one at a time.",
    "too_many_loose": "I can hear {n} motors. Connect only the {joint} motor.",
    "loose_wrong_motor": "That motor already got number {id}. Connect the {joint} motor instead.",
    "wiggle": "Wiggle the {joint} gently back and forth.",
    "wiggle_help": "Nothing yet? Try the other joints one at a time. When the meter fills up, "
                   "tap the joint you moved.",
    "which_joint": "I felt it! Which joint did you move? Tap it.",
    "pick_joint": "Tap the joint you moved first.",
    "parked_glitch": "Hmm, that answer was a bit noisy. Checking again…",
    "finish_retry": "Almost done! Press Try again to give the motors their real numbers.",
    "found": "That's the {joint}!",
    "assigned": "Got it: that's the {joint}.",
    "done": "All 6 motors are numbered! Next: calibrate the {arm}.",
    "loose_step": "Connect ONLY the {joint} motor to the board (one cable, nothing else).",
    "loose_found": "{joint} is now motor {j}!",
    "loose_already": "{joint} already is motor {j}!",
    "loose_done": "All 6 motors are numbered! Build the arm, plug everything in, then calibrate.",
    "write_failed": "The motor didn't accept its new number. Check the cable and try again.",
    "verify_failed": "Something is still not right after numbering. {summary}",
    "bus_error": "Lost contact with the board. Check the USB cable.",
    "too_many_ok": "I can hear more than one motor on that number. Connect only one.",
    "none_ok": "I can't hear that motor any more. Check the cable.",
    "id_taken": "Another motor already uses number {id}.",
    "joint_taken": "That joint is already motor {id}. Tap a different one or go Back.",
    "finish_first": "Finish all 6 motors first",
}


def text(key: str, **params) -> str:
    t = TEXTS.get(key, key)
    try:
        return t.format(**params)
    except (KeyError, IndexError, ValueError):
        return t


class MotorSetupError(Exception):
    """A setup step failed. ``key`` is a message key (TEXTS), ``str()`` is friendly English."""

    def __init__(self, key: str, **params):
        self.key = key
        self.params = params
        super().__init__(text(key, **params))


def _fmt_ids(ids) -> str:
    ids = [str(i) for i in ids]
    if len(ids) <= 1:
        return "".join(ids)
    return ", ".join(ids[:-1]) + " and " + ids[-1]


# ============================================================================ bus functions
def probe(bus, sid: int) -> dict:
    """{"status": "ok"|"none"|"collision", "model": int|None} for one id at the bus baud.
    Identical PING replies from several motors can overlap cleanly, so an "ok" ping is followed
    by two position reads (positions differ between motors) and a model read.
    A single garbled reply can also be line noise / late USB timing on a lone motor, so a
    garbled result is only called a collision when it repeats (2 of 3 tries)."""
    st, _raw = bus.ping_raw(sid)
    if st == "none":
        return {"status": "none", "model": None}
    if st != "ok":
        again = [bus.ping_raw(sid)[0] for _ in range(2)]
        garbled = 1 + sum(1 for s in again if s not in ("ok", "none"))
        if garbled >= 2:
            return {"status": "collision", "model": None}
        if "ok" not in again:
            return {"status": "none", "model": None}
    a = bus.read_raw(sid, _POS[0], _POS[1])
    b = bus.read_raw(sid, _POS[0], _POS[1])
    m = bus.read_raw(sid, _MODEL[0], _MODEL[1])
    sts = [a[0], b[0], m[0]]
    bad = sum(1 for s in sts if s == "garbled")
    if bad == 1:                      # one glitch: read once more before calling it a collision
        c = bus.read_raw(sid, _POS[0], _POS[1])
        if c[0] == "garbled":
            bad = 2
        if m[0] == "garbled" and c[0] == "ok":
            m = bus.read_raw(sid, _MODEL[0], _MODEL[1])
    if bad >= 2:
        return {"status": "collision", "model": None}
    return {"status": "ok", "model": m[2] if m[0] == "ok" else None}


def summarize(res: dict) -> tuple[str, str]:
    dup, miss, wb, unexp = (res.get("duplicates") or [], res.get("missing") or [],
                            res.get("wrong_baud") or [], res.get("unexpected_ids") or [])
    if not res.get("motors") and not dup:
        return "no_motors", text("no_motors")
    parts: list[tuple[str, str]] = []
    if dup:
        parts.append(("duplicates", text("duplicates", ids=_fmt_ids(dup))))
    wb_ids = {w["id"] for w in wb}
    miss_shown = [] if dup else [i for i in miss if i not in wb_ids]
    if miss_shown:
        parts.append(("missing", text("missing" if len(miss_shown) == 1 else "missing_many",
                                      ids=_fmt_ids(miss_shown))))
    if wb:
        parts.append(("wrong_baud", text("wrong_baud", id=_fmt_ids([w["id"] for w in wb]))))
    if unexp:
        parts.append(("unexpected", text("unexpected", ids=", ".join(str(i) for i in unexp))))
    if not parts:
        return "all_good", text("all_good")
    if len(parts) == 1:
        return parts[0]
    return "mixed", " ".join(p[1] for p in parts[:2]) + " Let's number the motors."


SHARED_TRIES = 5      # shared_id_suspect: pings + position reads of the suspect id


def shared_id_suspect(bus, sid: int = 1, tries: int = SHARED_TRIES) -> bool:
    """Hardware evidence (six factory-fresh motors all on ID 1): the replies to id 1 collide
    on the wire, so over a few tries they come back as a MIX of clean packets, partial
    fragments, bad checksums and silence. Called only when every other expected id is silent.
    True when id 1 looks shared: garbled bytes twice (or once, plus silence), or clean replies
    that come and go (intermittent)."""
    ok = garbled = none = 0
    for _ in range(int(tries)):
        for st in (bus.ping_raw(sid)[0], bus.read_raw(sid, _POS[0], _POS[1])[0]):
            if st == "ok":
                ok += 1
            elif st == "none":
                none += 1
            else:
                garbled += 1
    return garbled >= 2 or (garbled >= 1 and none >= 1) or (ok >= 1 and none >= 3)


def _with_shared_check(bus, res: dict, expected, checked) -> dict:
    """Every expected id but 1 is silent and 1 isn't already a duplicate: look closer at 1."""
    if 1 not in expected or 1 in res["duplicates"] or not getattr(bus, "ping_raw", None):
        return res
    others_ok = {m["id"] for m in res["motors"] if m["id"] in expected and m["id"] != 1}
    if others_ok:
        return res
    if not shared_id_suspect(bus, 1):
        return res
    ok = {m["id"]: m for m in res["motors"] if m["id"] != 1}
    return make_result(ok, set(res["duplicates"]) | {1}, list(checked), expected, res.get("ms", 0))


def scan(bus, ids=SCAN_IDS, bauds=(TARGET_BAUD,), expected=JOINT_IDS,
         shared_check: bool = False) -> dict:
    """Probe every id at every baud (later bauds only for ids not seen yet). The bus baud is
    always restored. Returns a ScanResult (JSON-safe dict). ``shared_check`` (connect and the
    Motors tab health check): when only id 1 (or nothing) answers, ``shared_id_suspect`` decides
    whether id 1 is really several motors talking over each other."""
    t0 = time.perf_counter()
    if not getattr(bus, "is_open", True):
        bus.open()
    orig = getattr(bus, "baud", TARGET_BAUD)
    ok: dict[int, dict] = {}
    coll: set[int] = set()
    checked = []
    try:
        for n, b in enumerate(bauds):
            bus.set_baud(b)
            checked.append(int(b))
            for sid in ids:
                if n and (sid in ok or sid in coll):
                    continue
                p = probe(bus, sid)
                if p["status"] == "ok":
                    ok[sid] = {"id": sid, "model": p["model"], "baud": int(b)}
                elif p["status"] == "collision":
                    coll.add(sid)
        res = make_result(ok, coll, checked, expected, int((time.perf_counter() - t0) * 1000))
        if shared_check and TARGET_BAUD in checked:
            bus.set_baud(TARGET_BAUD)
            res = _with_shared_check(bus, res, expected, checked)
    finally:
        bus.set_baud(orig)
    return res


def make_result(ok: dict, coll: set, checked: list, expected=JOINT_IDS, ms: int = 0) -> dict:
    motors = [ok[i] for i in sorted(ok)]
    at1m = {m["id"] for m in motors if m["baud"] == TARGET_BAUD}
    dup = sorted(coll)
    res = {
        "ok": False,
        "baud": TARGET_BAUD,
        "bauds_checked": checked,
        "motors": motors,
        "duplicates": dup,
        "missing": [i for i in expected if i not in at1m and i not in coll],
        "wrong_baud": [{"id": m["id"], "baud": m["baud"]} for m in motors if m["baud"] != TARGET_BAUD],
        "unexpected_ids": sorted(i for i in at1m if i not in expected),
        "ms": ms,
    }
    res["ok"] = (at1m == set(expected) and not dup and not res["wrong_baud"]
                 and not res["unexpected_ids"])
    res["key"], res["summary"] = summarize(res)
    return res


def connect_check(bus, expected=JOINT_IDS) -> dict:
    """Scan at the bus baud only (what connect uses when ids 1..6 don't all answer)."""
    return scan(bus, bauds=(getattr(bus, "baud", TARGET_BAUD),), expected=expected,
                shared_check=True)


def relax_all(bus) -> None:
    bus.write(BROADCAST_ID, _TORQUE[0], 0, _TORQUE[1])


def _w(bus, sid, reg, value) -> bool:
    return bool(bus.write(sid, reg[0], int(value), reg[1]))


def _require_single(bus, sid: int) -> None:
    st = probe(bus, sid)["status"]
    if st == "collision":
        raise MotorSetupError("too_many_ok")
    if st != "ok":
        raise MotorSetupError("none_ok")


def set_id(bus, old_id: int, new_id: int, at_baud: int = TARGET_BAUD) -> None:
    """Give the ONLY motor on `old_id` (at `at_baud`) the id `new_id` and 1 Mbaud.
    Bus baud ends at 1M."""
    old_id, new_id = int(old_id), int(new_id)
    bus.set_baud(at_baud)
    try:
        _require_single(bus, old_id)
        if new_id != old_id and probe(bus, new_id)["status"] != "none":
            raise MotorSetupError("id_taken", id=new_id)
        relax_all(bus)
        _w(bus, old_id, _TORQUE, 0)
        if not _w(bus, old_id, _LOCK, 0):
            raise MotorSetupError("write_failed")
        if new_id != old_id:
            _w(bus, old_id, _ID, new_id)          # the ack may come from the new id: ignored
        if at_baud != TARGET_BAUD:
            _w(bus, new_id, _BAUD, BAUD_CODES[TARGET_BAUD])
            bus.set_baud(TARGET_BAUD)
        if not _w(bus, new_id, _LOCK, 1):
            raise MotorSetupError("write_failed")
    finally:
        bus.set_baud(TARGET_BAUD)
    if probe(bus, new_id)["status"] != "ok":
        raise MotorSetupError("verify_failed", summary="")


def set_baud(bus, sid: int, from_baud: int, to_baud: int = TARGET_BAUD) -> None:
    """Move the only motor on `sid` from `from_baud` to `to_baud`. Bus baud ends at to_baud."""
    sid = int(sid)
    if int(to_baud) not in BAUD_CODES:
        raise ValueError(f"unsupported baud {to_baud}")
    bus.set_baud(from_baud)
    try:
        _require_single(bus, sid)
        relax_all(bus)
        _w(bus, sid, _TORQUE, 0)
        if not _w(bus, sid, _LOCK, 0):
            raise MotorSetupError("write_failed")
        _w(bus, sid, _BAUD, BAUD_CODES[int(to_baud)])   # reply comes at the new speed: ignored
        bus.set_baud(to_baud)
        if not _w(bus, sid, _LOCK, 1):
            raise MotorSetupError("write_failed")
        if probe(bus, sid)["status"] != "ok":
            raise MotorSetupError("verify_failed", summary="")
    finally:
        bus.set_baud(to_baud)


def read_position(bus, sid: int) -> int | None:
    v = bus.read(int(sid), _POS[0], _POS[1])
    if v is None:
        return None
    return max(0, min(4095, decode_sm(v, 15)))


def session_path(cal_dir) -> Path:
    return Path(cal_dir) / "motor_setup.json"


def load_saved(cal_dir) -> dict | None:
    p = session_path(cal_dir)
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict) or d.get("arm") not in ("follower", "leader") \
            or d.get("method") not in ("chain", "loose"):
        return None
    return d


def write_saved(cal_dir, data: dict) -> None:
    p = session_path(cal_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def delete_saved(cal_dir) -> None:
    try:
        session_path(cal_dir).unlink()
    except OSError:
        pass


def saved_summary(d: dict | None) -> dict | None:
    if not d:
        return None
    parked = d.get("parked") or {}
    return {"arm": d["arm"], "method": d["method"], "step": int(d.get("step", 1)), "total": TOTAL,
            "parked_count": len(parked) if d["method"] == "chain" else len(d.get("loose_done") or [])}


# ============================================================================ the wizard
def _circ(a: int, b: int) -> int:
    d = abs(int(a) - int(b)) % 4096
    return min(d, 4096 - d)


class SetupSession:
    """Wizard state machine (PROTOCOL.md "Wizard step model")."""

    def __init__(self, arm: str, method: str, names: list[str], data: dict | None = None,
                 clock=time.monotonic):
        if method not in ("chain", "loose"):
            raise ValueError("method must be 'chain' or 'loose'")
        self.arm = arm
        self.method = method
        self.names = list(names) + [f"joint {k}" for k in range(len(names) + 1, TOTAL + 1)]
        self.clock = clock
        self.total = TOTAL
        self.step = 1
        self.phase = "instruct"
        self.key = ""
        self.params: dict = {}
        self.hint: dict | None = None
        self.error: dict | None = None
        self.found: dict | None = None
        self.parked: dict[int, int | None] = {}
        self.loose_done: list[int] = []
        self.last_scan: dict | None = None
        self.done: dict | None = None
        self.busy = False
        self.finishing = False          # chain: renaming parked ids -> joint ids has started
        self._parked_glitch = 0
        self._wig_reset()
        if data:
            self._load(data)
        self._instruct()
        if self.finishing:              # resumed mid-rename: Try again re-runs finish()
            self._set_error("finish_retry")

    # ---------------------------------------------------------------- helpers
    def _jname(self, j: int | None) -> str:
        if j is None or not 1 <= int(j) <= len(self.names):
            return "joint"
        return self.names[int(j) - 1]

    def _say(self, key: str, **params) -> None:
        self.key, self.params = key, params

    @staticmethod
    def _msg(key: str, params: dict | None = None) -> dict:
        p = dict(params or {})
        return {"key": key, "message": text(key, **p), "params": p}

    def _set_hint(self, key: str, **params) -> None:
        self.hint = self._msg(key, params)

    def _set_error(self, key: str, **params) -> None:
        self.phase = "error"
        self.error = self._msg(key, params)

    def _wig_reset(self) -> None:
        self.wig_id: int | None = None
        self.wig_base: int | None = None
        self.wig_delta = 0
        self.wig_moving = False
        self.wig_since: float | None = None
        self.wig_motion_at: float | None = None
        self._wig_hist: deque = deque(maxlen=50)

    def expected_joint(self) -> int:
        if self.method == "loose":
            return LOOSE_ORDER[self.step - 1]
        taken = {j for p, j in self.parked.items() if j is not None and p != PARK_BASE + self.step}
        if self.step not in taken:
            return self.step
        return next((j for j in JOINT_IDS if j not in taken), self.step)

    def _instruct(self) -> None:
        """(Re)enter the instruct phase of the current step."""
        self.phase = "instruct"
        self.hint = None
        self.error = None
        self.found = None
        self._wig_reset()
        k = self.step
        if self.method == "chain":
            self._say("chain_step", k=k, prev_k=k - 1)
        else:
            j = LOOSE_ORDER[k - 1]
            self._say("loose_step", joint=self._jname(j), j=j)

    # ---------------------------------------------------------------- bus steps
    def begin_scan(self, bus) -> dict | None:
        """Chain: a 1M scan first; if every motor already has its own number -> done."""
        if self.method != "chain":
            return None
        res = scan(bus)
        self.last_scan = res
        if res["ok"] and not self.parked:
            self._finish_good(res, "already_good")
        return res

    def _finish_good(self, res: dict, key: str) -> None:
        self.phase = "done"
        self.hint = self.error = None
        self.done = {"ok": bool(res["ok"]) if res else True, "scan": res}
        self._wig_reset()
        if key == "done":
            self._say("done", arm=self.arm)
        elif key == "loose_done":
            self._say("loose_done")
        else:
            self._say(key)

    def check(self, bus, bauds: bool = False) -> dict:
        """Scan for the current step and act on it (park / number one motor)."""
        if self.phase not in ("instruct", "error"):
            return self.to_frame()
        if self.finishing:              # a rename was interrupted: finish it (idempotent)
            self.finish(bus)
            return self.to_frame()
        try:
            if self.method == "chain":
                self._check_chain(bus, bauds)
            else:
                self._check_loose(bus, bauds)
        except MotorSetupError as e:
            if e.key in ("write_failed", "verify_failed"):
                self._set_error(e.key, **e.params)
            else:                       # the motor vanished / changed between scan and write
                self.phase = "instruct"
                self._set_hint(e.key, **e.params)
        except OSError:
            self._set_error("bus_error")
        return self.to_frame()

    def _check_chain(self, bus, bauds: bool) -> None:
        k = self.step
        target = PARK_BASE + k
        P = [PARK_BASE + i for i in range(1, k)]
        res = scan(bus, bauds=SWEEP_BAUDS if bauds else (TARGET_BAUD,))
        self.last_scan = res
        okb = {m["id"]: m["baud"] for m in res["motors"]}
        dup = set(res["duplicates"])
        self.error = None
        self.phase = "instruct"
        if k == 1 and not self.parked and res["ok"]:
            self._finish_good(res, "already_good")
            return
        for p in P:
            if p in dup:
                # Parked ids are unique by construction: the first time this is most likely a
                # noisy reply, so just look again; only a repeat is a real problem.
                self._parked_glitch += 1
                if self._parked_glitch < 2:
                    self._set_hint("parked_glitch")
                    return
                self._parked_glitch = 0
                self._set_error("parked_collision", id=p)
                return
        self._parked_glitch = 0
        if any(okb.get(p) != TARGET_BAUD for p in P):
            self._set_hint("parked_missing")
            return
        new_ok = [(i, b) for i, b in okb.items() if i not in P]
        new_coll = [d for d in dup if d not in P]
        n = len(new_ok) + 2 * len(new_coll)
        if n == 0:
            self._set_hint("none_new_power" if bauds else "none_new")
            return
        if n >= 2:
            if new_coll:
                self._set_hint("too_many_shared", k=k)
            else:
                self._set_hint("too_many", n=n, k=k)
            return
        x, b = new_ok[0]
        if not (x == target and b == TARGET_BAUD):
            set_id(bus, x, target, at_baud=b)
        self.hint = None
        self.parked[target] = None
        self.found = {"id": target, "from_id": x, "from_baud": b, "joint": None, "auto": False}
        self.phase = "wiggle"
        self._wig_reset()
        self.wig_id = target
        self.wig_since = self.clock()
        self._say("wiggle", joint=self._jname(self.expected_joint()))

    def _check_loose(self, bus, bauds: bool) -> None:
        k = self.step
        j = LOOSE_ORDER[k - 1]
        res = scan(bus)
        if not res["motors"] and not res["duplicates"] and bauds:
            res = scan(bus, bauds=SWEEP_BAUDS)
        self.last_scan = res
        self.error = None
        self.phase = "instruct"
        n = len(res["motors"]) + 2 * len(res["duplicates"])
        if n == 0:
            self._set_hint("none_new_loose")
            return
        if n >= 2:
            self._set_hint("too_many_loose", n=n, joint=self._jname(j))
            return
        m = res["motors"][0]
        x, b = m["id"], m["baud"]
        if x in self.loose_done and x != j:
            self._set_hint("loose_wrong_motor", id=x, joint=self._jname(j))
            return
        if x == j and b == TARGET_BAUD:
            key = "loose_already"
        else:
            set_id(bus, x, j, at_baud=b)
            key = "loose_found"
        self.hint = None
        self.found = {"id": j, "from_id": x, "from_baud": b, "joint": j, "auto": True}
        if j not in self.loose_done:
            self.loose_done.append(j)
        self.phase = "found"
        self._say(key, joint=self._jname(j), j=j)

    def finish(self, bus) -> dict | None:
        """Chain: rename parked ids -> joint ids and verify. Loose: nothing on the bus."""
        if self.method == "loose":
            if not (self.step == TOTAL and self.phase == "found"):
                raise MotorSetupError("finish_first")
            self._finish_good(None, "loose_done")
            return None
        joints = [self.parked.get(PARK_BASE + k) for k in range(1, TOTAL + 1)]
        if None in joints or sorted(joints) != list(JOINT_IDS):
            raise MotorSetupError("finish_first")
        # Idempotent: a retry after a partial rename (glitch, power, cable) skips the motors that
        # already moved (parked id silent, joint id answering) and renames the rest.
        self.finishing = True
        try:
            bus.set_baud(TARGET_BAUD)
            relax_all(bus)
            for k in range(1, TOTAL + 1):
                p, j = PARK_BASE + k, self.parked[PARK_BASE + k]
                sp = probe(bus, p)["status"]
                if sp == "none" and probe(bus, j)["status"] == "ok":
                    continue                                   # renamed by an earlier try
                if sp == "collision":
                    raise MotorSetupError("too_many_ok")
                if sp != "ok":
                    raise MotorSetupError("write_failed")
                if probe(bus, j)["status"] != "none":
                    raise MotorSetupError("id_taken", id=j)
                if not _w(bus, p, _LOCK, 0):
                    raise MotorSetupError("write_failed")
                _w(bus, p, _ID, j)
                if not _w(bus, j, _LOCK, 1):
                    raise MotorSetupError("write_failed")
            res = scan(bus)
        except MotorSetupError as e:
            self._set_error(e.key, **e.params)
            return None
        except OSError:
            self._set_error("bus_error")
            return None
        self.last_scan = res
        if not res["ok"]:
            self._set_error("verify_failed", summary=res["summary"])
            return res
        self.finishing = False
        self.parked = {}
        self._finish_good(res, "done")
        return res

    # ---------------------------------------------------------------- state-only steps
    def wiggle_sample(self, pos: int | None, now: float | None = None) -> bool:
        """Feed one Present_Position of the newly parked motor. True when the wiggle is found."""
        if self.phase != "wiggle" or pos is None:
            return False
        now = self.clock() if now is None else now
        if self.wig_base is None:
            self.wig_base = int(pos)
        self.wig_delta = max(self.wig_delta, _circ(pos, self.wig_base))
        old = None
        for t, p in self._wig_hist:
            if t <= now - 0.3:
                old = p
        if old is None and self._wig_hist:
            old = self._wig_hist[0][1]
        self.wig_moving = old is not None and _circ(pos, old) >= WIGGLE_MOVING_TICKS
        self._wig_hist.append((now, int(pos)))
        if self.wig_motion_at is None and self.wig_delta >= WIGGLE_MOVING_TICKS:
            self.wig_motion_at = now
        if self.wig_delta >= WIGGLE_FOUND_TICKS:
            self.phase = "found"
            self.hint = None
            since = 0.0 if self.wig_since is None else self.wig_motion_at - self.wig_since
            if since < WIGGLE_HELP_S:
                # Moved while the kid was asked to wiggle the expected joint: that's the one.
                j = self.expected_joint()
                self.parked[PARK_BASE + self.step] = j
                if self.found:
                    self.found["joint"] = j
                    self.found["auto"] = True
                self._say("found", joint=self._jname(j))
            else:
                # After the "try the other joints" hint we can't know which joint moved: ask.
                self.parked[PARK_BASE + self.step] = None
                if self.found:
                    self.found["joint"] = None
                    self.found["auto"] = False
                self._say("which_joint")
            return True
        return False

    def assign_joint(self, joint: int) -> None:
        joint = int(joint)
        if self.method != "chain":
            raise MotorSetupError("finish_first")
        if not 1 <= joint <= TOTAL:
            raise ValueError("joint must be 1..6")
        if self.phase not in ("wiggle", "found"):
            raise ValueError("Find the motor first")
        me = PARK_BASE + self.step
        for p, j in self.parked.items():
            if p != me and j == joint:
                raise MotorSetupError("joint_taken", id=p)
        self.parked[me] = joint
        if self.found:
            self.found["joint"] = joint
            self.found["auto"] = False
        self.phase = "found"
        self.hint = None
        self._say("assigned", joint=self._jname(joint))

    def next(self) -> bool:
        """Phase found -> next step. Returns True when this was the last step (finish now)."""
        if self.phase != "found":
            raise ValueError("Nothing found yet")
        if self.method == "chain" and self.parked.get(PARK_BASE + self.step) is None:
            raise MotorSetupError("pick_joint")
        if self.step >= self.total:
            return True
        self.step += 1
        self._instruct()
        return False

    def back(self) -> None:
        if self.phase == "done":
            return
        if self.finishing:              # motors may already carry their real numbers
            raise MotorSetupError("finish_retry")
        if self.method == "chain":
            if self.phase in ("wiggle", "found"):
                self.parked.pop(PARK_BASE + self.step, None)
            elif self.step > 1:
                self.parked.pop(PARK_BASE + self.step, None)
                self.step -= 1
                self.parked.pop(PARK_BASE + self.step, None)
        else:
            if self.phase == "found":
                pass
            elif self.step > 1:
                self.step -= 1
        self._instruct()

    # ---------------------------------------------------------------- frames / persistence
    def to_frame(self) -> dict:
        now = self.clock()
        hint = self.hint
        wiggle = None
        if self.phase == "wiggle":
            since = 0.0 if self.wig_since is None else max(0.0, now - self.wig_since)
            wiggle = {"id": self.wig_id, "moving": bool(self.wig_moving),
                      "delta": round(self.wig_delta / STEPS_PER_DEG, 1),
                      "level": round(min(1.0, self.wig_delta / WIGGLE_FOUND_TICKS), 3),
                      "since_s": round(since, 1)}
            if hint is None and since >= WIGGLE_HELP_S:
                hint = self._msg("wiggle_help")
        k = self.step
        if self.key == "chain_step":
            msg = text("chain_step_1" if k == 1 else "chain_step_last" if k == TOTAL else "chain_step",
                       k=k)
        else:
            msg = text(self.key, **self.params)
        return {
            "arm": self.arm, "method": self.method, "step": k, "total": self.total,
            "phase": self.phase, "busy": bool(self.busy),
            "key": self.key, "params": dict(self.params),
            "message": msg,
            "hint": hint, "error": self.error,
            "expected_joint": self.expected_joint(),
            "cable": ({"reach": k, "unplug_after": k if k < TOTAL else None}
                      if self.method == "chain" else None),
            "plug": {"joint": LOOSE_ORDER[k - 1]} if self.method == "loose" else None,
            "found": dict(self.found) if self.found else None,
            "parked": {str(p): j for p, j in sorted(self.parked.items())},
            "loose_done": list(self.loose_done),
            "wiggle": wiggle,
            "last_scan": self.last_scan,
            "done": self.done if self.phase == "done" else None,
        }

    def to_json(self) -> dict:
        return {"version": 1, "arm": self.arm, "method": self.method, "step": self.step,
                "parked": {str(p): j for p, j in sorted(self.parked.items()) if j is not None},
                "loose_done": list(self.loose_done), "finishing": bool(self.finishing),
                "saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}

    def _load(self, d: dict) -> None:
        try:
            self.step = max(1, min(TOTAL, int(d.get("step", 1))))
        except (TypeError, ValueError):
            self.step = 1
        self.finishing = bool(d.get("finishing")) and self.method == "chain" and self.step == TOTAL
        top = PARK_BASE + self.step + (1 if self.finishing else 0)
        parked = {}
        for p, j in (d.get("parked") or {}).items():
            try:
                p, j = int(p), int(j)
            except (TypeError, ValueError):
                continue
            if PARK_BASE < p < top and 1 <= j <= TOTAL:
                parked[p] = j
        self.parked = parked
        if self.finishing and len(parked) != TOTAL:
            self.finishing = False
        self.loose_done = [int(j) for j in (d.get("loose_done") or []) if str(j).isdigit()
                           and 1 <= int(j) <= TOTAL]

    @classmethod
    def from_json(cls, d: dict, names: list[str], clock=time.monotonic) -> "SetupSession":
        return cls(d["arm"], d["method"], names, data=d, clock=clock)

