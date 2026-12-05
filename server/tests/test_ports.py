"""Port identification by USB serial (server/ports.py, invariant L3). Fake port objects only."""
from types import SimpleNamespace as P

from server.ports import configured_follower_port, resolve_ports

CFG = {"port": "auto",
       "follower": {"port": "auto", "usb_serial": "5C94086722"},
       "leader": {"port": "auto", "usb_serial": "5B90151232", "enabled": True}}
F = P(device="COM15", vid=0x1A86, serial_number="5C94086722")
L = P(device="COM16", vid=0x1A86, serial_number="5B90151232")
U1 = P(device="COM3", vid=0x1A86, serial_number="AAAA")
U2 = P(device="COM4", vid=0x1A86, serial_number=None)


def ports_of(r):
    return (r["follower"] and r["follower"]["port"], r["leader"] and r["leader"]["port"])


def test_match_by_serial_any_order():
    assert ports_of(resolve_ports(CFG, [L, F])) == ("COM15", "COM16")
    r = resolve_ports(CFG, [F, L])
    assert r["follower"]["usb_serial"] == "5C94086722" and r["leader"]["usb_serial"] == "5B90151232"


def test_case_insensitive():
    lower = P(device="COM9", vid=0x1A86, serial_number="5c94086722")
    assert ports_of(resolve_ports(CFG, [lower])) == ("COM9", None)


def test_leader_board_alone_is_never_the_follower():
    assert ports_of(resolve_ports(CFG, [L])) == (None, "COM16")


def test_follower_board_alone_is_never_the_leader():
    assert ports_of(resolve_ports(CFG, [F])) == ("COM15", None)


def test_unknown_boards_fill_gaps_follower_first():
    assert ports_of(resolve_ports(CFG, [U2, U1])) == ("COM3", "COM4")
    assert ports_of(resolve_ports(CFG, [U1])) == ("COM3", None)
    assert ports_of(resolve_ports(CFG, [L, U1])) == ("COM3", "COM16")
    assert ports_of(resolve_ports(CFG, [F, U1])) == ("COM15", "COM3")


def test_no_leader_when_disabled():
    assert ports_of(resolve_ports(CFG, [F, L], leader_enabled=False)) == ("COM15", None)
    assert ports_of(resolve_ports(CFG, [L], leader_enabled=False)) == (None, None)


def test_overrides_and_explicit_config_win():
    assert ports_of(resolve_ports(CFG, [F, L], "COM7", "COM8")) == ("COM7", "COM8")
    cfg = dict(CFG, follower={"port": "COM20", "usb_serial": "X"})
    assert ports_of(resolve_ports(cfg, [F, L])) == ("COM20", "COM16")


def test_never_same_port_for_both():
    r = resolve_ports(CFG, [F], follower_override="COM15", leader_override="COM15")
    assert ports_of(r) == ("COM15", None)


def test_legacy_port_key():
    assert configured_follower_port({"port": "COM5"}) == "COM5"
    assert configured_follower_port({"port": "COM5", "follower": {"port": "auto"}}) is None
    assert configured_follower_port({"port": "COM5", "follower": {"usb_serial": "x"}}) == "COM5"
    old = {"port": "auto"}                      # an old config: plain VID fallback
    assert ports_of(resolve_ports(old, [U1, U2])) == ("COM3", "COM4")


def test_explicit_follower_port_on_leader_board_is_refused():
    """L3 binds explicit ports too: `--port COM16` (the leader board) never opens it as follower."""
    r = resolve_ports(CFG, [F, L], follower_override="COM16")
    assert ports_of(r) == ("COM15", "COM16")
    assert ports_of(resolve_ports(CFG, [L], follower_override="COM16")) == (None, "COM16")
    cfg = {**CFG, "follower": {"port": "COM16", "usb_serial": "5C94086722"}}
    assert ports_of(resolve_ports(cfg, [F, L])) == ("COM15", "COM16")


def test_explicit_leader_port_on_follower_board_is_refused():
    r = resolve_ports(CFG, [F, L], leader_override="COM15")
    assert ports_of(r) == ("COM15", "COM16")
    assert ports_of(resolve_ports(CFG, [F], leader_override="COM15")) == ("COM15", None)


def test_explicit_ports_still_used_when_not_the_other_arm():
    assert ports_of(resolve_ports(CFG, [F, L, U1], follower_override="COM3")) == ("COM3", "COM16")
    assert ports_of(resolve_ports(CFG, [], follower_override="COM9")) == ("COM9", None)
