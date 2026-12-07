"""What happens when ArmLab is closed (no GUI code here, so it can be tested).

Motors keep holding after the program ends, so closing while an arm is up is a decision the
user makes: keep holding, relax, or stay. Every way out (X, Alt+F4, Quit, an update) comes
through CloseFlow.run(), on a worker thread.
"""
from __future__ import annotations

import threading

SETTLE_S = 30.0


class CloseFlow:
    """``server``: server.runner.ServerHandle. ``ui`` shows things:
    ask(arms, purpose) -> "keep" | "relax" | "cancel";  busy(text | None);  problem(text);
    quit_anyway() -> bool (motor writes still running after SETTLE_S)."""

    def __init__(self, server, ui, settle_s: float = SETTLE_S):
        self.server = server
        self.lab = server.lab
        self.ui = ui
        self.settle_s = settle_s
        self._lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self._lock.locked()

    def run(self, purpose: str = "quit") -> bool:
        """True: the arms are dealt with, stop the server and go. False: stay open (cancelled,
        or another close is already being asked about)."""
        if not self._lock.acquire(blocking=False):
            return False
        ok = False
        try:
            if not self.server.alive:
                return True                      # nothing left that could talk to an arm
            ok = self._run(purpose)
            return ok
        finally:
            try:
                if not ok and self.server.alive:
                    self.server.call(self.lab.cancel_close(), 10)
                    self.ui.busy(None)
            finally:
                self._lock.release()

    def _run(self, purpose: str) -> bool:
        was_quiet = self.lab.quiet()
        self.server.call(self.lab.begin_close(), 30)
        if was_quiet and self.server.call(self.lab.settle(1.0), 30) and not self.lab.close_arms():
            return True                          # nothing to finish or ask, and nothing slipped in
        while True:
            self.ui.busy("Finishing. Don't unplug the arm.")
            while not self.server.call(self.lab.settle(self.settle_s), self.settle_s + 30):
                if self.ui.quit_anyway():
                    return True
            arms = self.lab.close_arms()
            if not arms:
                return True
            self.ui.busy(None)
            choice = self.ui.ask(arms, purpose)
            if choice not in ("keep", "relax"):
                return False
            if self.lab.close_arms() != arms:
                continue                         # an arm changed while the question was open
            if choice == "keep":
                return True
            self.ui.busy("Relaxing the arm.")
            failed = self.server.call(self.lab.relax_for_close(), 30)
            if failed:
                self.ui.problem("ArmLab stayed open because an arm did not relax. Support it by "
                                "hand and unplug its power.\n\n" + "\n".join(failed))
                return False
            if not any(a["status"] == "holding" for a in self.lab.close_arms()):
                return True
