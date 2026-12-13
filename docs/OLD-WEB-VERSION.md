# The old web version

Before there was a desktop app, ArmLab ran in a console window plus a browser tab. **New installs
should use the [desktop app](../README.md#install).** The web version has the same screens, still gets every
fix, and is kept for computers that cannot run the app:

- laptops where Smart App Control or a school / work policy blocks the app,
- Macs older than macOS 13.3.

## Install

1. Download **ArmLab-Installer.zip** from the
   [old web version's release page](https://github.com/HaiderAli3D/armlab/releases/tag/latest).
   (Its tag is called `latest` for historical reasons; the newest ArmLab is the desktop app.)
2. Extract it and double-click **Install ArmLab - Windows** or **Install ArmLab - Mac**
   (see `READ ME FIRST.txt` inside the zip for the security prompts).

The installer downloads a private Python 3.12 and the packages (wifi needed, about 40 MB, no admin
rights), installs to `%LOCALAPPDATA%\ArmLab` (Windows) or `~/ArmLab` (Mac), adds an **ArmLab**
shortcut to the Desktop (and the Windows Start menu) and starts ArmLab at http://localhost:8000.
Running it again updates or repairs the install and keeps calibration, arm roles and saved tricks.
The installed version is in the `VERSION` file of the install folder.

## Use

- Keep the black window open while you use ArmLab. Closing the browser tab does not stop ArmLab.
- **To stop:** support the arm, press RELAX, then close the black window. Closing it without RELAX
  leaves the arm holding, and there is no question first as in the desktop app.
- **Updates:** at start and every 6 hours it looks for a newer web version, and offers it in a large
  dialog as soon as no arm is moving. **Check for updates** at the bottom of the left sidebar looks
  right away. **Update now** runs the installer in its own window and restarts ArmLab. The web
  version never turns into the desktop app by itself.

## Change to the desktop app

1. Save unfinished Teach poses (they stay in the browser): in older versions with **Save as trick**, in newer ones with **Save them as a movement** in Teach.
2. Relax the arm and close the web version.
3. [Install the desktop app](../README.md#install). Its first start copies your arm roles, calibration backups
   and saved tricks. This happens once.
4. When everything is there, delete the old shortcut and, if you like, the old folder
   (`%LOCALAPPDATA%\ArmLab`, on a Mac `~/ArmLab`). Don't confuse it with the desktop app's
   `ArmLabData`.

## How it is built

`tools/build_installer.py` makes `dist/ArmLab-Installer.zip`: after every commit
(`.githooks/post-commit`, switched on once per clone with `git config core.hooksPath .githooks`), and
on every push to `main` (`.github/workflows/installer.yml`, which also runs the tests and replaces the
release). Installed copies ask for the release tagged `latest` and read the version from the brackets
in its title, so keep both.
