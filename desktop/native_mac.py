"""Everything the desktop app needs from macOS itself. The twin of native_win.py (same names)."""
from __future__ import annotations

import fcntl
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

GUI = "cocoa"
APP = "ArmLab.app"
# kAEQuitReason and its values: log out, "really" log out, restart, shut down (and their dialogs)
WHY = int.from_bytes(b"why?", "big")
SESSION_END = {int.from_bytes(c, "big") for c in (b"logo", b"rlgo", b"rrst", b"rsdn")}


# ------------------------------------------------------------------ before there is a window
def message(text: str, retry: bool = False) -> bool:
    """An error box; with ``retry`` a Retry / Cancel question."""
    import AppKit
    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(0)
    app.activateIgnoringOtherApps_(True)
    a = AppKit.NSAlert.alloc().init()
    a.setMessageText_("ArmLab")
    a.setInformativeText_(text)
    for title in ("Retry", "Cancel") if retry else ("OK",):
        a.addButtonWithTitle_(title)
    return a.runModal() == AppKit.NSAlertFirstButtonReturn


def default_data_dir() -> Path:
    return (Path.home() / "Library" / "Application Support" / "ArmLab").resolve()


def old_install_dir() -> Path:
    return Path.home() / "ArmLab"


class OneInstance:
    """A locked file holding our process id. (macOS itself brings a running app to the front when
    it is opened again; this also covers a second copy of the app and a start from Terminal.)"""

    def __init__(self, data: Path, suffix: str = ""):
        data.mkdir(parents=True, exist_ok=True)
        self._f = open(data / "armlab.lock", "a+", encoding="ascii")
        try:
            fcntl.flock(self._f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.first = True
            self._f.seek(0)
            self._f.truncate()
            self._f.write(str(os.getpid()))
            self._f.flush()
        except OSError:
            self.first = False

    def show_first(self) -> None:
        import AppKit
        try:
            self._f.seek(0)
            pid = int(self._f.read())
        except ValueError:
            return
        app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if app is not None:
            app.activateWithOptions_(AppKit.NSApplicationActivateIgnoringOtherApps)

    def wait_show(self) -> None:
        threading.Event().wait()         # macOS activates the window itself


def bundle_path() -> Path | None:
    """The .app we run from; None when started from source."""
    if not getattr(sys, "frozen", False):
        return None
    return next((p for p in Path(sys.executable).resolve().parents if p.suffix == ".app"), None)


def start_problem() -> str | None:
    """Why ArmLab cannot run here, or None."""
    app = str(bundle_path() or "")
    if app.startswith("/Volumes/") or "/AppTranslocation/" in app:
        # on the disk image, or a hidden read-only copy macOS makes of a downloaded app
        return ("Drag ArmLab into the Applications folder first, then open it from there. "
                "(Without an administrator password, use the Applications folder in your home "
                "folder: make it if there is none.)")
    return None


# ------------------------------------------------------------------ updates
def _run(*cmd) -> None:
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=300)
    if r.returncode:
        raise RuntimeError(f"{Path(str(cmd[0])).name}: {(r.stderr or r.stdout).strip()[-200:]}")


def prepare_update(path: Path, target: Path | None = None) -> tuple[Path, Path]:
    """Unpack and check the new app next to the present one, while ArmLab still runs: whatever
    can go wrong should go wrong before it closes. Returns (new, present)."""
    target = target or bundle_path()
    if target is None:
        raise RuntimeError("this copy was started from source")
    if not os.access(target.parent, os.W_OK) or not os.access(target, os.W_OK):
        raise RuntimeError(f"you may not change {target.parent}. Download the new ArmLab and "
                           "put it into Applications yourself")
    folder = Path(tempfile.mkdtemp(prefix="armlab-new-"))
    try:
        # ditto, not zipfile: the app contains symbolic links and executable files
        _run("/usr/bin/ditto", "-x", "-k", path, folder)
        _run("/usr/bin/codesign", "--verify", "--deep", "--strict", folder / APP)
        ours, theirs = (plistlib.loads((a / "Contents" / "Info.plist").read_bytes())
                        for a in (target, folder / APP))
        if ours["CFBundleIdentifier"] != theirs["CFBundleIdentifier"]:
            raise RuntimeError("that is not ArmLab")
        new = target.with_name(target.name + ".new")
        shutil.rmtree(new, ignore_errors=True)
        _run("/usr/bin/ditto", folder / APP, new)        # same disk: the swap is two renames
    finally:
        shutil.rmtree(folder, ignore_errors=True)
        shutil.rmtree(path.parent, ignore_errors=True)
    return new, target


# $1 our process id, $2 the new app, $3 the present one (logs/update.log says what it did)
SWAP = '''
set -x
date
i=0
while kill -0 "$1" 2>/dev/null && [ $i -lt 300 ]; do sleep 0.2; i=$((i+1)); done
if kill -0 "$1" 2>/dev/null; then rm -rf "$2"; exit 1; fi
rm -rf "$3.old"
if mv "$3" "$3.old" && mv "$2" "$3" && open "$3"; then rm -rf "$3.old"; exit 0; fi
if [ -d "$3.old" ]; then rm -rf "$3"; mv "$3.old" "$3"; fi
rm -rf "$2"
open "$3" --args --update-failed
'''


def start_update(prepared: tuple[Path, Path], one: OneInstance) -> None:
    new, target = prepared
    log = Path(os.environ.get("ARMLAB_DATA_DIR") or default_data_dir()) / "logs" / "update.log"
    out = open(log, "w", encoding="utf-8")
    subprocess.Popen(["/bin/sh", "-c", SWAP, "armlab-update", str(os.getpid()), str(new),
                      str(target)], start_new_session=True, close_fds=True, cwd="/",
                     stdin=subprocess.DEVNULL, stdout=out, stderr=out)


# ------------------------------------------------------------------ the window
class Native:
    """The real window. See native_win.Native for what it tells the Desktop."""

    mac = True

    def __init__(self, d):
        self.d = d
        self._keep = []                 # observers and activities that must stay alive

    @property
    def window(self):
        return self.d.win.native

    def _view(self):
        from webview.platforms.cocoa import BrowserView
        return BrowserView.instances[self.d.win.uid]

    def before_window(self) -> None:
        """pywebview does not tell us about a crashed page: add that method to its delegate
        (before WebKit looks at which methods there are)."""
        import objc
        from webview.platforms.cocoa import BrowserView

        def webViewWebContentProcessDidTerminate_(delegate, webview):
            print("[desktop] page process ended")
            threading.Thread(target=self.d.page_failed, args=(False,), daemon=True).start()
        objc.classAddMethods(BrowserView.BrowserDelegate, [objc.selector(
            webViewWebContentProcessDidTerminate_,
            selector=b"webViewWebContentProcessDidTerminate:", signature=b"v@:@")])

        make = BrowserView._recreate_menus

        def recreate(view, menu):
            return self._shortcuts(make(view, menu))
        BrowserView._recreate_menus = recreate

    @staticmethod
    def _shortcuts(main_menu):
        """ "Title\tCmd+O" -> a real menu shortcut. The page sees the keys first and handles them
        (web/js/desktop.js); the menu does when the page does not react."""
        for top in main_menu.itemArray():
            sub = top.submenu()
            for it in (sub.itemArray() if sub else ()):
                title, tab, key = str(it.title()).partition("\t")
                if tab:
                    it.setTitle_(title)
                    if key.startswith("Cmd+"):
                        it.setKeyEquivalent_(key[4:].lower())
        return main_menu

    def hook(self) -> None:
        """On the GUI thread, before the window shows."""
        import AppKit
        import Foundation
        self.d.win.events.closing += self._on_closing
        AppKit.NSApp.setAppearance_(
            AppKit.NSAppearance.appearanceNamed_(AppKit.NSAppearanceNameDarkAqua))
        center = Foundation.NSNotificationCenter.defaultCenter()
        for name, is_open in ((AppKit.NSMenuDidBeginTrackingNotification, True),
                              (AppKit.NSMenuDidEndTrackingNotification, False)):
            self._keep.append(center.addObserverForName_object_queue_usingBlock_(
                name, None, None, lambda _n, is_open=is_open: self.d.menu_open(is_open)))
        # App Nap would slow the arm's control loop down while the window is hidden. The Mac may
        # still go to sleep by itself.
        self._keep.append(Foundation.NSProcessInfo.processInfo().beginActivityWithOptions_reason_(
            Foundation.NSActivityUserInitiatedAllowingIdleSystemSleep
            | Foundation.NSActivityLatencyCritical, "Controlling a robot arm"))
        try:
            s = json.loads((self.d.data / "window.json").read_text(encoding="utf-8"))
            self.window.setFrameFromString_(s["frame"])      # also moves it onto a present screen
        except (OSError, ValueError, KeyError, TypeError):
            pass

    @staticmethod
    def _log_off() -> bool:
        """Is this quit part of a log-out, restart or shut down?"""
        import Foundation
        ev = Foundation.NSAppleEventManager.sharedAppleEventManager().currentAppleEvent()
        if ev is None:
            return False
        why = ev.attributeDescriptorForKeyword_(WHY) or ev.paramDescriptorForKeyword_(WHY)
        return why is not None and why.enumCodeValue() in SESSION_END

    def _on_closing(self):
        """GUI thread: the red button, Cmd+Q, the Dock menu, or the end of the session."""
        if self.d.approved:
            return True
        if self._log_off():              # never hold up a log-off with a question
            self.save_bounds()
            self.d.session_ends()
            self.d.server.stop(20)       # macOS ends the process as soon as we agree
            return True
        self.d.user_closes()
        return False

    def gui(self, fn):
        """Run fn on the GUI thread and return its result."""
        from PyObjCTools import AppHelper
        if threading.current_thread() is threading.main_thread():
            return fn()
        box, done = {}, threading.Event()

        def go():
            try:
                box["value"] = fn()
            except Exception as e:
                box["error"] = e
            finally:
                done.set()
        AppHelper.callAfter(go)
        done.wait()
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def box(self, text: str, ok_cancel: bool) -> bool:
        """GUI thread. The first button is the one Return presses."""
        import AppKit
        self.front()
        a = AppKit.NSAlert.alloc().init()
        a.setMessageText_("ArmLab")
        a.setInformativeText_(text)
        for title in ("Cancel", "OK") if ok_cancel else ("OK",):
            a.addButtonWithTitle_(title)
        res = a.runModal()
        return not ok_cancel or res == AppKit.NSAlertSecondButtonReturn

    def front(self) -> None:
        """GUI thread."""
        import AppKit
        if self.window.isMiniaturized():
            self.window.deminiaturize_(None)
        AppKit.NSApp.activateIgnoringOtherApps_(True)
        self.window.makeKeyAndOrderFront_(None)

    def reload(self) -> None:
        """GUI thread."""
        self._view().webview.reload()

    @property
    def full(self) -> bool:
        import AppKit
        return bool(self.window.styleMask() & AppKit.NSWindowStyleMaskFullScreen)

    def toggle_full(self) -> None:
        # not pywebview's: it loses count when the green button is used
        self.gui(lambda: self.window.toggleFullScreen_(None))

    def open_path(self, path: Path) -> None:
        subprocess.Popen(["/usr/bin/open", str(path)])

    def save_bounds(self) -> None:
        if self.full:
            return
        try:
            (self.d.data / "window.json").write_text(
                json.dumps({"frame": str(self.window.stringWithSavedFrame())}), encoding="utf-8")
        except OSError as e:
            print(f"[desktop] could not save the window size: {e}")
