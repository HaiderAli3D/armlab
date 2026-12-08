"""Which serial port is the follower and which is the leader (PROTOCOL.md "Port identification").

Both SO-101 boards usually have the same USB VID/PID, so they are told apart by their USB
serial number (config ``follower.usb_serial`` / ``leader.usb_serial``). Listing ports never
opens them. ``resolve_ports`` is a pure function so it can be tested with fake port objects.
"""
from __future__ import annotations


def _norm(s) -> str | None:
    if s is None:
        return None
    s = str(s).strip().upper()
    return s or None


def _explicit(port) -> str | None:
    """A configured port name, or None for missing / "auto" / empty."""
    if port is None:
        return None
    p = str(port).strip()
    return None if p == "" or p.lower() == "auto" else p


def follower_cfg(cfg: dict) -> dict:
    f = cfg.get("follower")
    return f if isinstance(f, dict) else {}


def leader_cfg(cfg: dict) -> dict:
    ld = cfg.get("leader")
    return ld if isinstance(ld, dict) else {}


def configured_follower_port(cfg: dict) -> str | None:
    """follower.port wins; the legacy top-level "port" is used only when follower has no port key."""
    f = follower_cfg(cfg)
    if "port" in f:
        return _explicit(f.get("port"))
    return _explicit(cfg.get("port"))


def list_candidates(cfg: dict) -> list:
    """Serial ports whose USB VID is in config usb_vids, sorted by device name. Never opens a port.
    Without ArmLab's own virtual arm, which is listed too where armlab_port is installed."""
    try:
        from serial.tools import list_ports
    except ImportError:
        return []
    vids = {str(v).upper() for v in cfg.get("usb_vids", [])}
    hits = [p for p in list_ports.comports()
            if getattr(p, "vid", None) is not None and f"{p.vid:04X}" in vids
            and not str(p.device).upper().startswith("ARMLAB")]
    hits.sort(key=lambda p: p.device)
    return hits


def resolve_ports(cfg: dict, ports, follower_override: str | None = None,
                  leader_override: str | None = None, leader_enabled: bool = True) -> dict:
    """Return {"follower": {"port", "usb_serial"} | None, "leader": {...} | None}.

    Rules (in order): explicit ports (CLI overrides, then non-"auto" config ports) are used as
    given; otherwise a candidate is matched by USB serial; a board whose serial is the OTHER
    arm's is never used for this arm; boards matching neither serial fill the gaps in device
    order (follower first, then leader); the same port is never returned for both.
    """
    ports = sorted(ports or [], key=lambda p: str(p.device))
    fser = _norm(follower_cfg(cfg).get("usb_serial"))
    lser = _norm(leader_cfg(cfg).get("usb_serial"))
    by_dev = {p.device: p for p in ports}

    def entry(dev):
        p = by_dev.get(dev)
        return {"port": dev, "usb_serial": getattr(p, "serial_number", None) if p else None}

    def serial_of(p):
        return _norm(getattr(p, "serial_number", None))

    def guarded(dev, other_ser, role, other_role):
        """Invariant L3 also binds explicit ports: a board whose serial is the other arm's is
        never used for this arm, even when named on the command line or in config.json."""
        if dev is None or not other_ser:
            return dev
        p = by_dev.get(dev)
        if p is not None and serial_of(p) == other_ser:
            print(f"[armlab] WARNING: {dev} is the {other_role} board (USB serial {other_ser}); "
                  f"not using it as the {role}.")
            return None
        return dev

    f_dev = guarded(follower_override or configured_follower_port(cfg), lser, "follower", "leader")
    l_dev = None
    if leader_enabled:
        l_dev = guarded(leader_override or _explicit(leader_cfg(cfg).get("port")), fser,
                        "leader", "follower")

    # 2. match by serial
    if f_dev is None and fser:
        for p in ports:
            if serial_of(p) == fser and p.device != l_dev:
                f_dev = p.device
                break
    if leader_enabled and l_dev is None and lser:
        for p in ports:
            if serial_of(p) == lser and p.device != f_dev:
                l_dev = p.device
                break
    # 3 + 4. unknown boards (neither serial) fill the gaps, follower first
    unknown = [p for p in ports
               if serial_of(p) not in {s for s in (fser, lser) if s}
               and p.device not in (f_dev, l_dev)]
    if f_dev is None and unknown:
        f_dev = unknown.pop(0).device
    if leader_enabled and l_dev is None and unknown:
        l_dev = unknown.pop(0).device
    # 5. never the same port for both
    if l_dev is not None and l_dev == f_dev:
        l_dev = None
    return {"follower": entry(f_dev) if f_dev else None,
            "leader": entry(l_dev) if (leader_enabled and l_dev) else None}


# ============================================================================ hot-plug support
# PROTOCOL.md "Board detection & hot-plug".
ROLES = ("follower", "leader")
LEADER_MAX_VOLT = 8.0          # SO-101 leader motors run at ~5 V, the follower at ~12 V
VOLT_ADDR, VOLT_SIZE = 62, 1   # Present_Voltage (0.1 V units)
VOLT_TRIES = 3


class AbsentBus:
    """Placeholder bus of a controller whose board is not plugged in. Never touches a port."""

    is_sim = False
    absent = True
    baud = 1_000_000

    def __init__(self, port=None, sim: bool = False):
        self.port = port
        self.is_sim = bool(sim)

    def open(self):
        raise OSError("not plugged in")

    def close(self):
        pass

    @property
    def is_open(self) -> bool:
        return False

    def _gone(self, *a, **k):
        raise OSError("not plugged in")

    ping = read = read_bytes = write = sync_read = sync_read_bytes = sync_write = _gone
    ping_raw = read_raw = transact_raw = _gone

    def set_baud(self, baud: int) -> None:
        self.baud = int(baud)


def is_absent(bus) -> bool:
    return bus is None or bool(getattr(type(bus), "absent", False))


def norm_serial(s) -> str | None:
    return _norm(s)


def board_key(port_obj) -> str:
    """USB serial (upper case) or, for a board without one, 'PORT:<device>'."""
    return _norm(getattr(port_obj, "serial_number", None)) or f"PORT:{port_obj.device}"


def migrate_known_boards(cfg: dict) -> bool:
    """Fold follower.usb_serial / leader.usb_serial into cfg["known_boards"] (kept in place
    too). Returns True if cfg changed."""
    kb = cfg.get("known_boards")
    changed = False
    if not isinstance(kb, dict):
        kb = {}
        changed = True
    clean = {}
    for k, v in kb.items():
        nk = _norm(k)
        if nk and v in ROLES + ("ignore",):
            clean[nk] = v
    changed = changed or clean != kb
    for role, sect in (("follower", follower_cfg(cfg)), ("leader", leader_cfg(cfg))):
        ser = _norm(sect.get("usb_serial"))
        if ser and ser not in clean:
            clean[ser] = role
            changed = True
    cfg["known_boards"] = clean
    return changed


def _parse_packets(raw: bytes, nparams: int):
    """Every checksum-valid status packet with `nparams` params inside `raw` -> [(id, params)].
    Colliding replies with identical content overlap into a valid packet plus junk."""
    from .feetech import checksum
    out = []
    i = 0
    total = 6 + nparams
    raw = bytes(raw or b"")
    while i + total <= len(raw):
        if raw[i] == 0xFF and raw[i + 1] == 0xFF and raw[i + 2] != 0xFF \
                and raw[i + 3] == nparams + 2 and checksum(raw[i + 2:i + total - 1]) == raw[i + total - 1]:
            out.append((raw[i + 2], raw[i + 5:i + 5 + nparams]))
            i += total
        else:
            i += 1
    return out


def _read_volt(bus, sid: int) -> float | None:
    rr = getattr(bus, "read_raw", None)
    if rr is not None:
        st, raw, val = rr(sid, VOLT_ADDR, VOLT_SIZE)
        if st == "ok" and val:
            return val / 10.0
        for rid, params in _parse_packets(raw, VOLT_SIZE):
            if rid == sid and params[0]:
                return params[0] / 10.0
        return None
    v = bus.read(sid, VOLT_ADDR, VOLT_SIZE)
    return v / 10.0 if v else None


def _broadcast_ids(bus) -> list[int]:
    """Ids found in the replies to a broadcast PING (only buses with transact_raw)."""
    tr = getattr(bus, "transact_raw", None)
    if tr is None:
        return []
    from .feetech import BROADCAST_ID, INST_PING, make_packet
    try:
        raw = tr(make_packet(BROADCAST_ID, INST_PING), 0.03)
    except OSError:
        return []
    return sorted({rid for rid, _p in _parse_packets(raw, 0) if rid < 0xFE})


def probe_volts(bus, ids=(1, 2, 3, 4, 5, 6), tries: int = VOLT_TRIES) -> list[float]:
    """Read-only: Present_Voltage of every motor that answers (bus must be open)."""
    volts = []
    seen = set()
    for sid in list(ids) + [i for i in _broadcast_ids(bus) if i not in ids]:
        for _ in range(tries):
            v = _read_volt(bus, sid)
            if v is not None:
                volts.append(v)
                seen.add(sid)
                break
    return volts


def median(vals):
    v = sorted(vals)
    if not v:
        return None
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2.0


def role_from_volts(volts) -> tuple[str | None, float | None]:
    m = median(volts)
    if m is None:
        return None, None
    return ("leader" if m < LEADER_MAX_VOLT else "follower"), round(m, 1)


def probe_role(bus) -> tuple[str | None, float | None]:
    """Open the board, read motor voltages, close it again. (role | None, median volts)."""
    try:
        bus.open()
        return role_from_volts(probe_volts(bus))
    finally:
        try:
            bus.close()
        except Exception:
            pass
