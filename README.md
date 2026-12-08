# ArmLab

ArmLab is a desktop app for Windows and Mac that drives SO-101 robot arms (6 Feetech STS3215
servos each) from one laptop, fully offline, made for workshops and projector demos. Its built-in
server is the only thing that talks to the arms and enforces every safety rule; the window shows a
live 3D twin of every arm and sends requests. It supports up to two follower/leader pairs, auto-detects which USB
board is which, and includes a simulator so you can rehearse with no hardware.

![ArmLab driving a real arm](docs/screenshots/05-live-real-arm.png)

> [!WARNING]
> **The arm's 12 V power plug is the real emergency stop.** FREEZE (on screen, or Esc / Space) is
> software. If anything looks wrong, pull the 12 V plug (not the USB cable) and keep it within
> reach. An arm can keep holding after ArmLab is closed. Read the
> [safety rules](docs/GUIDE.md#1-safety-rules-read-these-to-the-group) before every session.

## Download

| Computer | Download |
|---|---|
| **Windows** 10 or 11 (64-bit) | **[ArmLab-Setup.exe](https://github.com/HaiderAli3D/armlab/releases/download/desktop/ArmLab-Setup.exe)** |
| **Mac with an Apple chip** (M1 or newer) | **[ArmLab-Mac-arm64.dmg](https://github.com/HaiderAli3D/armlab/releases/download/desktop/ArmLab-Mac-arm64.dmg)** |
| **Mac with an Intel chip** | **[ArmLab-Mac-x86_64.dmg](https://github.com/HaiderAli3D/armlab/releases/download/desktop/ArmLab-Mac-x86_64.dmg)** |

No Python needed, and no admin rights on Windows. Macs need macOS 13.3 or newer.

**The first start needs one extra click**, because the app is not signed yet:

- **Windows:** if "Windows protected your PC" appears, choose *More info*, then *Run anyway*.
- **Mac:** drag ArmLab onto *Applications* and open it there. When macOS refuses, choose *Done*, then
  *System Settings > Privacy & Security > Open Anyway*.

More help, the offline setup and where your files are: [docs/DESKTOP.md](docs/DESKTOP.md).

**Updates:** ArmLab looks for a new version at start and every 6 hours, and offers it as soon as no arm
is moving. Nothing changes until you click **Update now**. Calibration, tricks and arm roles are kept.

<details>
<summary>The old web version (console window and browser tab)</summary>

Only for computers that cannot run the app, for example a school laptop that blocks it or an older Mac.
It has the same screens. See [the old web version](docs/OLD-WEB-VERSION.md) for how to install it, or how
to change from it to the app.

</details>

## Features

- **Auto-detection:** arms are found by USB vendor ID and given the follower or leader role from a
  remembered USB serial or by reading motor voltage (about 12 V follower, about 5 V leader).
  Plug and unplug at any time, no restart.
- **All arms in one 3D view:** click an arm (or its ARM A / ARM B pill) to control it; the others
  keep moving live. FREEZE stops every arm.
- **Direct manipulation:** jog with keyboard or gamepad, drag range bars, grab a joint in the 3D
  view, or drag the IK handle at the gripper tip (Shift = vertical only).
- **Tricks:** 29 built-in moves plus 27 looping idle animations and Shuffle, with live preview on
  a ghost arm, a speed dial and gripper sync so slow grippers still finish every move.
- **Teleop:** a leader arm drives its follower (LEADER DRIVES, or O); record takes from the
  leader and save them as tricks.
- **Teach mode:** pose the arm by hand, add keyframes with K, save to `tricks/user/`.
- **Calibration wizard:** re-calibrate with automatic backups and revert, export to LeRobot JSON.
- **Motors tab:** step-by-step wizard to number new motors (all shipped as ID 1).
- **Maths console:** a control panel around the 3D arm with everything live at once: motor torque,
  strain and power, the Jacobian, pose matrix and IK solver, dials, a what-if payload, tunable IK
  settings, the equations behind them, and the maths drawn on the arm.
- **Simulator:** `--sim` simulates both arms, including fresh motors and plug/unplug.

## Run from source

Requires Python 3.10 or newer.

```
pip install -r requirements.txt
python -m server.app            # in the browser, real arms; opens http://localhost:8000
python -m server.app --sim      # in the browser, simulator, no hardware needed
```

To run it in its own window, use Python 3.12 and install `packaging/requirements.txt` (Mac:
`packaging/requirements-mac.txt`), then `python -m desktop.main --sim`.

On Windows you can double-click `start.bat` instead (extra arguments are passed through, e.g.
`start.bat --sim`). All options (`--port`, `--leader`, `--no-leader`, `--http-port`, `--host`,
`--no-browser`, `--sim-arms`, `--sim-fresh-leader`, ...) are listed in
[the guide](docs/GUIDE.md#3-start) and in `python -m server.app --help`.

## Tests

```
python -m pytest server/tests -q
```

The tests only use the simulator.

## Developer notes

- **Desktop app:** every push to `main` runs `.github/workflows/desktop.yml`: tests and test builds for
  Windows and Mac. It is published to users only by hand, see
  [docs/DESKTOP.md](docs/DESKTOP.md#develop).
- **Old web version:** every push to `main` also runs `.github/workflows/installer.yml`, which publishes
  it straight away (release tag `latest`, a name its installed copies depend on). See
  [docs/OLD-WEB-VERSION.md](docs/OLD-WEB-VERSION.md#how-it-is-built) for the git hook that rebuilds its
  zip after each commit.
- `config.json` entries `known_boards` and `board_pairs` map USB serial numbers to roles and
  pairs, so they are specific to one computer's boards. Both versions ship a clean
  `config.json` (taken from the commit) and keep an existing install's arm roles.
- The frontend/backend contract is in [PROTOCOL.md](PROTOCOL.md).

## Repo layout

| Path | What it is |
|---|---|
| `server/` | Python backend: FastAPI app, arm controller, Feetech driver, port detection, simulator, tricks, calibration, motor setup, leader |
| `desktop/`, `packaging/` | The desktop app (Windows, Mac) and how it is built ([docs/DESKTOP.md](docs/DESKTOP.md)) |
| `server/tests/` | pytest suite (simulator only) |
| `web/` | The screens, shown by the app's window (or a browser): 3D twin and vendor libraries are local, no internet needed |
| `tricks/builtin.json` | Built-in tricks and idle animations; `tricks/user/` holds taught tricks |
| `calibration/` | Calibration backups and LeRobot exports |
| `config.json` | Boards, ports, speeds, thresholds, joint names/colours/keys, poses |
| `installer/`, `tools/build_installer.py` | Installer of the old web version |
| `launcher.py` | Source of an older `ArmLab.exe` launcher for the web version |
| `start.bat` | Windows launcher for a source checkout |
| `.githooks/post-commit` | Rebuilds the web version's zip after each commit |
| `.github/workflows/desktop.yml` | CI: tests, builds and publishes the desktop app |
| `.github/workflows/installer.yml` | CI: tests, builds and publishes the old web version |
| `docs/` | Facilitator guide, desktop app, old web version, screenshots |

## Docs

- [Desktop app](docs/DESKTOP.md): install, use, build and release.
- [Facilitator guide](docs/GUIDE.md): safety rules, setup, arm detection, modes, keyboard map,
  bring-up checklist, calibration and motor numbering.
- [The old web version](docs/OLD-WEB-VERSION.md): for computers that cannot run the app.
- [PROTOCOL.md](PROTOCOL.md): the WebSocket contract between backend and frontend.

## License

MIT, see [LICENSE](LICENSE). Bundled three.js is MIT, see [web/vendor/three/LICENSE](web/vendor/three/LICENSE).

