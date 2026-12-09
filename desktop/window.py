"""The ArmLab window (pywebview), the same on Windows and Mac. What differs is in native_win.py
and native_mac.py."""
from __future__ import annotations

import itertools
import json
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path

import webview
from webview.menu import Menu, MenuAction, MenuSeparator

from desktop.closing import CloseFlow
from server import filesio
from server import tricks as tr

if sys.platform == "darwin":
    from desktop import native_mac as native
else:
    from desktop import native_win as native

GUIDE_URL = "https://github.com/HaiderAli3D/armlab/blob/main/docs/GUIDE.md"
JSON_TYPES = ("ArmLab files (*.json)",)
PAGE_S = 3.0                # a page that does not answer within this is treated as hung

# a computer without a usable graphics card gives a context that is lost from the start
WEBGL_JS = """(() => { const g = document.createElement('canvas').getContext('webgl2');
  return !!g && !g.isContextLost(); })()"""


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
        self.native = native.Native(self)
        self.gui = self.native.gui
        self._qids = itertools.count(1)
        self._answers: dict[int, list] = {}      # question id -> [event, value]
        self._page = threading.Event()
        self._reloads: list[float] = []
        self._file_job = threading.Lock()
        self._leave = threading.Lock()  # held by the one close() in progress, kept once leaving
        self._holds = 0                 # menus and dialogs that have the keyboard
        self._holds_lock = threading.Lock()

    # ------------------------------------------------------------------ window
    def run(self) -> int:
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
        self.native.before_window()
        self.win = webview.create_window(
            "ArmLab", f"http://localhost:{self.server.port}/?desktop=1", js_api=Api(self),
            width=1440, height=900, min_size=(960, 640), background_color="#0b0c0e",
            menu=self._menu())
        self.win.events.before_show += self.native.hook
        ico = next((p for p in (self.resource / "armlab.ico",
                                self.resource / "installer" / "setup" / "armlab.ico")
                    if p.exists()), None)
        if self.native.mac:
            ico = None               # the app bundle has its own
        webview.start(self._after_start, gui=native.GUI, private_mode=False,
                      storage_path=str(self.data / "webview"), icon=str(ico) if ico else None)
        return self.exit_code

    def _menu(self):
        # "Title\tShortcut": shown by the native part, handled by web/js/desktop.js
        mac = self.native.mac
        ctrl = "Cmd+" if mac else "Ctrl+"

        def item(title, name):
            return MenuAction(title, lambda: self.action(name))
        reload_page = item(f"Reload page\t{ctrl}R" if mac else "Reload page\tF5", "reload")
        file = [item(f"Import trick...\t{ctrl}O", "import_trick"),
                item(f"Export trick...\t{ctrl}E", "export_trick"), MenuSeparator(),
                item("Back up calibration...", "backup_cal"),
                item("Restore calibration...", "restore_cal"), MenuSeparator(),
                item("Show data folder", "data_folder")]
        arm = [item("Freeze all" if mac else "Freeze all\tEsc", "freeze")]
        help_ = [item("Guide (web)", "guide"),
                 item("Keyboard help" if mac else "Keyboard help\tF1", "keys"), MenuSeparator(),
                 item("Check for updates", "update"), item("Show log file", "log"),
                 item("About ArmLab", "about")]
        if mac:          # macOS brings Quit and a View menu with full screen itself
            return [Menu("File", file), Menu("Arm", [*arm, MenuSeparator(), reload_page]),
                    Menu("Help", help_)]
        return [Menu("File", [*file, MenuSeparator(), item("Quit\tCtrl+Q", "quit")]),
                Menu("Arm", arm),
                Menu("View", [item("Full screen\tF11", "fullscreen"), reload_page]),
                Menu("Help", help_)]

    def native_box(self, text: str, ok_cancel: bool = False) -> bool:
        self._hold_input()
        try:
            return bool(self.gui(lambda: self.native.box(text, ok_cancel)))
        finally:
            self._release_input()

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
    def menu_open(self, is_open: bool) -> None:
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

    def page_failed(self, dead: bool) -> None:
        """On a worker thread: the page's process ended (``dead``: the whole web engine)."""
        self.freeze()                # nobody can see or stop the arm now
        now = time.monotonic()
        self._reloads = [t for t in self._reloads if now - t < 60] + [now]
        if dead or len(self._reloads) > 3:
            self.engine_dead()
        else:
            self._reload()

    def engine_dead(self) -> None:
        self.freeze()
        self.native_box("The ArmLab page stopped working. Moving arms were stopped; an arm that "
                        "was up is still holding.\n\nClose ArmLab and start it again.")

    def _reload(self) -> None:
        self._page.clear()
        self.gui(self.native.reload)

    # ------------------------------------------------------------------ closing
    def user_closes(self) -> None:
        """GUI thread: the window was told to close; it stays until close() has approved."""
        threading.Thread(target=self.close, name="close", daemon=True).start()

    def session_ends(self) -> None:
        """GUI thread: log-off or shut down. Stop, keep holding, ask nothing."""
        self.lab.updater.cancel()
        if not self.lab.quiet():
            self.freeze()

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
            self.gui(self.native.save_bounds)
        except Exception as e:
            print(f"[desktop] window size: {e!r}")
        try:
            if then:
                then()
        except Exception as e:
            print(f"[desktop] after closing: {e!r}")
            self.native_box("The update could not be started. ArmLab closes now; start it again to "
                            "use the version you have. An arm that was holding is still holding.")
        finally:
            self.win.destroy()
            # everything is done: an event loop that does not notice must not keep ArmLab (and an
            # update that waits for it) hanging
            t = threading.Timer(10.0, self._force_exit)
            t.daemon = True
            t.start()
        return True

    def _force_exit(self) -> None:
        if self.server.alive:            # it was not done in time: motor writes come first
            self.server.stop()
        print("[desktop] had to end the window loop")
        os._exit(self.exit_code)

    def _install_update(self, path: Path) -> bool:
        ready = native.prepare_update(path)
        return self.close("update", then=lambda: native.start_update(ready, self.one))

    # ---- CloseFlow's ui
    def ask(self, arms: list[dict], purpose: str) -> str:
        self.gui(self.native.front)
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
        full = not self.native.full
        self.native.toggle_full()
        if full and not self.native.mac:
            self.page("toast", "Press F11 to leave full screen", "info")

    def do_guide(self):
        webbrowser.open(GUIDE_URL)

    def do_keys(self):
        self.page("help")

    def do_log(self):
        self.native.open_path(self.log)

    def do_data_folder(self):
        self.native.open_path(self.data)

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
            old = next((x for x in self.lab.tricks if x["id"] == t["id"] and not x.get("builtin")), None)
            if old:              # (it may have been renamed since)
                if not self._confirm("Replace this trick?", "You already have this trick, called "
                                     f"\"{old['name']}\". Importing replaces it.", "Replace"):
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
                tr.write_trick(path, {**self.lab.full_trick(t), "builtin": False})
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
        threading.Thread(target=self._log_3d, daemon=True).start()
        if self.smoke:
            self._smoke_test()
        elif self.update_failed:
            self._page.wait(30)
            self.native_box("ArmLab could not be updated. This is still the version you had.\n\n"
                            "Try again later, or download the new version yourself.")

    def _log_3d(self) -> None:
        self._page.wait()
        err = self.page("twinError")
        if err:
            print(f"[desktop] no 3D view: {err}")

    def _show_loop(self) -> None:
        while True:
            self.one.wait_show()             # ArmLab was started a second time
            try:
                self.gui(self.native.front)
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
            # The window's page must send Origin, or ArmLab would take it for a script ("Scripts")
            # (a copy: the server's loop adds and removes clients meanwhile)
            res.update(page_is_script=any(getattr(c, "script", False) for c in list(self.lab.clients)))
            if res["page_is_script"]:
                raise RuntimeError("the page's websocket has no Origin header: it counts as a script")
            res.update(clients=len(self.lab.clients), ping=self.page("ping"),
                       arms=[p.arm.state for p in self.lab.pairs.values()],
                       tricks=len(self.lab.tricks),
                       canvas=self.js("document.querySelectorAll('canvas').length"),
                       webgl=self.js(WEBGL_JS), no_3d=self.page("twinError"))
            # a computer without WebGL (some build machines) runs ArmLab without the 3D view
            if not (res["ping"] is True and res["clients"] and res["tricks"]
                    and (res["canvas"] or res["webgl"] is False)):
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
