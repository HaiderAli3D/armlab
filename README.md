# ArmLab

ArmLab is a local, fully offline web app for driving SO-101 robot arms (6 Feetech STS3215
servos each) from one laptop, made for workshops and projector demos. A Python server is the only
thing that talks to the arms and enforces every safety rule; the browser shows a live 3D twin of
every arm and sends requests. It supports up to two follower/leader pairs, auto-detects which USB
board is which, and includes a simulator so you can rehearse with no hardware.

![ArmLab driving a real arm](docs/screenshots/05-live-real-arm.png)

> [!WARNING]
> **The arm's 12 V power plug is the real emergency stop.** FREEZE (on screen, or Esc / Space) is
> software. If anything looks wrong, pull the 12 V plug (not the USB cable) and keep it within
> reach. Closing the server does not relax the arm. Read the
> [safety rules](docs/GUIDE.md#1-safety-rules-read-these-to-the-group) before every session.

## Install (workshop laptops)

1. Download **ArmLab-Installer.zip** from the
   [latest release](https://github.com/HaiderAli3D/armlab/releases/tag/latest).
2. Extract it and double-click **Install ArmLab - Windows** or **Install ArmLab - Mac**
   (see `READ ME FIRST.txt` inside the zip for the security prompts).

The installer downloads a private Python 3.12 and the packages (wifi needed, about 40 MB, no admin
rights), installs to `%LOCALAPPDATA%\ArmLab` (Windows) or `~/ArmLab` (Mac), adds an **ArmLab**
shortcut to the Desktop (and the Windows Start menu) and starts the app at
http://localhost:8000. Running it again updates or repairs the install and keeps calibration, arm
roles and saved tricks. The installed version is in the `VERSION` file of the install folder.

**Updates:** an installed ArmLab checks the latest release in the background (at start and every
6 hours). When a newer build is out, a large "A new ArmLab is ready" dialog appears as soon as no arm is moving; **Update now** downloads the
installer, runs it in its own window and restarts ArmLab, keeping calibration, tricks and arm roles.
Nothing changes until you click it. A git checkout (no `VERSION` file) never updates itself.

**Trial: ArmLab as a Windows or Mac app.** The same ArmLab in its own window, without a
console or browser, is available as an optional download: see [ArmLab Desktop](docs/DESKTOP.md).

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
python -m server.app            # real arms; opens http://localhost:8000
python -m server.app --sim      # simulator, no hardware needed
```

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

- Enable the repo's git hooks once per clone: `git config core.hooksPath .githooks`.
  The `post-commit` hook then rebuilds `dist/ArmLab-Installer.zip` from the commit just made
  (never blocks the commit). Build it by hand with `python tools/build_installer.py`.
- Every push to `main` runs `.github/workflows/installer.yml`: tests, build the zip, and publish
  it as the `latest` GitHub release.
- `config.json` entries `known_boards` and `board_pairs` map USB serial numbers to roles and
  pairs, so they are specific to one computer's boards. The installer ships a clean
  `config.json` (taken from the commit) and keeps an existing install's arm roles.
- The frontend/backend contract is in [PROTOCOL.md](PROTOCOL.md).

## Repo layout

| Path | What it is |
|---|---|
| `server/` | Python backend: FastAPI app, arm controller, Feetech driver, port detection, simulator, tricks, calibration, motor setup, leader |
| `desktop/`, `packaging/` | The desktop app (Windows, Mac) and how it is built ([docs/DESKTOP.md](docs/DESKTOP.md)) |
| `server/tests/` | pytest suite (simulator only) |
| `web/` | Browser app: 3D twin and vendor libraries are local, no internet needed |
| `tricks/builtin.json` | Built-in tricks and idle animations; `tricks/user/` holds taught tricks |
| `calibration/` | Calibration backups and LeRobot exports |
| `config.json` | Boards, ports, speeds, thresholds, joint names/colours/keys, poses |
| `installer/` | One-click installer scripts for Windows and Mac |
| `tools/build_installer.py` | Builds `dist/ArmLab-Installer.zip` |
| `launcher.py` | Source of the optional `ArmLab.exe` launcher |
| `start.bat` | Windows launcher for a source checkout |
| `.githooks/post-commit` | Rebuilds the installer after each commit |
| `.github/workflows/installer.yml` | CI: tests, build, publish the `latest` release |
| `docs/` | Facilitator guide and screenshots |

## Docs

- [Facilitator guide](docs/GUIDE.md): safety rules, setup, arm detection, modes, keyboard map,
  bring-up checklist, calibration and motor numbering.
- [ArmLab Desktop](docs/DESKTOP.md): the Windows and Mac app: install, use, build and release.
- [PROTOCOL.md](PROTOCOL.md): the WebSocket contract between backend and frontend.

## License

MIT, see [LICENSE](LICENSE). Bundled three.js is MIT, see [web/vendor/three/LICENSE](web/vendor/three/LICENSE).

