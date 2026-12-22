"""Full-stack apps: Postgres and Redis next to the factory, the check of the project and its ZIP."""

import json
import uuid
import zipfile
from io import BytesIO
from pathlib import Path

import pytest

from ..builds import ProjectRejected, deliver
from .harness import RunnerCase, wait_for

FACTORY = "/usr/local/bin/factory-horde-factory"
APP = {"Dockerfile": "FROM golang:1\n", "README.md": "Run docker compose up\n"}


class FullStackTests(RunnerCase):
    def setUp(self) -> None:
        super().setUp()
        self.plan("build", files={f"/output/{name}": text for name, text in APP.items()}, hold="never")
        (self.fake / "never").touch()

    def full_stack_build(self) -> str:
        build_id = str(uuid.uuid4())
        body = {"specification": "# Salon\n", "app_type": "full_stack_web_app"}
        self.assertEqual(self.call("PUT", f"/builds/{build_id}", body)[0], 202)
        return build_id

    def compose_commands(self, build_id: str) -> list[str]:
        """The docker compose commands of the build's services, without their files: up ..., down ..."""
        return [" ".join(call[7:]) for call in self.calls() if call[0] == "compose" and call[2].endswith(build_id)]

    def delivered(self, build_id: str) -> tuple[dict[str, object], dict[str, bytes]]:
        """The build's task.json and the files of its ZIP."""
        task = json.loads((self.root / "data" / "builds" / build_id / "input" / "task.json").read_text())
        with zipfile.ZipFile(BytesIO(self.call("GET", f"/builds/{build_id}/artifact")[1])) as archive:
            return task, {name: archive.read(name) for name in archive.namelist()}

    def test_a_full_stack_build_and_its_change_run_next_to_db_and_cache_and_deliver_a_compose_project(self):
        self.start()
        build_id = self.full_stack_build()
        self.assertEqual(self.wait_until_finished(build_id)["status"], "completed")
        change_id = self.change(build_id, "Add opening hours")
        self.assertEqual(self.wait_until_finished(change_id)["status"], "completed")
        name = f"app-{build_id[:8]}"
        for each in (build_id, change_id):
            task, archive = self.delivered(each)
            self.assertEqual(task["app_type"], "full_stack_web_app")
            self.assertEqual(
                self.compose_commands(each), ["up --detach --wait db cache registry-proxy", "down --volumes"]
            )
            self.assertTrue(archive["compose.yaml"].decode().startswith(f"name: {name}\nservices:\n"))
            self.assertEqual(archive["README.md"], b"Run docker compose up\n")
            self.assertEqual(archive["app/Dockerfile"], b"FROM golang:1\n")
        for run in self.calls():
            if run[0] == "run":
                self.assertIn("DATABASE_URL=postgresql://app:app@db:5432/app", run)
                self.assertIn("REDIS_URL=redis://cache:6379", run)
                self.assertIn("PIP_PROXY=http://registry-proxy:3128", run)
                self.assertIn("npm_config_https_proxy=http://registry-proxy:3128", run)

    def test_db_and_cache_are_removed_when_the_build_is_cancelled(self):
        (self.fake / "never").unlink()
        self.start()
        build_id = self.full_stack_build()
        wait_for(lambda: self.workload_runs(FACTORY))
        self.assertEqual(self.call("DELETE", f"/builds/{build_id}")[0], 200)
        wait_for(lambda: len(self.compose_commands(build_id)) == 2)

    def test_db_and_cache_are_removed_when_they_cannot_start(self):
        (self.fake / "compose-up-fails").touch()
        self.start()
        build_id = self.full_stack_build()
        view = self.wait_until_finished(build_id)
        self.assertEqual(view["status"], "failed")
        self.assertIn("docker compose failed: dependency failed to start", view["error"])
        self.assertEqual(len(self.compose_commands(build_id)), 2)
        self.assertEqual(self.workload_runs(FACTORY), [])

    def test_a_cancel_while_the_services_start_ends_the_build_at_once_and_frees_its_slot(self):
        self.start(max_builds=1)
        starting = self.hold_docker("compose", "up")
        build_id = self.full_stack_build()
        starting.wait()
        self.assertEqual(self.call("DELETE", f"/builds/{build_id}")[0], 200)
        wait_for(lambda: len(self.compose_commands(build_id)) == 2, seconds=3)
        self.assertEqual(self.wait_until_finished(self.build())["status"], "completed")

    def test_a_teardown_that_blocks_holds_neither_the_build_nor_its_slot(self):
        self.start(build_seconds=3, max_builds=1)
        removing = self.hold_docker("compose", "down")
        build_id = self.full_stack_build()
        self.assertEqual(self.wait_until_finished(build_id)["status"], "completed")
        self.assertEqual(self.wait_until_finished(self.build())["status"], "completed")
        removing.release()
        wait_for(lambda: ["network", "rm", f"{self.calls_of_build(build_id)}-net"] in self.calls())

    def calls_of_build(self, build_id: str) -> str:
        """The build's workload name."""
        return next(call[2] for call in self.calls() if call[0] == "compose" and call[2].endswith(build_id))

    def test_a_change_on_a_base_with_a_damaged_task_json_answers_409(self):
        self.start()
        base = self.full_stack_build()
        self.assertEqual(self.wait_until_finished(base)["status"], "completed")
        task = self.root / "data" / "builds" / base / "input" / "task.json"
        task.write_text(task.read_text()[:20])
        answer = self.call("PUT", f"/builds/{uuid.uuid4()}", {"change": "Add opening hours", "base": base})
        self.assertEqual(answer, (409, {"error": "the base build is not available"}))


def test_a_full_stack_project_needs_only_a_dockerfile(tmp_path: Path) -> None:
    without, only = tmp_path / "without", tmp_path / "only"
    for folder, name, text in ((without, "main.go", "package main\n"), (only, "Dockerfile", "FROM golang:1\n")):
        folder.mkdir()
        (folder / name).write_text(text)
    with pytest.raises(ProjectRejected, match="^it has no Dockerfile$"):
        deliver(without, tmp_path / "without.zip", "app-00000000")
    deliver(only, tmp_path / "only.zip", "app-00000000")
