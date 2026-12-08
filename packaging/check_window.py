"""Drive the real desktop window through the cases that matter for safety, with simulated arms.

    python packaging/check_window.py [logoff]        (Windows or Mac; opens a window for ~1 minute)

Uses its own temporary data folder and sends messages only to its own window. Run by the build
workflow, because nobody has every kind of computer at hand.
"""
import json
import os
import shutil
import signal
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))
MODE = sys.argv[1] if len(sys.argv) > 1 else ""
DATA = Path(tempfile.mkdtemp(prefix="armlab-check-")).resolve()
os.environ["ARMLAB_DATA_DIR"] = str(DATA)
sys.argv = ["armlab", "--sim", "--sim-arms", "all"]
MAC = sys.platform == "darwin"

from desktop import main as M  # noqa: E402
from desktop import window as W  # noqa: E402

OUT, RESULTS, DONE = sys.stdout, [], threading.Event()


def check(name, ok, extra=""):
    RESULTS.append(bool(ok))
    OUT.write(f"{'PASS' if ok else 'FAIL'}  {name}  {str(extra)[:300]}\n")
    OUT.flush()


def wait(cond, secs=10.0):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


# ------------------------------------------------------------------ what differs per system
def click_x(d):
    if MAC:
        from PyObjCTools import AppHelper
        AppHelper.callAfter(lambda: d.win.native.performClose_(None))
    else:
        import ctypes
        ctypes.windll.user32.PostMessageW(
            ctypes.c_void_p(d.win.native.Handle.ToInt64()), 0x10, 0, 0)


def quit_command(d):
    """Cmd+Q / the Dock menu on a Mac; Windows has only the window."""
    if MAC:
        import AppKit
        from PyObjCTools import AppHelper
        AppHelper.callAfter(lambda: AppKit.NSApp.terminate_(None))
    else:
        click_x(d)


def crash_page(d):
    if MAC:
        os.kill(d.gui(lambda: d.native._view().webview._webProcessIdentifier()), signal.SIGKILL)
    else:
        d.gui(lambda: d.win.native.browser.webview.CoreWebView2.CallDevToolsProtocolMethodAsync(
            "Page.crash", "{}"))


def log_off(d, arm):
    if MAC:
        d.native._log_off = lambda: True          # the Apple event of a real log-out
        check("log-off is allowed without a question", d.gui(d.native._on_closing) is True)
        check("server stopped, arm still holding",
              not d.server.alive and arm.state == "HOLDING" and arm.maybe_powered)
    else:
        import ctypes
        res, u = ctypes.c_size_t(), ctypes.windll.user32
        hwnd = ctypes.c_void_p(d.win.native.Handle.ToInt64())

        def send(msg, wp):
            u.SendMessageTimeoutW(hwnd, msg, wp, 0, 2, 30000, ctypes.byref(res))
            return res.value
        check("log-off is allowed without a question", send(0x11, 0) == 1 and not d.flow.running)
        send(0x16, 0)                             # cancelled by another program
        check("still works after a cancelled log-off", d.server.alive and arm.state == "HOLDING")
        click_x(d)
        check("and asks again", wait(lambda: d.flow.running and d._answers))
        d.page("dismiss", next(iter(d._answers), 0))
        d.native_box = lambda text, ok_cancel=False: False
        wait(lambda: not d.flow.running)
        send(0x11, 0)
        send(0x16, 1)
        check("server stopped, arm still holding", not d.server.alive and arm.maybe_powered)


# The Maths tab is the page that leans most on the browser engine (equations, container queries), and
# WKWebView and WebView2 differ there: what its instruments show, as JSON.
MATHS_JS = r"""(() => {
  const q = (s) => [...document.querySelectorAll(s)].filter((e) => e.getClientRects().length);
  const box = (s) => q(s).map((e) => { const b = e.getBoundingClientRect(); return [b.left, b.top, b.right, b.bottom].map(Math.round); });
  const text = q('.m-mth, .rail').map((e) => e.innerText).join(' ');
  return JSON.stringify({
    dials: q('.m-mth-dial').length, motors: q('.jc-mth').length, instruments: q('.m-mth-mod').length,
    equations: q('.m-mth-head math').map((e) => Math.round(e.getBoundingClientRect().width)),
    tip: q('.m-mth-mid').map((e) => e.textContent.replace('−', '-')), watts: q('.m-mth-dialv b')[0]?.textContent,
    bad: (text.match(/NaN|undefined|Infinity/) || [''])[0], ik: q('.is-ik .m-mth-line')[0]?.textContent,
    deck: box('.m-mth-deck > *'), left: box('.m-mth-left')[0], rail: box('.inspector')[0],
    size: [innerWidth, innerHeight], toasts: document.getElementById('toasts').innerText,
  });
})()"""


def check_maths(d, gl):
    def look():
        return json.loads(d.js(MATHS_JS) or "{}")
    d.js("window.armlab.ui.selectTab('maths')")
    wait(lambda: (look().get("watts") or "--") != "--", 10)
    time.sleep(1)                 # the panels slide to their new places
    m = look()
    number = [x.replace(".", "", 1).lstrip("-").isdigit()
              for x in m.get("tip", [])]
    check("maths: every instrument is there", m.get("dials") == 4 and m.get("motors") == 6
          and m.get("instruments") == 8, m)
    # any message is a failure, except the one a computer without WebGL gets when the page opens
    expected = [""] if gl else ["", "3D view unavailable on this computer"]
    check("maths: live numbers", len(number) == 3 and all(number) and m["watts"] != "--"
          and not m["bad"] and m["toasts"].strip() in expected, m["toasts"] or m)
    check("maths: equations are drawn", len(m["equations"]) >= 3 and min(m["equations"]) > 30,
          m["equations"])
    deck = m["deck"]          # side by side along the bottom, between the sidebar and the motors
    check("maths: laid out as a console", len(deck) == 4 and len({b[1] for b in deck}) == 1
          and all(x[2] <= y[0] + 1 for x, y in zip(deck, deck[1:]))
          and m["left"][3] <= deck[0][1] and m["left"][2] < m["rail"][0], m)
    if gl:
        d.js("document.querySelector('.m-mth-btns button').click()")
        check("maths: a test target is solved", wait(
            lambda: (look().get("ik") or "").startswith(("Found", "Ran out")), 10), look().get("ik"))
    d.js("window.armlab.ui.selectTab('drive')")


# ------------------------------------------------------------------ the scenario
def scenario(d):
    lab = d.lab
    a, b = lab.pairs["A"].arm, lab.pairs["B"].arm

    def box():
        return d.js("document.querySelector('.desktop-box')?.innerText || ''") or ""

    def click(text):
        d.js("[...document.querySelectorAll('.desktop-box button')]"
             f".find(b => b.textContent.includes({json.dumps(text)}))?.click()")

    def key(k, kind="keydown"):
        d.js(f"document.activeElement.dispatchEvent(new KeyboardEvent('{kind}',"
             f"{{key: {json.dumps(k)}, bubbles: true, cancelable: true}}))")

    def asks():
        return wait(lambda: "still holding" in box())
    try:
        check("page ready", d._page.wait(60))
        check("arms connected", wait(lambda: a.state == b.state == "RELAXED" and lab.quiet(), 20))
        info = json.loads(d.js(
            "JSON.stringify({gl: " + W.WEBGL_JS + ","
            " pad: 'getGamepads' in navigator, audio: 'AudioContext' in window,"
            " canvas: document.querySelectorAll('canvas').length})") or "{}")
        check("gamepad and sound available", info.get("pad") and info.get("audio"), info)
        check("3D view" if info.get("gl") else "no 3D view: this computer has no WebGL",
              bool(info.get("canvas")) == bool(info.get("gl")), info)
        check_maths(d, info.get("gl"))
        d.js("document.getElementById('updateCheck').click()")
        check("Check for updates answers", wait(
            lambda: "development copy" in (d.js("document.getElementById('toasts').innerText") or "")))

        a.arm()
        if MODE == "logoff":
            log_off(d, a)
            return
        key("q")
        check("a held key jogs", wait(lambda: any(a.jog_vel), 4))
        if MAC:
            key("Meta")
            check("Cmd ends a jog", wait(lambda: not any(a.jog_vel), 2))
            key("q", "keyup")
            key("q")
            wait(lambda: any(a.jog_vel), 4)
        d.gui(lambda: menu(d, True))
        time.sleep(0.5)
        check("an open menu stops a held jog", lab.jog_block and not any(a.jog_vel))
        d._hold_input()
        d.gui(lambda: menu(d, False))
        time.sleep(1)
        check("a dialog opened from it keeps jogs blocked", lab.jog_block)
        d._release_input()
        check("then jogs are possible again, and off", wait(lambda: not lab.jog_block)
              and not any(a.jog_vel))

        click_x(d)
        check("closing asks while an arm holds", asks())
        check("Cancel has the focus", d.js("document.activeElement.textContent") == "Cancel")
        click_x(d)
        time.sleep(0.5)
        check("only one question", d.js("document.querySelectorAll('.desktop-box').length") == 1)
        key("Escape")
        check("Esc stays", wait(lambda: not d._leave.locked()) and a.state == "HOLDING"
              and not lab.closing)
        quit_command(d)
        check("the quit command asks too", asks())

        texts, real_box = [], d.native_box
        d.native_box = lambda text, ok_cancel=False: (texts.append(text), False)[1]
        d._reload()
        check("page gone during the question: native box", wait(
            lambda: texts and not d._leave.locked(), 25), texts[:1])
        d._page.wait(30)

        class Client:
            pair, jogging, arm_fail_at = "A", False, -1e9

            def send(self, msg, droppable=False):
                pass
        d.server.call(lab._handle(Client(), {"cmd": "idle_start"}), 10)
        check("an animation plays", a.state == "PLAYING")
        d._page.clear()
        crash_page(d)
        check("a crashed page stops the arm", wait(lambda: a.state == "HOLDING"), a.state)
        check("and comes back by itself", d._page.wait(40) and wait(
            lambda: d.page("ping") is True, 20))
        check("without a message", len(texts) == 1, texts[1:])
        d.native_box = real_box

        d.do_fullscreen()
        check("full screen", wait(lambda: d.gui(lambda: d.native.full), 10))
        time.sleep(8 if MAC else 1.5)         # macOS ignores the way back during the animation
        d.do_fullscreen()
        check("and back", wait(lambda: not d.gui(lambda: d.native.full), 20))
        time.sleep(1.5)

        f = DATA / "file.json"
        d._dialog = lambda save_as=None: f
        d.action("export_trick")
        wait(lambda: "Export a trick" in box())
        click("Export")
        check("export a trick", wait(f.exists))
        time.sleep(0.3)
        t = json.loads(f.read_text(encoding="utf-8"))
        f.write_text(json.dumps({**t, "id": "mine", "name": "Mine"}), encoding="utf-8")
        d.action("import_trick")
        check("import a trick", wait(lambda: any(x["id"] == "mine" for x in lab.tricks)))
        d.action("backup_cal")
        wait(lambda: "Back up calibration" in box())
        click("Back up")
        check("back up calibration", wait(lambda: "calibration" in f.read_text(encoding="utf-8")))
        time.sleep(0.3)
        d.action("restore_cal")
        wait(lambda: "Restore calibration" in box())
        click("Choose file")
        check("restoring warns first", wait(lambda: "Support the arm" in box()))
        click("Restore")
        check("restore calibration", wait(lambda: a.state == "RELAXED" and not lab._inflight))

        name = "-" + M.hashlib.sha1(str(DATA).lower().encode()).hexdigest()[:8]
        check("a second start is noticed", not M.native.OneInstance(DATA, name).first)

        a.arm()
        click_x(d)
        asks()
        click("Relax and quit")
        check("relax and quit", wait(lambda: d.approved, 20) and a.state == "RELAXED"
              and not d.server.alive, a.state)
    except Exception:
        check("scenario", False, traceback.format_exc()[-300:])
        traceback.print_exc(file=OUT)
    finally:
        DONE.set()
        threading.Thread(target=end, args=(d,), daemon=True).start()


def menu(d, is_open):
    """The notification the system sends when a menu opens or closes."""
    if MAC:
        import AppKit
        import Foundation
        Foundation.NSNotificationCenter.defaultCenter().postNotificationName_object_(
            AppKit.NSMenuDidBeginTrackingNotification if is_open
            else AppKit.NSMenuDidEndTrackingNotification, AppKit.NSApp.mainMenu())
    else:
        d.menu_open(is_open)


def finish(code):
    OUT.write((DATA / "logs" / "armlab.log").read_text(encoding="utf-8")[-3000:])
    OUT.write(f"\n{sum(RESULTS)} of {len(RESULTS)} passed\n")
    OUT.flush()
    sys.stdout.close()
    shutil.rmtree(DATA, ignore_errors=True)
    os._exit(code)


def end(d):
    if MODE == "logoff" and MAC:          # a real log-out would end the process here
        finish(0 if all(RESULTS) else 1)
    if not d.approved and all(RESULTS) and MODE != "logoff":
        check("window closed", False)
    time.sleep(15)
    check("window went away", False)
    finish(1)


W.Desktop._after_start = scenario
threading.Timer(300, lambda: (check("finished in time", False), finish(1))).start()
M.main()
check("scenario finished", DONE.wait(20))
check("window size remembered", (DATA / "window.json").exists() or (MODE == "logoff" and MAC))
finish(0 if RESULTS and all(RESULTS) else 1)
