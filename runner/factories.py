"""Factories: which image a call runs, and the images got ready since the runner started, one attempt per image
at a time in the background."""

import re
import threading
import time
from dataclasses import dataclass, field
from typing import cast

from .log import log
from .sandbox import Prepared, Sandbox

# The validator's ImageReference (validator/src/validator/records.py): a ghcr.io image pinned by its digest.
IMAGE_REFERENCE = re.compile(
    r"^ghcr\.io/[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)+@sha256:[0-9a-f]{64}\Z"
)
IMAGE_REFERENCE_LENGTH = 1024
FACTORY_ERROR = "factory must be an object with a ghcr.io image pinned by sha256 digest"
IMAGE_ERROR = "image must be a ghcr.io reference pinned by sha256 digest"
NO_DEFAULT_ERROR = "no factory named and the runner has no default"
# How often a caller waiting for an image checks its deadline and its stop.
WAIT_SECONDS = 0.1


class BadFactory(ValueError):
    """A request's factory is malformed."""


class NotPrepared(Exception):
    """The image could not be got ready; the message says why."""


def image_reference(value: object) -> str | None:
    """value when it is an image reference a request may name, otherwise None."""
    if not isinstance(value, str) or len(value) > IMAGE_REFERENCE_LENGTH or not IMAGE_REFERENCE.match(value):
        return None
    return value


@dataclass(frozen=True)
class Factory:
    """An image to run, and the miner whose factory it is, when known."""

    image: str
    miner_hotkey: str | None = None

    def view(self) -> dict[str, object]:
        """The factory as a build's status shows it."""
        return {"miner_hotkey": self.miner_hotkey, "image": self.image}


def named_factory(body: object) -> Factory | None:
    """The factory a turn's or a build's body names, or None when it names none.

    Raises:
        BadFactory: The body's factory is malformed.
    """
    if not isinstance(body, dict) or "factory" not in body:
        return None
    value = cast(dict[str, object], body)["factory"]
    if not isinstance(value, dict):
        raise BadFactory(FACTORY_ERROR)
    fields = cast(dict[str, object], value)
    image, hotkey = image_reference(fields.get("image")), fields.get("miner_hotkey")
    if image is None or (hotkey is not None and not isinstance(hotkey, str)):
        raise BadFactory(FACTORY_ERROR)
    return Factory(image, hotkey)


@dataclass
class Attempt:
    """One attempt to get an image ready; done once it has prepared it or failed."""

    done: threading.Event = field(default_factory=threading.Event)
    prepared: Prepared | None = None
    error: str | None = None


class Factories:
    """The runner's default factory, from RUNNER_IMAGE, and every image got ready since the runner started, kept
    in memory only. Each attempt runs in a thread of worker_type; a stop never waits for one.

    Calls that name no factory run the default; without a default they are refused.
    """

    def __init__(
        self, sandbox: Sandbox, default: Factory | None, worker_type: type[threading.Thread] = threading.Thread
    ):
        self.sandbox = sandbox
        self.default = default
        self.worker_type = worker_type
        self._attempts: dict[str, Attempt] = {}
        self._guard = threading.Lock()
        self._stopping = False

    def start(self) -> Prepared | None:
        """Get the default image ready, as a stopped runner left nothing ready; returns it, or None without a
        default.

        Raises:
            DockerError, subprocess.TimeoutExpired: Docker cannot get the default image ready.
        """
        with self._guard:
            self._attempts.clear()
            self._stopping = False
        if self.default is None:
            return None
        prepared = self.sandbox.prepare(self.default.image)
        attempt = Attempt(prepared=prepared)
        attempt.done.set()
        with self._guard:
            self._attempts[self.default.image] = attempt
        return prepared

    def stop(self) -> None:
        """Start no more attempts. Attempts still running end on their own; nobody waits for them."""
        with self._guard:
            self._stopping = True

    def post(self, body: object) -> tuple[int, dict[str, object]]:
        """POST /factories: where getting the image ready stands, starting an attempt when none runs and the
        image is not ready."""
        image = image_reference(cast(dict[str, object], body).get("image")) if isinstance(body, dict) else None
        if image is None:
            return 400, {"error": IMAGE_ERROR}
        with self._guard:
            if self._stopping:
                return 503, {"error": "the runner is stopping"}
            attempt = self._attempts.get(image)
            if attempt is None or not attempt.done.is_set():
                if attempt is None:
                    self._begin(image)
                return 202, {"image": image, "status": "preparing"}
            if attempt.prepared is None:
                # Answered as it failed; the next POST answers the new attempt.
                self._begin(image)
                return 200, {"image": image, "status": "failed", "error": attempt.error}
        prepared = attempt.prepared
        return 200, {"image": image, "status": "ready", "interviews": prepared.interviews, "changes": prepared.changes}

    def resolve(self, named: Factory | None) -> Factory | None:
        """The factory a call runs: the one it names, else the default, else None."""
        return named or self.default

    def ready(self, image: str) -> Prepared | None:
        """The image, when it is already ready."""
        with self._guard:
            attempt = self._attempts.get(image)
        return attempt.prepared if attempt is not None else None

    def prepare(self, image: str, ends: float, stop: threading.Event) -> Prepared | None:
        """The image once it is ready, starting an attempt when none runs and it is not ready; None when ends
        (time.monotonic()) passes or stop is set first.

        Raises:
            NotPrepared: The attempt failed, or the runner is stopping.
        """
        with self._guard:
            if self._stopping:
                raise NotPrepared("the runner is stopping")
            attempt = self._attempts.get(image)
            if attempt is None or (attempt.done.is_set() and attempt.prepared is None):
                attempt = self._begin(image)
        while not attempt.done.wait(min(WAIT_SECONDS, max(ends - time.monotonic(), 0))):
            if stop.is_set() or time.monotonic() >= ends:
                return None
        if attempt.prepared is None:
            raise NotPrepared(attempt.error)
        return attempt.prepared

    def _begin(self, image: str) -> Attempt:
        """Start a new attempt for the image in the background. Call with _guard held."""
        attempt = self._attempts[image] = Attempt()
        try:
            self.worker_type(target=self._attempt, args=(image, attempt), daemon=True).start()
        except RuntimeError as error:
            attempt.error = f"the runner could not start getting it ready: {error}"
            attempt.done.set()
        return attempt

    def _attempt(self, image: str, attempt: Attempt) -> None:
        log("factory_preparing", image=image)
        try:
            attempt.prepared = self.sandbox.prepare(image)
        except Exception as error:  # noqa: BLE001 - an attempt must always end, ready or failed
            attempt.error = str(error)
            log("factory_not_prepared", image=image, error=attempt.error)
        else:
            prepared = attempt.prepared
            log(
                "factory_ready",
                image=image,
                image_id=prepared.image_id,
                interviews=prepared.interviews,
                changes=prepared.changes,
            )
        finally:
            attempt.done.set()
