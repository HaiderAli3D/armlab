# Developer notes

How the desktop app is built and released is in [DESKTOP.md](DESKTOP.md#develop).

## Run from source

Needs Python 3.10 or newer. From the repo folder:

```
pip install -r requirements.txt
python -m server.app --sim      # simulated arms, opens http://localhost:8000 in the browser
python -m server.app            # real arms
```

On Windows you can double-click `start.bat` instead. It passes options on, e.g. `start.bat --sim`.

To run it in its own window, use Python 3.12, install `packaging/requirements.txt` (Mac:
`packaging/requirements-mac.txt`) and start `python -m desktop.main --sim`.

Rehearse numbering new motors with `python -m server.app --sim --sim-fresh-leader`. Open Motors and use the
small **SIM** strip under the steps to "plug in" cables and "wiggle" joints.

## Command-line options

`--http-port`, `--host`, `--allow-origin` and `--no-browser` only matter in the browser.

| Option | Meaning |
|---|---|
| `--sim` | Use simulated arms, even when real ones are plugged in |
| `--port COM15` | Pick the follower's serial port yourself |
| `--leader COM16` | Pick the leader's serial port yourself |
| `--no-leader` | Run without a leader arm, even if one is plugged in |
| `--http-port 8000` | Web port |
| `--host 127.0.0.1` | Bind address (default: this computer only) |
| `--allow-origin URL` | Only when the page is served by another server (`?ws=`): also accept that page, e.g. `http://localhost:5500`. Other web pages can never connect |
| `--no-browser` | Don't open a browser tab |
| `--sim-fresh-leader` / `--sim-fresh-follower` | Simulator: that arm's 6 motors all start on ID 1, like new motors |
| `--sim-arms follower,leader` | Simulator: which arms are plugged in at start: `follower`, `leader`, `follower2`, `leader2` (comma list), `both` (default), `none` or `all`. Plug and unplug them later from the Arms list |

`python -m server.app --help` lists them too. The environment variable `ARMLAB_DATA_DIR` keeps settings,
calibration and saved tricks in another folder. `server.app` needs a `config.json` in it; the desktop app makes one.
`ARMLAB_PORT_FILE` moves the file through which programs find the [virtual arm](PYTHON.md) (`~/.armlab/port.json`).

Programs cannot use the arms of `--sim`. To work on that without touching real arms, use a data folder whose
`config.json` has `"usb_vids": []`, start without `--sim` and choose **Virtual**.

## Tests

```
python -m pytest server/tests -q
```

They only use the simulator.

## Settings in config.json

In the app (also with `python -m desktop.main`), the file is in **File > Show data folder**. With
`python -m server.app` it is in the repo folder. In the old web version it is in the install folder
(`%LOCALAPPDATA%\ArmLab`, on a Mac `~/ArmLab`), and every update there resets your edits except arm roles,
pairs and the idle delay. Close ArmLab before you edit it.

| Key | Meaning |
|---|---|
| `known_boards` | USB serial number → `follower`, `leader` or `ignore`. Filled in by ArmLab |
| `board_pairs` | USB serial number → pair A or B. Filled in by ArmLab |
| `usb_vids` | USB vendor IDs that count as servo boards: CH340/CH343 `1A86`, FTDI `0403`, CP210x `10C4` |
| `joints[n].dir` | Set to -1 or 1 to flip a joint that turns the wrong way in the 3D view |
| `leader_map` | Per joint: follower = leader × `scale` + `offset`, e.g. `{"scale": -1, "offset": 0}` flips a joint |
| `max_joint_speed_dps` | Top joint speed (270°/s) |
| `stall_assist` | On by default (not in the file; add `false` to turn it off). A joint left short of its target under load, and not getting there by itself, is pushed a little harder until it arrives (PROTOCOL.md "Speed") |
| `stall_assist_max_deg` | The most the stall assist may push, in degrees past the target (default 4, 0 to 8; 0 turns it off) |
| `lead_in_dps` | Top speed of the move to a trick's first pose (150°/s) |
| `gripper_sync` | On by default and not in the file. Add `false` so that tricks don't wait for a slow gripper |
| `load_autofreeze` | `true` freezes the arm when a joint is at 75 % load or more for 1.5 s (`load_crit_pct`, `load_crit_secs`). The STRAIN label already shows at 50 %. Off by default |

`known_boards` and `board_pairs` belong to one computer's boards. Both released versions ship a clean
`config.json`, taken from the commit, and keep the arm roles of an existing install.

## Calibration data

- It lives in each servo's EEPROM (`Homing_Offset`, `Min_Position_Limit`, `Max_Position_Limit`), in LeRobot's
  convention. ArmLab reads it at start and needs no calibration file.
- Joint degrees = `(raw − (min + max) / 2) × 360 / 4096`. Gripper % is the position between min (0 %) and max
  (100 %). Wrist roll is a full turn (0 to 4095).
- **Export** writes `calibration/lerobot_so101_follower.json` or `lerobot_so101_leader.json` (arm B: `..._b.json`) as
  `{name: {id, drive_mode, homing_offset, range_min, range_max}}`.
- Backups are in `calibration/`, with `leader/`, `b/` and `b/leader/` below it. The simulator uses
  `calibration/sim/`, so its files never reach a real arm. **Revert** takes the newest backup of the same board.
- In calibration, a joint moved less than 100 ticks keeps its old range.
- ArmLab never writes `Torque_Enable` = 128 (the servo's own "set middle"), which would overwrite the calibration.

## Repo layout

| Path | What it is |
|---|---|
| `server/` | Python backend: FastAPI app, arm controller, Feetech driver, port detection, simulator, tricks, calibration, motor setup, leader |
| `server/tests/` | pytest suite (simulator only) |
| `web/` | The screens, shown by the app's window or a browser. The 3D view and all libraries are local, so no internet is needed |
| `armlab_port/`, `tools/build_port_wheel.py` | The package for [the user's own Python](PYTHON.md), and what makes the wheel in `web/port/`. Run it after every change in `armlab_port/` and commit the wheel |
| `desktop/`, `packaging/` | The desktop app (Windows, Mac) and how it is built ([DESKTOP.md](DESKTOP.md#develop)) |
| `tricks/builtin.json` | Built-in tricks and idle animations. `tricks/user/` holds saved tricks |
| `calibration/` | Calibration backups and LeRobot exports |
| `config.json` | [Settings](#settings-in-configjson) |
| `installer/`, `tools/build_installer.py` | Installer of the old web version |
| `launcher.py` | Source of an older `ArmLab.exe` launcher for the web version |
| `start.bat` | Windows launcher for a source checkout |
| `.githooks/post-commit` | Rebuilds the web version's zip after each commit |
| `.github/workflows/` | `desktop.yml`: the desktop app. `installer.yml`: the old web version |
| `docs/` | Guides and screenshots |
| `PROTOCOL.md` | The contract between server and screens: WebSocket messages, units, states, safety rules |

## Releases

- **Desktop app:** every push to `main` runs the tests and makes test builds. It is published only by hand, see
  [DESKTOP.md](DESKTOP.md#develop).
- **Old web version:** every push to `main` publishes it straight away (release tag `latest`, a name its
  installed copies depend on), and those copies then offer it as an update. See
  [how it is built](OLD-WEB-VERSION.md#how-it-is-built).
- The text of the two release pages comes from `.github/desktop-release.md` and `.github/old-web-release.md`.
  Keep the install steps there, in `README.md`, in `docs/DESKTOP.md` and in `packaging/READ ME FIRST (Mac).txt` alike.

## Screenshots

`docs/screenshots/` holds the pictures of the README and the guide: 1600x900, simulated arms, current design.
Retake them when a screen changes.
