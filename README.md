# ArmLab

**Control SO-101 robot arms from your Windows or Mac computer.** Free, works offline, nothing else to install.

<p align="center">
  <a href="https://github.com/HaiderAli3D/armlab/releases/download/desktop/ArmLab-Setup.exe"><img src="https://img.shields.io/badge/Download-Windows-2ea44f?style=for-the-badge" alt="Download for Windows" height="44"></a>
  <a href="https://github.com/HaiderAli3D/armlab/releases/download/desktop/ArmLab-Mac-arm64.dmg"><img src="https://img.shields.io/badge/Download-Mac_(Apple_chip)-2ea44f?style=for-the-badge" alt="Download for Mac with Apple chip" height="44"></a>
</p>
<p align="center">
  <b><a href="https://github.com/HaiderAli3D/armlab/releases/latest">All downloads (Releases page)</a></b> &nbsp;·&nbsp;
  <a href="docs/GUIDE.md">How to use ArmLab</a>
</p>

<a name="download"></a>

## Install

ArmLab is not registered with Microsoft or Apple yet, so your computer shows a security warning the first
time. The steps below get you past it.

### Install on Windows

Windows 10 or 11, 64-bit. You don't need administrator rights.

1. Download **[ArmLab-Setup.exe](https://github.com/HaiderAli3D/armlab/releases/download/desktop/ArmLab-Setup.exe)** and open it.
2. If a blue box says **"Windows protected your PC"**, click **More info**, then **Run anyway**.
3. Click through the setup and leave **Start ArmLab** ticked. ArmLab opens at the end.

Next time, open **ArmLab Desktop** from the Start menu or your desktop.

### Install on a Mac

macOS 13.3 or newer.

1. Find out which Mac you have: Apple menu > **About This Mac**. Then download the matching file:
   - "Chip: Apple M..." → **[ArmLab-Mac-arm64.dmg](https://github.com/HaiderAli3D/armlab/releases/download/desktop/ArmLab-Mac-arm64.dmg)**
   - "Processor: ... Intel ..." → Intel Macs are no longer supported. The last Intel version stays
     available as [ArmLab-Mac-x86_64.dmg](https://github.com/HaiderAli3D/armlab/releases/download/desktop/ArmLab-Mac-x86_64.dmg), but it gets no more updates.
2. Open the downloaded file and drag **ArmLab** onto the **Applications** folder next to it.
3. Open your **Applications** folder and double-click **ArmLab**. Your Mac blocks it the first time.
   **This is expected.** Click **Done** (on older Macs: **Cancel**), *not* "Move to Trash".
4. Open **System Settings** > **Privacy & Security** and scroll down to **Security**.
5. Next to the message that **ArmLab was blocked**, click **Open Anyway**.
6. Click **Open Anyway** again and enter your Mac password (or use Touch ID). ArmLab opens.

You only do this once. Next time, just open ArmLab from Applications.

### If it doesn't work

| Problem | What to do |
|---|---|
| Windows: the browser says the file "isn't commonly downloaded" | Open the browser's download list and choose to **keep** ArmLab-Setup.exe (in Edge it is behind the **...** button) |
| Mac: no **Open Anyway** button | It only shows for about an hour after ArmLab was blocked. Do step 3 again, then look again |
| Mac: no administrator password | See [install help](docs/DESKTOP.md#install-on-a-mac) |
| Windows: WebView2 is missing and there is no internet | Use [ArmLab-Setup-Offline.exe](https://github.com/HaiderAli3D/armlab/releases/download/desktop/ArmLab-Setup-Offline.exe) (317 MB) |
| A school or work computer blocks the app completely | Use the [old web version](docs/OLD-WEB-VERSION.md) |

**Updates:** ArmLab tells you when there is a new version. Click **Update now** to get it. Your calibration,
tricks and arm settings are kept.

**On the Releases page,** use the release with the green **Latest** label, *ArmLab for Windows and Mac*.
Use the links in its table. You don't need the other files in the list, such as "Update", ".zip" and "Source code".
The other release is the old web version.

## What is ArmLab?

![The Drive screen: a live 3D arm in the middle, the modes on the left, the six joints on the right](docs/screenshots/drive.png)

The [SO-101](https://github.com/TheRobotStudio/SO-ARM100) is a small 3D-printed robot arm with six motors.
ArmLab finds the arm when you plug it in, shows it live in 3D, and lets you move it with the keyboard, the
mouse, a gamepad or a second arm. It also numbers and calibrates the motors of a newly built arm.

It is made for workshops, classrooms and demos, and for anyone who has built an SO-101. It has
[virtual arms](docs/GUIDE.md#try-it-without-an-arm), so you can try it without any hardware, and even
[write your own Python code](#use-your-own-python-code) for an arm you don't have yet.

> [!WARNING]
> **The arm's power plug is the real emergency stop.** The FREEZE button is only software. If anything looks
> wrong, pull the **12 V power plug**, not the USB cable, and keep it within reach. Read the
> [safety rules](docs/GUIDE.md#safety-rules) before you start.

## Your first five minutes

New arm, never set up? [Number its motors](docs/GUIDE.md#motors) and [calibrate it](docs/GUIDE.md#calibrate) first.

1. **Clear the space around the arm.** Plug in its 12 V power, then its USB cable, and open ArmLab.
2. **Wait for the arm to appear.** The **Follower** box at the top stops saying "not plugged in".
3. **Turn the speed down.** Set the **Speed** slider on the right to about 20 %. It starts at 100 %.
4. **Know how to stop.** Press **Space** or **Esc**, or click the red **FREEZE** button. The arm stops and holds
   still. If that does not work, pull the 12 V plug.
5. **Move it.** On the **Drive** screen hold **Q** or **A** to turn the base, and let go to stop. The motors
   switch on by themselves, and a folded arm may first move a little to get into its safe range.
6. **Play a trick.** Open **Tricks**, point at a tile to preview it, and click it to play.
7. **Finish.** On **Drive** click **Rest** and wait until the arm stops. Then hold it with one hand, press
   **RELAX**, close ArmLab and unplug the power.

The [guide](docs/GUIDE.md) explains every screen.

## Use your own Python code

No arm yet? ArmLab's virtual arm can stand in for a real SO-101. Your program opens it like a real arm, and the 3D
arm moves. When you get a real one, the same code drives it.

![A Python program making the virtual arm wave. ArmLab shows PROGRAM at the top](docs/screenshots/python.png)

1. In ArmLab, click **Follower** at the top left, then **Virtual**.
2. Copy the install command from that menu and run it once, in the Python your program uses.
3. Use `ARMLAB` as the port:

```python
PORT = "ARMLAB"       # ArmLab's virtual arm
# PORT = "COM15"      # a real arm: the rest of the program stays the same
```

With LeRobot, the robot `id` changes too, because every arm has its own calibration.

It works with **LeRobot**, the **Feetech SDK** (`scservo_sdk`) and **pyserial**, on Windows and Mac. There is no driver
to install. ArmLab must be open while your program runs.

**[Read the Python guide](docs/PYTHON.md)** for complete examples that make the arm wave, what LeRobot needs, and how to
change to a real arm safely.

## Features

### Move the arm

- **Keyboard, mouse or gamepad:** hold a key, drag a joint's bar, or drag the arm itself in the 3D view.
- **Point and reach:** drag the blue ball at the gripper, and ArmLab works out how to bend the joints to get there.
- **Grip:** press Grip on the gripper's card and it closes on whatever it holds, squeezing gently (20 % effort) until you press Ungrip. Nothing else moves the gripper meanwhile: tricks, the leader, Relax and calibration work on the rest of the arm.
- **Leader arm:** move a second arm by hand and the first one copies it.
- **Two pairs at once:** up to two followers and two leaders on one computer.

![A leader arm driving a follower arm](docs/screenshots/leader.png)

### Play and teach

- **29 ready-made tricks,** such as Wave hello, Dance and Pick & place, each with a 3D preview.
- **27 idle animations** that loop on their own, and **Shuffle** to mix them.
- **Teach it a movement:** in **Teach**, press **Record**, move the arm with the sliders, the blue ball, a leader arm or your own hands, and press **Stop recording**. ArmLab repeats it with the same timing, once or over and over.
- **Share tricks** as files with **File > Import trick** and **Export trick**.

![The Tricks screen previewing a bow on a see-through arm](docs/screenshots/tricks.png)

### Set up a new arm

- **Finds arms by itself:** plug arms in or out at any time. ArmLab works out which is the follower and which is the leader.
- **Motor numbering:** a step-by-step helper for new motors, which all come with the same number.
- **Calibration:** two steps, with an automatic backup you can go back to. Exports to LeRobot.

![The Motors screen showing which cable to plug in next](docs/screenshots/motors-numbering.png)

### See the maths

- **Live control panel:** torque, power, reach, the Jacobian and the tip matrix, also drawn on the 3D arm.
- **Experiments:** give the gripper a pretend load, or change how the IK solver searches.
- **Explanations:** click the small **?** on an instrument to see what it means, usually with the equation.

![The Maths screen with dials, the Jacobian and the IK solver around the arm](docs/screenshots/maths.png)

## Guides and links

| I want to... | Go to |
|---|---|
| Download ArmLab | [Releases page](https://github.com/HaiderAli3D/armlab/releases/latest) |
| Learn how to use it | [Guide](docs/GUIDE.md) |
| Get help with installing, updating or removing it | [Install help](docs/DESKTOP.md) |
| Write Python code without having an arm | [Python guide](docs/PYTHON.md) |
| Run a workshop | [Workshop guide](docs/WORKSHOP.md) |
| Use it on a computer that blocks the app | [Old web version](docs/OLD-WEB-VERSION.md) |
| Change the code or run it from source | [Developer notes](docs/DEVELOPING.md) |
| Report a problem | [Issues](https://github.com/HaiderAli3D/armlab/issues) |

The screenshots use simulated arms.

## License

MIT, see [LICENSE](LICENSE). The bundled three.js is also MIT, see [its license](web/vendor/three/LICENSE).
