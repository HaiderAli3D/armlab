# ArmLab Desktop (Windows, trial)

ArmLab in its own window: no console, no browser tab. It has the same screens and the same server
as the browser version, and can be installed next to it. Macs keep the browser version for now.

## Install

1. Download **ArmLab-Setup.exe** from the
   [desktop release](https://github.com/HaiderAli3D/armlab/releases/tag/desktop).
2. Run it. It needs no admin rights (64-bit Windows 10 version 1809 or newer). It also needs no
   internet, unless Microsoft's WebView2 is missing: Windows 11 and most Windows 10 laptops have
   it, otherwise setup downloads it. For a laptop with neither WebView2 nor internet, use the much
   larger **ArmLab-Setup-Offline.exe**.
3. Start **ArmLab Desktop** from the Start menu or the desktop.

**Security warnings.** The app is not signed yet. Windows may say "Windows protected your PC":
choose *More info*, then *Run anyway*. If *Smart App Control* blocks it, Windows has no way to allow
only this app. Use the browser version on that laptop.

**Coming from the browser version.** The first start copies arm roles, calibration backups and
saved tricks from `%LOCALAPPDATA%\ArmLab`. This happens once; afterwards the two versions do not
share changes. Not copied: an unsaved Teach draft and display preferences, because they live in
the browser. Save a Teach draft as a trick first. Close one version before starting the other.

## Use

- **Closing** stops every arm first. If an arm is holding, ArmLab asks: keep holding and quit,
  relax and quit (support the arm, it may drop), or cancel. Cancel does not resume a trick.
- When Windows logs off or shuts down there is no question: arms stop and keep holding.
- **File:** import / export a trick, back up / restore a calibration. A calibration can only be
  restored to the arm it came from, and that arm goes limp while it is written.
- **Arm > Freeze all** works even when the page does not answer. If the page crashes, ArmLab
  freezes every arm and reloads it.
- **F11** is full screen, **F5** reloads the page (and freezes). Esc and Space are still FREEZE.
- **The 12 V plug is still the real emergency stop.**

**Updates.** ArmLab offers a new build in the same dialog as before. *Update now* downloads and
checks it, closes ArmLab (with the question above if an arm is holding), installs and reopens it.

**Your files** are in `%LOCALAPPDATA%\ArmLabData` (*File > Show data folder*), the log in its `logs`
folder. Uninstalling from *Installed apps* asks whether to delete calibration and tricks; the
default is to keep them.

## Develop

```
pip install -r packaging/requirements.txt       # Windows, Python 3.12
python -m desktop.main --sim
```

Like the packaged app, this uses `%LOCALAPPDATA%\ArmLabData`. Set `ARMLAB_DATA_DIR` to another
folder to keep a test apart.

| File | What it does |
|---|---|
| `desktop/main.py` | start: one instance, log, data folder, server |
| `desktop/window.py` | the window, menus, dialogs (the only pywebview code) |
| `desktop/closing.py` | the close flow, tested in `server/tests/test_closing.py` |
| `desktop/updater.py` | finds, checks and starts updates |
| `server/runner.py` | the server on a background thread |
| `web/js/desktop.js` | the page's side; does nothing in a browser |
| `packaging/` | PyInstaller recipe, Inno Setup script, pinned packages |

**Build:** `python packaging/build_desktop.py --build <number>` (needs Inno Setup 6). It starts the
packaged app with simulated arms before it makes the setup programs.

**Release:** `.github/workflows/desktop.yml` makes a test build on every push. Users get one only
when it is started by hand on `main`:
`gh workflow run desktop.yml --ref main -f publish=true`. Keep the workflow's file name: its run
number is the build number, and installed copies only accept a higher one.

### Check by hand before a release

1. Install without internet and without admin rights; on a Windows 10 without WebView2 (both
   setups); and on a laptop with Smart App Control on.
2. Close while idle, holding and moving, with one pair and with two; log off; sleep and wake.
3. Hold a jog key, and a gamepad stick, while opening a menu.
4. Update from the previous build. Uninstall, keeping and deleting the data.
5. Last, with a real arm that someone supports: keep holding and reopen; relax and quit; quit in
   the middle of a calibration.
