"""python -m armlab_port [lerobot-calibration]"""
import argparse
import importlib
import json
import sys
from pathlib import Path

import serial

from ._serial import NAMES, NOT_RUNNING, available

JOINTS = ("shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper")
MIN_LIMIT, MAX_LIMIT, HOMING_OFFSET = 9, 11, 31          # 2-byte motor registers


def read_register(port, motor, address):
    body = bytes([motor, 4, 2, address, 2])
    port.write(b"\xff\xff" + body + bytes([~sum(body) & 0xFF]))
    reply = port.read(8)
    if len(reply) != 8 or reply[2] != motor or ~sum(reply[2:7]) & 0xFF != reply[7]:
        raise SystemExit("Motor %d does not answer" % motor)
    return reply[5] | reply[6] << 8


def read_calibration(port_name):
    """The virtual arm's calibration as LeRobot stores it."""
    out = {}
    with serial.Serial(port_name, 1000000, timeout=1) as port:
        for motor, joint in enumerate(JOINTS, 1):
            offset = read_register(port, motor, HOMING_OFFSET)
            out[joint] = {"id": motor, "drive_mode": 0,
                          "homing_offset": -(offset & 2047) if offset & 2048 else offset,
                          "range_min": read_register(port, motor, MIN_LIMIT),
                          "range_max": read_register(port, motor, MAX_LIMIT)}
    return out


def lerobot_folder():
    """Where the installed LeRobot looks for the calibration of an SO-101 follower."""
    for module in ("lerobot.robots.so_follower", "lerobot.robots.so101_follower",
                   "lerobot.common.robots.so101_follower"):
        try:
            robot = importlib.import_module(module).SO101Follower
            constants = importlib.import_module(
                "lerobot.common.constants" if ".common." in module else "lerobot.utils.constants")
        except (ImportError, AttributeError):
            try:
                constants = importlib.import_module("lerobot.constants")
                robot = importlib.import_module(module).SO101Follower
            except (ImportError, AttributeError):
                continue
        return Path(constants.HF_LEROBOT_CALIBRATION) / constants.ROBOTS / robot.name
    raise SystemExit("LeRobot was not found in this Python. Use --folder to say where the file goes.")


def main():
    ap = argparse.ArgumentParser(prog="python -m armlab_port", description="ArmLab's virtual arm")
    sub = ap.add_subparsers(dest="what")
    cal = sub.add_parser("lerobot-calibration", help="make the calibration file LeRobot asks for")
    cal.add_argument("--port", default="ARMLAB", choices=NAMES)
    cal.add_argument("--id", help="the robot id your program uses (default: armlab)", default="armlab")
    cal.add_argument("--folder", type=Path, help="where to write it (default: LeRobot's own folder)")
    args = ap.parse_args()
    if args.what is None:
        ports = available()
        print("Ready: port " + " and ".join(ports) if ports else "No virtual arm. " + NOT_RUNNING)
        return 0 if ports else 1
    path = (args.folder or lerobot_folder()) / (args.id + ".json")
    if path.exists():
        print("%s exists already and was not changed. It may belong to a real arm:\n"
              "use another --id for the virtual one." % path)
        return 1
    try:
        data = read_calibration(args.port)
    except serial.SerialException as e:
        print(e)
        return 1
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=4), encoding="utf-8")
    print("Wrote %s\nUse port %r and id %r in your program. This file is for the virtual arm only:\n"
          "give a real arm another id and calibrate it with lerobot-calibrate." % (path, args.port, args.id))
    return 0


if __name__ == "__main__":
    sys.exit(main())
