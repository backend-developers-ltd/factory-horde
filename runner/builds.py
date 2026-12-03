"""Builds: one run of the build command each, a few at once, with their status kept on disk."""

import hashlib
import json
import stat
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

from . import files
from .log import log
from .sandbox import FACTORY, Sandbox
from .settings import Settings

# task.json is part of the build contract. The runner fills in placeholders: a customer build belongs
# to no round, and the demo factories do not read the file.
ROUND_ID = "00000000-0000-4000-8000-000000000001"
JUDGE_JOB_ID = "00000000-0000-4000-8000-000000000003"
PLACEHOLDER_HOTKEY = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
ACTIVE = ("waiting", "running")


class ProjectRejected(Exception):
    """The build's /output cannot be handed to the customer; the message says why."""


class BuildUnreadable(Exception):
    """A build's folder exists, but its status cannot be read."""


def deadline_after(seconds: float) -> str:
    """The UTC time seconds from now, as the status JSON shows it."""
    moment = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=seconds)
    return moment.isoformat().replace("+00:00", "Z")


def deliver(output: Path, artifact: Path) -> None:
    """Zip the project the factory left in output.

    Raises:
        ProjectRejected: The project is empty or holds something other than plain files and folders.
    """
    files.unlock(output)
    try:
        entries = files.plain_entries(output)
    except files.NotPlainFiles as error:
        raise ProjectRejected(str(error)) from None
    if not any(stat.S_ISREG(info.st_mode) for _, info in entries):
        raise ProjectRejected("the factory left no project in /output")
    try:
        files.zip_entries(output, entries, artifact)
    except OSError as error:
        raise ProjectRejected(f"it could not be packed: {error}") from error


@dataclass
class Build:
    """One build. Its folder holds input/, output/, factory.log, status.json and, once done, artifact.zip."""

    id: str
    folder: Path
    specification_sha256: str
    factory: dict[str, object]
    status: str = "waiting"
    deadline: str | None = None
    error: str | None = None
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    stop: threading.Event = field(default_factory=threading.Event, repr=False)

    def view(self) -> dict[str, object]:
        """What GET /builds/{id} answers. Call with the lock held."""
        result: dict[str, object] = {"status": self.status, "factory": self.factory}
        if self.deadline is not None:
            result["deadline"] = self.deadline
        if self.error is not None:
            result["error"] = self.error
        return result

    def save(self) -> None:
        """Keep the status on disk, so a restarted runner still knows how each build ended."""
        record = {"id": self.id, "specification_sha256": self.specification_sha256, **self.view()}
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
        )


class Builds:
    """Every build under one data folder, with at most settings.max_builds running at once."""

    def __init__(self, folder: Path, sandbox: Sandbox, settings: Settings):
        self.folder = folder
        self.sandbox = sandbox
        self.settings = settings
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
        """PUT /builds/{id}."""
        specification = cast(dict[str, object], body).get("specification") if isinstance(body, dict) else None
        if not isinstance(specification, str) or not specification.strip():
            return 400, {"error": "expected an object with a non-empty specification"}
        digest = hashlib.sha256(specification.encode("utf-8")).hexdigest()
        with self._guard:
            try:
                build = self._find(build_id)
            except BuildUnreadable:
                return 409, {"error": "a build with this id exists, but its status cannot be read"}
            if build is not None:
                if build.specification_sha256 != digest:
                    return 409, {"error": "another specification was already built under this id"}
                with build.lock:
                    return 200, build.view()
            if self._stopping:
                return 503, {"error": "the runner is stopping"}
            build = self._create(build_id, specification, digest)
            self._builds[build_id] = build
        threading.Thread(target=self._run, args=(build,), daemon=True).start()
        log("build_started", build=build_id)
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

    def _create(self, build_id: str, specification: str, digest: str) -> Build:
        """Write the build's input the way the validator does, and its first status. Call with _guard held
        and only for an ID with no folder: an existing build's files are never replaced."""
        folder = self.folder / build_id
        folder.mkdir(parents=True)
        for name in ("input", "output"):
            (folder / name).mkdir()
        (folder / "input" / "specification.md").write_text(specification, encoding="utf-8")
        task = {
            "protocol_version": 1,
            "round_id": ROUND_ID,
            "factory_job_id": build_id,
            "judge_job_id": JUDGE_JOB_ID,
            "miner_hotkey": self.settings.miner_hotkey or PLACEHOLDER_HOTKEY,
            "specification_sha256": digest,
        }
        (folder / "input" / "task.json").write_text(json.dumps(task), encoding="utf-8")
        factory: dict[str, object] = {"miner_hotkey": self.settings.miner_hotkey, "image": self.settings.image}
        build = Build(id=build_id, folder=folder, specification_sha256=digest, factory=factory)
        build.save()
        return build

    def _run(self, build: Build) -> None:
        """Wait for a slot, run the build command, then zip /output for the customer."""
        while not self._slots.acquire(timeout=1):
            if build.stop.is_set():
                return
        try:
            with build.lock:
                if build.status not in ACTIVE:
                    return
                build.status = "running"
                build.deadline = deadline_after(self.settings.build_seconds)
                if not build.settle():
                    return
            mounts = {"/input": build.folder / "input", "/output": build.folder / "output"}
            log_path = build.folder / "factory.log"
            container = self.sandbox.name("build", build.id)
            code, timed_out = self.sandbox.run(
                container, FACTORY, mounts, log_path, self.settings.build_seconds, build.stop
            )
            if timed_out:
                build.finish("failed", f"no result within {self.settings.build_seconds / 60:g} min")
            elif code != 0:
                build.finish("failed", f"the factory exited with code {code}")
            else:
                try:
                    deliver(build.folder / "output", build.folder / "artifact.zip")
                except ProjectRejected as rejection:
                    build.finish("failed", f"the project cannot be delivered: {rejection}")
                else:
                    build.finish("completed")
        except Exception as error:  # noqa: BLE001 - a build thread must always leave a final status
            build.finish("failed", f"the runner could not run the build: {error}")
        finally:
            self._slots.release()
