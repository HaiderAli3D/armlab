"""Re-install helper: carry the user's arm roles over into the new config.json.

ArmLab saves the arm roles (known_boards, and the older follower/leader usb_serial/port) in
config.json. A re-install copies a fresh config.json over it, so this script
copies just those values back from the previous config (everything else comes
from the new version, so updates still reach the user).

    python keep_arm_roles.py <previous config.json> <new config.json>
"""
import json
import os
import sys


def main(prev_path, new_path):
    try:
        with open(prev_path, encoding="utf-8-sig") as f:
            prev = json.load(f)
        with open(new_path, encoding="utf-8-sig") as f:
            new = json.load(f)
    except (OSError, ValueError) as e:
        print(f"   (Could not read the old settings, using defaults: {e})")
        return 0
    changed = False
    for role in ("follower", "leader"):
        old = prev.get(role)
        if not isinstance(old, dict):
            continue
        cur = new.setdefault(role, {})
        if not isinstance(cur, dict):
            continue
        for key in ("usb_serial", "port"):
            if key in old and cur.get(key) != old[key]:
                cur[key] = old[key]
                changed = True
    # Newer ArmLab remembers each board's role by USB serial in known_boards.
    old_kb = prev.get("known_boards")
    if isinstance(old_kb, dict) and old_kb:
        kb = new.get("known_boards")
        merged = dict(kb) if isinstance(kb, dict) else {}
        merged.update(old_kb)
        if merged != kb:
            new["known_boards"] = merged
            changed = True
    # Which pair (A / B) each board belongs to, and the "idle when left alone" delay.
    old_bp = prev.get("board_pairs")
    if isinstance(old_bp, dict) and old_bp:
        bp = new.get("board_pairs")
        merged = dict(bp) if isinstance(bp, dict) else {}
        merged.update(old_bp)
        if merged != bp:
            new["board_pairs"] = merged
            changed = True
    if "idle_after_s" in prev and new.get("idle_after_s") != prev["idle_after_s"]:
        new["idle_after_s"] = prev["idle_after_s"]
        changed = True
    if changed:
        tmp = new_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(new, indent=2) + "\n")
        os.replace(tmp, new_path)
        print("   Kept your arm settings (which arm is the leader).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
