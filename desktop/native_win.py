"""Everything the desktop app needs from Windows itself. native_mac.py is its twin: the same names,
used by desktop/main.py (functions, before there is a window) and desktop/window.py (Native)."""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import threading
from pathlib import Path

APP_ID = "ArmLab.Desktop"
MUTEX = "ArmLabDesktopMutex"     # packaging/armlab.iss waits for this one
SHOW = "ArmLabDesktopShow"
WEBVIEW2 = r"Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
GUI = "edgechromium"


# ------------------------------------------------------------------ before there is a window
def message(text: str, retry: bool = False) -> bool:
    """An error box; with ``retry`` a Retry / Cancel question."""
    flags = 0x10000 | (0x30 | 0x5 if retry else 0x10)
    return ctypes.windll.user32.MessageBoxW(None, text, "ArmLab", flags) == 4


def _local() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")


def default_data_dir() -> Path:
    return (_local() / "ArmLabData").resolve()


def old_install_dir() -> Path:
    return _local() / "ArmLab"


class OneInstance:
    """A named mutex; a second start asks the first to show its window."""

    def __init__(self, data: Path, suffix: str = ""):
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        for f in (self.k32.CreateMutexW, self.k32.CreateEventW):
            f.restype = ctypes.c_void_p
        self.name = MUTEX + suffix
        self.mutex = self.k32.CreateMutexW(None, False, self.name)
        self.first = ctypes.get_last_error() != 183          # ERROR_ALREADY_EXISTS
        self.event = self.k32.CreateEventW(None, False, False, SHOW + suffix)

    def show_first(self) -> None:
        ctypes.windll.user32.AllowSetForegroundWindow(-1)
        self.k32.SetEvent(ctypes.c_void_p(self.event))

    def wait_show(self) -> None:
        self.k32.WaitForSingleObject(ctypes.c_void_p(self.event), 0xFFFFFFFF)


def webview2_version() -> str | None:
    import winreg
    for root, key in ((winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\WOW6432Node\\" + WEBVIEW2),
                      (winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\" + WEBVIEW2),
                      (winreg.HKEY_CURRENT_USER, "Software\\" + WEBVIEW2)):
        try:
            with winreg.OpenKey(root, key) as k:
                v = winreg.QueryValueEx(k, "pv")[0]
        except OSError:
            continue
        if v and v != "0.0.0.0":
            return v
    return None


def start_problem() -> str | None:
    """Why ArmLab cannot run here, or None."""
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    if webview2_version():
        return None
    # without it pywebview would fall back to Internet Explorer, which cannot show the page
    return ("The Microsoft Edge WebView2 Runtime is missing on this computer. Connect to the "
            "internet and run ArmLab-Setup again, or use ArmLab-Setup-Offline, which includes it.")


# ------------------------------------------------------------------ updates
def prepare_update(path: Path) -> Path:
    return path


def start_update(path: Path, one: OneInstance) -> None:
    """The setup program waits until this ArmLab is gone (its mutex), installs and starts it."""
    subprocess.Popen([str(path), "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/UPDATE=1",
                      f"/MUTEX={one.name}"], cwd=str(path.parent), close_fds=True,
                     creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)


# ------------------------------------------------------------------ the window
def dark_menu(strip) -> None:
    """Paint the native menu bar in the page's colours (web/styles.css). WinForms only has a light
    one. Windows' high contrast themes keep their own colours."""
    from System.Drawing import ColorTranslator, Pen, Rectangle, SolidBrush
    from System.Windows.Forms import SystemInformation, ToolStripProfessionalRenderer
    if SystemInformation.HighContrast:
        return
    colour = ColorTranslator.FromHtml
    bar, drop = SolidBrush(colour("#0b0c0e")), SolidBrush(colour("#1e1f24"))
    hover, line = SolidBrush(colour("#34363d")), Pen(colour("#3a3c43"))
    text = colour("#e2e4e8")

    def fill(_s, e):
        e.Graphics.FillRectangle(drop if e.ToolStrip.IsDropDown else bar, e.AffectedBounds)

    def border(_s, e):
        if e.ToolStrip.IsDropDown:
            e.Graphics.FillRectangle(drop, e.ConnectedArea)     # a light strip under the title
            e.Graphics.DrawRectangle(line, Rectangle(0, 0, e.ToolStrip.Width - 1,
                                                     e.ToolStrip.Height - 1))
        else:
            e.Graphics.FillRectangle(bar, Rectangle(0, e.ToolStrip.Height - 2,
                                                    e.ToolStrip.Width, 2))

    def item(_s, e):
        on = e.Item.Selected or e.Item.Pressed
        base = drop if e.Item.IsOnDropDown else bar
        inset = 2 if e.Item.IsOnDropDown else 0
        e.Graphics.FillRectangle(base, Rectangle(0, 0, e.Item.Width, e.Item.Height))
        if on:
            e.Graphics.FillRectangle(hover, Rectangle(inset, 0, e.Item.Width - 2 * inset,
                                                      e.Item.Height))

    def separator(_s, e):
        y = e.Item.Height // 2
        e.Graphics.FillRectangle(drop, Rectangle(0, 0, e.Item.Width, e.Item.Height))
        e.Graphics.DrawLine(line, 8, y, e.Item.Width - 8, y)

    r = ToolStripProfessionalRenderer()
    r.RenderToolStripBackground += fill
    r.RenderImageMargin += fill
    r.RenderToolStripBorder += border
    r.RenderMenuItemBackground += item
    r.RenderSeparator += separator
    strip.Renderer = r
    for top in strip.Items:
        top.ForeColor = text
        top.DropDown.Renderer = r
        for it in top.DropDownItems:
            it.ForeColor = text


class Native:
    """The real window. ``d``: desktop.window.Desktop, which gets: d.menu_open(bool),
    d.page_failed(dead), d.engine_dead(), d.user_closes() and d.session_ends()."""

    mac = False

    def __init__(self, d):
        self.d = d
        self.strip = None
        self._ending = False
        self._log_off = False           # Windows is asking right now whether it may log off

    @property
    def form(self):
        return self.d.win.native

    def before_window(self) -> None:
        pass

    def hook(self) -> None:
        """On the GUI thread, before the window shows."""
        form = self.form
        form.FormClosing += self._on_form_closing
        form.browser.webview.CoreWebView2InitializationCompleted += self._on_engine
        for c in form.Controls:
            if c.GetType().Name == "MenuStrip":
                self.strip = c
                c.MenuActivate += lambda *_: self.d.menu_open(True)
                c.MenuDeactivate += lambda *_: self.d.menu_open(False)
                for top in c.Items:
                    for it in top.DropDownItems:
                        if "\t" in (it.Text or ""):
                            it.Text, it.ShortcutKeyDisplayString = it.Text.split("\t")
                dark_menu(c)
        form.is_dark_theme = lambda: True        # the title bar too, also when Windows is light
        form.update_title_bar_theme()
        self._watch_log_off(form)
        self._restore_bounds(form)

    def _watch_log_off(self, form) -> None:
        """CloseReason stays "WindowsShutDown" after a log-off that was cancelled, which would
        make a later close skip the question. So look at the window message itself."""
        c = ctypes
        proc_t = c.WINFUNCTYPE(c.c_ssize_t, c.c_void_p, c.c_uint, c.c_size_t, c.c_ssize_t,
                               c.c_size_t, c.c_size_t)
        default = c.windll.comctl32.DefSubclassProc
        default.argtypes = [c.c_void_p, c.c_uint, c.c_size_t, c.c_ssize_t]
        default.restype = c.c_ssize_t

        def proc(hwnd, msg, wp, lp, _id, _ref):
            if msg != 0x0011:            # WM_QUERYENDSESSION
                return default(hwnd, msg, wp, lp)
            self._log_off = True
            try:
                return default(hwnd, msg, wp, lp)
            finally:
                self._log_off = False
        self._proc = proc_t(proc)        # must stay alive as long as the window
        c.windll.comctl32.SetWindowSubclass(c.c_void_p(form.Handle.ToInt64()), self._proc,
                                            c.c_size_t(1), c.c_size_t(0))

    def _on_engine(self, sender, args) -> None:
        if not args.IsSuccess:
            print(f"[desktop] WebView2 failed: {args.InitializationException}")
            threading.Thread(target=self.d.engine_dead, daemon=True).start()
            return
        sender.CoreWebView2.ProcessFailed += self._on_page_failed
        sender.CoreWebView2.PermissionRequested += self._on_permission

    def _on_permission(self, _sender, args) -> None:
        """The webcam card (web/js/webcam.js): allow the camera for ArmLab's own page only, without
        WebView2's prompt (which a pywebview window may not show)."""
        try:
            from Microsoft.Web.WebView2.Core import CoreWebView2PermissionState
            from urllib.parse import urlsplit
            u = urlsplit(str(args.Uri))
            own = u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost") and not u.username
            if str(args.PermissionKind) == "Camera" and own:
                args.State = CoreWebView2PermissionState.Allow
        except Exception as err:          # never break the window over a permission
            print(f"[desktop] camera permission: {err}")

    def _on_page_failed(self, _sender, args) -> None:
        kind = str(args.ProcessFailedKind)
        print(f"[desktop] page process failed: {kind}")
        if kind.startswith(("Render", "Browser")):
            threading.Thread(target=self.d.page_failed, args=(kind.startswith("Browser"),),
                             daemon=True).start()

    def _on_form_closing(self, _sender, args) -> None:
        if self.d.approved:
            args.Cancel = False
        elif self._log_off:              # never hold up a log-off with a question
            self._session_ends()
            args.Cancel = False
        else:
            args.Cancel = True
            self.d.user_closes()

    def _session_ends(self) -> None:
        """Another program can still cancel the log-off, so the server stops in FormClosed."""
        if not self.d.lab.quiet():
            ctypes.windll.user32.ShutdownBlockReasonCreate(
                ctypes.c_void_p(self.form.Handle.ToInt64()),
                ctypes.c_wchar_p("Finishing with the robot arm's motors"))
        self.d.session_ends()
        self.save_bounds()
        if not self._ending:
            self._ending = True
            self.form.FormClosed += lambda *_: self.d.server.stop(20)

    def gui(self, fn):
        """Run fn on the GUI thread and return its result."""
        from System import Action
        form, box = self.form, {}
        if not form.InvokeRequired:
            return fn()

        def go():
            try:
                box["value"] = fn()
            except Exception as e:
                box["error"] = e
        form.Invoke(Action(go))
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def box(self, text: str, ok_cancel: bool) -> bool:
        """GUI thread. A message box that belongs to our window (never hidden behind it)."""
        from System.Windows.Forms import (DialogResult, MessageBox, MessageBoxButtons,
                                          MessageBoxDefaultButton, MessageBoxIcon)
        self.front()
        if ok_cancel:
            return MessageBox.Show(self.form, text, "ArmLab", MessageBoxButtons.OKCancel,
                                   MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2
                                   ) == DialogResult.OK
        MessageBox.Show(self.form, text, "ArmLab", MessageBoxButtons.OK, MessageBoxIcon.Information)
        return True

    def front(self) -> None:
        """GUI thread."""
        from System.Windows.Forms import FormWindowState
        form = self.form
        hwnd = ctypes.c_void_p(form.Handle.ToInt64())
        if form.WindowState == FormWindowState.Minimized:
            ctypes.windll.user32.ShowWindow(hwnd, 9)         # restore
        form.Activate()
        ctypes.windll.user32.SetForegroundWindow(hwnd)

    def reload(self) -> None:
        """GUI thread."""
        self.form.browser.webview.CoreWebView2.Reload()

    @property
    def full(self) -> bool:
        return bool(self.form.is_fullscreen)

    def toggle_full(self) -> None:
        self.d.win.toggle_fullscreen()
        if self.strip is not None:
            self.gui(lambda: setattr(self.strip, "Visible", not self.full))

    def open_path(self, path: Path) -> None:
        os.startfile(path)

    # ---- size and place
    def _restore_bounds(self, form) -> None:
        from System.Drawing import Rectangle
        from System.Windows.Forms import FormStartPosition, FormWindowState, Screen
        try:
            s = json.loads((self.d.data / "window.json").read_text(encoding="utf-8"))
            r = Rectangle(*(int(s[k]) for k in ("x", "y", "w", "h")))
            if r.Width < 400 or r.Height < 300:
                return
            for scr in Screen.AllScreens:       # enough of the title bar must be reachable
                seen = Rectangle.Intersect(scr.WorkingArea, Rectangle(r.X, r.Y, r.Width, 40))
                if seen.Width >= 200 and seen.Height >= 20:
                    form.StartPosition = FormStartPosition.Manual
                    form.Bounds = r
                    break
            if s.get("maximized"):
                form.WindowState = FormWindowState.Maximized
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass

    def save_bounds(self) -> None:
        from System.Windows.Forms import FormWindowState
        form = self.form
        if form.is_fullscreen:
            return
        r = form.Bounds if form.WindowState == FormWindowState.Normal else form.RestoreBounds
        try:
            (self.d.data / "window.json").write_text(json.dumps(
                {"x": r.X, "y": r.Y, "w": r.Width, "h": r.Height,
                 "maximized": form.WindowState == FormWindowState.Maximized}), encoding="utf-8")
        except OSError as e:
            print(f"[desktop] could not save the window size: {e}")
