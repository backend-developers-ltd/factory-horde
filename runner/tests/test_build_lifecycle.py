"""Builds and reloaded turns whose status cannot be saved, and builds next to a stop."""

import json
import uuid
from unittest.mock import patch

from ..builds import Build
from ..conversations import Turn
from .harness import RunnerCase, wait_for

FACTORY = "/usr/local/bin/factory-horde-factory"


class BuildLifecycleTests(RunnerCase):
    def removed(self, build_id: str) -> bool:
        """Whether the build's container was removed."""
        return (self.fake / f"removed-{self.runner.sandbox.name('build', build_id)}").exists()

    def test_build_whose_end_cannot_be_saved_fails_everywhere(self):
        self.start()
        save = Build.save

        def failing_save(build: Build) -> None:
            if build.status in ("completed", "failed"):
                raise OSError("the disk is full")
            save(build)

        with patch.object(Build, "save", failing_save):
            build_id = self.build()
            view = self.wait_until_finished(build_id)
        self.assertEqual(
            (view["status"], view.get("error")), ("failed", "the build's status could not be saved: the disk is full")
        )
        self.assertEqual(self.call("GET", f"/builds/{build_id}/artifact")[0], 409)
        self.runner.stop()
        self.start()
        self.assertEqual(self.call("GET", f"/builds/{build_id}")[1]["status"], "failed")

    def test_build_whose_running_status_cannot_be_saved_fails_without_a_container(self):
        self.start()
        save = Build.save

        def failing_save(build: Build) -> None:
            if build.status != "waiting":
                raise OSError("the disk is full")
            save(build)

        with patch.object(Build, "save", failing_save):
            build_id = self.build()
            view = self.wait_until_finished(build_id)
        self.assertEqual(
            (view["status"], view.get("error")), ("failed", "the build's status could not be saved: the disk is full")
        )
        self.assertEqual(self.workload_runs(FACTORY), [])

    def test_cancel_takes_effect_when_its_status_cannot_be_saved(self):
        self.plan("build", files={"/output/index.html": "x"}, sleep=10)
        self.start()
        build_id = self.build()
        # Its container has started: a build cancelled before that starts none.
        wait_for(lambda: self.workload_runs(FACTORY))
        save = Build.save

        def failing_save(build: Build) -> None:
            if build.status == "cancelled":
                raise OSError("the disk is full")
            save(build)

        with patch.object(Build, "save", failing_save):
            status, view = self.runner.builds.cancel(build_id)
        self.assertEqual((status, view["status"]), (200, "cancelled"))
        wait_for(lambda: self.removed(build_id))
        self.assertEqual(self.call("GET", f"/builds/{build_id}")[1]["status"], "cancelled")

    def test_stop_reaches_every_build_when_a_status_cannot_be_saved(self):
        self.plan("build", files={"/output/index.html": "x"}, sleep=10)
        self.start(max_builds=2)
        builds = [self.build(), self.build()]
        wait_for(lambda: len(self.workload_runs(FACTORY)) == 2)
        errors: list[Exception] = []

        def failing_save(build: Build) -> None:
            raise OSError("the disk is full")

        with patch.object(Build, "save", failing_save):
            try:
                self.runner.builds.stop()
            except Exception as error:  # noqa: BLE001 - the test reports it
                errors.append(error)
        self.assertEqual(errors, [])
        wait_for(lambda: all(self.removed(build_id) for build_id in builds))
        for build_id in builds:
            self.assertEqual(self.call("GET", f"/builds/{build_id}")[1]["error"], "the runner stopped during the build")

    def test_new_build_after_the_runner_began_stopping_is_refused(self):
        self.start()
        existing = self.build()
        self.wait_until_finished(existing)
        self.runner.builds.stop()
        build_id = str(uuid.uuid4())
        status, body = self.call("PUT", f"/builds/{build_id}", {"specification": "# Bakery\n"})
        self.assertEqual((status, body), (503, {"error": "the runner is stopping"}))
        self.assertFalse((self.root / "data" / "builds" / build_id).exists())
        self.assertEqual(self.call("PUT", f"/builds/{existing}", {"specification": "# Bakery\n"})[0], 200)
        self.assertEqual(len(self.workload_runs(FACTORY)), 1)

    def test_reloaded_running_turn_fails_when_its_status_cannot_be_saved(self):
        conversation_id = str(uuid.uuid4())
        folder = self.root / "data" / "conversations" / conversation_id / "turn"
        folder.mkdir(parents=True)
        (folder / "status.json").write_text(json.dumps({"status": "running", "deadline": "2026-12-03T11:15:00Z"}))
        self.start()

        def failing_save(turn: Turn) -> None:
            raise OSError("the disk is full")

        with patch.object(Turn, "save", failing_save):
            answer = self.runner.conversations.latest(conversation_id)
        self.assertEqual(answer, (200, {"status": "failed", "error": "the runner restarted during the turn"}))

    def test_reloaded_running_build_fails_when_its_status_cannot_be_saved(self):
        def left_running() -> str:
            build_id = str(uuid.uuid4())
            folder = self.root / "data" / "builds" / build_id
            folder.mkdir(parents=True)
            record: dict[str, object] = {
                "id": build_id,
                "specification_sha256": "0" * 64,
                "factory": {},
                "status": "running",
            }
            (folder / "status.json").write_text(json.dumps(record))
            return build_id

        at_start = left_running()

        def failing_save(build: Build) -> None:
            raise OSError("the disk is full")

        with patch.object(Build, "save", failing_save):
            self.start()
            later = left_running()
            for build_id in (at_start, later):
                status, view = self.call("GET", f"/builds/{build_id}")
                self.assertEqual((status, view["error"]), (200, "the runner restarted during the build"))
