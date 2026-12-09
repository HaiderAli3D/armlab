# Drive the virtual arm from your own Python program

ArmLab's virtual follower can stand in for a real SO-101. Your program opens it as a serial port called
`ARMLAB` and talks to its motors as it would to a real arm. It works with LeRobot, the Feetech SDK
(`scservo_sdk`) and plain pyserial. When you get a real arm, the same code drives it.

To drive any arm, real or virtual, through ArmLab itself, with ArmLab's limits and its FREEZE in charge, write a
script instead: [Drive the arm through ArmLab](#drive-the-arm-through-armlab-scripts).

## Set it up

1. Open ArmLab, click **Follower** at the top left, then **Virtual**.
2. In the same menu, under **Your own Python program**, click **Copy**. Run that command in a terminal, in the
   Python your program uses (activate its environment first). You do this once, and again after an ArmLab
   update that changes the command.

   ![The menu under Follower, with Virtual chosen and the install command](screenshots/python-menu.png)

3. Check it:

   ```
   python -m armlab_port
   ```

   It says `Ready: port ARMLAB`.

Then run your program. ArmLab shows **PROGRAM** at the top, and the 3D arm moves.

## Example: LeRobot

LeRobot wants a calibration file for every arm. Make the one for the virtual arm once, while it is ready:

```
python -m armlab_port lerobot-calibration
```

Then wave:

```python
import time
from lerobot.robots.so_follower import SO101Follower, SO101FollowerConfig

robot = SO101Follower(SO101FollowerConfig(port="ARMLAB", id="armlab"))
robot.connect()


def move(target, seconds):
    """Go there in small steps: LeRobot itself moves as fast as the motors can."""
    start = robot.get_observation()
    steps = max(1, int(seconds * 50))
    for i in range(1, steps + 1):
        robot.send_action({k: start[k] + (target[k] - start[k]) * i / steps for k in target})
        time.sleep(0.02)


rest = {k: v for k, v in robot.get_observation().items() if k.endswith(".pos")}
up = {"shoulder_pan.pos": 0, "shoulder_lift.pos": -30, "elbow_flex.pos": 40,
      "wrist_flex.pos": -20, "wrist_roll.pos": 0, "gripper.pos": 60}
move(up, 2)
for _ in range(3):
    move({**up, "wrist_roll.pos": 32}, 0.4)
    move({**up, "wrist_roll.pos": -32}, 0.4)
move(rest, 2)          # as far down as the joints' ranges allow
robot.disconnect()     # the motors go off: a real arm drops the rest of the way, so hold it
```

In older versions of LeRobot the import is `from lerobot.robots.so101_follower import ...`.

## Example: Feetech SDK

`pip install feetech-servo-sdk`. This one needs no calibration file: it reads each joint's range from the motors,
so a real arm must have been calibrated.

```python
import time
from scservo_sdk import GroupSyncWrite, PacketHandler, PortHandler

PORT = "ARMLAB"          # a real arm: "COM15", or "/dev/tty.usbmodem..." on a Mac
MIN_LIMIT, MAX_LIMIT, TORQUE, ACCELERATION, GOAL, SPEED, POSITION = 9, 11, 40, 41, 42, 46, 56

port, motors = PortHandler(PORT), PacketHandler(0)
port.openPort()
port.setBaudRate(1_000_000)


def read(motor, register):
    value, problem, _ = motors.read2ByteTxRx(port, motor, register)
    if problem:
        raise RuntimeError(f"motor {motor}: {motors.getTxRxResult(problem)}")
    return value


def go(goals):
    group = GroupSyncWrite(port, motors, GOAL, 2)
    for motor, goal in goals.items():
        group.addParam(motor, [goal & 255, goal >> 8])
    group.txPacket()


limits = {m: (read(m, MIN_LIMIT), read(m, MAX_LIMIT)) for m in range(1, 7)}
for m, (low, high) in limits.items():
    if m != 5 and not 100 < high - low < 4000:        # motor 5, the wrist roll, turns all the way round
        raise SystemExit(f"Motor {m} has no range yet: calibrate the arm first")
middle = {m: (low + high) // 2 for m, (low, high) in limits.items()}
rest = {m: read(m, POSITION) for m in range(1, 7)}


def degrees(*joints):
    return {m: middle[m] + round(d * 4096 / 360) for m, d in enumerate(joints, 1)}


for m in range(1, 7):
    motors.write1ByteTxRx(port, m, ACCELERATION, 20)
    motors.write2ByteTxRx(port, m, SPEED, 1000)       # about 90 degrees per second
go(rest)                                              # stay where you are when the motors come on
for m in range(1, 7):
    motors.write1ByteTxRx(port, m, TORQUE, 1)

go(degrees(0, -30, 40, -20, 0, 0))
time.sleep(2)
for _ in range(3):
    for roll in (32, -32):
        go(degrees(0, -30, 40, -20, roll, 0))
        time.sleep(0.8)
go(rest)                                              # as far down as the joints' ranges allow
time.sleep(2)
for m in range(1, 7):                                 # a real arm drops the rest of the way: hold it
    motors.write1ByteTxRx(port, m, TORQUE, 0)
port.closePort()
```

## Who has the arm

- **Your program, while its port is open.** ArmLab shows the arm, but its own controls are off. About two
  seconds after the program closes the port, ArmLab has the arm again.
- **To stop a program,** click **Disconnect program**. The program sees it like a pulled USB cable. After that
  no program can connect until you click **Follower**, then **Let programs connect**.
- **FREEZE does not stop a program.** It only stops arms that ArmLab itself is driving (and
  [scripts](#drive-the-arm-through-armlab-scripts), which drive through ArmLab).
- Only one program at a time, as with a real port. A second one gets "another program is using it".
- A virtual follower of the second pair is port `ARMLAB-B`.

## Change to a real arm

1. Number the motors and calibrate the arm, if that has not been done. ArmLab can do both
   ([Motors](GUIDE.md#motors), [Calibrate](GUIDE.md#calibrate)). Without it every joint goes to a wrong place and pushes
   against its end stop. The virtual arm is always calibrated, so it cannot warn you.
2. Close ArmLab. An arm is used either by ArmLab or by your program, never by both.
3. Change the port from `ARMLAB` to the real one, for example `COM15`. A program that looks for the arm by its
   USB ID (`1A86`) needs no change: without ArmLab it finds the real one.
4. With LeRobot, also use another `id`, and calibrate the arm with `lerobot-calibrate`.

> [!WARNING]
> Never use the virtual arm's calibration file with a real arm. If LeRobot offers to use a calibration file that
> was made for the virtual arm, do not press Enter: type `c` to calibrate.

The first time on a real arm:

- Clear the space around it and start with small, slow moves.
- Keep a hand at the **12 V plug**. It is the only stop: ArmLab's FREEZE cannot reach an arm that your program drives.
- **Hold the arm when your program ends.** The motors go off and it drops. The folded rest pose can be outside the
  joints' ranges, so moving back to it may stop well above it.

### A real arm is plugged in while you use the virtual one

The safest is to switch its 12 V power off. Otherwise:

- As long as ArmLab's follower is **Virtual**, a program that takes the first arm it finds by USB ID gets the virtual
  one. When ArmLab is closed, the same program finds the **real** arm.
- A program with a real port name, such as `COM15`, moves the **real** arm. Neither FREEZE nor **Disconnect program**
  can stop that: stop the program or pull the 12 V plug.
- If you plug in a follower while a program drives the virtual one, ArmLab leaves it alone. If no program is driving,
  the real arm replaces the virtual one, as [always](GUIDE.md#try-it-without-an-arm).

## What is different from a real arm

| | Virtual arm |
|---|---|
| Things in the way | It passes through the table, objects and itself. Nothing can be gripped |
| Accuracy | It reaches its goal exactly. A real joint under load stops a little short, so never wait for the exact position |
| Errors | It never overloads, overheats or loses a message |
| Motors off | Shoulder, elbow and wrist sink slowly to the rest pose. A real arm drops |
| Motors on | A joint goes to the last goal it was sent while it was off. This was not checked on a real motor, so send the present position first, as the examples do |
| Timing | Speed and acceleration are close, not exact. Pause between commands (`time.sleep(0.02)`): on a slow computer the arm can fall behind a program that writes non-stop |
| Calibrating by hand | Not possible, because nobody can move a limp virtual arm. It keeps a calibration your program writes |
| Motor modes | Only position mode moves. Speed, PWM and step mode keep still |
| Leader arm | Programs can only use the follower |

## If it does not work

| What you see | What to do |
|---|---|
| "ArmLab is not running" | Open ArmLab, click **Follower**, then **Virtual**. ArmLab always starts with real arms |
| "the follower is not virtual" | Click **Follower**, then **Virtual** |
| "programs were disconnected" | Click **Follower**, then **Let programs connect** |
| `could not open port 'ARMLAB': FileNotFoundError`, or `No module named armlab_port` | The package is not in this Python. Run the copied command with the same `python` that runs your program |
| pip cannot connect to 127.0.0.1 | ArmLab must be open. Behind a proxy, set `NO_PROXY=127.0.0.1` first |
| LeRobot asks for a calibration | Run `python -m armlab_port lerobot-calibration` and use `id="armlab"` |
| The real arm is "in use" or "access is denied" | ArmLab has it. Close ArmLab |

To remove it: `python -m pip uninstall armlab-port`. To switch it off for one program, set the environment
variable `ARMLAB_PORT=0`.

How it works: the package adds the port to pyserial when a program imports it, and passes the bytes to ArmLab on
the same computer. Other ports are not touched. Programs that don't use pyserial can't see it.

## Drive the arm through ArmLab (scripts)

The port `ARMLAB` gives your program the motors of a virtual arm. A **script** talks to ArmLab itself instead, over
the same connection the ArmLab window uses. It drives the arm ArmLab drives, real or virtual, inside all of ArmLab's
limits (joint ranges, top speed), and the person at ArmLab stays in charge:

- ArmLab shows **SCRIPT** and your script's name at the top. Clicking it lists the scripts, each with **Disconnect**,
  which closes the script's connection (code 4001) and stops the move it started.
- **FREEZE**, **RELAX** and **STOP** in ArmLab pause every script on that arm, and so does a fault. The script's next
  move is refused with `"code": "script_hold"` and the arm stays still until someone clicks **Resume scripts**.
- A script may move, stop and relax the arm, change the speed and read the calibration. Everything else
  (calibrating, motor setup, choosing arms) is for the ArmLab window.

`pip install websockets`, open ArmLab, then run:

```python
import json
import time
from pathlib import Path

from websockets.sync.client import connect

port = json.loads((Path.home() / ".armlab" / "server.json").read_text())["http"]   # where ArmLab is
arm = connect(f"ws://127.0.0.1:{port}/ws?name=wave")        # the name ArmLab shows
n = 0


def send(**command):
    """Send a command and wait for ArmLab's answer (in between it sends ~30 state messages a second)."""
    global n
    n += 1
    arm.send(json.dumps({**command, "req": n}))
    while True:
        message = json.loads(arm.recv())
        if message["type"] == "reply" and message["req"] == n:
            if not message["ok"]:
                raise SystemExit(message["error"])        # e.g. "Frozen in ArmLab: click Resume scripts"
            return message["data"]


# degrees for the 5 joints, % open for the gripper; at most 60 degrees per second
send(cmd="set_target", pose=[0, -30, 40, -20, 0, 60], dps=60)
time.sleep(2)
for roll in (30, -30, 30, -30, 0):
    send(cmd="set_target", pose=[None, None, None, None, roll, None], dps=150)   # None: leave that joint
    time.sleep(0.5)
send(cmd="pose", name="ready")                                # or "home", "rest"; tricks: cmd="play"
arm.close()
```

- `set_target` answers at once and the arm then moves there; wait before the next move, as above. Without `dps`
  it goes at ArmLab's speed setting.
- To jog, send `{"cmd": "jog", "vel": [...6 values from -1 to 1]}` (a fraction of the top speed) at least every
  0.3 s. The arm stops 0.3 s after the last one.
- The state messages (`"type": "state"`) carry the arm's position: `joints[i]["pos"]`.
- The whole list of messages is in [PROTOCOL.md](../PROTOCOL.md#scripts).

### Move the gripper to a point (IK)

`ik_target` gives ArmLab a point for the gripper tip and lets it work out the joint angles. Metres, measured from
the arm's base: x forward, y to the left, z up. With the `send` function above:

```python
# 25 cm forward, 5 cm left, 10 cm up, gripper pointing 45 degrees down, half open
result = send(cmd="ik_target", xyz=[0.25, 0.05, 0.10], pitch=-45, grip=50, dps=60)
print(result["ok"], result["err_mm"], result["pose"])   # pose: the 6 joint values it chose
```

- `pitch` (degrees, 0 level, -90 straight down), `roll` (wrist roll, degrees), `grip` (% open) and `dps` are
  optional; leave one out to keep it as it is.
- Out of reach the arm still moves as close as it can, and `ok` is `False` (`err_mm` says how far off it is).
- To follow something, send it up to 30 times a second; each one starts from where the last one was going.
- The ArmLab window shows the point as a blue ball in the 3D view (red when the arm cannot reach it).
