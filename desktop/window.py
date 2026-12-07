"""The ArmLab window. The only module that touches pywebview / WinForms."""
from __future__ import annotations

import ctypes
import itertools
import json
import os
import threading
import time
import webbrowser
from pathlib import Path

import webview
from webview.menu import Menu, MenuAction, MenuSeparator

from desktop.closing import CloseFlow
from desktop.updater import start_setup
from server import filesio
from server import tricks as tr

GUIDE_URL = "https://github.com/HaiderAli3D/armlab/blob/main/docs/GUIDE.md"
JSON_TYPES = ("ArmLab files (*.json)",)
PAGE_S = 3.0                # a page that does not answer within this is treated as hung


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


class Api:
    """What the page may call (window.pywebview.api). Never takes a file path."""

    def __init__(self, desktop: "Desktop"):
        self._d = desktop

    def ready(self):
        self._d.on_page_ready()

    def answer(self, qid, value):
        self._d.on_answer(qid, value)

    def action(self, name):
        self._d.action(str(name))


class Desktop:
    def __init__(self, server, data: Path, resource: Path, log: Path, one, smoke: Path | None,
                 update_failed: bool = False):
        self.server, self.lab = server, server.lab
        self.data, self.resource, self.log, self.one, self.smoke = data, resource, log, one, smoke
        self.update_failed = update_failed
        self.lab.updater.install = self._install_update
        self.flow = CloseFlow(server, self)
        self.approved = False           # the close flow said yes: let the window go
        self.exit_code = 0
        self.win = None
        self._strip = None
        self._qids = itertools.count(1)
        self._answers: dict[int, list] = {}      # question id -> [event, value]
        self._page = threading.Event()
        self._reloads: list[float] = []
        self._file_job = threading.Lock()
        self._leave = threading.Lock()  # held by the one close() in progress, kept once leaving
        self._holds = 0                 # menus and dialogs that have the keyboard
        self._holds_lock = threading.Lock()
        self._ending = False
        self._log_off = False           # Windows is asking right now whether it may log off

    # ------------------------------------------------------------------ window
    def run(self) -> int:
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
        self.win = webview.create_window(
            "ArmLab", f"http://localhost:{self.server.port}/?desktop=1", js_api=Api(self),
            width=1440, height=900, min_size=(960, 640), background_color="#0b0c0e",
            menu=self._menu())
        self.win.events.before_show += self._hook
        ico = next((p for p in (self.resource / "armlab.ico",
                                self.resource / "installer" / "setup" / "armlab.ico")
                    if p.exists()), None)
        webview.start(self._after_start, gui="edgechromium", private_mode=False,
                      storage_path=str(self.data / "webview"), icon=str(ico) if ico else None)
        return self.exit_code

    def _menu(self):
        # "Title\tShortcut": the shortcut is shown by _hook and handled by web/js/desktop.js
        def item(title, name):
            return MenuAction(title, lambda: self.action(name))
        return [
            Menu("File", [item("Import trick...\tCtrl+O", "import_trick"),
                          item("Export trick...\tCtrl+E", "export_trick"), MenuSeparator(),
                          item("Back up calibration...", "backup_cal"),
                          item("Restore calibration...", "restore_cal"), MenuSeparator(),
                          item("Show data folder", "data_folder"), MenuSeparator(),
                          item("Quit\tCtrl+Q", "quit")]),
            Menu("Arm", [item("Freeze all\tEsc", "freeze")]),
            Menu("View", [item("Full screen\tF11", "fullscreen"),
                          item("Reload page\tF5", "reload")]),
            Menu("Help", [item("Guide (web)", "guide"), item("Keyboard help\tF1", "keys"),
                          MenuSeparator(), item("Check for updates", "update"),
                          item("Show log file", "log"), item("About ArmLab", "about")]),
        ]

    def _hook(self) -> None:
        """On the GUI thread, before the window shows."""
        form = self.win.native
        form.FormClosing += self._on_form_closing
        form.browser.webview.CoreWebView2InitializationCompleted += self._on_engine
        for c in form.Controls:
            if c.GetType().Name == "MenuStrip":
                self._strip = c
                c.MenuActivate += lambda *_: self._menu_open(True)
                c.MenuDeactivate += lambda *_: self._menu_open(False)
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
            threading.Thread(target=self._engine_dead, daemon=True).start()
            return
        sender.CoreWebView2.ProcessFailed += self._on_page_failed

    def gui(self, fn):
        """Run fn on the GUI thread and return its result."""
        from System import Action
        form, box = self.win.native, {}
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

    def native_box(self, text: str, ok_cancel: bool = False) -> bool:
        """A message box that belongs to our window (never hidden behind it)."""
        from System.Windows.Forms import (DialogResult, MessageBox, MessageBoxButtons,
                                          MessageBoxDefaultButton, MessageBoxIcon)

        def go():
            self._front()
            if ok_cancel:
                return MessageBox.Show(self.win.native, text, "ArmLab", MessageBoxButtons.OKCancel,
                                       MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2
                                       ) == DialogResult.OK
            MessageBox.Show(self.win.native, text, "ArmLab", MessageBoxButtons.OK,
                            MessageBoxIcon.Information)
            return True
        self._hold_input()
        try:
            return bool(self.gui(go))
        finally:
            self._release_input()

    def _front(self) -> None:
        from System.Windows.Forms import FormWindowState
        form = self.win.native
        if form.WindowState == FormWindowState.Minimized:
            ctypes.windll.user32.ShowWindow(ctypes.c_void_p(form.Handle.ToInt64()), 9)  # restore
        form.Activate()
        ctypes.windll.user32.SetForegroundWindow(ctypes.c_void_p(form.Handle.ToInt64()))

    # ---- size and place
    def _restore_bounds(self, form) -> None:
        from System.Drawing import Rectangle
        from System.Windows.Forms import FormStartPosition, FormWindowState, Screen
        try:
            s = json.loads((self.data / "window.json").read_text(encoding="utf-8"))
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

    def _save_bounds(self) -> None:
        from System.Windows.Forms import FormWindowState
        form = self.win.native
        if form.is_fullscreen:
            return
        r = form.Bounds if form.WindowState == FormWindowState.Normal else form.RestoreBounds
        try:
            (self.data / "window.json").write_text(json.dumps(
                {"x": r.X, "y": r.Y, "w": r.Width, "h": r.Height,
                 "maximized": form.WindowState == FormWindowState.Maximized}), encoding="utf-8")
        except OSError as e:
            print(f"[desktop] could not save the window size: {e}")

    # ------------------------------------------------------------------ talking to the page
    def js(self, code: str, timeout: float = PAGE_S):
        """Result of a page expression, None when the page does not answer in time.
        (evaluate_js itself waits for ever, so it runs on a thread that can be left behind.)"""
        box = {}

        def go():
            try:
                box["v"] = self.win.evaluate_js(code)
            except Exception as e:
                print(f"[desktop] page: {e}")
        t = threading.Thread(target=go, daemon=True)
        t.start()
        t.join(timeout)
        return box.get("v")

    def page(self, fn: str, *args, timeout: float = PAGE_S):
        a = ", ".join(json.dumps(x) for x in args)
        return self.js(f"window.armlabDesktop ? window.armlabDesktop.{fn}({a}) : null", timeout)

    def question(self, fn: str, *args):
        """Show a page dialog and wait for the answer. None: the page cannot show it (any more)."""
        qid = next(self._qids)
        ev = threading.Event()
        self._answers[qid] = [ev, None]
        try:
            shown = self.page(fn, qid, *args) is True
            while shown and not ev.wait(2.0):
                shown = self.page("isOpen", qid) is True or ev.wait(0.5)
            if not shown:            # a page that was only slow must not show it later
                self.page("dismiss", qid, timeout=0.2)
                return None
            return self._answers[qid][1]
        finally:
            del self._answers[qid]

    def on_answer(self, qid, value) -> None:
        slot = self._answers.get(qid)
        if slot:
            slot[1] = value
            slot[0].set()

    def on_page_ready(self) -> None:
        self._page.set()

    # ------------------------------------------------------------------ safety hooks
    def _menu_open(self, is_open: bool) -> None:
        """A menu takes the keyboard, so the key-up of a held jog key never reaches the page."""
        if is_open:
            self._hold_input()
        else:
            self._release_input()

    def _hold_input(self) -> None:
        """Every hold needs one _release_input(); a menu and the dialog it opens overlap."""
        with self._holds_lock:
            self._holds += 1
            self.lab.jog_block = True
        self.lab.stop_jogs()

    def _release_input(self) -> None:
        """Give the keyboard back once the page has forgotten every held key (in the background:
        a page that is slow or reloading is asked again)."""
        def go():
            while self.page("stopJogs") is not True and self.server.alive:
                time.sleep(1.0)
            with self._holds_lock:
                self._holds -= 1
                self.lab.jog_block = self._holds > 0
        threading.Thread(target=go, name="release-input", daemon=True).start()

    def freeze(self) -> None:
        self.lab.stop_jogs()
        try:
            self.server.call(self.lab.freeze_all(), 10)
        except Exception as e:
            print(f"[desktop] freeze: {e!r}")

    def _on_page_failed(self, _sender, args) -> None:
        kind = str(args.ProcessFailedKind)
        print(f"[desktop] page process failed: {kind}")
        if kind.startswith(("Render", "Browser")):
            threading.Thread(target=self._page_failed, args=(kind,), daemon=True).start()

    def _page_failed(self, kind: str) -> None:
        self.freeze()                # nobody can see or stop the arm now
        now = time.monotonic()
        self._reloads = [t for t in self._reloads if now - t < 60] + [now]
        if kind.startswith("Browser") or len(self._reloads) > 3:
            self._engine_dead()
        else:
            self._reload()

    def _engine_dead(self) -> None:
        self.freeze()
        self.native_box("The ArmLab page stopped working. Moving arms were stopped; an arm that "
                        "was up is still holding.\n\nClose ArmLab and start it again.")

    def _reload(self) -> None:
        self._page.clear()
        self.gui(lambda: self.win.native.browser.webview.CoreWebView2.Reload())

    # ------------------------------------------------------------------ closing
    def _on_form_closing(self, _sender, args) -> None:
        """GUI thread."""
        if self.approved:
            args.Cancel = False
        elif self._log_off:
            self._session_ends()         # never hold up a log-off with a question
            args.Cancel = False
        else:
            args.Cancel = True
            threading.Thread(target=self.close, name="close", daemon=True).start()
        if not args.Cancel:
            self._save_bounds()

    def _session_ends(self) -> None:
        """Windows logs off or shuts down: stop, keep holding, finish motor writes, go. (The
        log-off can still be cancelled by another program, so the server stops in FormClosed.)"""
        self.lab.updater.cancel()
        if not self.lab.quiet():
            ctypes.windll.user32.ShutdownBlockReasonCreate(
                ctypes.c_void_p(self.win.native.Handle.ToInt64()),
                ctypes.c_wchar_p("Finishing with the robot arm's motors"))
            self.freeze()
        if not self._ending:
            self._ending = True
            self.win.native.FormClosed += lambda *_: self.server.stop(20)

    def close(self, purpose: str = "quit", then=None) -> bool:
        """The whole way out, on a worker thread. ``then()`` runs once the server has stopped.
        False: ArmLab stays open."""
        if not self._leave.acquire(blocking=False):
            return False                 # already being asked, or already on the way out
        try:
            going = self.flow.run(purpose)
        except Exception as e:
            print(f"[desktop] closing: {e!r}")
            going = self.quit_anyway()
        if not going:
            self._leave.release()
            return False
        if purpose != "update":
            self.lab.updater.cancel()
        self.page("busy", "Closing ArmLab.", timeout=0.5)
        clean = self.server.stop()
        problems = list(self.lab.exit_problems)
        if not clean:
            problems.append("ArmLab did not finish cleanly. Check the arm before you leave it.")
        if problems:
            self.native_box("\n\n".join(problems))
        self.approved = True
        try:
            if then:
                then()
        except Exception as e:
            print(f"[desktop] after closing: {e!r}")
            self.native_box("The update could not be started. ArmLab closes now; start it again to "
                            "use the version you have. An arm that was holding is still holding.")
        finally:
            self.win.destroy()
        return True

    def _install_update(self, path: Path) -> bool:
        return self.close("update", then=lambda: start_setup(path, self.one.name))

    # ---- CloseFlow's ui
    def ask(self, arms: list[dict], purpose: str) -> str:
        self.gui(self._front)
        self._hold_input()
        try:
            choice = self.question("askClose", arms, purpose)
            if choice is None:
                names = ", ".join(f"Arm {a['pair']}" for a in arms)
                ok = self.native_box(
                    f"{names}: the motors may still be on.\n\nOK: close and leave the arm holding.\n"
                    "Cancel: stay in ArmLab.", ok_cancel=True)
                choice = "keep" if ok else "cancel"
            return choice
        finally:
            self._release_input()

    def busy(self, text: str | None) -> None:
        self.page("busy", text)

    def problem(self, text: str) -> None:
        self.busy(None)
        self.native_box(text)

    def quit_anyway(self) -> bool:
        return self.native_box("ArmLab is still working with the arm's motors.\n\n"
                               "OK: quit anyway.\nCancel: keep waiting.", ok_cancel=True)

    # ------------------------------------------------------------------ menu actions
    def action(self, name: str) -> None:
        fn = getattr(self, f"do_{name}", None)
        if fn is None or (self._leave.locked() and name != "freeze"):
            return

        def go():
            try:
                fn()
            except Exception as e:
                print(f"[desktop] {name}: {e!r}")
                self.toast(str(e) or "That did not work", "error")
        threading.Thread(target=go, name=f"menu-{name}", daemon=True).start()

    def toast(self, text: str, kind: str = "info") -> None:
        if self.page("toast", text, kind) is not True:
            self.native_box(text)

    def do_quit(self):
        self.close()

    def do_freeze(self):
        self.freeze()
        self.page("toast", "All arms frozen", "warn")

    def do_reload(self):
        self.freeze()
        self._reload()

    def do_fullscreen(self):
        self.win.toggle_fullscreen()
        full = bool(self.win.native.is_fullscreen)
        if self._strip is not None:
            self.gui(lambda: setattr(self._strip, "Visible", not full))
        if full:
            self.page("toast", "Press F11 to leave full screen", "info")

    def do_guide(self):
        webbrowser.open(GUIDE_URL)

    def do_keys(self):
        self.page("help")

    def do_log(self):
        os.startfile(self.log)

    def do_data_folder(self):
        os.startfile(self.data)

    def do_about(self):
        self.native_box(f"ArmLab desktop\nVersion {self.lab.updater.version or 'development copy'}"
                        f"\n\nYour calibration and tricks are in:\n{self.data}")

    def do_update(self):
        self.page("checkUpdate")

    # ---- files
    def _dialog(self, save_as: str | None = None) -> Path | None:
        self._hold_input()
        try:
            kind = webview.FileDialog.SAVE if save_as else webview.FileDialog.OPEN
            res = self.win.create_file_dialog(kind, directory=str(Path.home() / "Documents"),
                                              save_filename=save_as or "", file_types=JSON_TYPES)
        finally:
            self._release_input()
        if not res:
            return None
        return Path(res if isinstance(res, str) else res[0])

    def _confirm(self, title: str, text: str, ok: str) -> bool:
        return self.question("choose", title, text, [], ok) == "ok"

    def do_import_trick(self):
        with self._file_job:
            path = self._dialog()
            if path is None:
                return
            t = filesio.read_trick(path)
            t["id"] = tr.free_id(t["id"], self.lab.tricks)
            if any(x["id"] == t["id"] and not x.get("builtin") for x in self.lab.tricks):
                if not self._confirm("Replace this trick?", "You already have a trick called "
                                     f"\"{t['name']}\". Importing replaces it.", "Replace"):
                    return
            self.server.call(self.lab.import_trick(t), 10)

    def do_export_trick(self):
        with self._file_job:
            tricks = self.lab.tricks
            first = self.page("selectedTrick")
            opts = sorted(([t["id"], t["name"]] for t in tricks),
                          key=lambda o: (o[0] != first, o[1].lower()))
            tid = self.question("choose", "Export a trick", "Save a trick as a file, to share it "
                                "or use it on another computer.", opts, "Export")
            t = next((t for t in tricks if t["id"] == tid), None)
            path = self._dialog(f"{t['id']}.json") if t else None
            if path:
                path.write_text(json.dumps({**t, "builtin": False}, indent=2), encoding="utf-8")
                self.toast(f"Saved {path.name}", "ok")

    def _pick_arm(self, title: str, text: str, ok: str) -> tuple[str, str] | None:
        opts = [[f"{p}:{w}", f"Arm {p}, {w}"] for p, w in self.lab.calibratable()]
        if not opts:
            raise ValueError("Plug in an arm and switch its power on first")
        got = self.question("choose", title, text, opts, ok)
        return tuple(got.split(":")) if got and ":" in got else None

    def do_backup_cal(self):
        with self._file_job:
            arm = self._pick_arm("Back up calibration", "Save an arm's calibration as a file. It "
                                 "can only be restored to that same arm.", "Back up")
            if not arm:
                return
            data = self.server.call(self.lab.calibration_backup(*arm), 30)
            path = self._dialog(f"armlab-calibration-{arm[1]}-{data['created']}.json")
            if path:
                path.write_text(json.dumps(data, indent=2), encoding="utf-8")
                self.toast(f"Saved {path.name}", "ok")

    def do_restore_cal(self):
        with self._file_job:
            arm = self._pick_arm("Restore calibration", "The present values are backed up first.",
                                 "Choose file")
            path = self._dialog() if arm else None
            if path is None:
                return
            data = filesio.read_calibration_backup(path, self.lab.board_serial(*arm))
            if self._confirm("Support the arm now", f"Arm {arm[0]} ({arm[1]}) goes limp and may "
                             f"drop while it gets the calibration from {path.name}. Hold it or "
                             "rest it on the table first.", "Restore"):
                self.server.call(self.lab.restore_calibration(*arm, data), 60)

    # ------------------------------------------------------------------ background
    def _after_start(self) -> None:
        threading.Thread(target=self._show_loop, daemon=True).start()
        if self.smoke:
            self._smoke_test()
        elif self.update_failed:
            self._page.wait(30)
            self.native_box("ArmLab could not be updated. This is still the version you had.\n\n"
                            "Try again later, or download ArmLab-Setup and run it.")

    def _show_loop(self) -> None:
        while True:
            self.one.wait_show()             # ArmLab was started a second time
            try:
                self.gui(self._front)
            except Exception as e:
                print(f"[desktop] show: {e!r}")

    def _smoke_test(self) -> None:
        """The packaged app works: page, websocket and simulated arms, and a clean close."""
        res = {"ok": False}
        try:
            if not self._page.wait(60):
                raise RuntimeError("the page did not become ready")
            end = time.monotonic() + 30
            while time.monotonic() < end and not (
                    self.lab.clients and self.lab.quiet() and self.page("ping") is True
                    and all(p.arm.state == "RELAXED" for p in self.lab.pairs.values())):
                time.sleep(0.2)
            res.update(clients=len(self.lab.clients), ping=self.page("ping"),
                       arms=[p.arm.state for p in self.lab.pairs.values()],
                       tricks=len(self.lab.tricks),
                       canvas=self.js("document.querySelectorAll('canvas').length"))
            if not (res["ping"] is True and res["clients"] and res["tricks"] and res["canvas"]):
                raise RuntimeError("the page did not connect")
            if res["arms"] != ["RELAXED", "RELAXED"]:
                raise RuntimeError("the simulated arms did not connect")
            res["ok"] = self.close(then=lambda: res.update(stopped=not self.server.alive))
        except Exception as e:
            res["error"] = repr(e)
        res["ok"] = bool(res["ok"] and res.get("stopped"))
        self.smoke.write_text(json.dumps(res, indent=1), encoding="utf-8")
        self.exit_code = 0 if res["ok"] else 1
        os._exit(self.exit_code)
