"""The runner's pieces wired together: one sandbox, the factories, the conversations and the builds."""

import fcntl
import threading
from collections.abc import Callable
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import TextIO

from . import files, server
from .builds import Builds
from .conversations import Conversations
from .factories import Factories, Factory
from .log import log
from .sandbox import Sandbox
from .settings import Settings


class RunnerBusy(RuntimeError):
    """Another runner already uses this data folder."""


class Runner:
    """Factories served over HTTP, owning one data folder while started.

    Its conversations remove folders with remove, builds_type keeps its builds, and its sandbox reads each proxy's
    output in a thread of reader_type.
    """

    def __init__(
        self,
        settings: Settings,
        remove: Callable[[Path], None] = files.remove,
        builds_type: type[Builds] = Builds,
        reader_type: type[threading.Thread] = threading.Thread,
    ):
        self.settings = settings
        self.sandbox = Sandbox(settings.owner, settings.proxy_removal_seconds, reader_type)
        default = None if settings.image is None else Factory(settings.image, settings.miner_hotkey)
        self.factories = Factories(self.sandbox, default)
        self.conversations = Conversations(
            settings.data / "conversations", self.sandbox, self.factories, settings.turn_seconds, remove
        )
        self.builds = builds_type(settings.data / "builds", self.sandbox, self.factories, settings)
        self._lock: TextIO | None = None

    def start(self) -> None:
        """Take the data folder, start the proxy, get the default image ready, then read earlier builds back.

        The lock comes first: preparing removes this owner's containers, which must never be another
        live runner's.

        Raises:
            RunnerBusy: Another runner uses the data folder; nothing was touched.
            DockerError: Docker cannot do what the runner needs.
        """
        self._take_lock()
        try:
            self.sandbox.start()
            prepared = self.factories.start()
            self.builds.load()
        except BaseException:
            self.stop()
            raise
        stocks = self.sandbox.stocks
        if prepared is None:
            log("runner_started", image=None, stocks=stocks)
        else:
            log(
                "runner_started",
                image=self.settings.image,
                image_id=prepared.image_id,
                interviews=prepared.interviews,
                changes=prepared.changes,
                stocks=stocks,
            )

    def stop(self) -> None:
        """Stop the turns and builds, remove this runner's containers and free the data folder. A step that
        fails is logged and the others still run. Does nothing without the lock."""
        if self._lock is None:
            return
        steps = (
            ("turns", self.conversations.stop),
            ("builds", self.builds.stop),
            ("factories", self.factories.stop),
            ("sandbox", self.sandbox.stop),
        )
        for name, step in steps:
            try:
                step()
            except Exception as error:  # noqa: BLE001 - shutting down goes on whatever one step left
                log("stop_failed", step=name, error=str(error))
        self._lock.close()
        self._lock = None
        log("runner_stopped")

    def serve(self, host: str, port: int) -> ThreadingHTTPServer:
        """Bind the HTTP API to host and port; the caller runs serve_forever()."""
        return server.serve(self.factories, self.conversations, self.builds, host, port)

    def _take_lock(self) -> None:
        self.settings.data.mkdir(parents=True, exist_ok=True)
        handle = (self.settings.data / "runner.lock").open("a")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            raise RunnerBusy(f"another runner already uses {self.settings.data}") from None
        self._lock = handle
