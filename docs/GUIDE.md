# How to use ArmLab

Not installed yet? Start with the [install steps](../README.md#install). The pictures here use simulated arms.

**Start here**
- [Safety rules](#safety-rules)
- [Plug in and make the first move](#plug-in-and-make-the-first-move)
- [The window](#the-window)
- [Try it without an arm](#try-it-without-an-arm), also from [your own Python program](PYTHON.md)

**The six modes**
- [Drive](#drive): move the arm
- [Tricks](#tricks): play ready-made moves
- [Teach](#teach): make your own moves, pose by pose
- [Calibrate](#calibrate): set each joint's middle and range
- [Motors](#motors): check and number the motors
- [Maths](#maths): see the numbers behind the arm

**More**
- [Record a movement](#record-a-movement): do it once, repeat it exactly
- [Leader arm](#leader-arm) and [two pairs of arms](#two-pairs-of-arms)
- [How ArmLab finds the arms](#how-armlab-finds-the-arms)
- [Keyboard](#keyboard), [gamepad](#gamepad) and [arm states](#arm-states)
- [Menus, files, updates and closing](#menus-files-updates-and-closing)
- [Troubleshooting](#troubleshooting)

## Safety rules

1. **The power plug is the real emergency stop.** FREEZE (the red button, Space or Esc) stops every arm and
   holds it still, but it is software. If anything looks wrong, pull the arm's **12 V power plug**, not the
   USB cable. Keep the plug within reach.
2. **Keep hands, hair and cables away** while the motors are on (the state at the top says HOLDING, MOVING,
   PLAYING or TELEOP).
3. **Many things switch the motors on by themselves:** a jog key, a joint bar, dragging the arm in the 3D
   view, a pose, a trick and LEADER DRIVES. ArmLab does not ask first.
4. **Support the arm before it goes limp.** RELAX, Start teaching, Re-calibrate, Revert, Restore calibration,
   motor numbering, Swap arms, and changing an arm's role or pair all let go of the arm. It may sink slowly
   or drop.
5. **Clear the table before you play a trick.** It starts as soon as you click, at full speed unless you
   turned the speed down.
6. **Watch for a red STRAIN label on a joint.** It is pushing hard against something (50 % load or more).
   ArmLab does not stop the arm for this. It shows motor temperature but does not act on it either: a
   motor switches itself off at about 70 °C, and the arm may then drop.
7. **A trick keeps playing when the window is hidden.** A jog stops when you release the key or switch windows.
8. **Don't mix up the power supplies.** The follower uses 12 V, the leader usually 5 V. 12 V can destroy a 5 V
   leader's motors. Check the label on the supply.
9. **An arm can keep holding after ArmLab is closed,** so that it does not fall. If ArmLab is closed and the
   arm still holds, support it and unplug its power.

## Plug in and make the first move

If the arm is newly built, do [Motors](#motors) first, then [Calibrate](#calibrate), then come back here.

1. Clear the space around the arm. Plug in its 12 V power, then its USB cable.
2. Open ArmLab (Windows: **ArmLab Desktop**, Mac: **ArmLab** in Applications). The arm is found within a
   second or two. If **Follower** still says "not plugged in", click **Recheck arms**.
3. Set **Speed** on the right to about 20 %. It starts at 100 %.
4. Open **Drive** and hold **Q**, then **A**. The base turns one way, then the other. Let go to stop.
   Joints that were folded past their safe range move back into it first.
5. Try the other joints: **W/S**, **E/D**, **R/F**, **T/G**, and **Y/H** for the gripper. Hold **Shift** to
   move slowly.
6. Press **Space**. This is FREEZE: the arm stops and holds. Get used to it before you go faster.

**To finish:** click **Rest** and wait until the arm has stopped (the state says HOLDING). Then support it with
one hand, press **RELAX**, close ArmLab and unplug the power.

## The window

![The ArmLab window with the Drive mode open](screenshots/drive.png)

| Where | What it does |
|---|---|
| **Top, left** | The **Follower** and **Leader** boxes show which arms are plugged in. Click one for [details](#how-armlab-finds-the-arms) or to use a [virtual arm](#try-it-without-an-arm). **Recheck arms** looks for them again. Next to it is the arm's [state](#arm-states) |
| **Top, right** | **ARM** switches the motors on. **RELAX** lets the arm go limp. **FREEZE** stops every arm and holds it |
| **Left** | The six modes. Below them: check for updates, sound, the large show layout, and keyboard help |
| **Middle** | The live 3D view of your arm |
| **Right** | The **Speed** slider and one card for each joint |
| **Bottom** | The controls of the mode you chose |

**Joint cards.** Drag a bar to move that joint. The white marker is where the joint is, the ring is where it
is going, and the striped ends are outside its safe range. **OUT OF RANGE** means the joint is past its safe
range, which is normal for a folded arm. It moves back in when the motors switch on.

**3D view.** Drag empty space to turn the view, use the mouse wheel to zoom, and click the cube button to
reset it. The view turns slowly by itself when you leave it alone. The eye-shaped button switches that off.
The crosshair button shows or hides the blue ball at the gripper.

**Resize the panels.** Drag the small handle between a panel and the 3D view. ArmLab remembers the sizes.
Double-click a handle to undo that one, or click the panels button (next to the cube, it appears once you have
resized something) to undo all of them.

**On a projector.** Press **F11** for full screen (Mac: the green button). Press **`** (the key left of 1 on
many keyboards) for the show layout, which makes the important things bigger and hides small details.

## Try it without an arm

1. Click **Follower** at the top left.
2. Next to Follower, click **Virtual**. The box now says **Follower (virtual)**, or **(v)** in a small window, and you can drive it, play
   tricks and look at the Maths tab as with a real arm.
3. For a leader, click **Virtual** next to Leader too. It stays still until you move it with the sliders below.
   Press **LEADER DRIVES** and the follower copies it.

You can mix them: a virtual leader can drive a real follower, and a real leader a virtual follower.

- **Back to the real arm:** click **Real**. If a real arm is plugged in while you use a virtual one, it takes
  over by itself, unless [your own program](PYTHON.md) is driving the virtual one. Either way a real follower stays still until you click **ARM**.
- **"Relax the follower first"** means the real arm is holding. Support it, press **RELAX**, then choose Virtual.
- ArmLab always starts with real arms. A virtual arm cannot be calibrated, have its motors numbered, or be
  moved by hand in Teach.

### Your own Python program

A program written for a real SO-101 can drive the virtual follower: it opens port `ARMLAB` instead of, say,
`COM15`. Click **Follower** to see the one command it needs, and read
[Drive the virtual arm from your own Python program](PYTHON.md), which has examples.

While a program drives the arm, ArmLab's own controls are off. **Disconnect program** ends it. FREEZE does not: it
only stops arms that ArmLab itself drives.

### Simulator

The simulator replaces every arm, and also lets you rehearse calibrating and numbering motors. On **Windows**:

1. Close ArmLab.
2. Press **Windows key + R**.
3. Paste this and press Enter:

   ```
   "%LOCALAPPDATA%\Programs\ArmLab\ArmLabApp.exe" --sim
   ```

The Follower box now says **Follower (sim)**. Click it to plug virtual arms in and out. Close ArmLab and open
it normally to go back to real arms. Tricks you save in the simulator are kept with your others.

To rehearse numbering new motors, add ` --sim-fresh-leader` to the end of that line. In **Motors**, the small
**SIM** strip then "plugs in" cables and "wiggles" joints.

On a Mac, [run ArmLab from source](DEVELOPING.md#run-from-source) for the simulator.

## Drive

**For:** moving the arm yourself.

| To do this | Do this |
|---|---|
| Move one joint | Hold its key. The colours on screen match the parts of the arm |
| Go to a set pose | Click **Home** (straight and centred), **Ready** (raised) or **Rest** (folded) |
| Move by an exact amount | Pick a joint (keys **1** to **6**), then click **−15°** to **+15°** |
| Centre a joint | Pick it, then click **Centre** (gripper: **Half open**) |
| Turn a joint in the 3D view | Drag that part of the arm |
| Move the gripper to a place | Drag the **blue ball** at its tip. Hold **Shift** before you drag to go only up or down. A red ball means it cannot reach |

> [!IMPORTANT]
> **The real arm moves while you drag,** not when you let go. The see-through arm shows where it is heading.
> Dragging in the 3D view works in every mode.

## Tricks

**For:** playing ready-made moves.

![The Tricks mode previewing a bow](screenshots/tricks.png)

1. Clear the table. For a first try, turn **Speed** down.
2. Open **Tricks** and point at a tile. The see-through arm shows the move.
3. Click the tile. The motors switch on and the trick plays at once.
4. Click **Stop** to end it early. The arm then holds still where it is.

**Good to know**

- One trick plays at a time. Stop it before you start another.
- The gripper never closes below 15 % open during a ready-made trick. If it is slow, the trick waits for it.
- Your own tricks and [recorded movements](#record-a-movement) are at the top, under **Yours**. Click the bin on a tile to delete it.

### Idle animations

Scroll down to **Idle** for 27 moves that loop, such as Breathe, Look about and Tai chi. **Shuffle** plays them
one after another at random.

- Click a tile to start it. Click it again, press **Stop**, or move the arm to end it.
- **When left alone** starts Shuffle by itself after 30 seconds, 2 minutes or 10 minutes. It is off at first,
  applies to every arm, and only starts on an arm that is already holding.
- Motors get warm when they hold for a long time. RELAX the arms during breaks.

## Record a movement

**For:** doing a movement once and having the arm repeat it exactly.

The **Record** button is above the 3D view in every mode. The **C** key does the same.

1. Click **Record**. Nothing is recorded yet: ArmLab waits for the arm to move.
2. Move the arm any way you like: drag a joint's bar, drag the blue ball at the gripper, hold the movement keys,
   or click **Leader drives** and move the [leader arm](#leader-arm). Recording starts with the first movement.
3. Click **Stop recording**, or press **C**. With a leader arm, use the key so you do not have to let go.
4. It is saved at once as "Movement 1", "Movement 2" and so on. Type a better name if you like.
5. Click **Play** to do it once, or **Repeat** to do it until you click **Stop**.

You find it again in **Tricks**, under **Yours**.

**Good to know**

- The arm first moves to where the recording began. That move follows the **Speed** slider. The movement itself
  always runs as fast as you recorded it, so clear the table before you click **Play**.
- The gripper closes as far as it did when you recorded, also around something.
- Pauses are part of the movement. One recording can be up to 5 minutes long.
- To choose where it begins, click **Record** and then Home, Ready or Rest. Recording starts when you move the arm after that.
- With a leader, the follower first catches up. That is not recorded.
- Moving a limp arm by hand is not recorded. Use [Teach](#teach) for that. Nor is what your own Python program does.
- FREEZE, RELAX or a pulled cable ends a recording. What you had until then is saved.
- ArmLab repeats what it told the motors, with the same timing. A heavier load, a weaker power supply, another arm or
  a new calibration can still make the real arm end up in a slightly different place.

## Teach

**For:** making your own moves. You pose the arm by hand and ArmLab plays the poses back.

![The Teach mode with five saved poses](screenshots/teach.png)

1. Support the arm with one hand and click **Start teaching**. The arm goes limp.
2. Move the arm to a pose and press **K** (or click **Add keyframe**). Do this for each pose, at least two.
3. In the **Filmstrip**, change how many seconds each pose takes, reorder poses or delete them.
4. Lower the arm until it rests on the table, take your hands away and click **Play**. The motors switch on and the arm moves. **Loop** repeats it.
5. Type a name and click **Save as trick**. It appears in **Tricks** under **Yours**.
6. Click **Clear** before you start a new one.

## Calibrate

**For:** telling ArmLab the middle and the ends of each joint. You need it for a newly built arm, after you
rebuild a joint, or when the 3D arm does not match the real one. [Number the motors](#motors) first.

![The Calibrate mode, waiting for the middle pose](screenshots/calibrate-middle-pose.png)

1. With a leader plugged in, choose **Follower** or **Leader**.
2. **Support the arm.** It goes limp as soon as you click **Re-calibrate**.
3. Click **Re-calibrate**. A backup of the old values is saved by itself.
4. Hold the arm like the see-through one: upright, elbow bent, wrist straight, gripper half open. Click
   **Set middle**.
5. Move each joint all the way to both ends. The bars grow as you go. Skip **Wrist roll**, which turns all
   the way round.
6. Lower the arm until it rests on the table, click **Done** and look for "Calibration saved".

**Good to know**

- **To undo,** click **Cancel** during the steps. Afterwards, support the arm and click **Revert to previous
  calibration**: the arm goes limp straight away.
- A joint you did not move keeps its old range.
- The calibration is stored in the motors, so it stays with the arm when you change computers.
- If ArmLab closes or the USB cable comes out during calibration, the old values are put back, at the latest
  when that arm is connected again. If only the arm's power went off, switch it on, click **Cancel** and start over.
- **Export LeRobot JSON** saves the values in LeRobot's format and shows where the file is.

## Motors

**For:** checking the motors, and giving each motor its own number (ID), 1 to 6. New motors all come as
number 1, and the arm cannot work until each has its own.

![The Motors mode with all six motors OK](screenshots/motors.png)

**To check an arm:** plug in its USB and its own power supply, open **Motors**, and choose **Follower** or
**Leader**. The follower (12 V) is the arm that moves by itself. The leader (usually 5 V) is a second arm that
you move by hand. If you have one arm, it is normally the follower. ArmLab checks by itself, and **All motors
OK** means you are done.

Checking the follower stops a trick that is playing. Checking the leader does not, so press FREEZE first if an
arm is moving.

**To number the motors,** click **Assign motor IDs** and choose how your arm is right now. A follower goes
limp, so rest it on the table first.

### It's already built

The motors are on the arm. **First unplug the cables from the board to the motors and from motor to
motor.** Leave the board's USB cable and power plugged in. Then add one motor cable per step.

![Numbering step 1: the cable to plug in glows green](screenshots/motors-numbering.png)

1. Plug in the cable that glows green in the picture. The first one goes from the board to the base motor.
2. Wait. ArmLab listens by itself and finds the motor.
3. Gently wiggle the joint it names. ArmLab goes on when it feels the movement. If a different joint moved,
   tap that joint's button, then **Next**.
4. Do the same for each motor up to the gripper.
5. Click **Next: Calibrate**.

![The wiggle test for the base](screenshots/motors-wiggle.png)

### Loose motors

The motors are not on the arm yet.

1. Connect **only** the motor ArmLab names, starting with the gripper.
2. When it says the ID is assigned, unplug that motor, put it aside and click **Next**.
3. After the base motor, click **Finish**. Label the motors so you don't mix them up.
4. Build the arm, plug everything in, click **Check motors**, then [calibrate](#calibrate).

**Good to know**

- **Cancel** pauses and saves your progress. **Resume** carries on later.
- If one motor talks at the wrong speed, **Check motors** finds it and a **Fix speed of motor** button appears.
- **Show details** lists the technical side.

## Maths

**For:** seeing the numbers behind the arm. Everything is live and on screen at once.

![The Maths mode](screenshots/maths.png)

| Part | What it shows |
|---|---|
| **Dials** over the arm | Power, the hardest-working motor, freedom to move, and reach |
| **Joint cards** (right) | Torque needed and measured, strain, power, current and temperature. Drag a bar to move the joint |
| **Jacobian** | How the tip moves when each motor turns. Click a column or press **1** to **5** to light up that motor on the arm |
| **Freedom to move, Tip position, Tip matrix** | How easily the tip can move, and where it is |
| **Switches** | What is drawn on the arm: Axes, Ellipsoid, Strain glow, Weights. **Specs** lists motor and arm data |
| **Power, last minute** | A graph of the power used |
| **Pretend load** | Pick an egg, a phone or a can to see if the arm could hold it here. The arm does not move |
| **IK solver** | How ArmLab finds the joint angles for a place. **Test target** and **Too far** only move the see-through arm |

**Good to know**

- Click the small **?** button on a part for an explanation. Most include the equation.
- Make a part bigger by dragging the line between it and the next one. The left and bottom panels have handles too.
- **Home**, **Ready** and **Rest** here move the real arm, as they do in Drive.
- The IK settings also change the blue ball you drag. Click **Reset** when you are finished.
- Torque and power are estimates (torque to about 30 %), because the motors have no torque sensor.
- Without a follower it shows **Model only**: the sums for a folded arm.

## Leader arm

A **leader** is a second SO-101 that you move by hand. The **follower** copies it. ArmLab never switches the
leader's motors on.

![A leader arm driving the follower](screenshots/leader.png)

1. Plug in both arms, USB and power, each with [its own supply](#safety-rules). The **LEADER DRIVES** button appears at the top.
2. Keep clear of the follower and hold the leader in a safe pose.
3. Click **LEADER DRIVES** or press **O**. It says "catching up…" while the follower moves to the same pose.
4. When it says "following", move the leader.
5. Press **O** again to stop. The follower keeps holding, so support it before you press RELAX.

**Good to know**

- The **Speed** slider does not slow the follower down here.
- FREEZE, RELAX, a jog key, a pose or a trick also stop the leader driving.
- If the leader is unplugged, the follower holds still and catches up when it is back.
- "Leader isn't calibrated" means: open [Calibrate](#calibrate), choose **Leader**, and re-calibrate it.
- If a follower joint turns the wrong way or sits a few degrees off, see
  [settings](DEVELOPING.md#settings-in-configjson).

## Two pairs of arms

Plug in a second follower and it becomes **arm B**. A second leader drives arm B, at the same time as leader A
drives arm A. Two followers without leaders work too.

![Two pairs of arms in one 3D view](screenshots/two-pairs.png)

- **Choose an arm** by clicking it in the 3D view, or with **ARM A** / **ARM B** above it. The keys, the joint
  cards and every mode then belong to that arm. The other one carries on with what it was doing.
- **FREEZE stops every arm.** ARM and RELAX only affect the chosen one.
- Only the chosen arm's leader is drawn in 3D.
- To swap A and B, support the arms (they go limp), click a Follower or Leader box and change **Pair A** /
  **Pair B** next to the board.
- A third follower or leader is listed there but not used.

## How ArmLab finds the arms

Plug arms in or out at any time and in any order. You never choose a port.

<img src="screenshots/arms-list.png" alt="The Arms list, with a role next to each USB board" width="456">

Click the **Follower** or **Leader** box to open this list. ArmLab decides what each board is like this:

1. **It remembers** boards it has seen before.
2. **It measures the motor voltage** of a new board. About 12 V is a follower, about 5 V is a leader.
3. **It guesses** if no motor answers, and shows "Follower?" or "Leader?". Switch the arm's power on and it
   checks again.

**Wrong way round?** Support the arms first, because a follower that is holding goes limp. Then change **Follower / Leader / Ignore** next to the board. ArmLab remembers it.
**Swap arms** in Calibrate swaps the two.

A leader on its own also works: it moves in the 3D view, and you can use Motors and Calibrate on it.

## Keyboard

Press **F1** or **?** in ArmLab to see this list.

| Key | What it does |
|---|---|
| **Esc** | FREEZE, even while you type or a box is open. ArmLab must be the window in front |
| **Space** | FREEZE, except while you type or a drop-down list is selected |
| Backspace | RELAX. Support the arm first |
| Q / A | Base rotation |
| W / S | Shoulder lift |
| E / D | Elbow |
| R / F | Wrist flex |
| T / G | Wrist roll |
| Y / H | Gripper open / close |
| Shift (hold) | Move slowly |
| 1 to 6, then arrow keys | Pick a joint, then move it |
| Home / End | Home pose / Rest pose |
| − / = | Speed down / up |
| Tab / Shift+Tab | Next / previous mode |
| C | [Record a movement](#record-a-movement), or stop recording |
| P | Play the chosen trick (Tricks) or the filmstrip (Teach) |
| K | Teach: add a pose. Also works while the leader drives |
| L / Delete | Teach: loop on or off / delete the pose under the mouse, or the last one |
| O | LEADER DRIVES on or off |
| M | Sound on or off |
| ` | Show layout |
| F11 | Full screen (Windows) |

The movement keys work in every mode.

## Gamepad

Plug it in and wait for "Gamepad connected". If it is unplugged, every arm freezes.

| Control | What it does |
|---|---|
| Left stick | Base rotation (left / right), shoulder lift (up / down) |
| Right stick | Wrist roll (left / right), elbow (up / down) |
| D-pad up / down | Wrist flex |
| RT / LT | Open / close the gripper |
| RB / LB | Speed up / down |
| **B** | **FREEZE** |
| A | Play the chosen trick |
| Y | Home pose |
| Start | ARM |

These are the button names of an Xbox controller.

## Arm states

The state is shown at the top, next to **Recheck arms**.

| State | Meaning |
|---|---|
| RELAXED | The arm is limp. You can move it by hand |
| HOLDING | The motors are on and the arm is still |
| MOVING | A joint is being moved |
| PLAYING | A trick, an idle animation or a pose is playing |
| TEACH | The arm is limp so you can pose it |
| TELEOP | The leader is driving the follower |
| PROGRAM | [Your own program](PYTHON.md) is driving the virtual follower |
| CALIBRATING | Calibration is running |
| MOTOR SETUP | The motors are being numbered. The arm is limp |
| NEEDS SETUP | Motors share a number or are missing. Open [Motors](#motors) |
| NO FOLLOWER | No follower is plugged in |
| NO ARM | ArmLab has no connection to the arm |
| FAULT | ArmLab lost contact with the motors. Check power and USB. It tries again by itself |
| CONNECTING | The window is waiting for the rest of ArmLab to answer |

## Menus, files, updates and closing

- **Share a trick:** **File > Export trick** saves one as a file. **File > Import trick** loads one.
- **Keep a calibration safe:** **File > Back up calibration** and **Restore calibration**. A backup only fits the
  arm it came from. That arm goes limp while it is restored, so support it.
- **Find your files:** **File > Show data folder** has your tricks, calibration backups and settings.
- **Update:** when "A new ArmLab is ready" appears, click **Update now**, or **Later** to keep working. To look
  yourself, or to get it back after **Later**, click **Check for updates** at the bottom left.
- **See your version:** **Help > About ArmLab**.
- **Close:** ArmLab stops every arm first. If an arm is holding, it asks what to do:
  - **Relax and quit:** support the arm first, it may drop.
  - **Keep holding and quit:** the arm stays up with its motors on.
  - **Cancel:** go back. A trick that was playing does not carry on.

The [old web version](OLD-WEB-VERSION.md) has no menus and does not ask when you close it.

## Troubleshooting

| What you see | What to do |
|---|---|
| **Follower** says "not plugged in" | Check the USB cable at both ends, then click **Recheck arms**. Try another cable: some only charge |
| "no motor power", or "Follower?" | Plug in the arm's power supply |
| Follower and leader are the wrong way round | Click one of the boxes and change the [role](#how-armlab-finds-the-arms) next to the board |
| "motors need numbering" or NEEDS SETUP | Open [Motors](#motors) and follow the steps |
| FAULT | Check the power and the cables between the motors. ArmLab tries again every 2 seconds, or click **Reconnect** |
| The 3D arm does not match the real arm | [Calibrate](#calibrate) the arm |
| A joint says OUT OF RANGE | Normal for a folded arm. If it stays after the motors are on, [calibrate](#calibrate) the arm |
| A joint says STRAIN | Press FREEZE and look for something in the way or a load that is too heavy |
| LEADER DRIVES is missing | It only shows when there is a follower and a leader, real or [virtual](#try-it-without-an-arm) |
| "Real arm connected" and nothing moves | It replaced a virtual arm. Click **ARM** once |
| "A trick is already playing" | Press **Stop**, then start the other one |
| **Record** stays on "Move the arm…" | It starts when the motors move the arm, not when you push it by hand |
| **Add keyframe** does nothing | Click **Start teaching** first |
| "The browser version of ArmLab is running" | Close the old web version's black window, then click **Retry** |
| "3D view unavailable on this computer" | The computer has no usable graphics for 3D. The other controls still work |
| ArmLab is closed but the arm is stiff | It is still holding. Support it and unplug its power |
| ArmLab will not install, open or update | See [install help](DESKTOP.md) |

Still stuck? Open **Help > Show log file** and [report the problem](https://github.com/HaiderAli3D/armlab/issues).
