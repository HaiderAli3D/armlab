# ArmLab desktop app (Windows and Mac)

This is the normal way to use ArmLab: its own window, no console, no browser tab. It replaces
[the old web version](OLD-WEB-VERSION.md), which has the same screens and can stay installed next to it.

## Install on Windows

1. Download [**ArmLab-Setup.exe**](https://github.com/HaiderAli3D/armlab/releases/download/desktop/ArmLab-Setup.exe).
2. Run it. It needs no admin rights (64-bit Windows 10 version 1809 or newer). It also needs no
   internet, unless Microsoft's WebView2 is missing: Windows 11 and most Windows 10 laptops have
   it, otherwise setup downloads it. For a laptop with neither WebView2 nor internet, use the much
   larger [**ArmLab-Setup-Offline.exe**](https://github.com/HaiderAli3D/armlab/releases/download/desktop/ArmLab-Setup-Offline.exe).
3. Start **ArmLab Desktop** from the Start menu or the desktop.

**"Windows protected your PC"** appears because the app is not signed yet: click **More info**, then **Run
anyway**. If *Smart App Control* blocks it, Windows has no way to allow only this app. Use
[the old web version](OLD-WEB-VERSION.md) on that laptop.

## Install on a Mac

Needs macOS 13.3 (Ventura) or newer.

1. Download [**ArmLab-Mac-arm64.dmg**](https://github.com/HaiderAli3D/armlab/releases/download/desktop/ArmLab-Mac-arm64.dmg)
   for a Mac with an Apple chip (M1 or newer), or
   [**ArmLab-Mac-x86_64.dmg**](https://github.com/HaiderAli3D/armlab/releases/download/desktop/ArmLab-Mac-x86_64.dmg)
   for an Intel Mac. (Apple menu > *About This Mac* says which one it is.)
2. Follow these steps:

   1. Open the downloaded **.dmg** file and drag **ArmLab** onto the **Applications** folder next to it.
   2. Open your **Applications** folder and double-click **ArmLab**. The first time, your Mac blocks it and says
      it could not verify the app. **This is expected.** Click **Done** (*not* "Move to Trash").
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

The first start copies arm roles, calibration backups and saved tricks from the web version
(`%LOCALAPPDATA%\ArmLab`, on a Mac `~/ArmLab`). This happens once; afterwards the two versions do not
share changes. Not copied: an unsaved Teach draft and display preferences, because they live in
the browser. Save a Teach draft as a trick first. Close one version before starting the other.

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
- **The 12 V plug is still the real emergency stop.**

**Updates.** ArmLab offers a new build in the same dialog as before. *Update now* downloads and
checks it, closes ArmLab (with the question above if an arm is holding), installs and reopens it.

**Your files** are in `%LOCALAPPDATA%\ArmLabData`, on a Mac in
`~/Library/Application Support/ArmLab` (*File > Show data folder*), the log in its `logs` folder.
To uninstall on a Mac, move ArmLab to the Trash; your files stay. On Windows, uninstalling
from *Installed apps* asks whether to delete calibration and tricks; the default is to keep them.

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
GitHub runs both on Windows, an Apple chip Mac and an Intel Mac. Its Intel Mac has no graphics
card, so the 3D view is not checked there.

**Release:** `.github/workflows/desktop.yml` makes test builds on every push. Users get one only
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
