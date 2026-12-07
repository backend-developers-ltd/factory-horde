"""Builds and reloaded turns whose status cannot be saved, and builds next to a stop."""

import json
import uuid
from pathlib import Path

from .harness import RunnerCase, block_status, wait_for

FACTORY = "/usr/local/bin/factory-horde-factory"


class BuildLifecycleTests(RunnerCase):
    def removed(self, build_id: str) -> bool:
        """Whether the build's container was removed."""
        return (self.fake / f"removed-{self.runner.sandbox.name('build', build_id)}").exists()

    def folder(self, build_id: str) -> Path:
        return self.root / "data" / "builds" / build_id

    def saved_status(self, folder: Path) -> str:
        """The status a build or turn folder holds on disk."""
        return json.loads((folder / "status.json").read_text())["status"]

    def test_build_whose_end_cannot_be_saved_fails_everywhere(self):
        self.plan("build", hold="release", files={"/output/index.html": "<h1>Bakery</h1>"})
        self.start()
        build_id = self.build()
        wait_for(lambda: self.workload_runs(FACTORY))
        error = block_status(self.folder(build_id))
        (self.fake / "release").touch()
        view = self.wait_until_finished(build_id)
        self.assertEqual(
            (view["status"], view.get("error")), ("failed", f"the build's status could not be saved: {error}")
        )
        self.assertEqual(self.saved_status(self.folder(build_id)), "running")
        self.assertEqual(self.call("GET", f"/builds/{build_id}/artifact")[0], 409)
        self.runner.stop()
        self.start()
        self.assertEqual(self.call("GET", f"/builds/{build_id}")[1]["status"], "failed")

    def test_build_whose_running_status_cannot_be_saved_fails_without_a_container(self):
        self.plan("build", hold="release", files={"/output/index.html": "x"})
        self.start(max_builds=1)
        first = self.build()
        wait_for(lambda: self.workload_runs(FACTORY))
        # The only slot is busy, so the second build waits with its waiting status saved.
        second = self.build()
        self.assertEqual(self.call("GET", f"/builds/{second}")[1]["status"], "waiting")
        error = block_status(self.folder(second))
        (self.fake / "release").touch()
        view = self.wait_until_finished(second)
        self.assertEqual(
            (view["status"], view.get("error")), ("failed", f"the build's status could not be saved: {error}")
        )
        self.assertEqual(self.wait_until_finished(first)["status"], "completed")
        names = [run[run.index("--name") + 1] for run in self.workload_runs(FACTORY)]
        self.assertEqual(names, [self.runner.sandbox.name("build", first)])

    def test_cancel_takes_effect_when_its_status_cannot_be_saved(self):
        self.plan("build", files={"/output/index.html": "x"}, sleep=10)
        self.start()
        build_id = self.build()
        # Its container has started: a build cancelled before that starts none.
        wait_for(lambda: self.workload_runs(FACTORY))
        block_status(self.folder(build_id))
        status, view = self.runner.builds.cancel(build_id)
        self.assertEqual((status, view["status"]), (200, "cancelled"))
        self.assertEqual(self.saved_status(self.folder(build_id)), "running")
        wait_for(lambda: self.removed(build_id))
        self.assertEqual(self.call("GET", f"/builds/{build_id}")[1]["status"], "cancelled")

    def test_stop_reaches_every_build_when_a_status_cannot_be_saved(self):
        self.plan("build", files={"/output/index.html": "x"}, sleep=10)
        self.start(max_builds=2)
        builds = [self.build(), self.build()]
        wait_for(lambda: len(self.workload_runs(FACTORY)) == 2)
        for build_id in builds:
            block_status(self.folder(build_id))
        errors: list[Exception] = []
        try:
            self.runner.builds.stop()
        except Exception as error:  # noqa: BLE001 - the test reports it
            errors.append(error)
        self.assertEqual(errors, [])
        wait_for(lambda: all(self.removed(build_id) for build_id in builds))
        for build_id in builds:
            self.assertEqual(self.saved_status(self.folder(build_id)), "running")
            self.assertEqual(self.call("GET", f"/builds/{build_id}")[1]["error"], "the runner stopped during the build")

    def test_new_build_after_the_runner_began_stopping_is_refused(self):
        self.start()
        existing = self.build()
        self.wait_until_finished(existing)
        self.runner.builds.stop()
        build_id = str(uuid.uuid4())
        status, body = self.call("PUT", f"/builds/{build_id}", {"specification": "# Bakery\n"})
        self.assertEqual((status, body), (503, {"error": "the runner is stopping"}))
        self.assertFalse(self.folder(build_id).exists())
        self.assertEqual(self.call("PUT", f"/builds/{existing}", {"specification": "# Bakery\n"})[0], 200)
        self.assertEqual(len(self.workload_runs(FACTORY)), 1)

    def test_reloaded_running_turn_fails_when_its_status_cannot_be_saved(self):
        conversation_id = str(uuid.uuid4())
        folder = self.root / "data" / "conversations" / conversation_id / "turn"
        folder.mkdir(parents=True)
        (folder / "status.json").write_text(json.dumps({"status": "running", "deadline": "2026-12-03T11:15:00Z"}))
        block_status(folder)
        self.start()
        answer = self.runner.conversations.latest(conversation_id)
        self.assertEqual(answer, (200, {"status": "failed", "error": "the runner restarted during the turn"}))
        self.assertEqual(self.saved_status(folder), "running")

    def test_reloaded_running_build_fails_when_its_status_cannot_be_saved(self):
        def left_running() -> str:
            build_id = str(uuid.uuid4())
            folder = self.folder(build_id)
            folder.mkdir(parents=True)
            record: dict[str, object] = {
                "id": build_id,
                "specification_sha256": "0" * 64,
                "factory": {},
                "status": "running",
            }
            (folder / "status.json").write_text(json.dumps(record))
            block_status(folder)
            return build_id

        at_start = left_running()
        self.start()
        later = left_running()
        for build_id in (at_start, later):
            status, view = self.call("GET", f"/builds/{build_id}")
            self.assertEqual((status, view["error"]), (200, "the runner restarted during the build"))
            self.assertEqual(self.saved_status(self.folder(build_id)), "running")
