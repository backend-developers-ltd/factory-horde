"""Builds: one run of the build command each, or of the change command for a change on an earlier build, a few at
once, with their status kept on disk."""

import hashlib
import json
import shutil
import stat
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import BinaryIO, cast

from . import apps, files
from .factories import NO_DEFAULT_ERROR, BadFactory, Factories, Factory, NotPrepared, named_factory
from .log import log
from .sandbox import CHANGE, FACTORY, SUBSCRIPTION_TOKEN_PREFIX, Sandbox, key_kind
from .server import canonical_id
from .settings import Settings

# task.json is part of the build contract. The runner fills in placeholders: a customer build belongs
# to no round, and the demo factories do not read the file.
ROUND_ID = "00000000-0000-4000-8000-000000000001"
JUDGE_JOB_ID = "00000000-0000-4000-8000-000000000003"
PLACEHOLDER_HOTKEY = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
ACTIVE = ("waiting", "running")
# The facilitator refuses a status with more progress entries or a longer text, so both limits are hard.
PROGRESS_ENTRIES = 500
PROGRESS_TEXT = 500
# A longer line is never progress, so at most this much of an unfinished line is kept while following the log.
PROGRESS_LINE_BYTES = 64 * 1024
PROGRESS_CHUNK_BYTES = 64 * 1024
PROGRESS_POLL_SECONDS = 0.5
BUILD_NOT_STARTED = "the runner could not start the build"
SUBSCRIPTION_TOKEN_REFUSED = (
    "a Claude subscription token cannot pay for a build: send an OpenRouter or Claude Console API key"
)
SPECIFICATION_ERROR = "expected an object with a non-empty specification"
BOTH_ERROR = "send either a specification or a change with its base, not both"
CHANGE_ERROR = "change must be a non-empty string"
BASE_ERROR = "base must be the id of a build, a canonical UUID"
BASE_UNAVAILABLE = "the base build is not available"
NO_CHANGE = "this factory does not change projects"
APP_TYPE_ERROR = f"app_type must be one of {', '.join(apps.APP_TYPES)}"
# change.json is part of the change contract.
CHANGE_VERSION = 1


class ProjectRejected(Exception):
    """The build's /output cannot be handed to the customer; the message says why."""


class BuildUnreadable(Exception):
    """A build's folder exists, but its status cannot be read."""


class BaseUnavailable(Exception):
    """A change's base is not a completed build of this runner."""


def build_request(fields: dict[str, object]) -> tuple[str, str | None] | str:
    """What a PUT body asks to build, a specification or a change, and the change's base; or the error that refuses
    it."""
    if "change" not in fields and "base" not in fields:
        specification = fields.get("specification")
        if not isinstance(specification, str) or not specification.strip():
            return SPECIFICATION_ERROR
        return specification, None
    if "specification" in fields:
        return BOTH_ERROR
    change, base = fields.get("change"), fields.get("base")
    if not isinstance(change, str) or not change.strip():
        return CHANGE_ERROR
    if not isinstance(base, str) or not canonical_id(base):
        return BASE_ERROR
    return change, base


def utc_text(moment: datetime) -> str:
    """A UTC moment as the status JSON shows it, to the second."""
    return moment.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def deadline_after(seconds: float) -> str:
    """The UTC time seconds from now, as the status JSON shows it."""
    return utc_text(datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=seconds))


def paid_with_for(api_key: str | None) -> str:
    """What pays for a build's inference, as its status says: `runner` (no key: the runner's own OpenRouter key), or
    the key's kind: `openrouter_key` or `api_key`. Never the key itself."""
    return "runner" if api_key is None else key_kind(api_key).value


def progress_text(line: bytes) -> str | None:
    """The text of a progress line, `{"event": "progress", "text": "..."}`, stripped and cut to PROGRESS_TEXT
    characters; None for any other line."""
    line = line.strip()
    if not line.startswith(b"{") or len(line) > PROGRESS_LINE_BYTES:
        return None
    try:
        document: object = json.loads(line)
    except ValueError, RecursionError:
        return None
    if not isinstance(document, dict):
        return None
    fields = cast(dict[str, object], document)
    text = fields.get("text")
    if fields.get("event") != "progress" or not isinstance(text, str) or not text.strip():
        return None
    return text.strip()[:PROGRESS_TEXT]


def deliver(output: Path, artifact: Path, app_name: str | None = None) -> None:
    """Zip the project the factory left in output. A full-stack app, one with an app_name, must have a Dockerfile and
    goes into app/, next to its compose.yaml and a copy of its README.md.

    Raises:
        ProjectRejected: The project is empty, holds something other than plain files and folders, or is a full-stack
            app without a Dockerfile.
    """
    files.unlock(output)
    try:
        entries = files.plain_entries(output)
    except files.NotPlainFiles as error:
        raise ProjectRejected(str(error)) from None
    if not any(stat.S_ISREG(info.st_mode) for _, info in entries):
        raise ProjectRejected("the factory left no project in /output")
    top: dict[str, bytes] = {}
    if app_name is not None:
        if not (output / "Dockerfile").is_file():
            raise ProjectRejected("it has no Dockerfile")
        top["compose.yaml"] = apps.compose(app_name).encode()
        if (output / "README.md").is_file():
            top["README.md"] = (output / "README.md").read_bytes()
    try:
        files.zip_entries(output, entries, artifact, "" if app_name is None else "app/", top)
    except OSError as error:
        raise ProjectRejected(f"it could not be packed: {error}") from error


@dataclass
class Build:
    """One build. Its folder holds input/, output/, factory.log, status.json and, once done, artifact.zip."""

    id: str
    folder: Path
    specification_sha256: str
    # The factory the build was started with, as its status shows it.
    factory: dict[str, object]
    status: str = "waiting"
    deadline: str | None = None
    error: str | None = None
    # Only ever replaced, never changed in place, so a view taken under the lock stays as it was.
    progress: list[dict[str, str]] = field(default_factory=list[dict[str, str]])
    # paid_with_for() the build's key, fixed when it is created; None for a saved record without it: the view omits it.
    paid_with: str | None = None
    # A change's base build and the SHA-256 of its request; None for an ordinary build. A change keeps the base's
    # specification_sha256.
    base: str | None = None
    change_sha256: str | None = None
    # A full-stack app's name, app- and the start of its first build's id, which every change keeps; None for any other
    # build. Saved, but not in the view.
    app_name: str | None = None
    # The customer's OpenRouter or Claude Console API key, kept only in memory until the run ends; None: the runner's
    # own key pays.
    api_key: str | None = field(default=None, repr=False)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    stop: threading.Event = field(default_factory=threading.Event, repr=False)

    def view(self) -> dict[str, object]:
        """What GET /builds/{id} answers. Call with the lock held."""
        result: dict[str, object] = {"status": self.status, "factory": self.factory}
        if self.base is not None:
            result["base"] = self.base
        if self.paid_with is not None:
            result["paid_with"] = self.paid_with
        if self.deadline is not None:
            result["deadline"] = self.deadline
        result["progress"] = self.progress
        if self.error is not None:
            result["error"] = self.error
        return result

    def save(self) -> None:
        """Keep the status on disk, so a restarted runner still knows how each build ended."""
        record = {"id": self.id, "specification_sha256": self.specification_sha256, **self.view()}
        if self.change_sha256 is not None:
            record["change_sha256"] = self.change_sha256
        if self.app_name is not None:
            record["app_name"] = self.app_name
        partial = self.folder / ".status.json.partial"
        partial.write_text(json.dumps(record), encoding="utf-8")
        partial.replace(self.folder / "status.json")

    def settle(self) -> bool:
        """Save the status just set, before anyone can see it; returns whether that worked. Call with the lock
        held.

        When the status cannot be saved the build fails instead; saving that is best effort, and a restarted
        runner reports a build still saved as waiting or running as failed too.
        """
        try:
            self.save()
        except OSError as failure:
            self.status, self.error = "failed", f"the build's status could not be saved: {failure}"
            try:
                self.save()
            except OSError as again:
                log("build_not_saved", build=self.id, error=str(again))
            return False
        return True

    def finish(self, status: str, error: str | None = None) -> None:
        """Record how the build ended, on disk first, unless it was cancelled or the runner stopped first."""
        with self.lock:
            if self.status not in ACTIVE:
                return
            self.status, self.error = status, error
            self.settle()
            status, error = self.status, self.error
        log("build_finished", build=self.id, status=status, error=error)

    @classmethod
    def load(cls, record_path: Path) -> Build:
        """Read a build back from its status.json.

        Raises:
            OSError, ValueError, KeyError: The record is missing or unreadable.
        """
        record = json.loads(record_path.read_text(encoding="utf-8"))
        return cls(
            id=record["id"],
            folder=record_path.parent,
            specification_sha256=record["specification_sha256"],
            factory=record["factory"],
            status=record["status"],
            deadline=record.get("deadline"),
            error=record.get("error"),
            progress=record.get("progress", []),
            paid_with=record.get("paid_with"),
            base=record.get("base"),
            change_sha256=record.get("change_sha256"),
            app_name=record.get("app_name"),
        )


class ProgressFollower:
    """Follows a running build's factory.log from where it last read and turns its progress lines into the
    build's progress, saved with its status about every PROGRESS_POLL_SECONDS.

    The log is the factory's untrusted output, so memory stays bounded: it is read in chunks, and of a line
    longer than PROGRESS_LINE_BYTES only the fact that it is too long is kept. Nothing here can fail the build:
    a failure is logged and following stops, and a save that fails keeps the new entries out of the build until
    a later save works.
    """

    def __init__(self, build: Build, log_path: Path):
        self.build = build
        self.log_path = log_path
        self._ended = threading.Event()
        self._thread = threading.Thread(target=self._follow, daemon=True)
        self._partial = b""
        self._too_long = False
        self._pending: list[dict[str, str]] = []
        self._seen = len(build.progress)
        self._full = False
        self._saved_at = time.monotonic()

    def start(self) -> None:
        """Start following in the background."""
        self._thread.start()

    def finish(self) -> None:
        """The build's container has exited: read what the log still holds, save it and stop."""
        self._ended.set()
        self._thread.join()

    def _follow(self) -> None:
        handle = None
        try:
            while True:
                ended = self._ended.wait(PROGRESS_POLL_SECONDS)
                if handle is None and self.log_path.exists():
                    handle = self.log_path.open("rb")
                if handle is not None:
                    self._read(handle, ended)
                self._save()
                if ended or self._full:
                    return
        except Exception as error:  # noqa: BLE001 - progress never stops the build
            log("progress_failed", build=self.build.id, error=str(error))
        finally:
            if handle is not None:
                handle.close()

    def _read(self, handle: BinaryIO, ended: bool) -> None:
        """Take every line written since the last read; once the container has exited, its last unfinished
        line too."""
        while not self._full:
            chunk = handle.read(PROGRESS_CHUNK_BYTES)
            if not chunk:
                break
            self._take(chunk)
            if time.monotonic() - self._saved_at >= PROGRESS_POLL_SECONDS:
                self._save()
        if ended and not self._too_long and not self._full:
            self._line(self._partial)
            self._partial = b""

    def _take(self, chunk: bytes) -> None:
        data = self._partial + chunk
        start = 0
        while not self._full:
            end = data.find(b"\n", start)
            if end < 0:
                break
            if self._too_long:
                self._too_long = False
            else:
                self._line(data[start:end])
            start = end + 1
        rest = data[start:]
        if self._too_long or len(rest) > PROGRESS_LINE_BYTES:
            self._too_long, rest = True, b""
        self._partial = rest

    def _line(self, line: bytes) -> None:
        text = progress_text(line)
        if text is None:
            return
        if self._seen >= PROGRESS_ENTRIES:
            self._full = True
            log("progress_limit", build=self.build.id, entries=PROGRESS_ENTRIES)
            return
        self._seen += 1
        self._pending.append({"time": utc_text(datetime.now(UTC)), "text": text})

    def _save(self) -> None:
        """Add the new entries to the build, on disk before anyone can see them."""
        self._saved_at = time.monotonic()
        if not self._pending:
            return
        with self.build.lock:
            kept = self.build.progress
            self.build.progress = kept + self._pending
            try:
                self.build.save()
            except OSError as error:
                self.build.progress = kept
                log("progress_not_saved", build=self.build.id, error=str(error))
                return
        self._pending = []


class Builds:
    """Every build under one data folder, with at most settings.max_builds running at once, each in a thread of
    worker_type. Each build runs the factory its first request named, or the default of factories."""

    def __init__(
        self,
        folder: Path,
        sandbox: Sandbox,
        factories: Factories,
        settings: Settings,
        worker_type: type[threading.Thread] = threading.Thread,
    ):
        self.folder = folder
        self.sandbox = sandbox
        self.factories = factories
        self.settings = settings
        self.worker_type = worker_type
        self._builds: dict[str, Build] = {}
        self._guard = threading.Lock()
        self._slots = threading.Semaphore(settings.max_builds)
        self._stopping = False

    def load(self) -> None:
        """Read the earlier builds back. A build whose status cannot be read keeps its ID reserved:
        every request for it is refused until the status reads again, so its files are never replaced."""
        if not self.folder.is_dir():
            return
        for folder in sorted(path for path in self.folder.iterdir() if path.is_dir()):
            try:
                self._builds[folder.name] = self._read(folder)
            except BuildUnreadable as error:
                log("build_unreadable", build=folder.name, error=str(error))

    def stop(self) -> None:
        """Refuse new builds and stop every build still waiting or running; a stopped build cannot be continued
        later."""
        with self._guard:
            self._stopping = True
            builds = list(self._builds.values())
        for build in builds:
            with build.lock:
                build.stop.set()
                if build.status in ACTIVE:
                    build.status, build.error = "failed", "the runner stopped during the build"
                    try:
                        build.save()
                    except OSError as error:
                        log("build_not_saved", build=build.id, error=str(error))

    def put(self, build_id: str, body: object) -> tuple[int, dict[str, object]]:
        """PUT /builds/{id}: a build of a specification, or a change on the completed build base. An optional api_key,
        the customer's OpenRouter or Claude Console API key, pays for a new build, an optional factory names what it
        runs and a build's optional app_type goes into its task.json; a repeated request's key, factory and app_type
        are ignored. A Claude subscription token is refused."""
        fields = cast(dict[str, object], body) if isinstance(body, dict) else {}
        asked = build_request(fields)
        if isinstance(asked, str):
            return 400, {"error": asked}
        text, base = asked
        key = fields.get("api_key")
        if key is not None and not isinstance(key, str):
            return 400, {"error": "api_key must be a string"}
        app_type = fields.get("app_type")
        if app_type is not None and app_type not in apps.APP_TYPES:
            return 400, {"error": APP_TYPE_ERROR}
        try:
            named = named_factory(fields)
        except BadFactory as bad:
            return 400, {"error": str(bad)}
        api_key = (key or "").strip() or None
        if api_key is not None and api_key.startswith(SUBSCRIPTION_TOKEN_PREFIX):
            return 400, {"error": SUBSCRIPTION_TOKEN_REFUSED}
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        with self._guard:
            try:
                build = self._find(build_id)
            except BuildUnreadable:
                return 409, {"error": "a build with this id exists, but its status cannot be read"}
            if build is not None:
                if (build.base, build.change_sha256 or build.specification_sha256) != (base, digest):
                    kind = "specification" if base is None else "change"
                    return 409, {"error": f"another {kind} was already built under this id"}
                with build.lock:
                    return 200, build.view()
            factory = self.factories.resolve(named)
            if factory is None:
                return 400, {"error": NO_DEFAULT_ERROR}
            if self._stopping:
                return 503, {"error": "the runner is stopping"}
            if base is not None:
                prepared = self.factories.ready(factory.image)
                if prepared is not None and not prepared.changes:
                    return 404, {"error": NO_CHANGE}
            try:
                build = self._create(build_id, text, base, factory, paid_with_for(api_key), cast(str | None, app_type))
            except BaseUnavailable, BuildUnreadable:
                return 409, {"error": BASE_UNAVAILABLE}
            except OSError as error:
                log("build_not_created", build=build_id, error=str(error))
                if base is not None:
                    return 409, {"error": BASE_UNAVAILABLE}
                return 500, {"error": BUILD_NOT_STARTED}
            build.api_key = api_key
            self._builds[build_id] = build
        try:
            self.worker_type(target=self._run, args=(build, factory.image), daemon=True).start()
        except RuntimeError as error:
            build.api_key = None
            log("build_not_started", build=build_id, error=str(error))
            build.finish("failed", BUILD_NOT_STARTED)
            return 500, {"error": BUILD_NOT_STARTED}
        log("build_started", build=build_id, paid_by="runner" if api_key is None else "customer")
        with build.lock:
            return 202, build.view()

    def get(self, build_id: str) -> tuple[int, dict[str, object]]:
        """GET /builds/{id}."""
        build = self._existing(build_id)
        if not isinstance(build, Build):
            return build
        with build.lock:
            return 200, build.view()

    def artifact(self, build_id: str) -> tuple[int, dict[str, object] | Path]:
        """GET /builds/{id}/artifact."""
        build = self._existing(build_id)
        if not isinstance(build, Build):
            return build
        with build.lock:
            if build.status != "completed":
                return 409, {"error": f"the build is {build.status}"}
        return 200, build.folder / "artifact.zip"

    def cancel(self, build_id: str) -> tuple[int, dict[str, object]]:
        """DELETE /builds/{id}."""
        build = self._existing(build_id)
        if not isinstance(build, Build):
            return build
        with build.lock:
            if build.status in ACTIVE:
                build.status = "cancelled"
                build.stop.set()
                try:
                    build.save()
                except OSError as error:
                    # The disk still says waiting or running, so after a restart this build reads as failed
                    # because the runner restarted; until then it is cancelled.
                    log("build_not_saved", build=build_id, error=str(error))
                log("build_cancelled", build=build_id)
            return 200, build.view()

    def _existing(self, build_id: str) -> Build | tuple[int, dict[str, object]]:
        """The build, or the answer for a build that is missing or cannot be read."""
        with self._guard:
            try:
                build = self._find(build_id)
            except BuildUnreadable:
                return 500, {"error": "a build with this id exists, but its status cannot be read"}
        return (404, {"error": "no such build"}) if build is None else build

    def _find(self, build_id: str) -> Build | None:
        """The build with this ID, read back from disk if startup could not read it. Call with _guard held.

        Raises:
            BuildUnreadable: The build's folder exists, but its status cannot be read.
        """
        build = self._builds.get(build_id)
        if build is None and (self.folder / build_id).exists():
            build = self._builds[build_id] = self._read(self.folder / build_id)
        return build

    def _read(self, folder: Path) -> Build:
        """Read a build's status. One that was still waiting or running belongs to an earlier run and failed.

        Raises:
            BuildUnreadable: The status is missing or cannot be read.
        """
        try:
            build = Build.load(folder / "status.json")
        except (OSError, ValueError, KeyError) as error:
            raise BuildUnreadable(str(error)) from error
        if build.status in ACTIVE:
            build.status, build.error = "failed", "the runner restarted during the build"
            try:
                build.save()
            except OSError as error:
                # The disk still says waiting or running; the next run reads it as failed again.
                log("build_not_saved", build=build.id, error=str(error))
        return build

    def _create(
        self, build_id: str, text: str, base: str | None, factory: Factory, paid_with: str, app_type: str | None
    ) -> Build:
        """Write the build's input the way the validator does, and its first status. A change's input also holds its
        base's project, the specification the base carries and change.json, and it takes its base's app_type and app
        name instead of app_type. Call with _guard held and only for an ID with no folder: an existing build's files
        are never replaced. A folder left half written is removed.

        Raises:
            BaseUnavailable: The change's base is not a completed build whose files are still there.
            BuildUnreadable: The base's status cannot be read.
            OSError: The build's folder could not be written.
        """
        app_name = f"app-{build_id[:8]}" if app_type == apps.FULL_STACK else None
        specification, earlier = (text, []) if base is None else self._base(base)
        if base is not None:
            app_type, app_name = self._base_app(base)
        digest = hashlib.sha256(specification.encode("utf-8")).hexdigest()
        folder = self.folder / build_id
        folder.mkdir(parents=True)
        try:
            for name in ("input", "output"):
                (folder / name).mkdir()
            (folder / "input" / "specification.md").write_text(specification, encoding="utf-8")
            task = {
                "protocol_version": 1,
                "round_id": ROUND_ID,
                "factory_job_id": build_id,
                "judge_job_id": JUDGE_JOB_ID,
                "miner_hotkey": factory.miner_hotkey or PLACEHOLDER_HOTKEY,
                "specification_sha256": digest,
            }
            if app_type is not None:
                task["app_type"] = app_type
            (folder / "input" / "task.json").write_text(json.dumps(task), encoding="utf-8")
            build = Build(
                id=build_id,
                folder=folder,
                specification_sha256=digest,
                factory=factory.view(),
                paid_with=paid_with,
                app_name=app_name,
            )
            if base is not None:
                shutil.copytree(self.folder / base / "output", folder / "input" / "project", symlinks=True)
                change = {"version": CHANGE_VERSION, "request": text, "earlier_requests": earlier}
                (folder / "input" / "change.json").write_text(json.dumps(change), encoding="utf-8")
                build.base, build.change_sha256 = base, hashlib.sha256(text.encode("utf-8")).hexdigest()
            build.save()
        except BaseException:
            files.remove(folder)
            raise
        return build

    def _base(self, base_id: str) -> tuple[str, list[str]]:
        """A change's base: the specification it carries and the requests that changed it so far, oldest first. Call
        with _guard held.

        Raises:
            BaseUnavailable: The base is not a completed build whose files are still there.
            BuildUnreadable: Its status cannot be read.
        """
        base = self._find(base_id)
        if base is None or base.status != "completed" or not (base.folder / "output").is_dir():
            raise BaseUnavailable
        given = base.folder / "input"
        specification = (given / "specification.md").read_text(encoding="utf-8")
        if base.base is None:
            return specification, []
        change = json.loads((given / "change.json").read_text(encoding="utf-8"))
        return specification, [*change["earlier_requests"], change["request"]]

    def _base_app(self, base_id: str) -> tuple[str | None, str | None]:
        """The app_type in a change's base's task.json and the base's app name. Call after _base.

        Raises:
            BaseUnavailable: The base's task.json is not a JSON object.
        """
        base = self._builds[base_id]
        try:
            task = json.loads((base.folder / "input" / "task.json").read_text(encoding="utf-8"))
            return task.get("app_type"), base.app_name
        except ValueError, AttributeError:
            raise BaseUnavailable from None

    def _run(self, build: Build, image: str) -> None:
        """Wait for a slot, get the factory's image ready, run the build command, or the change command for a
        change, then zip /output for the customer, dropping the build's key once it is over. The time limit counts
        from the slot."""
        while not self._slots.acquire(timeout=1):
            if build.stop.is_set():
                build.api_key = None
                return
        try:
            with build.lock:
                if build.status not in ACTIVE:
                    return
                build.status = "running"
                build.deadline = deadline_after(self.settings.build_seconds)
                if not build.settle():
                    return
            ends = time.monotonic() + self.settings.build_seconds
            try:
                prepared = self.factories.prepare(image, ends, build.stop)
            except NotPrepared as error:
                build.finish("failed", f"the factory image could not be prepared: {error}")
                return
            if prepared is None:
                build.finish("failed", self._timed_out())
                return
            if build.base is not None and not prepared.changes:
                build.finish("failed", NO_CHANGE)
                return
            mounts = {"/input": build.folder / "input", "/output": build.folder / "output"}
            log_path = build.folder / "factory.log"
            container = self.sandbox.name("build", build.id)
            follower = ProgressFollower(build, log_path)
            follower.start()
            try:
                code, timed_out = self.sandbox.run(
                    container,
                    prepared.image_id,
                    FACTORY if build.base is None else CHANGE,
                    mounts,
                    log_path,
                    ends - time.monotonic(),
                    build.stop,
                    build.api_key,
                    stocks=True,
                    services=build.app_name is not None,
                )
            finally:
                follower.finish()
            if timed_out:
                build.finish("failed", self._timed_out())
            elif code != 0:
                build.finish("failed", f"the factory exited with code {code}")
            else:
                try:
                    deliver(build.folder / "output", build.folder / "artifact.zip", build.app_name)
                except ProjectRejected as rejection:
                    build.finish("failed", f"the project cannot be delivered: {rejection}")
                else:
                    build.finish("completed")
        except Exception as error:  # noqa: BLE001 - a build thread must always leave a final status
            build.finish("failed", f"the runner could not run the build: {error}")
        finally:
            build.api_key = None
            self._slots.release()

    def _timed_out(self) -> str:
        return f"no result within {self.settings.build_seconds / 60:g} min"
