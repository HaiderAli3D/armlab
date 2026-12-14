"""ArmLab web server: FastAPI + one websocket (/ws). See PROTOCOL.md.

Run from the armlab/ folder:
    python -m server.app [--sim] [--port COM15] [--leader COM16] [--no-leader]
                         [--http-port 8000] [--no-browser]
                         [--sim-fresh-leader] [--sim-fresh-follower]
                         [--sim-arms follower,leader|leader|follower|none]

Boards are detected live (PROTOCOL.md "Board detection & hot-plug"): a watcher task lists the
serial ports every second, identifies each new board's role (known_boards, else the motor
voltage) and attaches it to the follower controller or a new Leader with a freshly opened bus.

Threading model: the Arm runs its own controller thread (the only follower-bus user) and the
optional Leader runs its own read-only thread (the only leader-bus user). Arm methods that
need the bus block until the loop thread has run them, so the asyncio side calls them through
``asyncio.to_thread``. Cheap lock-only calls (heartbeat, jog, snapshot) are called directly.
Each websocket client has its own outgoing queue + sender task so frames never interleave.
"""

from __future__ import annotations

import argparse
import asyncio
import contextvars
import json
import math
import os
import random
import sys
import threading
import time
import webbrowser
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from server import calibration as calib
from server import motor_setup as ms
from server import server_file
from server import tricks as tr
from server import updater as upd
from server.arm import PLUG_FOLLOWER, SETUP_STATES, Arm, ArmError, awake_clock
from server.feetech import decode_sm, encode_sm
from server.leader import Leader
from server import ik as ikmod
from server import ports as portsel
from server.paths import DATA_DIR, RESOURCE_DIR
from server.ports import AbsentBus
from server.program_bus import ProgramBus, seed_from, usable
from server.virtual_port import NAMES as PORT_NAMES, Refused, VirtualPort, program_joints

CONFIG_PATH = DATA_DIR / "config.json"
WEB_DIR = RESOURCE_DIR / "web"
PORT_WHEEL = next((f"/port/{p.name}" for p in (WEB_DIR / "port").glob("*.whl")), None)   # armlab_port
TRICKS_DIR = RESOURCE_DIR / "tricks"             # builtin.json
USER_TRICKS_DIR = DATA_DIR / "tricks" / "user"
CAL_DIR = DATA_DIR / "calibration"
LEROBOT_EXPORT = CAL_DIR / "lerobot_so101_follower.json"
POSE_TRICKS = {"home", "ready", "rest"}
ARMS = ("follower", "leader")
NO_LEADER = {"state": "NONE", "connected": False, "port": None, "usb_serial": None, "sim": False,
             "fault": None, "setup_summary": None, "age_ms": None, "uncalibrated": False,
             "joints": []}
MS_POLL_S = 0.1          # wiggle poller period
WATCH_S = 1.0            # board watcher period
REPROBE_S = 3.0          # an unidentified (no motor power) board is probed again this often...
REPROBE_MAX_S = 60.0     # ...backing off (doubling) up to this while it never answers
FAULT_HOLD_S = 1.5       # a serial fault alarm waits this long: if the board left, it is dropped
FORGET_S = 30.0          # a board that left is listed (present: false) this long
SIM_BOARDS = {"follower": ("SIM", "SIMF", 12.2), "leader": ("SIM-LEADER", "SIML", 5.0),
              "follower2": ("SIM-2", "SIMF2", 12.2), "leader2": ("SIM-LEADER-2", "SIML2", 5.0)}
SIM_SERIALS = {v[1]: v for v in SIM_BOARDS.values()}
SIM_PAIRS = {"SIMF": "A", "SIML": "A", "SIMF2": "B", "SIML2": "B"}
RESTORE_FIRST = ("Calibration was interrupted: open Calibrate and use Revert to put the old "
                 "values back first")
VIRTUAL_NO_CAL = "A virtual arm needs no calibration or motor setup"
# A real follower took the place of a virtual one: a key, stick or drag meant for the virtual arm
# may still be held, so only a click on ARM lets it move (Arm.motion_block).
CLICK_ARM = "Real arm connected. Click ARM to use it."
PROGRAM_DRIVES = "A program is driving this arm. Disconnect it first (click Follower at the top)."
PROGRAM_BACK_S = 2.0     # after a program closed the port, ArmLab waits this long (it may reopen it)
PROGRAM_MOVING_S = 15.0  # ...and at most this long for the arm to finish its last move
ROLE_NAME = {"follower": "Follower", "leader": "Leader"}
# Pairs (PROTOCOL.md "Pairs"): up to two leader -> follower pairs run side by side. Every
# per-pair attribute of ArmLab (arm, leader, calibration, wizard, motor setup...) lives in a
# PairState and is reached through the pair of the current context (_CUR_PAIR): a websocket
# command runs in its client's pair, tasks it spawns inherit that pair.
PAIRS = ("A", "B")
_CUR_PAIR: contextvars.ContextVar = contextvars.ContextVar("armlab_pair", default="A")
# commands that are not about one pair (their "pair" field, if any, is an argument)
SHARED_CMDS = {"set_board_role", "sim_usb", "save_trick", "delete_trick", "rename_trick",
               "recheck_arms", "idle_auto"}
# Handled beside the others of their socket: they can take long (a watcher pass, a leader without
# power, a slow disk), and FREEZE comes on that same socket and must never wait.
SLOW_CMDS = {"virtual_arm", "program_disconnect", "save_trick", "save_pose", "delete_trick", "rename_trick"}
# still accepted while ArmLab is closing (a jog only when it stops one)
CLOSING_CMDS = {"freeze", "stop", "teleop_stop", "rec_stop"}
CLOSING = "ArmLab is closing"
# An open update dialog holds auto-idle off this long at a time. It reports every 10 s, but a
# browser runs the timers of a hidden page only once a minute.
UPDATE_HOLD_S = 75.0
RESTORING = "A calibration is being restored"
# commands that end an idle animation (the user took over)
TAKEOVER_CMDS = {"set_target", "ik_target", "freeze", "relax", "arm", "pose", "play", "stop", "teleop_start",
                 "rec_start", "teach_start", "cal_begin", "motors_setup_begin",
                 "motors_fix_baud", "reconnect"}
# Scripts (PROTOCOL.md "Scripts"): a /ws client without an Origin header is a Python program on
# this computer, not ArmLab's page. It may only drive the arm, and a person's stop outranks it.
SCRIPT_CMDS = {"hb", "jog", "set_target", "ik_target", "play", "pose", "stop", "freeze", "relax", "arm",
               "speed", "select_pair", "cal_read"}
SCRIPT_MOVES = {"jog", "set_target", "ik_target", "play", "pose", "arm"}   # refused while script_hold is set
PAGE_STOPS = {"freeze", "relax", "stop"}                     # from the page: set script_hold
SCRIPT_HOLD = "Frozen in ArmLab: click Resume scripts"
SCRIPT_GONE = 4001          # close code of a script that the page disconnected
LOST = ("FAULT", "DISCONNECTED", "ABSENT")   # the follower faulted or left: scripts pause
_CUR_SCRIPT: contextvars.ContextVar = contextvars.ContextVar("armlab_script", default=None)


def _skip(skip: tuple) -> dict:
    """calibration.py's ``skip`` (a gripped gripper, PROTOCOL.md "Grip"), only when there is one."""
    return {"skip": skip} if skip else {}


class ScriptRefused(ArmError):
    """A script's command that is refused; ``code`` goes into the reply ("not_for_scripts",
    "script_hold")."""

    def __init__(self, code: str, msg: str):
        super().__init__(msg)
        self.code = code


def script_name(raw: str | None) -> str:
    """?name= of a script: at most 40 printable characters, "script" if there is none."""
    name = "".join(ch for ch in str(raw or "") if ch.isprintable()).strip()[:40].strip()
    return name or "script"


def export_path(which: str, sim: bool = False, pair: str = "A") -> Path:
    # computed from CAL_DIR at call time (tests monkeypatch CAL_DIR).
    # In --sim the export goes under calibration/sim/ so simulator values never
    # overwrite a real arm's LeRobot file. Pair B gets its own files (..._b.json).
    base = CAL_DIR / "sim" if sim else CAL_DIR
    sfx = "" if pair == "A" else f"_{pair.lower()}"
    return base / f"lerobot_so101_{'leader' if which == 'leader' else 'follower'}{sfx}.json"


def leader_uncalibrated(cal: list[dict]) -> bool:
    """Joints 1-4 all at factory values (limits 0..4095, offset 0)."""
    first = [c for c in cal if int(c.get("id", 0)) in (1, 2, 3, 4)]
    return len(first) == 4 and all(
        int(c.get("range_min", c.get("min", -1))) == 0 and int(c.get("range_max", c.get("max", -1))) == 4095
        and int(c.get("homing_offset", c.get("offset", -1))) == 0 for c in first)


def write_config_atomic(path: Path, cfg: dict) -> None:
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def load_config() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- port selection

def leader_enabled(args, cfg: dict) -> bool:
    if getattr(args, "no_leader", False):
        return False
    if getattr(args, "leader", None):
        return True
    return bool(portsel.leader_cfg(cfg).get("enabled", True))


def parse_sim_arms(text: str | None) -> dict:
    """--sim-arms follower,leader | leader | follower | none -> {"follower": bool, "leader": bool}.
    "follower2" / "leader2" (the sim boards of pair B) add those keys; "all" = all four."""
    parts = {p.strip().lower() for p in str(text if text is not None else "follower,leader").split(",")}
    parts.discard("")
    bad = parts - {"follower", "leader", "follower2", "leader2", "none", "both", "all"}
    if bad:
        raise ValueError(f"--sim-arms: unknown arm(s) {sorted(bad)}")
    every = "all" in parts
    both = "both" in parts or every
    out = {"follower": both or "follower" in parts, "leader": both or "leader" in parts}
    for k in ("follower2", "leader2"):
        if every or k in parts:
            out[k] = True
    return out


def pinned_ports(args, cfg: dict) -> dict:
    """Explicit ports (CLI, then non-"auto" config) pin a role to a port name."""
    pins = {}
    f = getattr(args, "port", None) or portsel.configured_follower_port(cfg)
    lp = getattr(args, "leader", None) or portsel._explicit(portsel.leader_cfg(cfg).get("port"))
    if f:
        pins[f] = "follower"
    if lp and lp != f:
        pins[lp] = "leader"
    return pins


LOOPBACK = ("localhost", "127.0.0.1", "::1")


def local_hosts(bind_host: str | None) -> set[str]:
    """Names a browser may legitimately use for this server: loopback always; when the server
    is bound to the network (--host), also that address / this computer's name and addresses."""
    import socket
    hosts = set(LOOPBACK)
    b = (bind_host or "127.0.0.1").strip().lower()
    if b in LOOPBACK:
        return hosts
    if b not in ("0.0.0.0", "::", ""):
        hosts.add(b)
    try:
        name = socket.gethostname()
        hosts.add(name.lower())
        hosts.update(a.lower() for a in socket.gethostbyname_ex(name)[2])
    except OSError:
        pass
    return hosts


def origin_allowed(origin: str | None, hosts=LOOPBACK, port: int | None = None,
                   extra=()) -> bool:
    """May a websocket with this Origin header drive the arms? Browsers always send Origin, so
    this stops any other web page open on this computer from connecting to the local server
    (cross-site websocket hijacking). The Origin is compared with what THIS server knows about
    itself (its own names and port, fixed at start), never with the request's Host header, so a
    foreign name pointed at this computer (DNS rebinding) is refused too. No Origin = not a
    browser: allowed, such a program already runs on this computer. On /ws it is a *script*
    (PROTOCOL.md "Scripts"): it may only drive the arm, and a person's FREEZE outranks it.
    ``extra``: exact origins allowed on top (--allow-origin)."""
    if not origin:
        return True
    if origin in extra:
        return True
    from urllib.parse import urlsplit
    try:
        u = urlsplit(origin)
        o_port = u.port
    except ValueError:
        return False
    if u.scheme not in ("http", "https") or not u.hostname:
        return False
    if u.hostname.lower() not in hosts:
        return False
    if port is None:
        return True
    return (o_port or (443 if u.scheme == "https" else 80)) == port


# --------------------------------------------------------------------------- per-client sender

class Client:
    def __init__(self, ws: WebSocket, script: bool = False, name: str | None = None, cid: int = 0):
        self.ws = ws
        self.q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self.jogging = False
        self.pair = "A"            # the pair this client looks at / drives (select_pair)
        self.arm_fail_at = -1e9    # last failed jog auto-arm (don't retry every heartbeat)
        self.task: asyncio.Task | None = None
        self.id = cid
        self.script = script       # no Origin header: a program, not ArmLab's page ("Scripts")
        self.name = name           # scripts: ?name=, shown in the page's SCRIPT badge
        self.cut = False           # disconnected by the page: nothing more it sends counts

    def send(self, msg: dict, droppable: bool = False) -> None:
        """Queue a frame. State frames are droppable when a slow client falls behind."""
        if self.q.full():
            if droppable:
                return
            try:
                self.q.get_nowait()   # make room by dropping the oldest frame
            except asyncio.QueueEmpty:
                pass
        self.q.put_nowait(json.dumps(msg, separators=(",", ":")))

    async def pump(self):
        try:
            while True:
                await self.ws.send_text(await self.q.get())
        except Exception:
            pass  # connection gone; the receive loop cleans up


# --------------------------------------------------------------------------- application

class PairState:
    """Everything that belongs to ONE leader -> follower pair."""

    def __init__(self, pid: str, arm: Arm, cal_dir: Path):
        self.id = pid
        self.arm = arm
        self.port = None
        self.leader: Leader | None = None
        self.follower_info: dict = {"port": None, "usb_serial": None}
        self.leader_info: dict | None = None
        self.leader_calibration: list[dict] = []
        self.calibration: list[dict] = []
        self.cal_dir = cal_dir
        self.leader_cal_dir = cal_dir / "leader"
        self.cal_arm: str | None = None
        self._sweep_task: asyncio.Task | None = None
        self.cal_step: str | None = None
        self.cal_backup: str | None = None
        self.cal_old: list[dict] = []
        self.cal_acc: dict | None = None
        self.cal_eeprom_changed = False
        self.cal_skip: tuple = ()             # servos the wizard leaves alone (a gripped gripper)
        self.restoring = False               # File > Restore calibration is writing
        self.ms = None
        self._ms_saved = None
        self._ms_task: asyncio.Task | None = None
        self.idle: dict | None = None        # {"name", "mode": "loop"|"shuffle"} while idling
        self.last_active = time.monotonic()  # last user command (auto-idle)
        self.was_virtual: set[str] = set()   # roles whose virtual arm is making way for a board
        # recording (PROTOCOL.md "Recorded movements")
        self.rec_serial: str | None = None   # the follower board when Record was pressed
        self.saving: asyncio.Task | None = None
        self.save_retry_at = 0.0
        self.save_failed = False             # the oldest take could not be written (said once)
        # Programs (PROTOCOL.md "Programs"). program_bus: the virtual follower while a program has
        # it, also shortly after it closed the port; the Arm controller is ABSENT meanwhile.
        self.program_bus: ProgramBus | None = None
        self.programs_ok = True              # False after "Disconnect program"
        self.real_cal: dict | None = None    # of the real follower a virtual one stands in for
        # Scripts (PROTOCOL.md "Scripts"): set by a person's stop while a script is on this pair;
        # script motion is refused until Resume scripts, or until the last script leaves.
        self.script_hold = False
        self.follower_was: str | None = None   # follower state at the last broadcast (fault edge)


PAIR_ATTRS = ("arm", "port", "leader", "follower_info", "leader_info", "leader_calibration",
              "calibration", "cal_dir", "leader_cal_dir", "cal_arm", "_sweep_task", "cal_step",
              "cal_backup", "cal_old", "cal_acc", "cal_eeprom_changed", "cal_skip", "restoring", "ms", "_ms_saved",
              "_ms_task", "idle", "last_active")


class _PairAttr:
    """ArmLab.<name> -> the same attribute of the current context's pair."""

    def __init__(self, name: str):
        self.name = name

    def __get__(self, obj, objtype=None):
        if obj is None:
            return self
        return getattr(obj.pairs[_CUR_PAIR.get()], self.name)

    def __set__(self, obj, value):
        setattr(obj.pairs[_CUR_PAIR.get()], self.name, value)


class ArmLab:
    """Glue between websocket clients, the Arm controllers, tricks and calibration."""

    def __init__(self, arm: Arm, cfg: dict, sim: bool, open_browser_url: str | None = None,
                 leader: Leader | None = None, ports_info: dict | None = None,
                 leader_wanted: bool = True, config_path: Path | None = None, bus_factory=None,
                 list_ports=None, pins: dict | None = None, sim_arms: dict | None = None,
                 sim_opts: dict | None = None):
        cal_root = CAL_DIR / "sim" if sim else CAL_DIR
        self.pairs: dict[str, PairState] = {}
        for pid in PAIRS:
            p_arm = arm if pid == "A" else Arm(AbsentBus(sim=sim), cfg)
            p_dir = cal_root if pid == "A" else cal_root / pid.lower()
            self.pairs[pid] = PairState(pid, p_arm, p_dir)
            if pid != "A":
                self.pairs[pid]._ms_saved = ms.load_saved(p_dir)
        self.cfg = cfg
        self.sim = sim
        self.update_open_until = 0.0         # auto-idle waits: the update dialog is on screen
        # who may open the control socket (see origin_allowed); main() narrows it to our port
        self.origin_hosts: set[str] = set(LOOPBACK)
        self.origin_port: int | None = None
        self.origin_extra: tuple = ()
        self.updater = upd.Updater()
        self.port = getattr(arm.bus, "port", None)
        self.leader = leader
        self.leader_wanted = leader_wanted
        self.config_path = config_path or CONFIG_PATH
        self._bus_factory = bus_factory        # port -> bus (swap_arms / reconnect leader)
        info = ports_info or {}
        self.follower_info = dict(info.get("follower") or {"port": self.port, "usb_serial": None})
        self.leader_info = dict(info.get("leader") or {}) or (
            {"port": leader.port, "usb_serial": None} if leader else None)
        self.leader_calibration: list[dict] = []
        self.clients: set[Client] = set()
        # The library as every page gets it; the (many) rows of recorded movements are kept apart.
        self.rec_frames: dict[str, list] = {}
        self.tricks = tr.load_tricks(TRICKS_DIR, USER_TRICKS_DIR, self.rec_frames)
        self._lib_lock = asyncio.Lock()        # one change of the library at a time
        self.calibration: list[dict] = []
        self.open_browser_url = open_browser_url
        # Simulator backups go to their own folder: "Revert to previous calibration" on the real
        # arm uses the newest backup and must never pick up simulator values.
        self.cal_dir = CAL_DIR / "sim" if sim else CAL_DIR
        self.leader_cal_dir = self.cal_dir / "leader"
        self.cal_arm: str | None = None       # which arm the running wizard is on
        self._bcast: asyncio.Task | None = None
        self._sweep_task: asyncio.Task | None = None
        # calibration wizard state
        self.cal_step: str | None = None      # None | begin | middle | sweep
        self.cal_backup: str | None = None
        self.cal_old: list[dict] = []
        self.cal_acc: dict | None = None
        self.cal_eeprom_changed = False
        # motor setup (PROTOCOL.md "Motor setup")
        self.ms: ms.SetupSession | None = None
        self._ms_saved = ms.load_saved(self.cal_dir)
        self._ms_task: asyncio.Task | None = None
        self._ms_autopoll = True                # tests drive _ms_poll_once() themselves
        # board detection & hot-plug (PROTOCOL.md "Board detection & hot-plug")
        portsel.migrate_known_boards(cfg)
        # sim boards are identified by voltage every run: never remembered in config.json
        self.known: dict = {} if sim else dict(cfg.get("known_boards") or {})
        # which pair a board belongs to (config "board_pairs"); sim boards have fixed pairs
        self.board_pairs: dict = dict(SIM_PAIRS) if sim else {
            portsel.norm_serial(k): v for k, v in (cfg.get("board_pairs") or {}).items()
            if v in PAIRS and portsel.norm_serial(k)}
        self.boards: dict[str, dict] = {}
        self._board_seq = 0
        self.pins = dict(pins or {})
        self.sim_plugged = dict(sim_arms or {"follower": True, "leader": True})
        self._sim_opts = dict(sim_opts or {})
        self._sim_bus: dict[str, object] = {}
        self._slow_cmds: set[asyncio.Task] = set()   # commands that do not hold up their socket
        self._virtual_bus: dict[str, object] = {}    # board key -> SimBus ("Virtual arms")
        self.vport: VirtualPort | None = None        # build_lab: not in the simulator
        if list_ports is None and sim:
            list_ports = self._sim_list_ports
        self._list_ports = list_ports          # None: no watcher (tests with hand-made buses)
        self._poll_lock: asyncio.Lock | None = None
        self._watch_task: asyncio.Task | None = None
        self._threads = False                  # startup(): controllers run their own threads
        self._unsaved: set[str] = set()        # known_boards keys whose config.json write failed
        self._held: list[tuple] = []   # (t, role, ev, pair): faults that may be unplugs
        self._kick_at = -1e9
        # board key -> calibration backup (or None) of a wizard interrupted by unplugging that
        # board: put back as soon as the board returns, before it can be armed
        self._pending_revert: dict[str, str | None] = self._load_interrupted()
        self._revert_next: dict[str, float] = {}    # board key -> when to try again
        self._last_bcast: float | None = None
        # closing (desktop app, see "closing" below)
        self.loop: asyncio.AbstractEventLoop | None = None
        self.closing = False
        self.jog_block = False                 # a native menu / dialog has the keyboard
        self._reverting = 0                    # interrupted calibrations being put back
        self._inflight = 0                     # websocket commands being handled
        self._left_powered: dict[str, dict] = {}   # unplugged while holding: board key -> arm
        self.exit_problems: list[str] = []     # what the shutdown could not put right
        self._client_seq = 0                   # websocket clients get ids 1, 2, ... (scripts list)
        self._closing_scripts: set[asyncio.Task] = set()   # sockets of scripts the page cut off
        # ~/.armlab/server.json (server_file.py): written once http_server (uvicorn.Server, set by
        # main() / runner.ServerHandle) listens; tests that build an ArmLab never write it.
        self.http_server = None
        self._served: dict | None = None
        self._announce_task: asyncio.Task | None = None
        self._register_initial(arm, leader)

    # ---- lifecycle
    async def startup(self):
        self._threads = True
        self.loop = asyncio.get_running_loop()
        for pid in PAIRS:
            with self._as(pid):
                self.arm.auto_retry = self._list_ports is not None
                self.arm.start()
                if self.leader is not None:
                    self.leader.start()
                if not portsel.is_absent(self.arm.bus):
                    asyncio.create_task(self._refresh_calibration())
                if self.leader is not None:
                    asyncio.create_task(self._refresh_leader_calibration())
        if self.vport is not None:
            try:
                self.vport.start(self.loop)
            except OSError as e:
                print(f"[armlab] programs cannot use the virtual arm: {e}")
                self.vport = None
        self._bcast = asyncio.create_task(self._broadcast_loop())
        if self._list_ports is not None:
            self._watch_task = asyncio.create_task(self._watch_loop())
        if self.http_server is not None:
            self._announce_task = asyncio.create_task(self._announce())
        if self.open_browser_url:
            url = self.open_browser_url
            threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    async def shutdown(self):
        if self.vport is not None:
            self.vport.stop()
            for pid, p in self.pairs.items():
                if p.program_bus is not None:
                    self._save_virtual_cal(pid, p.program_bus)
        for t in (self._bcast, self._watch_task, self._announce_task):
            if t:
                t.cancel()
        if self._served is not None:          # scripts must not find a server that is going away
            server_file.remove(self._served)
            self._served = None
        holding = False
        for pid in PAIRS:
            with self._as(pid):
                for t in (self._sweep_task, self._ms_task):
                    if t:
                        t.cancel()
                await self._abort_calibration_on_exit()
                holding = holding or (bool(self.arm.snapshot().get("torque"))
                                      and not self._is_virtual("follower"))
                if self.leader is not None:
                    await asyncio.to_thread(self.leader.stop)
                # Freeze (keep holding), never relax on exit: relaxing would let the arm drop.
                await asyncio.to_thread(self.arm.stop, False)
        # Only now that every arm has stopped: a file can be locked for a moment (antivirus, sync).
        give_up = time.monotonic() + 3.0
        while True:
            for p in self.pairs.values():
                await self._save_takes(p)
            if not any(p.arm.takes() for p in self.pairs.values()):
                break
            if time.monotonic() >= give_up:
                self.exit_problems.append("A recorded movement could not be saved.")
                print("[armlab] WARNING: a recorded movement could not be saved.")
                break
            await asyncio.sleep(0.3)
        print("\n[armlab] Server stopped.")
        if holding:
            print("[armlab] NOTE: the arm is STILL HOLDING its position (torque on).")
            print("[armlab] To let it go: support the arm by hand and unplug its power,")
            print("[armlab] or restart ArmLab and press RELAX.")

    async def _abort_calibration_on_exit(self):
        """A wizard interrupted after set_middle leaves open limits (0..4095) and new offsets in
        EEPROM. Put the backup back before stopping so the next start isn't uncalibrated."""
        if not self.cal_step:
            return
        try:
            ctl = self._ctl(self.cal_arm or "follower")
            if self.cal_eeprom_changed and self.cal_backup:
                path, skip = self.cal_backup, self.cal_skip
                await asyncio.to_thread(ctl.run_exclusive,
                                        lambda bus: calib.revert(bus, path, **_skip(skip)), 10.0)
                print(f"[armlab] Calibration was not finished: restored {Path(path).name}")
                self._clear_interrupted(self.cal_arm or "follower")
            else:
                skip = self.cal_skip
                await asyncio.to_thread(ctl.run_exclusive,
                                        lambda bus: calib.finish_unlocked(bus, **_skip(skip)), 10.0)
        except Exception as e:
            self.exit_problems.append(f"The unfinished calibration could not be undone ({e}). "
                                      "ArmLab tries again at the next start.")
            print(f"[armlab] WARNING: could not undo the unfinished calibration ({e}).")
            print("[armlab] Next time, open the Calibrate tab and use Revert to previous calibration.")
        self._cal_reset()

    # ---- closing (desktop/closing.py drives this; the browser version just shuts down)
    def _controllers(self):
        for p in self.pairs.values():
            yield p.arm
            if p.leader is not None:
                yield p.leader

    def _working(self) -> bool:
        return (self._inflight > 0 or any(c.busy for c in self._controllers())
                or any(p.arm.takes() and not p.save_failed for p in self.pairs.values()))

    def quiet(self) -> bool:
        """Nothing holds, moves, connects or is being written: closing needs no question.
        Reads memory only (any thread)."""
        return not (self._working() or self.close_arms()
                    or any(p.cal_step or p.ms is not None
                           or p.arm.state in ("DISCONNECTED", "CALIBRATING", "MOTOR_SETUP")
                           for p in self.pairs.values()))

    def close_arms(self) -> list[dict]:
        """Follower arms whose motors are on: status "holding" (can be relaxed) or "unknown"
        (out of reach while it was holding, or a relax that did not reach every motor)."""
        out = []
        for pid, p in self.pairs.items():
            arm = p.arm
            if self._is_virtual("follower", pid):
                continue
            if arm.torque_on or arm.grip:
                status = "holding"
            elif arm.maybe_powered and arm.state != "ABSENT":
                status = "unknown"
            else:
                continue
            out.append({"pair": pid, "status": status})
        out += [dict(a) for a in self._left_powered.values()]
        return out

    async def freeze_all(self) -> None:
        """The desktop app's own FREEZE (Arm menu, a page that crashed or reloads, closing). It
        pauses scripts as the page's FREEZE does (PROTOCOL.md "Scripts")."""
        for pid, p in self.pairs.items():
            p.idle = None
            p.last_active = time.monotonic()
            self._set_script_hold(pid, True, "FREEZE in ArmLab")
        await asyncio.gather(*(asyncio.to_thread(p.arm.freeze) for p in self.pairs.values()),
                             return_exceptions=True)

    def stop_jogs(self) -> None:
        """A menu or dialog took the keyboard: the key-up may never arrive (any thread)."""
        for p in self.pairs.values():
            with p.arm._lock:
                moving = any(v != 0.0 for v in p.arm.jog_vel)
            if moving:
                p.arm.jog([0.0] * 6)

    async def begin_close(self) -> None:
        """Stop everything and accept nothing new, until cancel_close() or the shutdown."""
        self.closing = True
        for p in self.pairs.values():
            p.arm.auto_retry = False
        await self.freeze_all()

    async def settle(self, timeout: float = 30.0) -> bool:
        """Wait until no command, board check or motor write is running, then freeze once more
        (one of them may have started something). False: still busy after ``timeout``."""
        end = time.monotonic() + timeout
        if self._poll_lock is None:
            self._poll_lock = asyncio.Lock()
        while self._working() or self._poll_lock.locked() or self._reverting:
            if time.monotonic() >= end:
                return False
            await asyncio.sleep(0.05)
        await self.freeze_all()
        return True

    async def relax_for_close(self) -> list[str]:
        """Relax every holding arm and have each motor confirm it. Returns what went wrong."""
        failed = []
        for pid, p in self.pairs.items():
            if self._is_virtual("follower", pid) or not (p.arm.torque_on or p.arm.grip):
                continue
            try:
                await asyncio.to_thread(p.arm.relax_confirmed)
            except (ArmError, TimeoutError, OSError) as e:
                failed.append(f"Arm {pid}: {e or 'no answer in time'}")
        return failed

    async def cancel_close(self) -> None:
        now = time.monotonic()
        for p in self.pairs.values():
            p.last_active = now
            p.arm.auto_retry = self._list_ports is not None
        self.closing = False

    # ---- files (the desktop app's File menu; contents were checked by server/filesio.py)
    @asynccontextmanager
    async def _job(self, pid: str = "A"):
        if self.closing:
            raise ArmError(CLOSING)
        self._inflight += 1
        try:
            with self._as(pid):
                yield
        finally:
            self._inflight -= 1

    async def import_trick(self, trick: dict) -> None:
        async with self._job():
            await self.cmd_save_trick({"trick": trick})

    def calibratable(self) -> list[tuple[str, str]]:
        """(pair, "follower" | "leader") of every connected arm."""
        out = []
        for pid, p in self.pairs.items():
            if (p.arm.torque_on or p.arm.state in ("RELAXED", "TEACH")) \
                    and not self._is_virtual("follower", pid):
                out.append((pid, "follower"))
            if p.leader is not None and p.leader.state == "LIVE" \
                    and not self._is_virtual("leader", pid):
                out.append((pid, "leader"))
        return out

    def board_serial(self, pid: str, which: str) -> str | None:
        with self._as(pid):
            return self._board_serial(which)

    async def calibration_backup(self, pid: str, which: str) -> dict:
        async with self._job(pid):
            self._no_virtual(which)
            if self.cal_step or self._needs_revert(which):
                raise ArmError("Finish or undo the calibration first")
            # not calib.backup(): a new file in that folder would be what Revert goes back to
            cal = await self._excl_on(which, calib.read_calibration)
            return {"created": time.strftime("%Y%m%d-%H%M%S"), "calibration": cal,
                    "usb_serial": portsel.norm_serial(self._board_serial(which))}

    async def restore_calibration(self, pid: str, which: str, data: dict) -> None:
        """Write a checked backup into the motors (the arm goes limp). The values it replaces are
        backed up, and put back if this is interrupted."""
        async with self._job(pid):
            self._no_virtual(which)
            if self.cal_step:
                raise ArmError("Finish or cancel calibration first")
            if self.ms is not None:
                raise ArmError("Finish or cancel motor setup first")
            if self._needs_revert(which):
                raise ArmError(RESTORE_FIRST)
            directory, serial = self._cal_dir_for(which), self._board_serial(which)
            if portsel.norm_serial(data.get("usb_serial")) != portsel.norm_serial(serial):
                raise ArmError("That backup belongs to another arm")
            b = self._attached(which)
            if b is None or self.restoring:
                raise ArmError(RESTORING if self.restoring else "That arm is not plugged in")
            key = b["key"]                       # this board, whatever happens to its role or cable
            src = directory / "restore.json"
            self.restoring = True
            try:
                await self._idle_takeover()
                if which == "leader":
                    await self._call(self.arm.teleop_stop, "calibrate")
                await self._set_cal(which, True)
                before = await self._excl_on(which, lambda bus: calib.backup(bus, directory, serial))
                write_config_atomic(src, data)
                self._mark_interrupted(which, before)
                # until it is done, the old values are what belongs in there (the watcher writes
                # them back if this fails or the cable is pulled)
                self._pending_revert[key] = before
                if which == "follower":
                    self.arm.arm_block = RESTORE_FIRST
                skip = self._grip_skip(which)
                cal = await self._excl_on(which, lambda bus: calib.revert(bus, src, **_skip(skip)))
                self._clear_interrupted(which, key)
            finally:
                try:
                    src.unlink(missing_ok=True)
                    if self._ctl_state(which) == "CALIBRATING":
                        await self._set_cal(which, False)
                finally:
                    self.restoring = False
            self._store_cal(which, cal)
            self.event("saved", "Calibration restored from the file",
                       {"calibration": cal, "backup": before, "arm": which})
            self.send_hello_all()

    # ---- calibration interrupted by a crash / power cut: between "Set middle" and the end of the
    # wizard the motors hold open limits, so which backup to put back is kept on disk
    def _interrupted_path(self) -> Path:
        return self.pairs["A"].cal_dir / "interrupted.json"

    def _read_interrupted(self) -> dict:
        try:
            d = json.loads(self._interrupted_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return d if isinstance(d, dict) else {}

    def _load_interrupted(self) -> dict:
        out = {}
        if self.sim:                       # the simulator's motors start fresh every time
            return out
        root = self._interrupted_path().parent
        for key, rec in self._read_interrupted().items():
            try:
                path = root / rec["backup"]
                if len(json.loads(path.read_text(encoding="utf-8"))["calibration"]) != 6:
                    raise ValueError("not a full backup")
                out[key] = str(path)
            except (OSError, ValueError, TypeError, KeyError) as e:
                print(f"[armlab] WARNING: a calibration was interrupted, but its backup cannot be "
                      f"used ({e}). Calibrate that arm again.")
        return out

    def _mark_interrupted(self, which: str, backup: str | None) -> None:
        """Before the first motor write. Raises OSError (nothing was written to the motors).
        A board without a USB serial is only known by its port: another board could get the
        backup after a restart, so it is not recorded."""
        b = self._attached(which)
        if self.sim or not backup or b is None or b["key"].startswith("PORT:"):
            return
        path = self._interrupted_path()
        try:
            rel = Path(backup).resolve().relative_to(path.parent.resolve()).as_posix()
        except ValueError:
            rel = str(Path(backup).resolve())
        path.parent.mkdir(parents=True, exist_ok=True)
        write_config_atomic(path, {**self._read_interrupted(),
                                   b["key"]: {"backup": rel, "role": which}})

    def _clear_interrupted(self, which: str, key: str | None = None) -> None:
        """The limits of the board acting as ``which`` (or of board ``key``) are good again."""
        b = self._attached(which)
        key = key or (b["key"] if b else None)
        if key is None:
            return
        self._pending_revert.pop(key, None)
        if which == "follower" and b is not None and b["key"] == key:
            self.arm.arm_block = None
        d = self._read_interrupted()
        if d.pop(key, None) is None:
            return
        try:
            if d:
                write_config_atomic(self._interrupted_path(), d)
            else:
                self._interrupted_path().unlink()
        except OSError as e:
            print(f"[armlab] could not clear the interrupted calibration record: {e}")

    def _needs_revert(self, which: str) -> bool:
        b = self._attached(which)
        return b is not None and bool(self._pending_revert.get(b["key"]))

    async def _retry_reverts(self) -> None:
        """Boards whose limits are still to be restored (motor power came later, a write failed)."""
        for pid in PAIRS:
            with self._as(pid):
                for role, ready in (("follower", "RELAXED"), ("leader", "LIVE")):
                    b = self._attached(role)
                    if (b is None or not self._needs_revert(role) or self._ctl_state(role) != ready
                            or time.monotonic() < self._revert_next.get(b["key"], 0.0)):
                        continue
                    self._revert_next[b["key"]] = time.monotonic() + 5.0
                    if await self._apply_pending_revert(role):
                        self.send_hello_all()

    async def _refresh_calibration(self):
        if self.arm.snapshot().get("state") == "ABSENT":
            self.calibration = []
            return self.calibration
        for _ in range(20):  # the arm may still be connecting
            snap = self.arm.snapshot()
            if snap.get("state") not in ("DISCONNECTED",):
                break
            await asyncio.sleep(0.25)
        if self.arm.snapshot().get("state") in SETUP_STATES:
            return self.calibration          # ids are broken: nothing to read
        try:
            self.calibration = await asyncio.to_thread(self.arm.run_exclusive, calib.read_calibration)
        except Exception as e:
            print(f"[armlab] could not read calibration: {e}")
        return self.calibration

    async def _refresh_leader_calibration(self):
        ld = self.leader
        if ld is None:
            self.leader_calibration = []
            return []
        for _ in range(20):
            if ld.state in ("LIVE", "CALIBRATING") + SETUP_STATES:
                break
            await asyncio.sleep(0.25)
        if ld.state in SETUP_STATES:
            return self.leader_calibration
        try:
            self.leader_calibration = await asyncio.to_thread(ld.run_exclusive, calib.read_calibration, 10.0)
        except Exception as e:
            print(f"[armlab] could not read the leader calibration: {e}")
            if ld.state not in ("LIVE", "CALIBRATING"):
                self.leader_calibration = []
        return self.leader_calibration

    async def _leader_appeared(self):
        await self._apply_pending_revert("leader")
        await self._refresh_leader_calibration()
        self.send_hello_all()

    # ---- pairs
    @contextmanager
    def _as(self, pid: str):
        """Run the block as pair ``pid`` (self.arm, self.leader, ... are that pair's)."""
        tok = _CUR_PAIR.set(pid)
        try:
            yield self.pairs[pid]
        finally:
            _CUR_PAIR.reset(tok)

    def pairs_frame(self) -> list[dict]:
        """Short status of every pair (the header's A | B switch)."""
        out = []
        for pid, p in self.pairs.items():
            snap = p.arm.snapshot()
            ld = p.leader
            n = sum(1 for b in self.boards.values()
                    if b["present"] and b["attached"] and (b.get("pair") or "A") == pid)
            out.append({"id": pid, "follower": snap.get("state"),
                        "leader": ld.state if ld is not None else (
                            "ABSENT" if self.leader_wanted and self._list_ports is not None
                            else "NONE"),
                        "teleop": snap.get("state") == "TELEOP",
                        "playing": (snap.get("playing") or {}).get("name"),
                        "idle": p.idle is not None, "boards": n})
        return out

    def arms_frame(self, snaps: dict | None = None) -> list[dict]:
        """Live pose of EVERY pair, in every state frame: the page draws all the arms in one
        view and the user clicks the one to control (PROTOCOL.md "Pairs")."""
        out = []
        for pid, p in self.pairs.items():
            snap = (snaps or {}).get(pid) or self._snap(pid)
            state = snap.get("state")
            here = state != "ABSENT" or p.program_bus is not None
            ld = p.leader
            lsnap = ld.snapshot() if ld is not None else None
            out.append({
                "pair": pid, "state": state, "present": here,
                "torque": bool(snap.get("torque")),
                "joints": [j.get("pos") for j in snap.get("joints", [])] if here else None,
                "program": p.program_bus is not None,
                "leader": {"state": lsnap.get("state"),
                           "joints": [j.get("pos") for j in lsnap.get("joints", [])]} if lsnap else None,
                "teleop": state == "TELEOP",
                "playing": (snap.get("playing") or {}).get("name"),
                "rec": (snap.get("rec") or {}).get("phase"),
                "idle": p.idle is not None})
        return out

    # ---- frames
    def _snap(self, pid: str) -> dict:
        """The follower's state. While a program has it, the controller is ABSENT and the joints
        come from the virtual motors."""
        p = self.pairs[pid]
        snap, bus = p.arm.snapshot(), p.program_bus
        if bus is not None:
            slots = bus.observe()
            snap["joints"] = program_joints(p.arm, slots)
            held = bus.held        # a gripped gripper is not "the arm holding" (PROTOCOL.md "Grip")
            snap["torque"] = any(s["torque"] == 1 for s in slots if s["slot"] != held)
        return snap

    def program_frame(self) -> dict | None:
        """None: programs cannot use this pair's follower (it is real, or not there)."""
        if self.vport is None or not self._is_virtual("follower"):
            return None
        pid = _CUR_PAIR.get()
        p = self.pairs[pid]
        return {"port": PORT_NAMES[pid], "driving": p.program_bus is not None,
                "connected": p.program_bus is not None and p.program_bus.session is not None,
                "allowed": p.programs_ok}

    def hello(self) -> dict:
        ld = self.leader
        linfo = self.leader_info or {}
        return {"type": "hello", "version": self.updater.version, "config": self.cfg, "tricks": self.tricks,
                "calibration": self.calibration, "sim": self.sim, "port": self.port,
                "virtual": self._is_virtual("follower"), "program": self.program_frame(),
                "port_wheel": PORT_WHEEL,
                "follower": {"port": self.port, "usb_serial": self.follower_info.get("usb_serial")},
                "leader": {"port": ld.port if ld else None,
                           "usb_serial": linfo.get("usb_serial") if ld else None,
                           "connected": bool(ld and ld.state in ("LIVE", "CALIBRATING")),
                           "sim": bool(ld and ld.is_sim),
                           "enabled": bool(self.leader_wanted)},
                "leader_calibration": self.leader_calibration if ld else [],
                "leader_uncalibrated": bool(ld) and leader_uncalibrated(self.leader_calibration),
                "servo": self.arm.servo_info(),
                "boards": self.boards_frame(),
                "pair": _CUR_PAIR.get(), "pairs": self.pairs_frame(), "arms": self.arms_frame(),
                "scripts": self.scripts_frame(),
                "script_hold": self.pairs[_CUR_PAIR.get()].script_hold}

    def send_hello_all(self):
        cache: dict[str, dict] = {}
        for c in list(self.clients):
            pid = getattr(c, "pair", "A")
            if pid not in cache:
                with self._as(pid):
                    cache[pid] = self.hello()
            c.send(cache[pid])

    def leader_snapshot(self) -> dict:
        if self.leader is None:
            snap = dict(NO_LEADER)
            if self.leader_wanted and self._list_ports is not None:
                snap["state"] = "ABSENT"
            return snap
        snap = self.leader.snapshot()
        snap["usb_serial"] = (self.leader_info or {}).get("usb_serial")
        return snap

    def event(self, kind: str, msg: str, data: dict | None = None):
        """An event of the current pair: sent to the clients looking at that pair. Board,
        trick-library and "could not save the recording" events concern everyone."""
        ev = {"type": "event", "kind": kind, "msg": msg, "data": data or {}}
        if kind in ("board", "record") or "tricks" in ev["data"]:
            for c in list(self.clients):
                c.send(ev)
        else:
            self._send_all(ev)

    def state_frame(self, snap: dict | None = None) -> dict:
        """The `state` frame of the current pair (same shape as with a single pair)."""
        snap = self._snap(_CUR_PAIR.get()) if snap is None else snap
        snap["program"] = self.program_frame()
        snap["sim"] = self.sim
        snap["virtual"] = self._is_virtual("follower")
        snap["motion_block"] = self.arm.motion_block if snap.get("state") != "ABSENT" else None
        snap.setdefault("teleop", None)
        snap["leader"] = self.leader_snapshot()
        if self.cal_step:
            cal = {"arm": self.cal_arm or "follower", "step": self.cal_step,
                   "old": self.cal_old, "backup": self.cal_backup}
            if self.cal_acc:
                cal["min"] = self.cal_acc["min"]
                cal["max"] = self.cal_acc["max"]
            snap["cal"] = cal
        self._add_motor_frames(snap)
        if snap.get("playing"):
            t = tr.find_trick(self.tricks, snap["playing"]["name"])
            snap["playing"]["title"] = t.get("name") if t else None
        st = self.idle
        snap["idle"] = {"name": st.get("name"), "mode": st.get("mode")} if st else None
        snap["idle_after_s"] = self._idle_after_s()
        snap["pair"] = _CUR_PAIR.get()
        snap["scripts"] = self.scripts_frame()
        snap["script_hold"] = self.pairs[_CUR_PAIR.get()].script_hold
        return snap

    async def _broadcast_loop(self):
        period = 1.0 / float(self.cfg.get("broadcast_hz", 30))
        while True:
            try:
                self.broadcast_once()
            except Exception as e:  # never let the broadcaster die
                print(f"[armlab] broadcast error: {e}")
            await asyncio.sleep(period)

    def broadcast_once(self) -> None:
        # Snapshots first, events after: every event behind a snapshot's state is then already
        # drained when the idle logic looks at that state.
        snaps = {pid: self._snap(pid) for pid in self.pairs}
        now, awake = time.monotonic(), awake_clock()
        if self._last_bcast is not None and awake - self._last_bcast > 2.0:
            for p in self.pairs.values():    # the laptop slept: auto-idle waits its delay again
                p.last_active = now
        self._last_bcast = awake
        self._pump_events()
        for pid, p in self.pairs.items():    # a follower that faults or leaves pauses its scripts
            st = snaps[pid].get("state")
            if st in LOST and p.follower_was not in LOST:
                self._set_script_hold(pid, True, "the follower arm left" if st == "ABSENT"
                                      else "the follower arm faulted")
            p.follower_was = st
        frames = {}
        for pid in PAIRS:
            p = self.pairs[pid]
            if p.arm.takes() and p.saving is None and now >= p.save_retry_at:
                p.saving = asyncio.create_task(self._save_takes(p))
            with self._as(pid):
                self._idle_tick(snaps[pid])
                if any(getattr(c, "pair", "A") == pid for c in self.clients):
                    frames[pid] = self.state_frame(snaps[pid])
        if not frames:
            return
        boards, pairs, arms = self.boards_frame(), self.pairs_frame(), self.arms_frame(snaps)
        for fr in frames.values():
            fr["boards"], fr["pairs"], fr["arms"] = boards, pairs, arms
        for c in list(self.clients):
            c.send(frames[getattr(c, "pair", "A")], droppable=True)

    @staticmethod
    def _maybe_unplug(ev: dict) -> bool:
        """A controller event that pulling the USB cable also causes (lost contact, teleop
        ended by that fault). It waits FAULT_HOLD_S: if the board left meanwhile it was an
        unplug (the watcher says so in a grey 'board' event), not a fault: no alarm."""
        k, d = ev.get("kind"), ev.get("data") or {}
        if k == "fault":
            return not d.get("setup") and d.get("error") is not None
        if k == "teleop":
            return not d.get("active") and d.get("reason") == "fault"
        if k == "leader":
            return d.get("connected") is False and not d.get("setup") and d.get("error") is not None
        return False

    def _send_all(self, ev: dict) -> None:
        """To every client looking at the current pair."""
        pid = _CUR_PAIR.get()
        for c in list(self.clients):
            if getattr(c, "pair", "A") == pid:
                c.send(ev)

    def _pump_events(self, now: float | None = None, release: bool = True) -> None:
        """Forward controller events to the clients (serial faults are held, see _maybe_unplug)."""
        now = time.monotonic() if now is None else now
        for pid in PAIRS:
            with self._as(pid):
                sources = [("follower", self.arm)]
                if self.leader is not None:
                    sources.append(("leader", self.leader))
                for role, ctl in sources:
                    for ev in ctl.drain_events():
                        if role == "follower" and self._idle_event(ev):
                            continue
                        if self._list_ports is not None and self._maybe_unplug(ev):
                            self._held.append((now, role, ev, pid))
                            self._kick_poll(now)
                            continue
                        self._send_all(ev)
                        if role == "leader" and ev.get("data", {}).get("connected"):
                            asyncio.create_task(self._leader_appeared())
        if not release:
            return
        keep = []
        for t, role, ev, pid in self._held:
            if now - t >= FAULT_HOLD_S:
                with self._as(pid):
                    b = self._attached(role)
                    if b is not None and b["claim"] != role and ev.get("kind") != "teleop":
                        continue         # role only guessed (no motor answers yet): no alarm
                    self._send_all(ev)   # the board is still there: a real fault
            else:
                keep.append((t, role, ev, pid))
        self._held = keep

    def _kick_poll(self, now: float) -> None:
        """Look at the port list right away (the board may just have been unplugged)."""
        if now - self._kick_at < 0.3:
            return
        self._kick_at = now
        try:
            asyncio.get_running_loop().create_task(self.poll_boards())
        except RuntimeError:
            pass

    def _drop_held(self, role: str) -> None:
        """The board of ``role`` (current pair) left: its held faults were the unplug."""
        keep = []
        cur = _CUR_PAIR.get()
        for t, r, ev, pid in self._held:
            if r != role or pid != cur:
                keep.append((t, r, ev, pid))
            elif ev.get("kind") == "teleop":       # still say teleop ended, but why: unplugged
                ev = dict(ev, data=dict(ev.get("data") or {}, reason="unplugged"))
                self._send_all(ev)
        self._held = keep

    # ---- scripts (PROTOCOL.md "Scripts")
    def scripts_on(self, pid: str) -> list:
        """The scripts connected to pair ``pid``."""
        return [c for c in self.clients
                if getattr(c, "script", False) and getattr(c, "pair", "A") == pid]

    def scripts_frame(self) -> list[dict]:
        """Every connected script, for the page's SCRIPT badge (state frames and hello)."""
        out = [c for c in self.clients if getattr(c, "script", False)]
        return [{"id": c.id, "name": c.name, "pair": c.pair, "jogging": bool(c.jogging)}
                for c in sorted(out, key=lambda c: c.id)]

    def _set_script_hold(self, pid: str, on: bool, why: str = "") -> None:
        """Set or clear the latch of pair ``pid``. It is only set while a script is connected
        to that pair; their jogs stop at once. Every client hears of a change."""
        p = self.pairs[pid]
        scripts = self.scripts_on(pid)
        if (on and not scripts) or p.script_hold == on:
            return
        p.script_hold = on
        if on:
            for c in scripts:
                if c.jogging:
                    c.jogging = False
                    p.arm.jog([0.0] * 6)
        msg = f"Scripts paused: {why}" if on else "Scripts may move the arm again"
        print(f"[armlab] {msg} (arm {pid}{'' if on else ', ' + why})")
        ev = {"type": "event", "kind": "script", "msg": msg, "data": {"hold": on, "pair": pid}}
        for c in list(self.clients):
            c.send(ev)

    def _scripts_left(self, pid: str) -> None:
        """A script left pair ``pid``: with no script left there, nothing is held any more."""
        if not self.scripts_on(pid):
            self._set_script_hold(pid, False, "no script left")

    def _script_may(self, client, msg: dict) -> bool:
        """May this script send this command now? If not, the refusal is sent here."""
        cmd, req = msg.get("cmd"), msg.get("req")
        if cmd not in SCRIPT_CMDS:
            self._refuse(client, req, ScriptRefused(
                "not_for_scripts", f"Scripts may not send {str(cmd)[:40]!r}: only ArmLab's page can"))
            return False
        mp = msg.get("pair")
        if mp is not None and mp != client.pair and cmd != "select_pair":
            self._refuse(client, req, ScriptRefused(
                "not_for_scripts", "A script drives the arm it is connected to: send select_pair first"))
            return False
        if cmd in SCRIPT_MOVES and self.pairs[client.pair].script_hold:
            self._refuse(client, req, ScriptRefused("script_hold", SCRIPT_HOLD))
            return False
        return True

    @staticmethod
    def _refuse(client, req, e: ScriptRefused) -> None:
        if e.code == "script_hold" and req is None:
            return       # a script's jogs come 10 times a second: no flood of replies
        client.send({"type": "reply", "req": req, "ok": False, "code": e.code, "error": str(e)})

    def _hold_guard(self):
        """For a script's motion command (None for the page): checked again on the controller
        thread right before the command runs, so a stop that was sent first always wins. A
        script the page cut off is refused too: its last command may still be on its way, and
        the latch clears when it was the last script on the arm."""
        client = _CUR_SCRIPT.get()
        if client is None:
            return None
        p = self.pairs[_CUR_PAIR.get()]

        def guard() -> bool:
            if p.script_hold or client.cut:
                raise ScriptRefused("script_hold", SCRIPT_HOLD)
            return True
        return guard

    def _guard_kw(self) -> dict:
        g = self._hold_guard()
        return {} if g is None else {"guard": g}

    async def cmd_script_disconnect(self, msg):
        """The page cuts a script off (its SCRIPT badge). The script's pair is held, which ends
        by itself when that was the last script there. What the script set going (a slow
        set_target, a looping trick) stops too: the arm holds where it is, as with STOP."""
        try:
            cid = int(msg.get("id"))
        except (TypeError, ValueError):
            raise ValueError("id must be the number of a connected script") from None
        c = next((c for c in self.clients if getattr(c, "script", False) and c.id == cid), None)
        if c is None:
            raise ArmError("That script is not connected any more")
        p = self.pairs[c.pair]
        was_held = p.script_hold         # then the scripts moved nothing since: leave the arm be
        self._set_script_hold(c.pair, True, f"{c.name} was disconnected")
        c.cut = True     # from now on nothing it sends counts, and it is gone from the list
        self.clients.discard(c)
        print(f"[armlab] script {c.name!r} disconnected by the page")
        self._scripts_left(c.pair)
        # Closing a socket whose program does not read can take ~20 s. The page's FREEZE comes
        # on the page's own socket, right behind this command, so the close must not hold it up.
        t = asyncio.create_task(self._close_script(c))
        self._closing_scripts.add(t)
        t.add_done_callback(self._closing_scripts.discard)
        await asyncio.sleep(0)           # (the close starts now)
        if not was_held and p.arm.state in ("MOVING", "PLAYING"):
            try:
                await asyncio.to_thread(p.arm.stop_play)
            except (ArmError, TimeoutError, OSError) as e:
                print(f"[armlab] could not stop arm {c.pair} after disconnecting a script: {e}")
        return {"id": cid}

    @staticmethod
    async def _close_script(c) -> None:
        try:
            await c.ws.close(code=SCRIPT_GONE, reason="Disconnected in ArmLab")
        except Exception:
            pass         # already gone

    async def cmd_script_resume(self, msg):
        """Resume scripts (the page's banner): scripts on this pair may move the arm again."""
        self._set_script_hold(_CUR_PAIR.get(), False, "Resume scripts")
        return {"hold": False}

    def _http_port(self) -> int | None:
        try:
            return int(self.http_server.servers[0].sockets[0].getsockname()[1])
        except Exception:
            return self.origin_port

    async def _announce(self) -> None:
        """~/.armlab/server.json (server_file.py): written once the web server listens, and
        again whenever it is missing (another ArmLab that had replaced it has stopped)."""
        warned = False
        while True:
            try:
                if self._served is None and getattr(self.http_server, "started", False):
                    port = self._http_port()
                    if port:
                        self._served = await asyncio.to_thread(
                            server_file.write, port, self.updater.version)
                elif self._served is not None and not server_file.path().exists():
                    self._served = await asyncio.to_thread(
                        server_file.write, self._served["http"], self.updater.version)
            except OSError as e:
                if not warned:
                    print(f"[armlab] could not write {server_file.path()}: {e}")
                    warned = True
            await asyncio.sleep(0.05 if self._served is None else 2.0)

    # ---- websocket session
    async def hb_session(self, ws: WebSocket):
        """Heartbeat-only socket (/ws?role=hb, from web/js/hb-worker.js): accepts {"cmd":"hb"}
        and nothing else, sends nothing. Jogs never come this way (see Arm.jog watchdog)."""
        await ws.accept()
        try:
            while True:
                try:
                    msg = json.loads(await ws.receive_text())
                except ValueError:
                    continue
                if isinstance(msg, dict) and msg.get("cmd") == "hb":
                    for p in self.pairs.values():
                        p.arm.heartbeat()
        except WebSocketDisconnect:
            pass
        except Exception as e:
            print(f"[armlab] heartbeat socket error: {e}")

    async def session(self, ws: WebSocket):
        origin = ws.headers.get("origin")
        if not origin_allowed(origin, self.origin_hosts, self.origin_port, self.origin_extra):
            shown = "".join(ch for ch in (origin or "")[:100] if ch.isprintable())
            print(f"[armlab] refused a connection from another web page ({shown!r})")
            await ws.close(code=1008)
            return
        if ws.query_params.get("role") == "hb":
            await self.hb_session(ws)
            return
        await ws.accept()
        self._client_seq += 1
        # No Origin header: not a browser, so not ArmLab's page. A script ("Scripts").
        script = not origin
        client = Client(ws, script=script, cid=self._client_seq,
                        name=script_name(ws.query_params.get("name")) if script else None)
        if ws.query_params.get("pair") in PAIRS:      # the page remembers its pair
            client.pair = ws.query_params.get("pair")
        client.task = asyncio.create_task(client.pump())
        self.clients.add(client)
        if script:
            print(f"[armlab] script {client.name!r} connected (arm {client.pair})")
        with self._as(client.pair):
            client.send(self.hello())
        try:
            while True:
                text = await ws.receive_text()
                try:
                    msg = json.loads(text)
                    if not isinstance(msg, dict):
                        raise ValueError("expected a JSON object")
                except ValueError as e:
                    client.send({"type": "reply", "req": None, "ok": False, "error": f"bad message: {e}"})
                    continue
                if msg.get("cmd") in SLOW_CMDS:
                    t = asyncio.create_task(self._handle(client, {"pair": client.pair, **msg}))
                    self._slow_cmds.add(t)
                    t.add_done_callback(self._slow_cmds.discard)
                else:
                    await self._handle(client, msg)
        except WebSocketDisconnect:
            pass
        except Exception as e:
            if not client.cut:               # (a script the page disconnected: no error)
                print(f"[armlab] websocket error: {e}")
        finally:
            self.clients.discard(client)
            client.task.cancel()
            if client.jogging:   # stop a jog this client started (other clients' hb would mask the watchdog)
                self.pairs[client.pair].arm.jog([0.0] * 6)
            if client.script and not client.cut:
                print(f"[armlab] script {client.name!r} disconnected")
                self._scripts_left(client.pair)

    async def _handle(self, client: Client, msg: dict):
        """Run one command in the client's pair (or the pair named by the message)."""
        cmd = msg.get("cmd")
        req = msg.get("req")
        pid = getattr(client, "pair", "A")
        if getattr(client, "cut", False):    # a script the page disconnected
            return
        if cmd == "hb":                      # hot path: every arm, no reply
            for p in self.pairs.values():
                p.arm.heartbeat()
            return
        script = getattr(client, "script", False)
        if script and not self._script_may(client, msg):
            return
        if cmd == "select_pair":
            new = msg.get("pair")
            if new not in PAIRS:
                client.send({"type": "reply", "req": req, "ok": False,
                             "error": "pair must be 'A' or 'B'"})
                return
            if getattr(client, "jogging", False):
                self.pairs[pid].arm.jog([0.0] * 6)
                client.jogging = False
            client.pair = new
            # A key / stick still held from driving the old arm must not move the new one:
            # jogs from this client are ignored until it lets go (a zero jog) or a moment passes.
            client.jog_hold_until = time.monotonic() + 0.6
            if script and new != pid:
                self._scripts_left(pid)
            with self._as(new):
                client.send(self.hello())
            if req is not None:
                client.send({"type": "reply", "req": req, "ok": True, "data": {"pair": new}})
            return
        mp = msg.get("pair")
        if mp is not None and cmd not in SHARED_CMDS:
            if mp not in PAIRS:
                client.send({"type": "reply", "req": req, "ok": False,
                             "error": "pair must be 'A' or 'B'"})
                return
            pid = mp
        if not script and cmd in PAGE_STOPS:
            # A person stopped the arm in ArmLab: scripts on it pause until Resume scripts. Set
            # before the stop is sent, so no script command can slip in behind it.
            for p in (PAIRS if cmd == "freeze" and msg.get("all") else (pid,)):
                self._set_script_hold(p, True, f"{cmd.upper()} in ArmLab")
        tok = _CUR_PAIR.set(pid)
        stok = _CUR_SCRIPT.set(client if script else None)
        try:
            await self._handle_in_pair(client, msg)
        finally:
            _CUR_SCRIPT.reset(stok)
            _CUR_PAIR.reset(tok)

    async def _handle_in_pair(self, client: Client, msg: dict):
        if self.closing and msg.get("cmd") not in CLOSING_CMDS and not (
                msg.get("cmd") == "jog" and not any(msg.get("vel") or [])):
            if msg.get("req") is not None or msg.get("cmd") != "jog":
                client.send({"type": "reply", "req": msg.get("req"), "ok": False, "error": CLOSING})
            return
        self._inflight += 1
        try:
            await self._run_command(client, msg)
        finally:
            self._inflight -= 1

    async def _run_command(self, client: Client, msg: dict):
        cmd = msg.get("cmd")
        req = msg.get("req")
        # Hot path: no reply, no thread hop.
        if cmd == "jog":
            vel = msg.get("vel") or [0] * 6
            if self.jog_block:
                vel = [0] * 6
            if self.arm.grip and isinstance(vel, list) and len(vel) > 5:
                vel = list(vel)
                vel[5] = 0                    # the grip holds the gripper: no arming, no takeover
            if getattr(client, "jog_hold_until", 0.0):
                if any(bool(v) for v in vel) and time.monotonic() < client.jog_hold_until:
                    if req is not None:
                        client.send({"type": "reply", "req": req, "ok": True, "data": {}})
                    return
                client.jog_hold_until = 0.0
            if any(bool(v) for v in vel) and self.arm.motion_block and self.arm.state != "ABSENT":
                if req is not None:
                    client.send({"type": "reply", "req": req, "ok": False,
                                 "error": self.arm.motion_block})
                return
            if any(bool(v) for v in vel):
                self.last_active = time.monotonic()
                if self.idle is not None:
                    await self._idle_takeover()
            if self.arm.snapshot().get("state") == "ABSENT":
                if req is not None:
                    client.send({"type": "reply", "req": req, "ok": True, "data": {}})
                return
            if any(bool(v) for v in vel) and self.arm.snapshot().get("state") in ("RELAXED", "TEACH"):
                # Jogging a relaxed arm arms it first (no "press ARM first").
                loop = asyncio.get_running_loop()
                if loop.time() - client.arm_fail_at < 1.0:
                    return
                guard = self._hold_guard()
                try:
                    if guard is None:
                        await asyncio.to_thread(self.arm.ensure_armed)
                    else:
                        await asyncio.to_thread(self.arm.ensure_armed, guard)
                except ScriptRefused as e:
                    self._refuse(client, req, e)
                    return
                except (ArmError, TimeoutError, OSError) as e:
                    client.arm_fail_at = loop.time()
                    client.send({"type": "reply", "req": req, "ok": False,
                                 "error": str(e) or "could not arm"})
                    return
            if _CUR_SCRIPT.get() is not None and (self.pairs[_CUR_PAIR.get()].script_hold
                                                  or client.cut):
                # a person stopped the arm (or cut the script off) while this jog waited
                # (idle takeover, arming)
                self._refuse(client, req, ScriptRefused("script_hold", SCRIPT_HOLD))
                return
            self.arm.jog(vel)
            client.jogging = any(bool(v) for v in vel)
            if req is not None:
                client.send({"type": "reply", "req": req, "ok": True, "data": {}})
            return
        handler = getattr(self, f"cmd_{cmd}", None) if isinstance(cmd, str) else None
        self.last_active = time.monotonic()
        if cmd in TAKEOVER_CMDS and self.idle is not None:
            await self._idle_takeover()
        try:
            if handler is None:
                raise ArmError(f"unknown command {cmd!r}")
            data = await handler(msg)
            if req is not None:
                client.send({"type": "reply", "req": req, "ok": True, "data": data or {}})
        except ScriptRefused as e:
            self._refuse(client, req, e)
        except (ArmError, calib.CalibrationError, ms.MotorSetupError, ValueError, KeyError,
                TimeoutError, OSError) as e:
            err = str(e) or e.__class__.__name__
            if isinstance(e, TimeoutError):
                err = "The arm controller did not answer in time"
            client.send({"type": "reply", "req": req, "ok": False, "error": err})
        except Exception as e:
            print(f"[armlab] error in {cmd}: {e!r}")
            client.send({"type": "reply", "req": req, "ok": False, "error": f"internal error: {e}"})

    # ---- helpers
    async def _call(self, fn, *args, **kw):
        return await asyncio.to_thread(fn, *args, **kw)

    async def _excl(self, fn):
        """Run fn(bus) on the controller thread (calibration bus access)."""
        return await asyncio.to_thread(self.arm.run_exclusive, fn)

    # ---- per-arm routing (follower | leader)
    @staticmethod
    def _arm_arg(msg) -> str:
        a = msg.get("arm") or "follower"
        if a not in ARMS:
            raise ValueError("arm must be 'follower' or 'leader'")
        return a

    def _wizard_arm(self, msg) -> str:
        """The arm a cal_* command acts on: the running wizard's arm, else msg.arm."""
        a = self._arm_arg(msg)
        if self.cal_step and self.cal_arm and msg.get("arm") and a != self.cal_arm:
            raise ArmError(f"Calibration is running on the {self.cal_arm}")
        return self.cal_arm if (self.cal_step and self.cal_arm) else a

    def _ctl(self, which: str):
        if which == "leader":
            if self.leader is None:
                raise ArmError("No leader arm connected")
            return self.leader
        return self.arm

    def _ctl_state(self, which: str):
        if which == "leader":
            return self.leader.state if self.leader else "NONE"
        return self.arm.snapshot().get("state")

    def _cal_dir_for(self, which: str) -> Path:
        return self.leader_cal_dir if which == "leader" else self.cal_dir

    def _board_serial(self, which: str) -> str | None:
        """USB serial of the board currently acting as ``which`` (None in sim / unknown)."""
        info = self.leader_info if which == "leader" else self.follower_info
        return (info or {}).get("usb_serial")

    async def _excl_on(self, which: str, fn):
        return await asyncio.to_thread(self._ctl(which).run_exclusive, fn)

    async def _set_cal(self, which: str, on: bool):
        await asyncio.to_thread(self._ctl(which).set_calibrating, on)

    def _require_cal(self, *steps):
        which = self.cal_arm or "follower"
        if self.cal_step is None or self._ctl_state(which) != "CALIBRATING":
            raise ArmError("Start the calibration wizard first")
        if steps and self.cal_step not in steps:
            raise ArmError(f"Wrong wizard step (currently '{self.cal_step}')")

    def _cal_reset(self):
        if self._sweep_task:
            self._sweep_task.cancel()
            self._sweep_task = None
        self.cal_step = None
        self.cal_acc = None
        self.cal_eeprom_changed = False
        self.cal_skip = ()
        self.cal_arm = None

    # ---- motion commands
    async def cmd_set_target(self, msg):
        pose = msg.get("pose")
        if not isinstance(pose, list):
            raise ValueError("pose must be a list of 6 values")
        kw = self._guard_kw()
        if msg.get("dps") is not None:       # the joints go there at most this fast (deg/s)
            try:
                dps = float(msg["dps"])
            except (TypeError, ValueError):
                dps = math.nan
            if not (math.isfinite(dps) and dps > 0):
                raise ValueError("dps must be a number above 0 (degrees per second)")
            kw["dps"] = dps
        await self._call(self.arm.set_target, pose, **kw)

    async def cmd_ik_target(self, msg):
        """Move the gripper tip to a point (PROTOCOL.md "ik_target"): solve on the server, then
        the normal set_target path (soft limits, speed caps, dps, script hold)."""
        def num(key, v, lo=-math.inf, hi=math.inf):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) \
                    or not lo <= v <= hi:
                raise ValueError(f"ik_target: {key} must be a real number"
                                 + ("" if lo == -math.inf else f" from {lo:g} to {hi:g}"))
            return float(v)
        xyz = msg.get("xyz")
        if not isinstance(xyz, list) or len(xyz) != 3:
            raise ValueError("ik_target: xyz must be a list of 3 numbers (x, y, z in metres)")
        xyz = [num("xyz", v, -2.0, 2.0) for v in xyz]
        pitch = None if msg.get("pitch") is None else num("pitch", msg["pitch"], -180, 180)
        roll = None if msg.get("roll") is None else num("roll", msg["roll"], -360, 360)
        grip = None if msg.get("grip") is None else num("grip", msg["grip"], 0, 100)
        kw = self._guard_kw()
        if msg.get("dps") is not None:
            kw["dps"] = num("dps", msg["dps"], 1e-9)
        seed, lims = self.arm.ik_frame()
        if 4 in self.arm.locked_joints():
            roll = None                       # a locked wrist_roll stays where it is
        if self.arm.grip:
            grip = None                       # the grip holds the gripper
        if roll is not None:
            roll = min(max(roll, lims[4][0]), lims[4][1])
            seed[4] = roll
        dirs = tuple(-1 if j.get("dir") == -1 else 1 for j in (self.cfg.get("joints") or [])[:6])
        dirs = dirs + (1,) * (6 - len(dirs))
        # Solve in the model's frame (calibrated middle pose = URDF zero), then back to user units.
        sh = self.arm.model_shift() if hasattr(self.arm, "model_shift") else [0.0] * 6
        mseed = [v + sh[k] for k, v in enumerate(seed)]
        mlims = [(lo + sh[k], hi + sh[k]) for k, (lo, hi) in enumerate(lims)]
        fixed = tuple(self.arm.locked_joints())
        q, err, perr = await asyncio.to_thread(ikmod.solve_ik, xyz, mseed, mlims, pitch, dirs,
                                               fixed=fixed)
        q = [v - sh[k] for k, v in enumerate(q)]
        ok = err * 1000 <= ikmod.OK_MM and (perr is None or perr <= ikmod.OK_PITCH_DEG)
        await self._call(self.arm.set_target, q[:4] + [roll, grip], **kw)
        pose = [round(v, 2) for v in q[:4]] + [round(seed[4], 2),
                                              round(seed[5] if grip is None else grip, 2)]
        out = {"ok": ok, "err_mm": round(err * 1000, 2), "pose": pose}
        ev = {"type": "ik", **out, "xyz": xyz, "req": msg.get("req"),
              "script": _CUR_SCRIPT.get() is not None}
        self._send_all(ev)
        return out

    async def cmd_freeze(self, msg):
        """FREEZE. With "all": every arm (the page's red button: all arms are on screen, so
        the stop must not depend on which one happens to be selected)."""
        if not msg.get("all"):
            await self._call(self.arm.freeze)
            return
        for pid in PAIRS:
            with self._as(pid):
                await self._idle_takeover()
                self.last_active = time.monotonic()
                try:
                    await self._call(self.arm.freeze)
                except (ArmError, TimeoutError, OSError) as e:
                    print(f"[armlab] freeze {pid}: {e}")

    async def cmd_relax(self, msg):
        await self._call(self.arm.relax)

    async def cmd_arm(self, msg):
        # "confirm" is accepted for compatibility; arming never asks any more.
        # "unlock": a click on the ARM button while the page showed motion_block.
        kw = self._guard_kw()
        if kw:           # a script: only the ARM button itself may end motion_block
            return await self._call(self.arm.arm, True, False, **kw)
        return await self._call(self.arm.arm, True, bool(msg.get("unlock")))

    async def cmd_lock(self, msg):
        j = msg.get("joint")
        k = -1 if j == "all" else int(j if j is not None else -9)
        return {"locked": self.arm.set_lock(k, bool(msg.get("on")))}

    async def cmd_grip(self, msg):
        """Grip / Ungrip (PROTOCOL.md "Grip"). Not for scripts: only a person lets go."""
        on = msg.get("on")
        if not isinstance(on, bool):
            raise ValueError("on must be true or false")
        p = self.pairs[_CUR_PAIR.get()]
        bus = p.program_bus
        if bus is not None and not on and bus.held is not None:
            # a program drives the virtual arm: the bus itself lets go (the arm is set aside)
            bus.release_held(self.arm.ids[5])
            self.arm.forget_grip()
            self.event("grip", "Let go", {"on": False})
            return {"on": False}
        return {"on": await self._call(self.arm.set_grip, on)}

    def _grip_skip(self, which: str) -> tuple:
        """Servos calibration must leave alone: a gripped follower's gripper (it keeps squeezing
        and keeps its calibration)."""
        return (self.arm.ids[5],) if which == "follower" and self.arm.grip else ()

    async def cmd_speed(self, msg):
        return {"pct": self.arm.set_speed(float(msg.get("pct", 40)))}

    async def cmd_pose(self, msg):
        name = msg.get("name")
        if name not in POSE_TRICKS:
            raise ValueError("pose must be home, ready or rest")
        t = tr.find_trick(self.tricks, name)
        if t is None:
            raise ArmError(f"pose '{name}' is missing from tricks/builtin.json")
        await self._call(self.arm.play, t["keyframes"], name, **self._guard_kw())

    async def cmd_play(self, msg):
        kw = self._guard_kw()            # a script's: checked again right before it starts
        if msg.get("keyframes") is not None:
            t = tr.validate_trick({"name": msg.get("name") or "teach", "keyframes": msg["keyframes"],
                                   "interp": msg.get("interp")})
            await self._call(self.arm.play, t["keyframes"], str(msg.get("name") or "teach"), t["interp"],
                             **kw)
            return {"name": msg.get("name") or "teach"}
        name = msg.get("name")
        t = tr.find_trick(self.tricks, name)
        if t is None:
            raise ArmError(f"no trick called {name!r}")
        if tr.is_recording(t):
            note = self._rec_note(t)
            await self._call(self.arm.play_recording, self.rec_frames[t["id"]], t["id"],
                             bool(msg.get("loop")), **kw)
            return {"name": t["id"], "note": note}
        interp = t.get("interp") or "cosine"
        if interp not in tr.INTERPS:
            raise ValueError(f"trick {name!r} has an unknown interp {interp!r}")
        await self._call(self.arm.play, t["keyframes"], t["id"], interp, **kw)
        return {"name": t["id"]}

    async def cmd_stop(self, msg):
        await self._call(self.arm.stop_play)

    # ---- idle animations (PROTOCOL.md "Idle animations")
    def _idle_after_s(self) -> float:
        try:
            return max(0.0, float(self.cfg.get("idle_after_s") or 0))
        except (TypeError, ValueError):
            return 0.0

    def _idle_tricks(self) -> list[dict]:
        return [t for t in self.tricks if t.get("idle")]

    async def _idle_play(self, mode: str, name: str | None = None, prev: str | None = None,
                         st: dict | None = None) -> dict:
        """Start an idle trick on the current pair. mode "loop": that trick over and over;
        "shuffle": one idle trick after another (the next is picked when one ends)."""
        if name:
            t = tr.find_trick(self.tricks, name)
            if t is None or tr.is_recording(t):
                raise ArmError(f"no idle animation called {name!r}")
        else:
            idles = self._idle_tricks()
            if not idles:
                raise ArmError("No idle animations found")
            t = random.choice([x for x in idles if x["id"] != prev] or idles)
        interp = t.get("interp") or "cosine"
        if interp not in tr.INTERPS:
            raise ValueError(f"trick {t['id']!r} has an unknown interp {interp!r}")
        auto = st is not None                # a shuffle continuation / auto-idle, not a click
        if st is None:
            st = {}
            self.idle = st
        st.update(name=t["id"], mode=mode, prev=prev, starting=True)
        pair = self.pairs[_CUR_PAIR.get()]
        arm = pair.arm

        def still_mine() -> bool:
            # On the controller thread, right before the trick starts: the user may have taken
            # over meanwhile, and an idle that starts by itself never arms or overrides motion.
            if pair.idle is not st:
                return False
            if auto and not (arm.torque_on and arm.state == "HOLDING"):
                return False
            if arm.rec is not None:
                return False
            with arm._lock:
                return not any(v != 0.0 for v in arm.jog_vel)
        try:
            await self._call(arm.play, t["keyframes"], t["id"], interp, mode == "loop", still_mine,
                             True)
        except BaseException:
            if self.idle is st:
                self.idle = None
            raise
        st["starting"] = False
        return st

    async def _idle_takeover(self) -> None:
        """The user took over: drop the idle AND stop its playback (a looping trick would
        otherwise keep going under a jog / ARM, which do not end playback by themselves)."""
        st, self.idle = self.idle, None
        if st is None:
            return
        pl = self.arm.snapshot().get("playing")
        if pl and pl.get("name") == st.get("name"):
            try:
                await self._call(self.arm.stop_play)
            except (ArmError, TimeoutError, OSError):
                pass

    def hold_auto_idle(self) -> None:
        """The update dialog is on screen and covers FREEZE: no arm starts to idle behind it."""
        self.update_open_until = time.monotonic() + UPDATE_HOLD_S

    async def _idle_next(self, st: dict) -> None:
        """Shuffle: the idle trick ended (or auto-idle fires): play another one."""
        try:
            if self.idle is st:
                await self._idle_play("shuffle", prev=st.get("name"), st=st)
        except Exception as e:
            if self.idle is st:
                self.idle = None
            print(f"[armlab] idle animation stopped: {e}")

    def _idle_event(self, ev: dict) -> bool:
        """A follower event of the current pair, seen by the idle logic first. True: don't
        forward it (the "trick done" between two shuffled idle tricks)."""
        st = self.idle
        kind = ev.get("kind")
        if kind in ("freeze", "fault"):
            self.last_active = time.monotonic()
            if st is not None:               # a safety stop always wins over the idle loop
                self.idle = None
                if st.get("starting"):
                    asyncio.create_task(self._idle_abort())
            return False
        if st is not None and st.get("mode") == "shuffle" and kind == "trick_done":
            return (ev.get("data") or {}).get("name") in (st.get("name"), st.get("prev"))
        return False

    async def _idle_abort(self) -> None:
        try:
            await self._call(self.arm.stop_play)
        except (ArmError, TimeoutError, OSError):
            pass

    def _idle_tick(self, snap: dict) -> None:
        """Once per broadcast, per pair: keep a shuffle going, notice that the idle animation
        was ended by something else, start the auto-idle."""
        if self.closing:
            return
        if self.arm.motion_block:            # nothing starts by itself on an arm just swapped in
            self.idle = None
            self.last_active = time.monotonic()
            return
        st = self.idle
        state = snap.get("state")
        if st is not None:
            if st.get("starting"):
                return
            pl = snap.get("playing")
            if pl and pl.get("name") == st.get("name"):
                return
            if st.get("mode") == "shuffle" and state == "HOLDING" and snap.get("torque"):
                st["starting"] = True
                asyncio.create_task(self._idle_next(st))
            else:
                self.idle = None
                self.last_active = time.monotonic()
            return
        if (state != "HOLDING" or not snap.get("torque") or self.cal_step or self.ms is not None
                or snap.get("rec")):
            # the timer counts quiet HOLDING time only: an arm coming back from a fault, a
            # re-plug, a trick or teleop waits the whole delay again
            self.last_active = time.monotonic()
            return
        if time.monotonic() < self.update_open_until:
            return
        after = self._idle_after_s()
        if after > 0 and self._idle_tricks() and time.monotonic() - self.last_active >= after:
            # only an arm that is already holding: idling never switches the motors on
            st = {"name": None, "mode": "shuffle", "prev": None, "starting": True}
            self.idle = st
            asyncio.create_task(self._idle_next(st))

    async def cmd_idle_start(self, msg):
        if self.cal_step:
            raise ArmError("Finish or cancel calibration first")
        if self.ms is not None:
            raise ArmError("Finish or cancel motor setup first")
        if self.arm.rec is not None:
            raise ArmError("Stop recording first")
        name = msg.get("name")
        if name in (None, "", "shuffle"):
            st = await self._idle_play("shuffle")
        else:
            st = await self._idle_play("loop", str(name))
        return {"idle": {"name": st["name"], "mode": st["mode"]}}

    async def cmd_idle_auto(self, msg):
        """Auto-idle: after `seconds` without a command a HOLDING arm starts idling (0 = off).
        Saved in config.json (idle_after_s), for every pair."""
        try:
            sec = float(msg.get("seconds") or 0)
        except (TypeError, ValueError):
            raise ValueError("seconds must be a number") from None
        sec = round(min(3600.0, max(0.0, sec)), 1)
        self.cfg["idle_after_s"] = sec
        now = time.monotonic()
        for p in self.pairs.values():
            p.last_active = now
        if not self.sim:
            try:
                disk = json.loads(Path(self.config_path).read_text(encoding="utf-8"))
                disk["idle_after_s"] = sec
                write_config_atomic(Path(self.config_path), disk)
            except (OSError, ValueError) as e:
                print(f"[armlab] could not save idle_after_s to config.json: {e}")
        self.send_hello_all()
        return {"idle_after_s": sec}

    async def cmd_recheck_arms(self, msg):
        """'Recheck arms' button: look for boards again, then reopen every present arm fresh
        and re-check its motors. Returns a one-line summary for the toast."""
        await self.poll_boards()
        for pid in PAIRS:
            with self._as(pid):
                await self._recheck_pair()
        await asyncio.sleep(0.6)               # let the arms finish their connect check
        await self.poll_boards()
        self.send_hello_all()

        def word(state, summary=None):
            return {"ABSENT": "not plugged in", "NONE": "not plugged in", "RELAXED": "OK",
                    "HOLDING": "OK", "LIVE": "OK", "MOVING": "OK", "TELEOP": "OK",
                    "PLAYING": "OK", "TEACH": "OK", "NEEDS_SETUP": "motors need numbering",
                    "FAULT": "no motors answering (power on?)",
                    "DISCONNECTED": "not connected"}.get(state, str(state).lower())
        f = self.arm.snapshot().get("state")
        ls = self.leader.state if self.leader is not None else "NONE"
        parts = []
        for pr in self.pairs_frame():
            if pr["id"] != "A" and not pr["boards"]:
                continue
            tag = "" if pr["id"] == "A" else f" {pr['id']}"
            has = self.pairs[pr["id"]].program_bus is not None
            follower = "driven by a program" if has else word(pr["follower"])
            parts.append(f"Follower{tag}: {follower} · Leader{tag}: {word(pr['leader'])}")
        return {"follower": f, "leader": ls, "summary": " · ".join(parts)}

    async def _recheck_pair(self):
        busy = {self.cal_arm or "follower"} if self.cal_step else set()
        if self.ms is not None:
            busy.add(self.ms.arm)
        if "follower" not in busy and self.arm.snapshot().get("state") != "ABSENT":
            try:
                await self._call(self.arm.reconnect)
                await self._refresh_calibration()
            except Exception as e:
                print(f"[armlab] recheck follower: {e!r}")
        if "leader" not in busy and self.leader is not None:
            try:
                await self._call(self.leader.reconnect)
                await self._refresh_leader_calibration()
            except Exception as e:
                print(f"[armlab] recheck leader: {e!r}")

    async def cmd_reconnect(self, msg):
        which = self._arm_arg(msg)
        if self.cal_step and (self.cal_arm or "follower") == which:
            raise ArmError("Finish or cancel calibration first")
        if self.ms is not None and self.ms.arm == which:
            raise ArmError("Motor setup is running")
        if which == "follower":
            if self.arm.snapshot().get("state") == "ABSENT":
                await self.poll_boards()          # re-run detection; still absent is no error
                return {}
            await self._call(self.arm.reconnect)
            await self._refresh_calibration()
            return {}
        if self.leader is not None:
            await self._call(self.leader.reconnect)
            await self._refresh_leader_calibration()
            self.send_hello_all()
            return {}
        if self._list_ports is None:
            raise ArmError("No leader arm found")
        self.leader_wanted = True
        await self.poll_boards()
        return {}

    def _make_real_bus(self, port: str):
        if self._bus_factory is not None:
            return self._bus_factory(port)
        from server.feetech import FeetechBus
        return FeetechBus(port, baud=int(self.cfg.get("baud", 1_000_000)))

    # ---- teleop / swap
    async def cmd_teleop_start(self, msg):
        if self.cal_step:
            raise ArmError("Finish or cancel calibration first")
        if self.leader is None or self.leader.state != "LIVE":
            raise ArmError("No leader arm connected")
        if self._needs_revert("leader"):
            raise ArmError(RESTORE_FIRST)
        return await self._call(self.arm.teleop_start, self.leader)

    async def cmd_teleop_stop(self, msg):
        return await self._call(self.arm.teleop_stop)

    # ---- recorded movements (PROTOCOL.md "Recorded movements")
    async def cmd_rec_start(self, msg):
        self.pairs[_CUR_PAIR.get()].rec_serial = portsel.norm_serial(self._board_serial("follower"))
        return await self._call(self.arm.rec_start)

    async def cmd_rec_stop(self, msg):
        """The take is saved by the next broadcast (the "saved" event says so), like one that was
        ended by FREEZE, a fault or its length."""
        return await self._call(self.arm.rec_stop, bool(msg.get("only_waiting")))

    async def _save_takes(self, p: PairState) -> None:
        """Write finished takes to the library. One that cannot be written is kept and tried again."""
        try:
            for take in p.arm.takes():
                async with self._lib_lock:
                    if take not in p.arm.takes():         # (shutdown while a save was running)
                        continue
                    tid = base = time.strftime("movement_%Y%m%d_%H%M%S")
                    n = 2
                    while tr.find_trick(self.tricks, tid):
                        tid, n = f"{base}_{n}", n + 1
                    rec = {"kind": "recording", "id": tid, "name": tr.next_movement_name(self.tricks),
                           "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "cal": take.cal,
                           "serial": p.rec_serial}

                    def write():
                        return tr.save_trick(TRICKS_DIR, {**rec, "frames": take.rows()},
                                             USER_TRICKS_DIR)
                    try:
                        t = await asyncio.to_thread(write)
                    except Exception as e:             # (never lose the take, whatever it was)
                        p.save_retry_at = time.monotonic() + 5.0
                        if not p.save_failed:
                            p.save_failed = True
                            with self._as(p.id):
                                self.event("record", f"Could not save the recording of arm {p.id}: {e}. "
                                           "Trying again.",
                                           {"error": str(e)})
                        return
                    p.save_failed = False
                    p.arm.take_done(take)
                    entry = self._library_add(t)
                self.event("saved", f"Saved '{t['name']}'",
                           {"trick": entry, "tricks": self.tricks, "recorded": True, "pair": p.id,
                            "reason": take.reason})
        finally:
            p.saving = None

    def _rec_note(self, t: dict) -> str | None:
        """Angles count from the calibrated middle: with other limits they mean other positions."""
        now = [[*self.arm.lim[k], self.arm.offset[k]] for k in range(6)]
        serial = portsel.norm_serial(self._board_serial("follower"))
        if (t.get("cal") and t["cal"] != now) or (t.get("serial") and serial and t["serial"] != serial):
            return "Recorded with a different calibration or arm: positions may differ"
        return None

    async def cmd_swap_arms(self, msg):
        """Convenience: the follower board becomes the leader and the other way round
        (via set_board_role, so it is remembered in known_boards)."""
        fb, lb = self._attached("follower"), self._attached("leader")
        if fb is None or lb is None:
            raise ArmError("Swap needs both arms plugged in")
        if fb["virtual"] or lb["virtual"]:   # the real one would be saved with the wrong role
            raise ArmError("Swap needs two real arms")
        if self.arm.grip:                   # a leader is never powered: the object would drop
            raise ArmError("Ungrip first")
        await self._set_role(fb, "leader", _CUR_PAIR.get())
        return {"boards": self.boards_frame(),
                "follower": dict(self.follower_info), "leader": dict(self.leader_info or {})}

    async def cmd_set_board_role(self, msg):
        role = msg.get("role")
        if role not in portsel.ROLES + ("ignore",):
            raise ValueError("role must be 'follower', 'leader' or 'ignore'")
        pid = msg.get("pair")
        if pid is not None and pid not in PAIRS:
            raise ValueError("pair must be 'A' or 'B'")
        b = self._find_board(msg.get("usb_serial") or msg.get("port"))
        if b is None:
            raise ArmError("No such board")
        await self._set_role(b, role, pid)
        return {"boards": self.boards_frame()}

    async def cmd_sim_usb(self, msg):
        if not self.sim:
            raise ArmError("Simulator only")
        which = self._arm_arg(msg) + ("2" if msg.get("pair") == "B" else "")
        self.sim_plugged[which] = bool(msg.get("plugged", True))
        await self.poll_boards()
        return {"boards": self.boards_frame()}

    # ---- virtual arms (PROTOCOL.md "Virtual arms"): a SimBus in the place of a real board,
    # chosen in the Arms menu. They are boards like any other, except that they never leave by
    # themselves, are never saved, and make way for a real arm. "Virtual" is a property of the
    # attached board, not of its bus (with --sim every bus is simulated).
    def _is_virtual(self, role: str, pid: str | None = None) -> bool:
        b = self._attached(role, pid)
        return b is not None and b["virtual"]

    def _no_virtual(self, which: str) -> None:
        if self._is_virtual(which):
            raise ArmError(VIRTUAL_NO_CAL)

    async def cmd_virtual_arm(self, msg):
        """The current pair's follower / leader becomes a virtual arm (on) or the real one (off)."""
        role, pid, on = self._arm_arg(msg), _CUR_PAIR.get(), bool(msg.get("on", True))
        if self.sim or self._list_ports is None:
            raise ArmError("The simulator's arms are virtual already")
        if not self._wanted(role):
            raise ArmError("The leader arm is turned off (--no-leader)")
        if self._poll_lock is None:
            self._poll_lock = asyncio.Lock()
        async with self._poll_lock:          # a watcher pass can take seconds: check after it
            if on != self._is_virtual(role):
                self._check_can_change(role)
                if on:
                    await self._virtual_on(role, pid)
                else:
                    await self._drop_virtual(role, pid)
                    self._end_aside(role, pid)
                    await self._assign()
                    self.pairs[pid].was_virtual.discard(role)    # nothing is plugged in
        if role == "follower":
            await self._refresh_calibration()
        else:
            await self._refresh_leader_calibration()
        self.send_hello_all()
        return {"boards": self.boards_frame()}

    def _check_can_change(self, role: str) -> None:
        if self.cal_step:
            raise ArmError("Finish or cancel calibration first")
        if self.ms is not None:
            raise ArmError("Motor setup is running")
        if self.restoring or self._reverting:
            raise ArmError(RESTORING)
        if self._ctl_state(role) in ("DISCONNECTED", "CALIBRATING", "MOTOR_SETUP"):
            raise ArmError("That arm is busy: try again in a moment")

    async def _virtual_on(self, role: str, pid: str) -> None:
        real = self._attached(role)
        if real is not None:
            await asyncio.to_thread(calib.tag_untagged_backups, self._cal_dir_for(role),
                                    self._board_serial(role))
            real["volt"] = self._board_volt(real)
            if role == "follower":
                self.pairs[pid].real_cal = {
                    c["id"]: (c["min"], c["max"], encode_sm(c["offset"], 11)) for c in self.calibration}
                await self._call(self.arm.detach, False, True)     # ArmError while it holds
                self.idle = None
            await self._detach(real, relax=False)
        if role == "leader":                 # never carry on with another leader
            await self._call(self.arm.teleop_stop, "unplugged")
        for b in self.boards.values():       # plugged in now: not used until the user says so
            if b["present"] and not b["attached"] and not b["aside"] and (b is real
                                                                         or b["claim"] == role):
                b["aside"] = (role, pid)
        port = PORT_NAMES[pid] if role == "follower" else f"VIRTUAL-LEADER-{pid}"
        b = self._new_board(f"PORT:{port}", port, None, how="virtual", claim=role)
        b["virtual"] = b["announced"] = True
        self.boards[b["key"]] = b
        if role == "follower":
            self.pairs[pid].programs_ok = True
        await self._attach(b, role, fallback=False, pid=pid)
        self._offer_ports()

    async def _drop_virtual(self, role: str, pid: str) -> None:
        """Remove the virtual arm. Whatever it was doing ends with it."""
        b = self._attached(role, pid)
        with self._as(pid):
            if role == "follower":
                self._end_program(pid)
                self.idle = None
                self.last_active = time.monotonic()
            await self._detach(b, relax=True)
            if role == "leader":             # never carry on with another leader
                await self._call(self.arm.teleop_stop, "unplugged")
        self.boards.pop(b["key"], None)
        self._virtual_bus.pop(b["key"], None)
        self.pairs[pid].was_virtual.add(role)
        self._offer_ports()

    def _end_aside(self, role: str, pid: str) -> None:
        for b in self.boards.values():
            if b["aside"] == (role, pid):
                b["aside"] = None

    async def cmd_virtual_leader_pose(self, msg):
        pose = msg.get("pose")
        if not isinstance(pose, list) or len(pose) != 6:
            raise ValueError("pose must be a list of 6 values")
        pose = [None if v is None else float(v) for v in pose]
        if not all(v is None or math.isfinite(v) for v in pose):
            raise ValueError("pose must be numbers")
        if not self._is_virtual("leader"):
            raise ArmError("Only a virtual leader can be moved from here")
        await self._call(self.leader.move_virtual, pose)

    # ---- programs (PROTOCOL.md "Programs"): somebody else's Python code drives a virtual follower
    # through virtual_port.py. The arm has one owner at a time. While a program has it, the Arm
    # controller has no bus at all (ABSENT), so nothing it still has to do can meet the program's
    # motors, and nothing of the program can ever meet a bus that the controller gets instead.
    def _offer_ports(self) -> None:
        if self.vport is not None:
            here = [pid for pid in PAIRS if self._is_virtual("follower", pid)]
            self.vport.offer([PORT_NAMES[pid] for pid in here],
                             [PORT_NAMES[pid] for pid in here if not self.pairs[pid].programs_ok])

    def _virtual_cal_path(self, pid: str) -> Path:
        return CAL_DIR / "virtual" / f"follower_{pid.lower()}.json"

    def _virtual_seed(self, pid: str) -> dict | None:
        """The calibration a new virtual follower gets: what it had last time, else that of the real
        arm it stands in for, else the simulator's (None)."""
        try:
            cal = {c["id"]: (int(c["range_min"]), int(c["range_max"]),
                             encode_sm(c["homing_offset"], 11))
                   for c in json.loads(self._virtual_cal_path(pid).read_text("utf-8")).values()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            cal = None
        for c in (cal, self.pairs[pid].real_cal):
            if c and sorted(c) == [1, 2, 3, 4, 5, 6] and usable(c):
                return seed_from(c)
        return None

    def _save_virtual_cal(self, pid: str, bus: ProgramBus) -> None:
        """Like a real arm, a virtual one keeps the calibration a program gave it."""
        cal = bus.calibration()
        if not usable(cal):
            return
        rows = [{"id": s, "name": calib.NAMES[s - 1], "homing_offset": decode_sm(off, 11),
                 "range_min": mn, "range_max": mx} for s, (mn, mx, off) in cal.items()]
        try:
            calib.export_lerobot(rows, self._virtual_cal_path(pid))
        except OSError as e:
            print(f"[armlab] could not save the virtual arm's calibration: {e}")

    async def program_open(self, pid: str, link) -> ProgramBus:
        """A program opens the port: it gets the arm, or Refused."""
        if self._poll_lock is None:
            self._poll_lock = asyncio.Lock()
        async with self._poll_lock:
            with self._as(pid) as p:
                if link.given_up or self.closing:
                    raise Refused("ArmLab is closing")
                if not self._is_virtual("follower"):
                    raise Refused("the follower is not virtual: in ArmLab click Follower, then Virtual")
                if not p.programs_ok:
                    raise Refused("programs were disconnected: in ArmLab click Follower, then "
                                  "Let programs connect")
                bus = self._virtual_bus[self._attached("follower")["key"]]
                for _ in range(30):          # the same program closed it a moment ago
                    if bus.session is None:
                        break
                    await asyncio.sleep(0.02)
                else:
                    raise Refused("another program is using it")
                first = p.program_bus is None
                if first:
                    self.idle = None
                    self.arm.absent_why = PROGRAM_DRIVES
                    p.program_bus = bus
                    # a gripped gripper stays gripped: the program can't move or relax it
                    # (decided by detach on the controller thread, see ProgramBus.hold)
                    try:
                        await self._call(self.arm.detach, False, False, True)
                    except (ArmError, TimeoutError, OSError) as e:
                        asyncio.create_task(self._program_back(pid, bus))
                        raise Refused(f"ArmLab could not let go of the arm ({e or 'no answer'})") from None
                if not p.programs_ok or link.given_up:      # Disconnect was clicked meanwhile
                    asyncio.create_task(self._program_back(pid, bus))
                    raise Refused("programs were disconnected in ArmLab")
                bus.begin_program(link)
                self.vport.watch(bus)
                if first:
                    self.event("program", "A program is driving the virtual arm", {"driving": True})
                    self.send_hello_all()
                return bus

    async def program_closed(self, pid: str) -> None:
        bus = self.pairs[pid].program_bus
        if bus is not None and bus.session is None:
            await self._program_back(pid, bus)

    async def _program_back(self, pid: str, bus: ProgramBus) -> None:
        """The port was closed. The arm finishes its last move, as a real one would, and unless a
        program opens the port again ArmLab then has it back."""
        start, opened = time.monotonic(), bus.opened
        while True:
            await asyncio.sleep(0.1)
            if bus.opened != opened or self.pairs[pid].program_bus is not bus:
                return
            waited = time.monotonic() - start
            if waited >= PROGRAM_BACK_S and (waited >= PROGRAM_MOVING_S
                                             or not any(s["moving"] for s in bus.observe())):
                break
        await self._take_back(pid, bus, opened)

    async def _take_back(self, pid: str, bus: ProgramBus, opened: int | None = None) -> None:
        async with self._poll_lock:
            p = self.pairs[pid]
            if p.program_bus is not bus or (opened is not None and bus.opened != opened):
                return
            self._end_program(pid)
            with self._as(pid):
                try:
                    await asyncio.to_thread(self.arm.attach, bus, False, True)
                except (ArmError, TimeoutError, OSError) as e:
                    print(f"[armlab] virtual follower: {e}")
                await self._refresh_calibration()
                self.last_active = time.monotonic()
                self.event("program", "The program is disconnected: ArmLab has the arm again",
                           {"driving": False})
        self.send_hello_all()

    def _end_program(self, pid: str) -> None:
        """Cut the program off and make the virtual arm ArmLab's again (it is not attached yet)."""
        p = self.pairs[pid]
        bus, p.program_bus = p.program_bus, None
        p.arm.absent_why = PLUG_FOLLOWER
        if bus is None:
            return
        VirtualPort.cut(bus)
        if self.vport is not None:
            self.vport.unwatch(bus)
        bus.end_program()
        self._save_virtual_cal(pid, bus)

    async def cmd_program_disconnect(self, msg):
        """The Disconnect program button. Programs stay out until program_allow."""
        pid = _CUR_PAIR.get()
        p = self.pairs[pid]
        if self.program_frame() is None:
            raise ArmError("Only a virtual follower can be used by programs")
        p.programs_ok = False
        self._offer_ports()
        bus = p.program_bus
        if bus is not None:
            VirtualPort.cut(bus)             # at once, not after a watcher pass
            await self._take_back(pid, bus)
        self.send_hello_all()

    async def cmd_program_allow(self, msg):
        if self.program_frame() is None:
            raise ArmError("Only a virtual follower can be used by programs")
        self.pairs[_CUR_PAIR.get()].programs_ok = True
        self._offer_ports()
        self.send_hello_all()

    # ---- board detection & hot-plug (PROTOCOL.md "Board detection & hot-plug")
    def _sim_list_ports(self) -> list:
        from types import SimpleNamespace
        out = []
        for role, (port, serial, _v) in SIM_BOARDS.items():
            if self.sim_plugged.get(role):
                out.append(SimpleNamespace(device=port, vid=0x1A86, pid=0x55D3, serial_number=serial))
        return out

    def _sim_board_bus(self, serial: str):
        """One persistent SimBus per sim board (its motors keep their state across re-plugs)."""
        bus = self._sim_bus.get(serial)
        if bus is None:
            from server.sim import LEADER_SEED, SimBus
            port = SIM_SERIALS[serial][0]
            if serial.startswith("SIML"):
                bus = SimBus(port=port, seed=LEADER_SEED, drift=True, volt=5.0,
                             fresh=bool(self._sim_opts.get("fresh_leader")))
            else:
                bus = SimBus(port=port, volt=12.2, fresh=bool(self._sim_opts.get("fresh_follower")))
            self._sim_bus[serial] = bus
        return bus

    def _board_bus(self, b: dict):
        """A FRESH bus object for this board (real boards: a new serial handle every time)."""
        if b["virtual"]:
            bus = self._virtual_bus.get(b["key"])
            if bus is None:
                from server.sim import LEADER_SEED, SimBus
                bus = (SimBus(port=b["port"], seed=LEADER_SEED, volt=5.0)
                       if b["claim"] == "leader" else
                       ProgramBus(port=b["port"], seed=self._virtual_seed(_CUR_PAIR.get())))
                self._virtual_bus[b["key"]] = bus
            return bus
        if self.sim and b["usb_serial"] in SIM_SERIALS:
            return self._sim_board_bus(b["usb_serial"])
        return self._make_real_bus(b["port"])

    def _new_board(self, key: str, port: str, serial, how=None, claim=None) -> dict:
        self._board_seq += 1
        return {"key": key, "port": port, "usb_serial": serial, "claim": claim,
                "claim_how": how, "volt": None, "present": True, "attached": None, "pair": None,
                "seq": self._board_seq, "next_probe": 0.0, "no_probe": False, "left_at": None,
                "virtual": False,            # a virtual arm chosen in the Arms menu
                "aside": None}               # (role, pair) of the virtual arm used instead of it

    def _register_initial(self, arm, leader) -> None:
        """Controllers handed in already connected (tests / legacy): list their boards."""
        for role, ctl, info in (("follower", arm, self.follower_info),
                                ("leader", leader, self.leader_info)):
            if ctl is None or portsel.is_absent(ctl.bus):
                continue
            port = getattr(ctl.bus, "port", None)
            serial = (info or {}).get("usb_serial")
            if self.sim and getattr(ctl.bus, "is_sim", False):
                serial = SIM_BOARDS[role][1]
                self._sim_bus.setdefault(serial, ctl.bus)
                if info is not None:
                    info["usb_serial"] = serial
            key = portsel.norm_serial(serial) or f"PORT:{port}"
            b = self._new_board(key, port, serial, how="known", claim=role)
            b["attached"], b["pair"] = role, "A"
            self.boards[key] = b

    def _attached(self, role: str, pid: str | None = None) -> dict | None:
        """The present board driving ``role`` in pair ``pid`` (default: the current pair)."""
        pid = pid or _CUR_PAIR.get()
        for b in self.boards.values():
            if b["attached"] == role and b["present"] and (b.get("pair") or "A") == pid:
                return b
        return None

    def _find_board(self, ident) -> dict | None:
        if not ident:
            return None
        k = portsel.norm_serial(ident)
        for b in self.boards.values():
            if b["key"] == k or b["port"] == ident or b["key"] == f"PORT:{ident}":
                return b
        return None

    def _board_volt(self, b: dict):
        p = self.pairs[b.get("pair") or "A"]
        if b["attached"] == "follower":
            vs = [j.get("volt") for j in p.arm.snapshot().get("joints", []) if j.get("volt")]
        elif b["attached"] == "leader" and p.leader is not None:
            vs = [j.get("volt") for j in p.leader.snapshot().get("joints", []) if j.get("volt")]
        else:
            vs = []
        m = portsel.median(vs)
        return round(m, 1) if m is not None else b["volt"]

    def boards_frame(self) -> list[dict]:
        out = []
        for b in sorted(self.boards.values(), key=lambda x: x["seq"]):
            claim = b["claim"]
            if b["aside"]:
                role, how = claim or b["aside"][0], "aside"
            elif b["attached"]:
                role, how = b["attached"], b["claim_how"] if claim == b["attached"] else "fallback"
            elif claim in portsel.ROLES:
                # a third board of a role: both pairs already have one
                full = all(self._attached(claim, pid) not in (None, b) for pid in PAIRS)
                role = claim
                how = "conflict" if (full and b["present"]) else (b["claim_how"] or "unknown")
            elif claim == "ignore":
                role, how = "ignore", b["claim_how"] or "manual"
            else:
                role, how = "unknown", "unknown"
            if b["attached"]:
                pair = b.get("pair") or "A"
            else:
                pair = self.board_pairs.get(b["key"]) if claim in portsel.ROLES else None
            out.append({"port": b["port"], "usb_serial": b["usb_serial"], "role": role,
                        "how": how, "volt": self._board_volt(b), "present": b["present"],
                        "pair": pair, "virtual": b["virtual"], "aside": bool(b["aside"])})
        return out

    def _remember_pair(self, b: dict, pid: str) -> None:
        """board_pairs[serial] = pair, persisted like known_boards."""
        key = b["key"]
        if key.startswith("PORT:"):
            self.board_pairs[key] = pid      # no USB serial: this session only, never saved
            return
        if self.board_pairs.get(key) == pid and key not in self._unsaved:
            return
        self.board_pairs[key] = pid
        if self.sim:
            return
        bp = dict(self.cfg.get("board_pairs") or {})
        bp[key] = pid
        self.cfg["board_pairs"] = bp
        self._unsaved.add(key)
        self._save_known()

    def _remember(self, b: dict, role: str) -> None:
        """known_boards[serial] = role, persisted (never in sim, never for serial-less boards).
        A failed config.json write (file briefly locked on Windows) is retried by the watcher."""
        key = b["key"]
        if key.startswith("PORT:") or (self.known.get(key) == role and key not in self._unsaved):
            return
        self.known[key] = role
        if self.sim:
            return
        kb = dict(self.cfg.get("known_boards") or {})
        kb[key] = role
        self.cfg["known_boards"] = kb
        self._unsaved.add(key)
        self._save_known()

    def _save_known(self) -> bool:
        """Write the unsaved known_boards entries to config.json (True when all were saved)."""
        if not self._unsaved:
            return True
        try:
            try:
                disk = json.loads(Path(self.config_path).read_text(encoding="utf-8"))
            except FileNotFoundError:
                disk = json.loads(json.dumps(self.cfg))
            dkb = dict(disk.get("known_boards") or {})
            for key in self._unsaved:
                if key in self.known:
                    dkb[key] = self.known[key]
            disk["known_boards"] = dkb
            dbp = dict(disk.get("board_pairs") or {})
            for key in self._unsaved:
                if key in self.board_pairs:
                    dbp[key] = self.board_pairs[key]
            if dbp:
                disk["board_pairs"] = dbp
            write_config_atomic(Path(self.config_path), disk)
        except (OSError, ValueError) as e:
            print(f"[armlab] could not save known_boards to config.json (will retry): {e}")
            return False
        self._unsaved.clear()
        return True

    def _initial_claim(self, b: dict) -> None:
        pin = self.pins.get(b["port"])
        known = self.known.get(b["key"])
        if pin and known in portsel.ROLES and known != pin:
            print(f"[armlab] WARNING: {b['port']} is the {known} board (USB serial {b['key']}); "
                  f"not using it as the {pin}.")
            pin = None
        if pin:
            b["claim"], b["claim_how"] = pin, "known"
        elif known:
            b["claim"], b["claim_how"] = known, "known"

    async def _watch_loop(self):
        while True:
            try:
                await self.poll_boards()
            except Exception as e:          # never let the watcher die
                print(f"[armlab] board watcher: {e!r}")
            await asyncio.sleep(WATCH_S)

    async def poll_boards(self) -> bool:
        """One watcher pass. Returns True if anything changed (hello was re-sent)."""
        if self._list_ports is None or self.closing:
            return False
        if self._poll_lock is None:
            self._poll_lock = asyncio.Lock()
        async with self._poll_lock:
            changed = await self._poll_once()
        if changed:
            self.send_hello_all()
        return changed

    async def _poll_once(self) -> bool:
        try:
            ports = await asyncio.to_thread(self._list_ports)
        except Exception as e:
            print(f"[armlab] listing serial ports failed: {e}")
            return False
        now = time.monotonic()
        if self._unsaved:
            self._save_known()
        seen = {}
        for p in ports or []:
            seen[portsel.board_key(p)] = p
        changed = False
        # 1. departures (the same board back on another COM number = leave + arrive)
        for key, b in list(self.boards.items()):
            if b["virtual"]:
                continue
            p = seen.get(key)
            if b["present"] and (p is None or p.device != b["port"]):
                await self._board_left(b)
                changed = True
            if not b["present"] and b["left_at"] is not None and now - b["left_at"] > FORGET_S \
                    and key not in seen:
                del self.boards[key]
                changed = True
        # 2. arrivals
        for key, p in seen.items():
            b = self.boards.get(key)
            if b is not None and b["present"]:
                continue
            b = self._new_board(key, p.device, getattr(p, "serial_number", None))
            self.boards[key] = b
            self._initial_claim(b)
            changed = True
        # 3. identify unclaimed boards by their motor voltage (never a port someone owns)
        for b in sorted(self.boards.values(), key=lambda x: x["seq"]):
            if (not b["present"] or b["attached"] or b["claim"] is not None or b["no_probe"]
                    or b["aside"] or now < b["next_probe"]):
                continue
            role, volt = await self._probe(b)
            # a board that never answers (no motor power, or not an arm at all: an Arduino on
            # the same USB chip) is opened less and less often; re-plugging starts over
            b["probe_fails"] = 0 if role is not None else b.get("probe_fails", 0) + 1
            b["next_probe"] = time.monotonic() + min(
                REPROBE_MAX_S, REPROBE_S * 2 ** max(0, b["probe_fails"] - 1))
            if role is not None:
                b["claim"], b["claim_how"], b["volt"] = role, "voltage", volt
                self._remember(b, role)
                changed = True
        # 4. a provisionally assigned board told us what it really is
        changed |= await self._check_fallbacks()
        # 5. give free roles to boards
        changed |= await self._assign()
        await self._retry_reverts()
        return changed

    async def _probe(self, b: dict):
        try:
            bus = self._board_bus(b)
            return await asyncio.to_thread(portsel.probe_role, bus)
        except Exception as e:          # busy port, driver glitch...: try again later
            print(f"[armlab] could not probe {b['port']}: {e}")
            return None, None

    async def _check_fallbacks(self) -> bool:
        changed = False
        for pid in PAIRS:
            for role in portsel.ROLES:
                b = self._attached(role, pid)
                p = self.pairs[pid]
                ctl = p.arm if role == "follower" else p.leader
                if b is None or ctl is None:
                    continue
                if ctl.wrong_role:
                    real, volt = ctl.wrong_role, ctl.board_volt
                    await self._detach(b, relax=False)       # nothing was written to it
                    b["claim"], b["claim_how"], b["volt"] = real, "voltage", volt
                    self._remember(b, real)
                    changed = True
                elif b["claim"] is None and ctl.board_volt is not None:
                    b["claim"], b["claim_how"], b["volt"] = role, "voltage", ctl.board_volt
                    ctl.expect_role = None
                    self._remember(b, role)
                    changed = True
        return changed

    def _wanted(self, role: str) -> bool:
        return role == "follower" or bool(self.leader_wanted)

    async def _assign(self) -> bool:
        changed = False
        present = sorted((b for b in self.boards.values()
                          if b["present"] and not b["virtual"] and not b["aside"]),
                         key=lambda x: x["seq"])
        for role in portsel.ROLES:
            holder = self._attached(role, "A")
            if holder is not None and holder["claim"] != role and self._wanted(role):
                # held only as a guess (fallback): a board proven to be this role takes it
                proven = next((b for b in present if b["claim"] == role and not b["attached"]),
                              None)
                if proven is not None:
                    await self._detach(holder, relax=False)     # nothing was written to it
                    holder["claim"], holder["claim_how"] = None, None
                    changed = True
            if not self._wanted(role):
                continue
            cands = [b for b in present if b["claim"] == role and not b["attached"]]
            for b in cands:                 # 1. the pair each board was in last time
                pref = self.board_pairs.get(b["key"])
                if role == "follower" and self._leave_to_programs(b):
                    changed = True
                    continue
                if pref in PAIRS and self._open_to_real(role, pref):
                    await self._place(b, role, pref)
                    changed = True
            for b in cands:                 # 2. the first free pair (A, then B), remembered
                if b["attached"] or b["aside"]:
                    continue
                if role == "follower" and self._leave_to_programs(b):    # the others took the free pair
                    changed = True
                    continue
                free = next((pid for pid in PAIRS if self._open_to_real(role, pid)), None)
                if free is None:
                    break                   # a third board of this role: "conflict"
                await self._place(b, role, free)
                # remembered even when it had another pair (that one was taken): two boards
                # never keep the same remembered pair, so A / B do not depend on plug order
                self._remember_pair(b, free)
                changed = True
        # the blind guess (one board that never answered a probe) only ever fills pair A
        unknown = [b for b in present if b["claim"] is None and not b["attached"]]
        if len(unknown) == 1:
            free = [r for r in portsel.ROLES if self._wanted(r) and self._attached(r, "A") is None]
            if free:
                await self._attach(unknown[0], free[0], fallback=True, pid="A")
                changed = True
        return changed

    def _leave_to_programs(self, b: dict) -> bool:
        """A real follower that would replace a virtual one while a program drives that: it is set
        aside. The program carries on, and can open the real arm's port, which ArmLab leaves alone.
        Asked for each board just before it is placed: where it goes depends on the ones before it."""
        pid = self.board_pairs.get(b["key"])
        if pid not in PAIRS or not self._open_to_real("follower", pid):
            pid = next((x for x in PAIRS if self._open_to_real("follower", x)), None)
        if pid is None or self.pairs[pid].program_bus is None:
            return False
        b["aside"] = ("follower", pid)
        if not b.get("announced"):
            b["announced"] = True
            self.event("board", "Follower arm plugged in. A program is using the virtual arm, so "
                       "ArmLab leaves the real one alone",
                       {"event": "arrived", "port": b["port"], "role": "follower", "pair": pid})
        return True

    def _open_to_real(self, role: str, pid: str) -> bool:
        """Free, or held by a virtual arm, which makes way for a real one."""
        return self._attached(role, pid) is None or self._is_virtual(role, pid)

    async def _place(self, b: dict, role: str, pid: str) -> None:
        was = self._is_virtual(role, pid)
        if was:
            await self._drop_virtual(role, pid)
        await self._attach(b, role, fallback=False, pid=pid)
        if was:                              # only now: an older board must not get in first
            self._end_aside(role, pid)

    async def _attach(self, b: dict, role: str, fallback: bool, pid: str = "A") -> None:
        with self._as(pid):
            await self._attach_here(b, role, fallback)

    async def _attach_here(self, b: dict, role: str, fallback: bool) -> None:
        pid = _CUR_PAIR.get()
        bus = self._board_bus(b)
        b["attached"], b["pair"] = role, pid
        info = {"port": b["port"], "usb_serial": b["usb_serial"]}
        replaces = role in self.pairs[pid].was_virtual and not b["virtual"]
        self.pairs[pid].was_virtual.discard(role)
        if role == "follower":
            # Before it connects. Only ARM ends a block: not a loose cable, not another pair.
            keep = not b["virtual"] and (self.arm.motion_block or b.get("blocked"))
            self.arm.block_motion(CLICK_ARM if replaces or keep else None)
            self.arm.wrong_role = None
            self.arm.board_volt = None
            self.arm.expect_role = "follower" if fallback else None
            self.arm.arm_block = RESTORE_FIRST if self._needs_revert("follower") else None
            try:
                was = self._left_powered.pop(b["key"], None)
                await asyncio.to_thread(self.arm.attach, bus, was is not None)
            except (ArmError, TimeoutError, OSError) as e:
                print(f"[armlab] follower on {b['port']}: {e}")
            self.port = b["port"]
            self.follower_info = info
            asyncio.create_task(self._after_follower_attach())
        else:
            ld = Leader(bus, self.cfg)
            ld.expect_role = "leader" if fallback else None
            self.leader = ld
            self.leader_info = info
            if self._threads:
                ld.start()                   # its "connected" event refreshes calibration
            else:
                try:
                    await asyncio.to_thread(ld.connect)
                except (ArmError, TimeoutError, OSError) as e:
                    print(f"[armlab] leader on {b['port']}: {e}")
            if self.arm.leader is not None:  # a follower in TELEOP picks up the new leader
                self.arm.leader = ld
        if not b.get("announced"):          # once per plug-in, not on role changes
            b["announced"] = True
            tag = "" if pid == "A" else f" {pid}"
            more = "" if not replaces else ": it replaces the virtual one" + (
                ". Click ARM to use it" if role == "follower" else "")
            self.event("board", f"{ROLE_NAME[role]} arm{tag} plugged in{more}",
                       {"event": "arrived", "port": b["port"], "role": role, "pair": pid})

    async def _after_follower_attach(self):
        await self._apply_pending_revert("follower")
        await self._refresh_calibration()
        self.send_hello_all()

    async def _apply_pending_revert(self, role: str) -> bool:
        """The board of ``role`` was unplugged during calibration: undo the half-done wizard."""
        if self.closing:
            return False
        self._reverting += 1
        try:
            return await self._revert_now(role)
        finally:
            self._reverting -= 1

    async def _revert_now(self, role: str) -> bool:
        b = self._attached(role)
        if b is None or b["key"] not in self._pending_revert:
            return False
        path = self._pending_revert.pop(b["key"])
        ctl = self.arm if role == "follower" else self.leader
        if ctl is None:
            return False
        for _ in range(20):                       # the controller may still be connecting
            st = self._ctl_state(role)
            if st not in ("DISCONNECTED",):
                break
            await asyncio.sleep(0.25)
        if self._ctl_state(role) in SETUP_STATES + ("FAULT", "ABSENT", "NONE"):
            self._pending_revert[b["key"]] = path  # try again next time it connects
            return False
        try:
            if path:
                await self._set_cal(role, True)    # relaxed, no goals, while EEPROM is written
                try:
                    skip = self._grip_skip(role)
                    cal = await asyncio.to_thread(
                        ctl.run_exclusive, lambda bus: calib.revert(bus, path, **_skip(skip)), 10.0)
                finally:
                    await self._set_cal(role, False)
                self._store_cal(role, cal)
                self._clear_interrupted(role)
                self.event("saved", "Calibration was interrupted: restored the previous values",
                           {"calibration": cal, "backup": path, "arm": role})
            else:
                skip = self._grip_skip(role)
                await asyncio.to_thread(ctl.run_exclusive,
                                        lambda bus: calib.finish_unlocked(bus, **_skip(skip)), 10.0)
        except Exception as e:
            print(f"[armlab] could not undo the interrupted calibration: {e}")
            self._pending_revert[b["key"]] = path
            if path:
                self.event("alarm", "Calibration was interrupted: open Calibrate and use Revert",
                           {"arm": role, "backup": path})
            return False
        return True

    async def _detach(self, b: dict, relax: bool) -> None:
        """Let go of a board's controller (board gone, or given another role / pair)."""
        if b["attached"] is None:
            return
        with self._as(b.get("pair") or "A"):
            await self._detach_here(b, relax)

    async def _detach_here(self, b: dict, relax: bool) -> None:
        role = b["attached"]
        b["attached"] = None
        if self.cal_step and (self.cal_arm or "follower") == role:
            # The wizard's arm is gone. After "Set middle" its EEPROM holds open limits and new
            # offsets: put the backup back when this board returns (before it can be armed).
            if self.cal_eeprom_changed and self.cal_backup:
                self._pending_revert[b["key"]] = self.cal_backup
            else:
                self._pending_revert[b["key"]] = None     # just lock the EEPROM again
            self._cal_reset()
            self.event("cal_step", "Calibration stopped: the arm was unplugged",
                       {"step": None, "arm": role})
        if self.ms is not None and self.ms.arm == role:
            self.ms = None                   # the saved session file stays (resumable)
            if self._ms_task:
                self._ms_task.cancel()
                self._ms_task = None
        if role == "follower":
            b["blocked"] = bool(self.arm.motion_block)
            try:
                await asyncio.to_thread(self.arm.detach, relax)
                if self.arm.maybe_powered and not b["virtual"]:
                    self._left_powered[b["key"]] = {"pair": _CUR_PAIR.get(), "status": "unknown"}
            except (ArmError, TimeoutError, OSError) as e:
                print(f"[armlab] releasing the follower: {e}")
            self.port = None
            self.follower_info = {"port": None, "usb_serial": None}
            self.calibration = []
        else:
            ld, self.leader = self.leader, None
            self.leader_info = None
            self.leader_calibration = []
            if ld is not None:
                await asyncio.to_thread(ld.stop)
                ld.mark_absent()

    async def _board_left(self, b: dict) -> None:
        role = b["attached"] or (b["claim"] if b["claim"] in portsel.ROLES else "unknown")
        was_attached = b["attached"]
        pid = (b.get("pair") or "A") if was_attached else None
        if was_attached:
            self._pump_events(release=False)     # take its last events (they may be the unplug)
            with self._as(pid):
                self._drop_held(was_attached)    # its "lost contact" was this unplug
        await self._detach(b, relax=False)
        if b["key"].startswith("PORT:"):         # another board may show up on this COM port
            self.board_pairs.pop(b["key"], None)
        b["present"] = False
        b["left_at"] = time.monotonic()
        tag = "" if pid in (None, "A") else f" {pid}"
        name = f"{ROLE_NAME[was_attached]} arm{tag}" if was_attached else "Arm board"
        self.event("board", f"{name} unplugged",
                   {"event": "left", "port": b["port"], "role": role, "pair": pid})

    async def _set_role(self, b: dict, role: str, pid: str | None = None) -> None:
        """set_board_role: remember it, then apply it live. ``pid``: the pair the board
        should be in (default: where it is / was / the current pair)."""
        if b["virtual"]:
            raise ArmError("A virtual arm keeps its role")
        prev = b["attached"]
        prev_pid = (b.get("pair") or "A") if prev else None
        pid = pid or prev_pid or self.board_pairs.get(b["key"]) or _CUR_PAIR.get()
        touched = [x for x in PAIRS if x in (pid, prev_pid)]
        # a gripped follower never leaves its board by a role change (the object would drop)
        if prev == "follower" and (role, pid) != (prev, prev_pid) and self.pairs[prev_pid].arm.grip:
            raise ArmError("Ungrip first")
        held = self._attached("follower", pid) if role == "follower" else None
        if held is not None and held is not b and self.pairs[pid].arm.grip:
            raise ArmError("Ungrip first")
        for x in touched:
            p = self.pairs[x]
            if p.cal_step:
                raise ArmError("Finish or cancel calibration first")
            if p.ms is not None:
                raise ArmError("Motor setup is running")
        if self._poll_lock is None:
            self._poll_lock = asyncio.Lock()
        async with self._poll_lock:
            if any(self.pairs[x].restoring for x in touched):
                raise ArmError(RESTORING)
            # Untagged backups: stamp them with the board they came from while that is still
            # known, so "Revert" never applies them to another board after a role change.
            for x in PAIRS:
                with self._as(x):
                    for d, which in ((self.cal_dir, "follower"), (self.leader_cal_dir, "leader")):
                        await asyncio.to_thread(calib.tag_untagged_backups, d,
                                                self._board_serial(which))
            for x in touched:
                await self._call(self.pairs[x].arm.teleop_stop)
            made_way = False
            if role in portsel.ROLES:
                other = self._attached(role, pid)
                if other is not None and other["virtual"]:
                    await self._drop_virtual(role, pid)
                    made_way, other = True, None
                if other is not None and other is not b:
                    await self._detach(other, relax=True)
                    if prev in portsel.ROLES and (prev != role or prev_pid != pid):
                        # a straight swap: it takes the place this board had
                        other["claim"], other["claim_how"] = prev, "manual"
                        self._remember(other, prev)
                        self._remember_pair(other, prev_pid)
                    else:
                        free = [r for r in portsel.ROLES
                                if r != role and self._attached(r, pid) is None]
                        spare = next((x for x in PAIRS if x != pid
                                      and self._open_to_real(role, x)), None)
                        if free:              # it takes the other, free role of this pair
                            other["claim"], other["claim_how"] = free[0], "manual"
                            self._remember(other, free[0])
                            self._remember_pair(other, pid)
                        elif spare:           # same role, in the other pair
                            self._remember_pair(other, spare)
                        else:                 # nothing left for it: unknown, not re-probed
                            other["claim"], other["claim_how"] = None, None
                            other["no_probe"] = True
            if prev and (prev != role or prev_pid != pid):
                await self._detach(b, relax=True)
            b["claim"], b["claim_how"], b["no_probe"] = role, "manual", False
            b["aside"] = None
            self._remember(b, role)
            if role in portsel.ROLES:
                self._remember_pair(b, pid)
            await self._assign()
            if made_way:
                self._end_aside(role, pid)
        for x in PAIRS:
            with self._as(x):
                await self._refresh_calibration()
                await self._refresh_leader_calibration()
        self.send_hello_all()

    # ---- teach & trick storage
    async def cmd_teach_start(self, msg):
        await self._call(self.arm.teach_start)

    async def cmd_teach_snapshot(self, msg):
        return {"pose": self.arm.pose()}

    def _library_add(self, t: dict) -> dict:
        """A user trick was written: put it in the list (and a recording's rows beside it)."""
        self.rec_frames.pop(t["id"], None)
        if tr.is_recording(t):
            self.rec_frames[t["id"]] = t["frames"]
        entry = tr.library_entry(t)
        self.tricks = tr.with_trick(self.tricks, entry)
        return entry

    def full_trick(self, t: dict) -> dict:
        """A library entry as its file has it (a recording: with its rows)."""
        if not tr.is_recording(t):
            return t
        return {**{k: v for k, v in t.items() if k != "preview"}, "frames": self.rec_frames[t["id"]]}

    async def cmd_save_trick(self, msg):
        async with self._lib_lock:
            t = await self._call(tr.save_trick, TRICKS_DIR, msg.get("trick") or {}, USER_TRICKS_DIR)
            t = self._library_add(t)
        self.event("saved", f"Saved trick '{t['name']}'", {"trick": t, "tricks": self.tricks})
        return {"trick": t, "tricks": self.tricks}

    async def cmd_save_pose(self, msg):
        """Save where the arm is now as a pose (one keyframe): going there later holds it."""
        st = self.arm.snapshot()
        if st.get("state") in ("ABSENT", None):
            raise ArmError("No arm connected")
        if st.get("rec"):
            raise ArmError("Stop the recording first")
        pose = self.arm.pose()
        if len(pose) < 6 or any(v is None for v in pose[:6]):
            raise ArmError("No arm connected: no position to save")
        pair = _CUR_PAIR.get()
        async with self._lib_lock:
            n = 1
            while tr.find_trick(self.tricks, f"pose_{n}"):
                n += 1
            t = tr.pose_trick(pose[:5], pose[5], tr.next_pose_name(self.tricks), f"pose_{n}")
            t = await self._call(tr.save_trick, TRICKS_DIR, t, USER_TRICKS_DIR)
            t = self._library_add(t)
        self.event("saved", f"Saved '{t['name']}'",
                   {"trick": t, "tricks": self.tricks, "pose": True, "pair": pair})
        return {"trick": t, "tricks": self.tricks}

    async def cmd_rename_trick(self, msg):
        """Only the name changes: the id (and file) stays."""
        name = str(msg.get("name") or "").strip()
        if not name:
            raise ValueError("a name is needed")
        async with self._lib_lock:
            t = tr.find_trick(self.tricks, str(msg.get("id") or ""))
            if t is None or t.get("builtin"):
                raise ValueError("only your own saved tricks can be renamed")
            t = await self._call(tr.save_trick, TRICKS_DIR, {**self.full_trick(t), "name": name},
                                 USER_TRICKS_DIR)
            t = self._library_add(t)
        self.event("saved", "", {"trick": t, "tricks": self.tricks, "renamed": True})
        return {"trick": t, "tricks": self.tricks}

    async def cmd_delete_trick(self, msg):
        tid = str(msg.get("id", ""))
        async with self._lib_lock:
            if not await self._call(tr.delete_trick, TRICKS_DIR, tid, USER_TRICKS_DIR):
                raise ValueError("only your own saved tricks can be deleted")
            t = tr.find_trick(self.tricks, tid)
            self.tricks = tr.without_trick(self.tricks, tid)
            self.rec_frames.pop(tid, None)
        self.event("saved", f"Deleted '{t['name'] if t else tid}'", {"deleted": tid, "tricks": self.tricks})
        return {"tricks": self.tricks}

    # ---- calibration
    async def cmd_cal_read(self, msg):
        which = self._arm_arg(msg)
        if which == "leader":
            self._ctl("leader")
            return {"calibration": await self._refresh_leader_calibration(), "arm": "leader"}
        return {"calibration": await self._refresh_calibration(), "arm": "follower"}

    async def cmd_cal_export(self, msg):
        which = self._arm_arg(msg)
        self._no_virtual(which)
        cal = await self._excl_on(which, calib.read_calibration)
        path = export_path(which, self.sim, _CUR_PAIR.get())
        path.parent.mkdir(parents=True, exist_ok=True)
        data = calib.export_lerobot(cal, path)
        self.event("saved", f"Exported LeRobot calibration to {path.name}",
                   {"path": str(path), "arm": which})
        return {"path": str(path), "json": data, "arm": which}

    async def cmd_cal_begin(self, msg):
        """One click: silent backup, arm goes limp (state CALIBRATING), wait for Set middle."""
        if self.cal_step:
            raise ArmError("Calibration is already running")
        which = self._arm_arg(msg)
        self._no_virtual(which)
        if self.restoring:
            raise ArmError(RESTORING)
        if self._needs_revert(which):        # its open limits must not become the new backup
            raise ArmError(RESTORE_FIRST)
        if self.ms is not None:
            raise ArmError("Finish or cancel motor setup first")
        if self._ctl_state(which) in SETUP_STATES:
            raise ArmError("Number the motors first (Motors tab)")
        if which == "leader":
            if self.leader is None or self.leader.state != "LIVE":
                raise ArmError("No leader arm connected")
            await self._call(self.arm.teleop_stop, "calibrate")
        directory = self._cal_dir_for(which)
        await self._set_cal(which, True)
        try:
            self._no_virtual(which)          # changed meanwhile? From here on it cannot any more
            self.cal_old = await self._excl_on(which, calib.read_calibration)
            serial = self._board_serial(which)
            skip = self.cal_skip = self._grip_skip(which)   # the whole wizard leaves it alone
            self.cal_backup = await self._excl_on(
                which, lambda bus: calib.begin(bus, directory, serial, **_skip(skip)))
        except Exception:
            await self._set_cal(which, False)
            raise
        self.cal_arm = which
        self.cal_step = "begin"
        self.cal_eeprom_changed = False
        self.event("cal_step", "Put the arm in the middle pose, then click Set middle",
                   {"step": "begin", "backup": self.cal_backup, "arm": which})
        return {"backup": self.cal_backup, "old": self.cal_old, "arm": which}

    async def cmd_cal_middle(self, msg):
        """Write the homing offsets, then start the range sweep straight away."""
        which = self._wizard_arm(msg)
        self._require_cal("begin", "middle")
        self._mark_interrupted(which, self.cal_backup)
        if which == "follower":          # also if it drops out of CALIBRATING (power blip)
            self.arm.arm_block = RESTORE_FIRST
        self.cal_eeprom_changed = True   # set first: a failure half way still needs a revert
        skip = self.cal_skip
        res = await self._excl_on(which, lambda bus: calib.set_middle(bus, **_skip(skip)))
        self.cal_step = "middle"
        await self._start_sweep()
        self.event("cal_step", "Move every joint end to end, then click Done",
                   {"step": "sweep", "result": res, "arm": which})
        return {"result": res, "min": self.cal_acc["min"], "max": self.cal_acc["max"]}

    async def _start_sweep(self):
        # locals, not self.<attr>, inside the lambdas: they run on the controller thread, where
        # "the current pair" is not set
        acc = calib.new_sweep()
        self.cal_acc = acc
        await self._excl_on(self.cal_arm or "follower", lambda bus: calib.sweep_sample(bus, acc))
        self.cal_step = "sweep"
        if self._sweep_task:
            self._sweep_task.cancel()
        self._sweep_task = asyncio.create_task(self._sweep_loop())

    async def cmd_cal_sweep_start(self, msg):
        """(Re)start the sweep (cal_middle already starts it)."""
        self._wizard_arm(msg)
        self._require_cal("middle", "sweep")
        await self._start_sweep()
        return {"min": self.cal_acc["min"], "max": self.cal_acc["max"]}

    async def _sweep_loop(self):
        # The controller already sync-reads every position each cycle (also while CALIBRATING),
        # so sample its snapshot instead of adding bus traffic. 20 Hz is plenty for hand motion.
        while self.cal_step == "sweep" and self.cal_acc is not None:
            snap = self._ctl(self.cal_arm or "follower").snapshot()
            calib.sweep_update(self.cal_acc, {j["id"]: j["raw"] for j in snap.get("joints", [])})
            await asyncio.sleep(0.05)

    async def cmd_cal_done(self, msg):
        """Stop the sweep and write the limits at once (no review). Unswept joints keep their
        old limits; per-servo write problems come back as warnings instead of errors."""
        which = self._wizard_arm(msg)
        self._require_cal("sweep")
        if self._sweep_task:
            self._sweep_task.cancel()
            self._sweep_task = None
        acc = self.cal_acc
        snap = self._ctl(which).snapshot()   # last sample, in case the 20 Hz loop missed it
        calib.sweep_update(acc, {j["id"]: j["raw"] for j in snap.get("joints", [])})
        skip = self.cal_skip
        kept = calib.validate_sweep(acc, **_skip(skip))
        old = self.cal_old
        warnings: list[str] = []
        new = await self._excl_on(which, lambda bus: calib.commit(bus, acc, old, warnings, **_skip(skip)))
        await self._set_cal(which, False)
        self._store_cal(which, new)
        self._clear_interrupted(which)
        backup = self.cal_backup
        self._cal_reset()
        self.event("saved", "Calibration saved",
                   {"calibration": new, "old": old, "kept": kept, "warnings": warnings, "arm": which})
        if which == "leader":
            self.send_hello_all()
        return {"calibration": new, "old": old, "backup": backup, "kept": kept, "warnings": warnings,
                "arm": which}

    def _store_cal(self, which: str, cal: list[dict]) -> None:
        if which == "leader":
            self.leader_calibration = cal
        else:
            self.calibration = cal

    # Older clients: sweep_stop / commit both finish the one-shot flow.
    cmd_cal_sweep_stop = cmd_cal_done
    cmd_cal_commit = cmd_cal_done

    async def cmd_cal_revert(self, msg):
        which = self._wizard_arm(msg)
        self._no_virtual(which)
        if self.restoring:
            raise ArmError(RESTORING)
        ctl = self._ctl(which)
        in_wizard = bool(self.cal_step) and (self.cal_arm or "follower") == which
        other = "follower" if which == "leader" else "leader"
        # Backups are matched to the BOARD (USB serial), not the role: after Swap arms a board's
        # backups are in the other role's folder, and the other board's must never be applied.
        b = self._attached(which)
        pending = self._pending_revert.get(b["key"]) if b else None
        path = (self.cal_backup if in_wizard else None) or pending or calib.latest_backup(
            self._cal_dir_for(which), self._board_serial(which), also=(self._cal_dir_for(other),))
        if not path:
            raise ArmError("No calibration backup to revert to")
        was_cal = self._ctl_state(which) == "CALIBRATING"
        if not was_cal:
            if which == "leader":
                await self._call(self.arm.teleop_stop, "calibrate")
            await self._set_cal(which, True)   # relax, no goal writes / no teleop meanwhile
        skip = self.cal_skip if in_wizard else self._grip_skip(which)
        try:
            cal = await asyncio.to_thread(ctl.run_exclusive, lambda bus: calib.revert(bus, path, **_skip(skip)))
        finally:
            await self._set_cal(which, False)
        if in_wizard:
            self._cal_reset()
        self._clear_interrupted(which)
        self._store_cal(which, cal)
        self.event("saved", "Calibration restored from backup",
                   {"calibration": cal, "backup": path, "arm": which})
        if which == "leader":
            self.send_hello_all()
        return {"calibration": cal, "backup": path, "arm": which}

    async def cmd_cal_cancel(self, msg):
        if self.cal_step is None:
            return {}
        which = self._wizard_arm(msg)
        backup, skip = self.cal_backup, self.cal_skip
        if self.cal_eeprom_changed and backup:
            cal = await self._excl_on(which, lambda bus: calib.revert(bus, backup, **_skip(skip)))
            self._store_cal(which, cal)
            self._clear_interrupted(which)
        else:
            await self._excl_on(which, lambda bus: calib.finish_unlocked(bus, **_skip(skip)))
        await self._set_cal(which, False)
        self._cal_reset()
        self.event("cal_step", "Calibration cancelled - nothing changed", {"step": None, "arm": which})
        return {"calibration": self.leader_calibration if which == "leader" else self.calibration,
                "arm": which}

    # ---- motor setup (PROTOCOL.md "Motor setup")
    def _names(self) -> list[str]:
        return [j.get("nick") or j.get("name") or f"joint {k + 1}"
                for k, j in enumerate(self.cfg.get("joints", []))]

    def _add_motor_frames(self, snap: dict) -> None:
        snap.setdefault("setup_summary", None)
        snap["motors_setup"] = self.ms.to_frame() if self.ms is not None else None
        snap["motors_setup_saved"] = (ms.saved_summary(self._ms_saved)
                                      if self.ms is None and self._ms_saved else None)
        if self.sim:
            snap["sim_wiring"] = {"follower": self._wiring(self.arm.bus),
                                  "leader": self._wiring(self.leader.bus) if self.leader else None}

    @staticmethod
    def _wiring(bus):
        w = getattr(bus, "wiring", None)
        return w() if callable(w) else None

    async def _ms_excl(self, which: str, fn, timeout: float = 120.0):
        """Run fn(bus) on that arm's controller thread; the leader opens the L1 setup window."""
        ctl = self._ctl(which)
        if which == "leader":
            return await asyncio.to_thread(ctl.run_exclusive, fn, timeout, True)
        return await asyncio.to_thread(ctl.run_exclusive, fn, timeout)

    def _ms_save(self) -> None:
        if self.ms is None:
            return
        if self.ms.phase == "done":
            ms.delete_saved(self.cal_dir)
            self._ms_saved = None
            return
        data = self.ms.to_json()
        try:
            ms.write_saved(self.cal_dir, data)
        except OSError as e:
            print(f"[armlab] could not save the motor setup progress: {e}")
        self._ms_saved = data

    def _ms_event(self, msg: str | None = None) -> None:
        s = self.ms
        if s is None:
            return
        fr = s.to_frame()
        self.event("motors", msg or fr["message"],
                   {"arm": s.arm, "phase": s.phase, "key": (fr["error"] or {}).get("key") or s.key})

    def _require_ms(self) -> ms.SetupSession:
        if self.ms is None:
            raise ArmError("Motor setup is not running")
        return self.ms

    def _ms_start_poller(self) -> None:
        if self._ms_autopoll and (self._ms_task is None or self._ms_task.done()):
            self._ms_task = asyncio.create_task(self._ms_poll_loop())

    async def _ms_poll_loop(self):
        while self.ms is not None:
            try:
                await self._ms_poll_once()
            except Exception as e:      # never let the poller die on a flaky read
                print(f"[armlab] motor setup poll: {e}")
            await asyncio.sleep(MS_POLL_S)

    async def _ms_poll_once(self) -> bool:
        """One wiggle sample of the newly parked motor (phase wiggle only)."""
        s = self.ms
        if s is None or s.phase != "wiggle" or s.wig_id is None or s.busy:
            return False
        sid = s.wig_id
        try:
            pos = await asyncio.to_thread(self._ctl(s.arm).run_exclusive,
                                          lambda bus: ms.read_position(bus, sid), 5.0)
        except (ArmError, TimeoutError, OSError):
            return False
        if s is not self.ms:
            return False
        if s.wiggle_sample(pos):
            self._ms_save()
            self._ms_event()
            return True
        return False

    async def _ms_complete(self) -> None:
        """Session reached `done`: back to normal operation (reconnect), refresh, hello."""
        s = self.ms
        if s is None:
            return
        self._ms_save()       # phase done -> deletes the file
        await self._ms_exit(s.arm, missing_ok=(s.method == "loose"))
        self._ms_event()

    async def _ms_exit(self, which: str, missing_ok: bool = False) -> None:
        try:
            await asyncio.to_thread(self._ctl(which).exit_motor_setup, missing_ok)
        except (ArmError, TimeoutError, OSError) as e:
            print(f"[armlab] reconnect after motor setup: {e}")
        if which == "leader":
            await self._refresh_leader_calibration()
        else:
            await self._refresh_calibration()
        self.send_hello_all()

    async def cmd_motors_scan(self, msg):
        which = self._arm_arg(msg)
        self._no_virtual(which)
        if self.cal_step:
            raise ArmError("Finish or cancel calibration first")
        if self.ms is not None and self.ms.arm == which:
            raise ArmError("Motor setup is running")
        ctl = self._ctl(which)
        if which == "follower" and self._ctl_state("follower") in ("MOVING", "PLAYING", "TELEOP"):
            await self._call(self.arm.freeze)
        bauds = ms.SWEEP_BAUDS if msg.get("bauds") else (ms.TARGET_BAUD,)
        res = await asyncio.to_thread(
            ctl.run_exclusive, lambda bus: ms.scan(bus, bauds=bauds, shared_check=True), 120.0)
        if self._ctl_state(which) == "NEEDS_SETUP":
            ctl.set_setup_summary(res)
            if res["ok"]:
                try:
                    await self._call(ctl.reconnect)
                except (ArmError, TimeoutError, OSError):
                    pass
                if which == "leader":
                    await self._refresh_leader_calibration()
                else:
                    await self._refresh_calibration()
                self.send_hello_all()
        return {**res, "arm": which}

    async def cmd_motors_setup_begin(self, msg):
        which = self._arm_arg(msg)
        method = msg.get("method")
        if method not in ("chain", "loose"):
            raise ValueError("method must be 'chain' or 'loose'")
        self._no_virtual(which)
        if which == "follower" and self.arm.grip and self.arm.state not in ("FAULT", "NEEDS_SETUP"):
            raise ArmError("Ungrip first: motor setup switches every motor off")
        if self.restoring:
            raise ArmError(RESTORING)
        if self.cal_step:
            raise ArmError("Finish or cancel calibration first")
        ctl = self._ctl(which)          # "No leader arm connected"
        if self.ms is not None:
            if self.ms.arm != which:
                raise ArmError(f"Motor setup is running on the {self.ms.arm}")
            if self.ms.method == method and self.ms.phase != "done":
                return {"motors_setup": self.ms.to_frame()}
        saved = self._ms_saved
        resume = (saved if saved and not msg.get("fresh") and saved.get("arm") == which
                  and saved.get("method") == method else None)
        if saved and not resume:
            ms.delete_saved(self.cal_dir)
            self._ms_saved = None
        if self.ms is None or self._ctl_state(which) != "MOTOR_SETUP":
            if which == "leader":
                await self._call(self.arm.teleop_stop, "setup")
            await asyncio.to_thread(ctl.enter_motor_setup)
        sess = ms.SetupSession(which, method, self._names(), data=resume)
        self.ms = sess
        if not resume:
            sess.busy = True
            try:
                await self._ms_excl(which, sess.begin_scan)
            except (ArmError, TimeoutError, OSError):
                pass               # the first check will scan again
            finally:
                sess.busy = False
        self._ms_save()
        if sess.phase == "done":
            await self._ms_complete()
        else:
            self._ms_start_poller()
        return {"motors_setup": sess.to_frame()}

    async def cmd_motors_setup_check(self, msg):
        s = self._require_ms()
        if s.busy:
            return {"motors_setup": s.to_frame(), "busy": True}
        if s.phase not in ("instruct", "error"):
            return {"motors_setup": s.to_frame(), "busy": False}
        before = (s.step, s.phase)
        s.busy = True
        try:
            await self._ms_excl(s.arm, lambda bus: s.check(bus, bool(msg.get("bauds"))))
        except (ArmError, TimeoutError) as e:
            s._set_error("bus_error")
            print(f"[armlab] motor setup check: {e}")
        finally:
            s.busy = False
        if s is not self.ms:
            return {"motors_setup": None, "busy": False}
        self._ms_save()
        if s.phase == "done":
            await self._ms_complete()
        elif (s.step, s.phase) != before and s.phase in ("found", "error"):
            self._ms_event()
        return {"motors_setup": s.to_frame(), "busy": False}

    async def _ms_wait_idle(self, s, timeout: float = 15.0) -> None:
        """A check / finish is running on the controller thread: let it land first, so a Back /
        Next / joint tap never races it (it would act on the old step)."""
        t_end = time.monotonic() + timeout
        while s.busy:
            if time.monotonic() >= t_end:
                raise ArmError("Still checking, try again in a moment")
            await asyncio.sleep(0.02)
        if s is not self.ms:
            raise ArmError("Motor setup is not running")

    async def cmd_motors_setup_assign_joint(self, msg):
        s = self._require_ms()
        await self._ms_wait_idle(s)
        try:
            j = int(msg.get("joint"))
        except (TypeError, ValueError):
            raise ValueError("joint must be 1..6") from None
        s.assign_joint(j)
        self._ms_save()
        return {"motors_setup": s.to_frame()}

    async def cmd_motors_setup_next(self, msg):
        s = self._require_ms()
        await self._ms_wait_idle(s)
        if s.next():
            return await self.cmd_motors_setup_finish(msg)
        self._ms_save()
        return {"motors_setup": s.to_frame()}

    async def cmd_motors_setup_back(self, msg):
        s = self._require_ms()
        await self._ms_wait_idle(s)
        s.back()
        self._ms_save()
        return {"motors_setup": s.to_frame()}

    async def cmd_motors_setup_finish(self, msg):
        s = self._require_ms()
        if s.busy:
            raise ArmError("Still checking, try again in a moment")
        if s.method == "chain":
            joints = [s.parked.get(ms.PARK_BASE + k) for k in range(1, ms.TOTAL + 1)]
            if None in joints or sorted(joints) != list(ms.JOINT_IDS):
                raise ArmError("Finish all 6 motors first")
        s.busy = True
        try:
            res = await self._ms_excl(s.arm, s.finish)
        except (ArmError, TimeoutError) as e:
            s._set_error("bus_error")
            print(f"[armlab] motor setup finish: {e}")
            res = None
        finally:
            s.busy = False
        self._ms_save()
        if s.phase == "done":
            await self._ms_complete()
        else:
            self._ms_event()
        return {"motors_setup": s.to_frame(), "scan": res}

    async def cmd_motors_setup_cancel(self, msg):
        s = self.ms
        if s is None:
            if msg.get("discard"):
                ms.delete_saved(self.cal_dir)
                self._ms_saved = None
            return {}
        done = s.phase == "done"
        self.ms = None
        if self._ms_task:
            self._ms_task.cancel()
            self._ms_task = None
        if msg.get("discard") or done:
            ms.delete_saved(self.cal_dir)
            self._ms_saved = None
        if self._ctl_state(s.arm) == "MOTOR_SETUP":
            # Paused half way (loose motors on the table, cables out): missing motors are
            # expected, so a quiet NEEDS_SETUP rather than a red fault.
            await self._ms_exit(s.arm, missing_ok=True)
        return {}

    async def cmd_motors_fix_baud(self, msg):
        which = self._arm_arg(msg)
        self._no_virtual(which)
        if which == "follower" and self.arm.grip and self.arm.state not in ("FAULT", "NEEDS_SETUP"):
            raise ArmError("Ungrip first: motor setup switches every motor off")
        if self.ms is not None:
            raise ArmError("Motor setup is running")
        if self.cal_step:
            raise ArmError("Finish or cancel calibration first")
        if self.restoring:
            raise ArmError(RESTORING)
        sid = int(msg.get("id"))
        baud = int(msg.get("baud"))
        if baud not in ms.BAUD_CODES:
            raise ValueError(f"unsupported baud {baud}")
        ctl = self._ctl(which)
        if which == "leader":
            await self._call(self.arm.teleop_stop, "setup")
        await asyncio.to_thread(ctl.enter_motor_setup)
        try:
            def go(bus):
                ms.set_baud(bus, sid, baud, ms.TARGET_BAUD)
                return ms.scan(bus)
            res = await self._ms_excl(which, go)
        finally:
            await self._ms_exit(which)
        return {"id": sid, "baud": ms.TARGET_BAUD, "scan": res}

    def _require_sim(self, which: str):
        ctl = self._ctl(which)
        if not (self.sim and getattr(ctl.bus, "is_sim", False)):
            raise ArmError("Simulator only")
        return ctl

    async def cmd_sim_cable(self, msg):
        which = self._arm_arg(msg)
        ctl = self._require_sim(which)
        n = int(msg.get("connected_upto", 6))
        return await asyncio.to_thread(
            ctl.run_exclusive, lambda bus: bus.set_wiring(connected_upto=n, loose=False), 5.0)

    async def cmd_sim_plug(self, msg):
        which = self._arm_arg(msg)
        ctl = self._require_sim(which)
        j = msg.get("joint")
        j = None if j is None else int(j)
        return await asyncio.to_thread(
            ctl.run_exclusive, lambda bus: bus.set_wiring(loose=True, plugged=j), 5.0)

    async def cmd_sim_wiggle(self, msg):
        which = self._arm_arg(msg)
        ctl = self._require_sim(which)
        j = int(msg.get("joint"))
        await asyncio.to_thread(ctl.run_exclusive, lambda bus: bus.sim_wiggle(j), 5.0)
        return {}


for _name in PAIR_ATTRS:
    setattr(ArmLab, _name, _PairAttr(_name))


# --------------------------------------------------------------------------- FastAPI wiring

def create_app(lab: ArmLab) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app):
        await lab.startup()
        try:
            yield
        finally:
            await lab.shutdown()

    app = FastAPI(title="ArmLab", lifespan=lifespan)

    @app.middleware("http")
    async def no_stale_assets(request, call_next):
        # Make browsers revalidate JS/CSS on every load, so an updated module is never
        # silently replaced by a cached old one (ES module imports are cached aggressively).
        resp = await call_next(request)
        resp.headers.setdefault("Cache-Control", "no-cache")
        return resp

    @app.get("/api/config")
    async def api_config():
        return JSONResponse({**lab.cfg, "tricks": lab.tricks})

    @app.get("/api/update")
    async def api_update_status():
        return JSONResponse(lab.updater.status())

    @app.post("/api/update/check")
    async def api_update_check(request: Request):
        if not origin_allowed(request.headers.get("origin"), lab.origin_hosts,
                              lab.origin_port, lab.origin_extra):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        return JSONResponse(await asyncio.to_thread(lab.updater.check))

    @app.post("/api/update/open")
    async def api_update_open(request: Request):
        if not origin_allowed(request.headers.get("origin"), lab.origin_hosts,
                              lab.origin_port, lab.origin_extra):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        lab.hold_auto_idle()
        return JSONResponse({"ok": True})

    @app.post("/api/update")
    async def api_update_apply(request: Request):
        # Only the ArmLab page itself may make ArmLab reinstall itself: an Origin is required
        # (the page's fetch always sends one) and must be this server's own.
        origin = request.headers.get("origin")
        if not origin or not origin_allowed(origin, lab.origin_hosts, lab.origin_port,
                                            lab.origin_extra):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        for pid in PAIRS:                    # idling is not a reason to refuse, a trick is
            with lab._as(pid):
                await lab._idle_takeover()
        lab.hold_auto_idle()
        if any(a.get("teleop") or a.get("playing") for a in lab.arms_frame()):
            return JSONResponse({"ok": False, "error": "Stop the arm first (a trick or the "
                                 "leader is moving it)."}, status_code=409)
        if any(p.program_bus is not None and p.program_bus.session is not None
               for p in lab.pairs.values()):
            return JSONResponse({"ok": False, "error": "A program is using the virtual arm. Stop it "
                                 "or disconnect it first."}, status_code=409)
        res = await asyncio.to_thread(lab.updater.apply)
        return JSONResponse(res, status_code=200 if res.get("ok") else 500)

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket):
        await lab.session(ws)

    @app.get("/")
    async def index():
        idx = WEB_DIR / "index.html"
        if not idx.exists():
            return JSONResponse({"error": "web/index.html missing"}, status_code=404)
        return FileResponse(idx, headers={"Cache-Control": "no-store"})

    if WEB_DIR.is_dir():
        app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app


def parse_args(argv=None):
    ap = argparse.ArgumentParser(prog="python -m server.app", description="ArmLab SO-101 workshop server")
    ap.add_argument("--sim", action="store_true", help="use the simulated arm")
    ap.add_argument("--port", help="serial port of the FOLLOWER board, e.g. COM15 (default: by USB serial)")
    ap.add_argument("--leader", help="serial port of the LEADER board, e.g. COM16 (default: by USB serial)")
    ap.add_argument("--no-leader", action="store_true", help="run without a leader arm")
    ap.add_argument("--http-port", type=int, default=8000, help="web server port (default 8000)")
    ap.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1, this laptop only)")
    ap.add_argument("--no-browser", action="store_true", help="don't open the browser")
    ap.add_argument("--sim-fresh-leader", action="store_true",
                    help="simulator: the leader's 6 motors all start on ID 1 (motor setup demo)")
    ap.add_argument("--sim-fresh-follower", action="store_true",
                    help="simulator: the follower's 6 motors all start on ID 1")
    ap.add_argument("--sim-arms", default="follower,leader",
                    help="simulator: which sim boards are plugged in at start "
                         "(follower,leader | leader | follower | none; follower2 / leader2 "
                         "= the second pair, all = all four)")
    ap.add_argument("--allow-origin", action="append", default=[], metavar="URL",
                    help="also accept the page served from this origin, e.g. http://localhost:5500 "
                         "(only needed when the web page is served by another server, ?ws=)")
    return ap.parse_args(argv)


def build_lab(args) -> ArmLab:
    cfg = load_config()
    if portsel.migrate_known_boards(cfg) and not args.sim:
        try:
            disk = load_config()
            disk["known_boards"] = cfg["known_boards"]
            write_config_atomic(CONFIG_PATH, disk)
        except OSError as e:
            print(f"[armlab] could not save known_boards: {e}")
    sim = bool(args.sim)
    arm = Arm(AbsentBus(sim=sim), cfg)
    url = f"http://localhost:{args.http_port}/"
    list_ports = None if sim else (lambda: portsel.list_candidates(cfg))
    lab = ArmLab(arm, cfg, sim, open_browser_url=None if args.no_browser else url,
                 leader_wanted=leader_enabled(args, cfg), list_ports=list_ports,
                 pins={} if sim else pinned_ports(args, cfg),
                 sim_arms=parse_sim_arms(args.sim_arms) if sim else None,
                 sim_opts={"fresh_follower": args.sim_fresh_follower,
                           "fresh_leader": args.sim_fresh_leader})
    if not sim:
        lab.vport = VirtualPort(lab)
    lab.origin_hosts = local_hosts(args.host)
    lab.origin_port = args.http_port
    lab.origin_extra = tuple(o.rstrip("/") for o in args.allow_origin)
    return lab


def main(argv=None):
    args = parse_args(argv)
    lab = build_lab(args)
    desc = "simulator" if lab.sim else "arm boards detected live (plug them in any time)"
    url = f"http://localhost:{args.http_port}/"
    app = create_app(lab)
    lab.updater.start_background()

    print(f"[armlab] ArmLab starting with the {desc}")
    print(f"[armlab] Open {url}   (Ctrl+C to stop)")
    import uvicorn
    # uvicorn.run() made by hand, so the lab can tell when the server listens (server.json)
    server = uvicorn.Server(uvicorn.Config(app, host=args.host, port=args.http_port,
                                           log_level="warning"))
    lab.http_server = server
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    return 0 if server.started else 1


if __name__ == "__main__":
    sys.exit(main())
