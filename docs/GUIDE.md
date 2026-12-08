# ArmLab facilitator guide

The hands-on guide for running a workshop with ArmLab. For install and developer notes see the
[README](../README.md).

ArmLab is a desktop app for Windows and Mac that drives the SO-101 follower arm (6 Feetech STS3215
servos) from one laptop, usually shown on a projector. It runs fully offline. Its built-in server is
the only thing that talks to the arm, and it enforces every safety rule. The window only sends requests.

If a laptop cannot run the app, use [the old web version](OLD-WEB-VERSION.md). The screens are the same;
this guide says where starting and stopping differ.

---

## 1. Safety rules (read these to the group)

1. **Unplugging the power is the real emergency stop.** The on-screen FREEZE button (or Esc / Space)
   stops motion and holds position, but it is software. If anything looks wrong, pull the arm's
   **12 V power plug**, not the USB cable. Keep that plug within reach of the facilitator.
2. Keep hands, hair and cables out of the arm's reach while it is **armed** (torque on, state
   pill HOLDING / MOVING / PLAYING).
3. Before you press **RELAX**, support the arm with one hand. Relax uses damping mode, so the arm
   sinks slowly rather than dropping, but the gripper and wrist can still swing.
4. Clear the table in front of the arm before you play tricks. Tricks start the moment you
   click them and run at full speed by default (turn the speed dial down if you want).
5. When a joint strains against something (load 50 % or more), its card turns orange. Load never
   stops the arm unless you set `"load_autofreeze": true` in `config.json`. ArmLab does no
   temperature handling (the number is shown only); the servo firmware cuts out on its own at about 70 °C.
6. If ArmLab loses a held jog key (you switch to another window or open a menu), the jog stops within
   0.3 s. A playing trick keeps going even when the window is hidden; press FREEZE to stop it.
7. **An arm can keep holding after ArmLab is closed**, so that it can't fall. If an arm is holding when
   you close ArmLab, it asks: **Keep holding and quit**, **Relax and quit** (support the arm first, it may
   drop) or **Cancel**. At the end of a session support the arm and choose *Relax and quit*.
   ArmLab is already closed and the arm still holds? Support it and unplug its power.
   The old web version, in the browser, does not ask: press RELAX while you support the arm, *then*
   close its black window.

## 2. Setup (once per laptop)

**Send attendees to the [download table in the README](../README.md#download)**, or straight to:

- Windows 10 or 11: [ArmLab-Setup.exe](https://github.com/HaiderAli3D/armlab/releases/download/desktop/ArmLab-Setup.exe)
- Mac with an Apple chip: [ArmLab-Mac-arm64.dmg](https://github.com/HaiderAli3D/armlab/releases/download/desktop/ArmLab-Mac-arm64.dmg)
- Mac with an Intel chip: [ArmLab-Mac-x86_64.dmg](https://github.com/HaiderAli3D/armlab/releases/download/desktop/ArmLab-Mac-x86_64.dmg)

Expect one security prompt per laptop, because the app is not signed yet. [DESKTOP.md](DESKTOP.md) has the
clicks for Windows and Mac. Tips for the day:

- Ask people to install at home. Put the files on a USB stick too, with **ArmLab-Setup-Offline.exe** (from
  the [release page](https://github.com/HaiderAli3D/armlab/releases/tag/desktop)) for a Windows laptop without WebView2 when the wifi is bad.
- If a school or work laptop blocks the app, use [the old web version](OLD-WEB-VERSION.md) there. It needs
  wifi to install.
- ArmLab updates itself when you click **Update now**. Do that before the workshop, not during it.

Manual setup, for development:

- Python 3.10 or newer (3.12 to run or build the desktop app, see [DESKTOP.md](DESKTOP.md#develop)).
- `pip install -r requirements.txt` (pyserial, fastapi, uvicorn, numpy, websockets; pytest and httpx
  are only needed for the tests). `requirements-runtime.txt` is the smaller set the old web version installs.
- Connect the arm's USB servo board. ArmLab finds it by USB vendor ID (CH340/CH343 `1A86`, FTDI
  `0403` or CP210x `10C4`, set in `config.json` under `usb_vids`) and works out by itself
  whether it is the follower or the leader (see section 3a). The COM number does not matter.

## 3. Start

- **Open ArmLab**: on Windows *ArmLab Desktop* in the Start menu or on the desktop, on a Mac *ArmLab* in
  Applications. Only one ArmLab can use the arms: close the web version first if it is running.
- For a projector press **F11** (Mac: the green button) for full screen.
- The app starts even with no arm plugged in. The top bar then shows grey chips,
  **Follower · not plugged in** and **Leader · not plugged in**. Plug the arms in at any time,
  in any order: each one is found within a second or two ("Leader arm plugged in"), with no
  restart. Unplugging an arm is not an error either: its chip just goes grey again. The app
  only switches to the simulator when you start it with `--sim`.

**From source** (developers): `python -m desktop.main` opens the window; `start.bat` or
`python -m server.app` uses the browser at http://localhost:8000. Command-line options (`--http-port`,
`--host`, `--allow-origin` and `--no-browser` only matter in the browser):

| Option | Meaning |
|---|---|
| `--sim` | Use the simulated arm, even when the real one is plugged in |
| `--port COM15` | Pick the follower's serial port yourself |
| `--leader COM16` | Pick the leader's serial port yourself |
| `--no-leader` | Run without a leader arm, even if one is plugged in |
| `--http-port 8000` | Web port |
| `--host 127.0.0.1` | Bind address (default: this laptop only) |
| `--allow-origin URL` | Only when the web page is served by another server (`?ws=`): also accept that page, e.g. `http://localhost:5500`. Other web pages can never connect |
| `--no-browser` | Don't open a browser tab |
| `--sim-fresh-leader` / `--sim-fresh-follower` | Simulator: that arm's 6 motors all start on ID 1, like new motors (to rehearse the Motors tab) |
| `--sim-arms follower,leader` | Simulator: which virtual arms are plugged in at start (`leader`, `follower` or `none`; default both; `follower2` / `leader2` add the second pair, `all` = all four). Plug and unplug them later from the Arms popover |

`python -m server.app --sim` runs a full demo with no hardware. Use it to rehearse.

## 3a. Finding the arms (auto-detection)

ArmLab watches the USB ports all the time. When a servo board appears it decides its role in
this order:

1. **Remembered board:** `known_boards` in `config.json` (in the app: *File > Show data folder*) maps each board's USB serial number to
   `follower`, `leader` or `ignore`. The two workshop boards are already in it.
2. **Motor voltage:** for a new board ArmLab only *reads* the motors' supply voltage (it writes
   nothing). The follower runs at about 12 V, the SO-101 leader at about 5 V: under 8 V means
   leader, 8 V or more means follower. The result is saved in `known_boards`, so next time the
   board is recognised at once. This also works when all six motors are still on number 1.
3. **No motor answers** (motor power off): if only one role is still free, the board gets it
   for now, marked "guessed" in the Arms popover. As soon as its motors are powered, the voltage
   is checked before anything is written, and the role is corrected if the guess was wrong.

Two boards are never given the same role: if a second board also looks like a follower, it is
marked **conflict** (amber) and not used until you pick its role.

**Arms popover:** click the Follower or Leader chip in the top bar. It shows each arm's status
with a quick button (Reconnect, Motors or Calibrate), and every plugged-in board with its port,
motor voltage, USB serial and how its role was found. The **Follower / Leader / Ignore**
dropdown changes a board's role straight away and remembers it. In the simulator the popover
also has plug / unplug switches for the two virtual arms.

With only the leader plugged in, the app still works: the leader's twin is live, and the Motors
and Calibrate tabs work on the leader. Drive, Tricks and Teach say "Plug in the follower arm".
The Maths tab works out its sums for the folded rest pose and marks them "Model only".
If the follower is unplugged while the leader drives, teleop ends cleanly. If the leader is
unplugged, the follower holds still and follows again when the leader is back.

## 3b. Several arms at once (2 followers, 2 leaders)

Plug in a second follower (and, if you have one, a second leader) and it becomes **arm B** by
itself; the first stays arm A. Leader A drives follower A, leader B drives follower B, both at
the same time. Two followers with no leaders work too.

**All the arms are drawn together in the 3D view, each in its own place.** Click an arm (or
its "ARM A / ARM B" pill at the top of the view) to control it: the keys, joint cards and
every tab (drive, tricks, teach, calibrate, motors, maths) then belong to that arm. The other arm
keeps doing what it was doing and keeps moving live on screen. **FREEZE (and Space) stops
every arm**, whichever one is selected; RELAX and ARM act on the selected arm.

Which board is A or B is remembered by its USB serial (`board_pairs` in `config.json`); to
change it, click an arm chip in the header and pick "Pair A / Pair B" next to the board. A
third follower (or leader) is listed but not used.

## 3c. Idle animations

In the **Tricks** tab, the **Idle** group has 27 looping moves that use the whole arm (Breathe,
Look about, Sway, Curious, Sleepy, Fidget, Stargaze, Double take, Yawn, Heartbeat, Metronome,
Sniff about, Groove, Listen, Little wave, Impatient, Seaweed, Tai chi, Conductor, Painter,
Curious bird, Cat stretch, Patrol, Shadow boxing, DJ, Sunflower, Explorer) and **Shuffle**,
which mixes them. They run without a break: the arm does not go back to the middle between
rounds, or between two shuffled moves. Click one to start; it keeps going
until you click it again, press Stop / FREEZE / RELAX, or move the arm any other way. "When
left alone" makes an arm that is armed and holding start idling by itself after that long (it
never switches the motors on by itself). Motors get warm when they hold for a long time:
RELAX the arms during breaks.

## 4. Arm states

| State | Meaning |
|---|---|
| RELAXED | Torque off or damping. You can move the arm by hand. |
| HOLDING | Torque on, holding still |
| MOVING | Jogging, or moving to a target |
| PLAYING | Playing a trick |
| TEACH | Relaxed so people can pose the arm by hand and record keyframes |
| TELEOP | LEADER DRIVES is on: the follower copies the leader arm |
| CALIBRATING | The calibration wizard is running |
| NOT PLUGGED IN | No board for this arm (grey chip, not an error). Plug it in: it is found by itself |
| FAULT | Lost contact with the servos (check power and USB). It retries by itself; Reconnect in the Arms popover retries now |
| NEEDS SETUP | Some motors share a number (or have an odd one, or aren't plugged in yet). Open the Motors tab |
| MOTOR SETUP | The Motors tab wizard is running. The arm is limp |

**ARM:** switches the motors on at once. A joint resting outside its safe range glides back
in at 60°/s. On this arm the shoulder lift and elbow usually rest just past their limits, so
expect them to move when you arm. You rarely need ARM at all: jogging, dragging a range bar,
picking a pose or playing a trick arms a relaxed arm by itself.

## 5. Modes

- **Drive:** jog each joint with the keyboard or a gamepad, or drag a joint card's range bar to
  set a target. In the 3D view you can also grab a part of the selected arm to rotate its joint,
  or drag the sphere at the gripper tip (the IK handle; Shift = up/down only) to move the arm
  there. Both preview on the ghost arm first. The crosshair button in the 3D view toggles the
  IK handle. The **Home** button sends every joint to mid-range. **Rest** folds the arm up.
- **Tricks:** 29 built-in moves (Home, Ready, Rest, Wave hello, Nod yes, Shake no, Bow, Look around, Chomp,
  Dance, Stretch, Ta-da!, Pick & place, Quick draw, Karate chop, Drum roll, Sneeze, Radar sweep,
  Applause, Robot, Cobra, Figure eight, Disco, Inspect, Gone fishing, Ripple, Peekaboo, Eureka,
  Weightlifter), plus the idle animations (section 3c). Hover a tile to preview it on the 3D
  ghost, and click it to play it straight away. Every trick first glides from wherever the arm
  is, at up to `lead_in_dps` (150°/s in `config.json`). The speed dial (default 100 %) scales
  playback, capped at `max_joint_speed_dps` (270°/s) per joint, and the gripper never closes
  below 15 % during a trick. **Gripper sync** (`gripper_sync`, on by default) slows a trick
  while the gripper is still travelling, so a slow gripper still completes every move.
- **Teach:** the arm relaxes. Pose it by hand and press **K** to add a keyframe, then edit each
  frame's duration and Play or Save. Saved tricks go to `tricks/user/<id>.json`. Delete files
  there to clean up after a session.
- **Calibrate:** a read-only table of each joint's offset and range, plus **Export LeRobot JSON**,
  which writes `calibration/lerobot_so101_follower.json`. The **Re-calibrate** button opens
  the re-calibration wizard (see section 8).
- **Motors:** check and number the servos (see section 8b).
- **Maths:** a control panel around the arm. Everything is on screen at once and live (in a small
  window the left panel scrolls and a few secondary numbers move to tooltips):
  - **Motor channels** (the joint cards on the right): drag a bar to move the joint, and see the torque
    it needs, what it measures, its strain, power, current and temperature.
  - **Dials** over the 3D view: power, hardest-working motor, freedom to move and reach.
  - **Jacobian, freedom, tip position and tip matrix** on the left. Click a column, or press 1 to 5, to
    pick a motor: its card, its axis and its arrow on the arm light up together.
  - **Master switches:** Home / Ready / Rest, and what is drawn on the arm (axes, ellipsoid, strain glow,
    weights). **Specs** lists the control loop, motor and arm data.
  - **Power** of the last minute, and a **pretend load** that shows what the gripper could hold here.
  - **IK solver:** the settings of the search behind the blue handle. They change the real handle until you
    press Reset or reload the page. Test targets only move the see-through arm.

  **?** on an instrument explains it, with the equation. Torque and power are estimates from each motor's
  current and voltage: the motors have no torque sensor.

  ![The Maths console](screenshots/11-maths-console-1600.png)

## 6. Keyboard map

| Key | Action |
|---|---|
| **Esc** | FREEZE (works everywhere, even while typing in a text field or with a dialog open) |
| **Space** | FREEZE (not while typing in a text field) |
| Backspace | RELAX (motors go limp: support the arm) |
| Q / A | Base rotation + / − |
| W / S | Shoulder lift + / − |
| E / D | Elbow + / − |
| R / F | Wrist flex + / − |
| T / G | Wrist roll + / − |
| Y / H | Gripper open / close |
| 1–6 then ← / → (or ↑ / ↓) | Select a joint, then jog it |
| Shift (held) | Fine (slow) jog |
| Home / End | Home pose / Rest pose |
| − / + | Speed down / up by 10 |
| Tab (Shift+Tab) | Next (previous) tab |
| K | Teach: add a keyframe (also while the leader drives) |
| P / L / Delete | Teach tab: play / loop on-off / delete the hovered (or last) keyframe |
| O | LEADER DRIVES on / off |
| M | Mute or unmute sounds |
| F1 or ? | Help overlay |
| ` (backtick) | Projector "Show" layout |

RELAX is one click on the on-screen button, or Backspace.

## 7. Bring-up checklist (real arm, start of every workshop)

1. Plug the power in first, then USB. Start `start.bat` and check that the Follower chip shows a
   COM port (not SIM, not "not plugged in"), that the Arms popover lists the board as Follower,
   and that all 6 joint cards show readings at about 12 V and room temperature.
2. **Torque off:** move each joint by hand. The 3D twin must follow in the same direction. If a
   joint turns the wrong way, flip its `dir` in `config.json`. Check that the gripper reads about
   0 % when closed and 100 % when open. If it's reversed, set `joints[5].dir` to -1 (this only
   affects the twin) and note it.
3. **RELAX:** check that damping works (joints feel stiff and sink slowly).
4. **ARM:** shoulder lift and elbow should glide back into range (60°/s).
5. Set the speed to 20 % and jog each joint a little both ways.
6. Play each trick once (lower the speed dial first if you like). Check that **Ready** and
   **Rest** clear the table.
7. Test FREEZE (Space) during a trick. Then switch windows during a jog: the arm must stop.
8. At the end, support the arm, press RELAX, then stop the server. Unplug power.

## 8. Calibration notes

- The calibration lives **in each servo's EEPROM**: Homing_Offset and Min/Max position limits,
  in LeRobot convention. ArmLab reads it at start-up and never needs a calibration file.
- Units: joint degrees = `(raw − (min+max)/2) × 360/4096`. Gripper % = position between min
  (0 %) and max (100 %). Wrist roll is full-turn (0..4095).
- **Export** writes `calibration/lerobot_so101_follower.json`, in LeRobot's format
  (`{name: {id, drive_mode, homing_offset, range_min, range_max}}`), so you can copy it into a
  LeRobot setup.
- **Re-calibrate** (two clicks, only when the calibration is clearly wrong). Support the arm first:
  1. Press **Re-calibrate**. It starts at once: a **backup** of the current values is saved
     silently to `calibration/backup-<date-time>.json` and the motors go limp.
  2. Hold the arm in the **middle pose** (every joint centred, like the ghost arm) and press
     *Set middle*. Every joint then reads about 2047 and the range sweep starts by itself.
  3. Move each joint from one end of its travel to the other (the bars grow), then press
     **Done**: the limits are written to the motors straight away ("Calibration saved").
     A joint you did not move (less than 100 ticks) keeps its old range; wrist roll is always
     0..4095. A servo whose write cannot be confirmed is reported as a warning, the rest are saved.
  *Cancel* during the wizard puts the backup back.
- **Motors:** checks that every motor answers with its own number, and numbers them step by
  step (see section 8b).
- **Revert to previous calibration** (link in the Calibrate tab) restores the most recent backup
  in `calibration/` at any time. If the server is stopped mid-wizard, it restores the backup itself.
  Simulator runs keep their backups in `calibration/sim/`, so they are never used on the real arm.
- ArmLab never writes Torque_Enable = 128, the servo "set middle" command. That would overwrite
  the calibration.

## 8a. Leader arm (optional)

A second SO-101, the **leader**, can be plugged in next to the follower. It is moved by hand and
the follower copies it. The leader is read-only: ArmLab only ever turns its torque off (and writes
its calibration from the wizard). It never sends it a goal or turns its motors on.
Without a leader, everything works as before and the Leader chip says "not plugged in".

- **Which board is which:** found automatically (section 3a): remembered USB serial, else the
  motor voltage (leader about 5 V, follower about 12 V). If the roles are ever wrong, change them
  in the Arms popover, or click **Swap arms** in the Calibrate tab, which swaps the two roles and
  remembers them. `--port` / `--leader` pin a role to a COM port.
- **Teleop:** press **LEADER DRIVES** (or **O**). The follower arms itself, glides to the leader's
  pose at 60°/s ("catching up…"), then follows at full speed ("following"). Every target stays
  inside the follower's safe range. If the leader stops answering, the follower holds still and
  catches up again when it is back. FREEZE, RELAX, jogging, a pose, a trick or calibration end
  teleop. The joint cards show the leader as a blue diamond, and the Drive tab shows the tracking
  error.
- **Direction or offset differences:** if a follower joint moves the wrong way or sits a few
  degrees off, edit `leader_map` in `config.json` (per joint: `follower = leader × scale + offset`,
  e.g. `{"scale": -1, "offset": 0}` to flip a joint).
- **Record from the leader:** Teach tab, **Record from leader** (starts teleop if needed), move the
  leader, then **Stop**. The take appears as one filmstrip item ("Recording 12.4 s", sampled at
  10 Hz, up to 5 minutes). Play, loop or **Save as trick**. Recorded tricks play back with smooth
  linear interpolation.
- **Calibrate the leader:** Calibrate tab, switch **Follower | Leader** to Leader. Export writes
  `calibration/lerobot_so101_leader.json`, and Re-calibrate runs the same wizard on the leader
  (backups go to `calibration/leader/`). If the leader still has factory values, the tab shows
  "Leader isn't calibrated: run Re-calibrate".
- `--sim` simulates both arms (virtual boards SIMF at 12.2 V and SIML at 5.0 V, found by the same
  voltage check); the simulated leader drifts slowly so teleop is visibly live.
  Simulator exports and backups go to `calibration/sim/`.

## 8b. Numbering motors (Motors tab)

Every motor needs its own number, 1 to 6. New motors all come as number 1, and when several
motors share a number they talk over each other, so the arm can't work. ArmLab notices this
and shows a yellow banner: **"Leader motors need numbering"** (or "Arm motors…"). Click
**Open Motors**. The app checks every step itself, so you just follow the big text.

1. **Pick the arm.** Use the **Follower | Leader** switch at the top. The card shows the six
   motors: green **OK**, **×2 shared**, or **? not heard**. **Check motors** listens again.
   If everything is fine it says **All good!**, and you're done.
2. **Press "Number the motors"** and pick how your arm is right now:
   - **It's already built:** the arm is assembled but the motor cables are **not plugged in
     yet**. You build up the chain by plugging in **one cable per step**:
     - Step 1: plug one cable from the board into the base motor.
     - Next steps: plug one more cable, from the last connected motor into the next one
       (base → shoulder → elbow → wrist flex → wrist roll → gripper). The cable to add glows
       green in the picture.
     - After each step, **wiggle the joint** that glows on the 3D arm. When the meter moves, the
       app says "That's the Base rotation!" and goes on. If a different joint moved, tap that
       joint's coloured button instead.
   - **Loose motors:** the motors aren't on the arm yet. Plug in **only one motor**, the one
     the app names (gripper first, then down the arm). The app numbers it, then you unplug it and
     plug in the next one.
3. **Done!** Confetti, then press **Next: Calibrate**. That opens the Calibrate tab for the same
   arm. After the loose-motors method, build the arm and plug everything in first. Until then the
   banner says "plug them all in", and **Check motors** clears it once all six answer.

If something is wrong, the app says what to do in plain words, for example "Two new motors
popped up at once: unplug the last cable and add motors one at a time" or "I can't hear a new motor: is the cable
pushed in all the way?". **Cancel** stops at any time. The wizard remembers where you were,
even if you reload the page, and **Resume** carries on. **Show details** shows the technical
side (IDs, speeds, scan times). If one motor talks at the wrong speed, a **Fix speed** button
appears. To rehearse without hardware: `python -m server.app --sim --sim-fresh-leader`, then use
the small **SIM** strip under the wizard to "plug in" cables and "wiggle" joints.

## 9. Files

```
start.bat            launcher
config.json          known_boards (USB serial -> role), board_pairs (A/B), ports, thresholds, joint names/colours/keys, twin dir signs, rest/ready poses
server/              Python backend (app, arm controller, Feetech driver, simulator, tricks, calibration)
tricks/builtin.json  built-in tricks; tricks/user/ = taught tricks
calibration/         backups + LeRobot export
web/                 the screens (3D twin and vendor files are local; no internet needed)
PROTOCOL.md          the backend <-> frontend contract
```

Run the tests with `python -m pytest server/tests -q`. They only use the simulator.
