# Drive the virtual arm from your own Python program

ArmLab's virtual follower can stand in for a real SO-101. Your program opens it as a serial port called
`ARMLAB` and talks to its motors as it would to a real arm. It works with LeRobot, the Feetech SDK
(`scservo_sdk`) and plain pyserial. When you get a real arm, the same code drives it.

## Set it up

1. Open ArmLab, click **Follower** at the top left, then **Virtual**.
2. In the same menu, under **Your own Python program**, click **Copy**. Run that command in a terminal, in the
   Python your program uses (activate its environment first). You do this once, and again after an ArmLab
   update that changes the command.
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
move(rest, 2)          # back down first: disconnect() lets the arm go limp
robot.disconnect()
```

In older versions of LeRobot the import is `from lerobot.robots.so101_follower import ...`.

## Example: Feetech SDK

`pip install feetech-servo-sdk`. This one needs no calibration file: it reads each joint's range from the motors.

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


middle = {m: (read(m, MIN_LIMIT) + read(m, MAX_LIMIT)) // 2 for m in range(1, 7)}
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
go(rest)
time.sleep(2)
for m in range(1, 7):
    motors.write1ByteTxRx(port, m, TORQUE, 0)
port.closePort()
```

## Who has the arm

- **Your program, while its port is open.** ArmLab shows the arm, but its own controls are off. About two
  seconds after the program closes the port, ArmLab has the arm again.
- **To stop a program,** click **Disconnect program**. The program sees it like a pulled USB cable. After that
  no program can connect until you click **Follower**, then **Let programs connect**.
- **FREEZE does not stop a program.** It stops real arms as always.
- Only one program at a time, as with a real port. A second one gets "another program is using it".
- A virtual follower of the second pair is port `ARMLAB-B`.

## Change to a real arm

1. Close ArmLab. An arm is used either by ArmLab or by your program, never by both.
2. Change the port from `ARMLAB` to the real one, for example `COM15`. A program that looks for the arm by its
   USB ID (`1A86`) needs no change: without ArmLab it finds the real one.
3. With LeRobot, also use another `id`, and calibrate the arm with `lerobot-calibrate`.

> [!WARNING]
> Never use the virtual arm's calibration file with a real arm. If LeRobot offers to use a calibration file that
> was made for the virtual arm, do not press Enter: type `c` to calibrate.

The first time on a real arm, go slowly: clear the space around it, keep a hand at the **12 V plug**, and start
with small, slow moves.

**A real arm plugged in while you use the virtual one:** a program that looks for the arm by its USB ID gets the
virtual one, because ArmLab lists it first. A program with a real port name, such as `COM15`, moves the **real**
arm. While a program is driving the virtual arm, ArmLab leaves a newly plugged-in follower alone.

## What is different from a real arm

| | Virtual arm |
|---|---|
| Things in the way | It passes through the table, objects and itself. Nothing can be gripped |
| Accuracy | It reaches its goal exactly. A real joint under load stops a little short, so never wait for the exact position |
| Errors | It never overloads, overheats or loses a message |
| Motors off | Shoulder, elbow and wrist sink slowly to the rest pose. A real arm drops |
| Timing | Speed and acceleration are close, not exact |
| Calibrating by hand | Not possible, because nobody can move a limp virtual arm. It keeps a calibration your program writes |
| Motor modes | Only position mode moves. Speed, PWM and step mode keep still |
| Leader arm | Programs can only use the follower |

## If it does not work

| What you see | What to do |
|---|---|
| "ArmLab is not running" | Open ArmLab, click **Follower**, then **Virtual**. ArmLab always starts with real arms |
| "the follower is not virtual" | Click **Follower**, then **Virtual** |
| `could not open port 'ARMLAB': FileNotFoundError`, or `No module named armlab_port` | The package is not in this Python. Run the copied command with the same `python` that runs your program |
| pip cannot connect to 127.0.0.1 | ArmLab must be open. Behind a proxy, set `NO_PROXY=127.0.0.1` first |
| LeRobot asks for a calibration | Run `python -m armlab_port lerobot-calibration` and use `id="armlab"` |
| The real arm is "in use" or "access is denied" | ArmLab has it. Close ArmLab |

To remove it: `python -m pip uninstall armlab-port`. To switch it off for one program, set the environment
variable `ARMLAB_PORT=0`.

How it works: the package adds the port to pyserial when a program imports it, and passes the bytes to ArmLab on
the same computer. Other ports are not touched. Programs that don't use pyserial can't see it.
