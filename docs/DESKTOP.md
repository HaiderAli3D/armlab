# Install help: the ArmLab app for Windows and Mac

More detail on installing, updating and removing ArmLab. The short steps are in the
[README](../README.md#install), and how to use it is in the [guide](GUIDE.md). All downloads are on the
[Releases page](https://github.com/HaiderAli3D/armlab/releases/latest).

- [Install on Windows](#install-on-windows)
- [Install on a Mac](#install-on-a-mac)
- [Coming from the old web version](#coming-from-the-old-web-version)
- [Use](#use): closing, menus, updates, your files, uninstalling
- [Develop](#develop): build and release the app

## Install on Windows

1. Download [**ArmLab-Setup.exe**](https://github.com/HaiderAli3D/armlab/releases/download/desktop/ArmLab-Setup.exe).
2. Run it. It needs no admin rights (64-bit Windows 10 version 1809 or newer). It also needs no
   internet, unless Microsoft's WebView2 is missing: Windows 11 and most Windows 10 laptops have
   it, otherwise setup downloads it. For a laptop with neither WebView2 nor internet, use the much
   larger [**ArmLab-Setup-Offline.exe**](https://github.com/HaiderAli3D/armlab/releases/download/desktop/ArmLab-Setup-Offline.exe).
3. Leave **Start ArmLab** ticked on the last page. Later, start **ArmLab Desktop** from the Start menu or the
   desktop.

If setup says **"ArmLab is running"**, close ArmLab and press **Retry**.

**"Windows protected your PC"** appears because the app is not signed yet: click **More info**, then **Run
anyway**. If *Smart App Control* blocks it, Windows has no way to allow only this app. Use
[the old web version](OLD-WEB-VERSION.md) on that laptop.

## Install on a Mac

Needs macOS 13.3 (Ventura) or newer.

1. Download [**ArmLab-Mac-arm64.dmg**](https://github.com/HaiderAli3D/armlab/releases/download/desktop/ArmLab-Mac-arm64.dmg)
   for a Mac with an Apple chip (M1 or newer). (Apple menu > *About This Mac* says which one it is.)
   Intel Macs are no longer supported: the last Intel version stays available as
   [ArmLab-Mac-x86_64.dmg](https://github.com/HaiderAli3D/armlab/releases/download/desktop/ArmLab-Mac-x86_64.dmg), but it gets no more updates.
2. Follow these steps:

   1. Open the downloaded **.dmg** file and drag **ArmLab** onto the **Applications** folder next to it.
   2. Open your **Applications** folder and double-click **ArmLab**. The first time, your Mac blocks it and says
      it could not verify the app. **This is expected.** Click **Done** (on older Macs: **Cancel**), *not* "Move to Trash".
   3. Open **System Settings** (Apple menu > System Settings).
   4. Click **Privacy & Security** in the list on the left.
   5. Scroll down to **Security**. Next to the message that **ArmLab was blocked**, click **Open Anyway**.
   6. Click **Open Anyway** again and enter your Mac password (or use Touch ID). ArmLab opens.

   You only do this once. Next time, just open ArmLab from Applications.

   **No "Open Anyway" button?** It only shows for about an hour after your Mac blocked ArmLab: do step 2 again, then
   look again. If it is still missing, your school or workplace may have turned it off.

**No administrator password?** Make a folder called *Applications* in your home folder and drag ArmLab there
instead. If your Mac does not let you choose "Open Anyway", use [the old web version](OLD-WEB-VERSION.md).

## Coming from the old web version

The app copies arm roles, calibration backups and saved tricks from the web version
(`%LOCALAPPDATA%\ArmLab`, on a Mac `~/ArmLab`) at its first start. This happens once; afterwards the two
versions do not share changes. If you install the web version only later, its calibration backups and tricks
are still copied at the next start, but not its arm roles. Not copied: an unsaved Teach draft and display preferences, because they live in
the browser. Unsaved poses from an older Teach: open Teach and click **Save them as a movement** first. Close one version before starting the other.

## Use

- **Closing** stops every arm first. If an arm is holding, ArmLab asks: keep holding and quit,
  relax and quit (support the arm, it may drop), or cancel. Cancel does not resume a trick.
- When the computer logs off or shuts down there is no question: arms stop and keep holding.
- **File:** import / export a trick, back up / restore a calibration. A calibration can only be
  restored to the arm it came from, and that arm goes limp while it is written.
- **Arm > Freeze all** works even when the page does not answer. If the page crashes, ArmLab
  freezes every arm and reloads it.
- **F11** is full screen, **F5** reloads the page (and freezes). On a Mac: the green button, and
  Cmd+R. Esc and Space are still FREEZE.
- **Help:** the guide, the keyboard list, *Check for updates*, the log file, and *About ArmLab* with the
  version you have.
- **The 12 V plug is still the real emergency stop.**

**Updates.** ArmLab looks for a new version when it starts and every 6 hours, and says *A new ArmLab is
ready*. *Update now* downloads and checks it, closes ArmLab (with the question above if an arm is holding),
installs and reopens it. *Later* hides it until the next start. **Check for updates** at the bottom of the left
sidebar looks right away, and says *Update ready* while one is waiting (a small window shows only its icon,
with a dot). If a Mac says you may not change the folder, download the new version and drag it into
Applications yourself.

**Your files** are in `%LOCALAPPDATA%\ArmLabData`, on a Mac in
`~/Library/Application Support/ArmLab` (*File > Show data folder*), the log in its `logs` folder.

**Uninstall.**

- **Windows:** remove *ArmLab Desktop* in Settings > Apps > Installed apps. It asks whether to delete your
  calibration backups and tricks too. *No* keeps them and your arm roles, but the log, display preferences and
  an unsaved Teach draft are always deleted.
- **Mac:** move ArmLab to the Trash. Your files stay. To delete them too, delete the folder
  `~/Library/Application Support/ArmLab`.

## Develop

```
pip install -r packaging/requirements.txt       # Windows, Python 3.12 (Mac: requirements-mac.txt)
python -m desktop.main --sim
```

Like the packaged app, this uses the normal data folder. Set `ARMLAB_DATA_DIR` to another
folder to keep a test apart.

| File | What it does |
|---|---|
| `desktop/main.py` | start: one instance, log, data folder, server |
| `desktop/window.py` | the window, menus, dialogs (pywebview), the same on both systems |
| `desktop/native_win.py`, `native_mac.py` | what differs: closing, log-off, crashes, updates |
| `desktop/closing.py` | the close flow, tested in `server/tests/test_closing.py` |
| `desktop/updater.py` | finds, checks and starts updates |
| `server/runner.py` | the server on a background thread |
| `web/js/desktop.js` | the page's side; does nothing in a browser |
| `packaging/` | PyInstaller recipe, Inno Setup script, pinned packages, checks of the real window |

**Build:** `python packaging/build_desktop.py --build <number>` on the system
you build for (Windows needs Inno Setup 6). It starts the packaged app with simulated arms.
`python packaging/check_window.py [logoff]` drives the real window through the safety cases.
GitHub runs both on Windows and an Apple chip Mac. Intel Macs were dropped on 2026-12-14: no new
Intel builds are made; the last one stays on the release, and installed Intel copies see no updates
(desktop.json has no `mac_x86_64` entry).

**Release:** `.github/workflows/desktop.yml` makes test builds on every push to `main`
(or `desktop-app`). Users get one only
when it is started by hand on `main`:
`gh workflow run desktop.yml --ref main -f publish=true`. Keep the workflow's file name: its run
number is the build number, and installed copies only accept a higher one.

### Check by hand before a release

1. Install without internet and without admin rights; on a Windows 10 without WebView2 (both
   setups); and on a laptop with Smart App Control on. On a Mac: download the .dmg with a browser
   and follow the steps above, with and without an administrator password.
2. Close while idle, holding and moving, with one pair and with two; log off; sleep and wake.
3. Hold a jog key, and a gamepad stick, while opening a menu.
4. Update from the previous build. Uninstall, keeping and deleting the data.
5. Last, with a real arm that someone supports: keep holding and reopen; relax and quit; quit in
   the middle of a calibration.
