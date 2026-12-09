"""Run the ArmLab server on a background thread (the desktop app's window owns the main one)."""
from __future__ import annotations

import asyncio
import socket
import threading
import time


def bind(ports, host: str = "127.0.0.1") -> socket.socket:
    """A socket on the first free port. Done before the server starts: starting opens the arms,
    which a second copy must never do."""
    err: OSError | None = None
    for port in ports:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:       # Mac, Linux: a port we used a moment ago is free again (one in use is not)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            s.listen(128)
            return s
        except OSError as e:
            s.close()
            err = e
    raise err or OSError("no port given")


class ServerHandle:
    def __init__(self, app, lab, sock: socket.socket):
        import uvicorn
        self.lab = lab
        self.port = sock.getsockname()[1]
        self.error: BaseException | None = None
        self._sock = sock
        # Without a limit uvicorn waits for open pages before lab.shutdown() stops the arms.
        self._server = uvicorn.Server(uvicorn.Config(app, log_level="warning", log_config=None,
                                                     timeout_graceful_shutdown=3))
        lab.http_server = self._server       # it writes ~/.armlab/server.json once this listens
        self._thread = threading.Thread(target=self._run, name="armlab-server", daemon=True)

    def _run(self) -> None:
        try:
            self._server.run(sockets=[self._sock])
        except BaseException as e:      # uvicorn exits with SystemExit when startup fails
            self.error = e
            print(f"[armlab] server stopped: {e!r}")

    def start(self, timeout: float = 20.0) -> None:
        self._thread.start()
        end = time.monotonic() + timeout
        while not self._server.started:
            if not self._thread.is_alive() or time.monotonic() > end:
                raise RuntimeError(f"the ArmLab server did not start ({self.error!r})")
            time.sleep(0.02)

    @property
    def alive(self) -> bool:
        return self._thread.is_alive()

    def call(self, coro, timeout: float | None = None):
        """Run a coroutine on the server's loop from another thread and return its result."""
        if not self.alive or self.lab.loop is None:
            coro.close()
            raise RuntimeError("the ArmLab server is not running")
        return asyncio.run_coroutine_threadsafe(coro, self.lab.loop).result(timeout)

    def stop(self, timeout: float = 45.0) -> bool:
        """Clean stop: arms frozen, an unfinished calibration undone, ports closed. True when it
        finished in time. Long on purpose: a calibration restore may take 10 s per arm."""
        self._server.should_exit = True
        self._thread.join(timeout)
        return not self._thread.is_alive()
