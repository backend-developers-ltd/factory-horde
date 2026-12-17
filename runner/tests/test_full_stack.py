"""Full-stack apps: Postgres and Redis next to the factory, the check of the project and its ZIP."""

import json
import uuid
import zipfile
from io import BytesIO
from pathlib import Path

import pytest

from .. import apps
from .harness import RunnerCase, wait_for

FACTORY = "/usr/local/bin/factory-horde-factory"
PYTHON = (apps.FOLDER / "python-3.14.Dockerfile").read_text()
NODE = (apps.FOLDER / "node-24.Dockerfile").read_text()
PYTHON_APP = {
    "Dockerfile": PYTHON,
    "start.sh": "python manage.py migrate\n",
    "requirements.txt": "# the web framework\nDjango==5.2.8\n\npsycopg[binary] >= 3.2  # Postgres\n",
    "README.md": "Run docker compose up\n",
}
NODE_APP = {"Dockerfile": NODE, "start.sh": "node server.js\n", "package.json": "{}", "package-lock.json": "{}"}


class FullStackTests(RunnerCase):
    def setUp(self) -> None:
        super().setUp()
        self.plan("build", files={f"/output/{name}": text for name, text in PYTHON_APP.items()}, hold="never")
        (self.fake / "never").touch()

    def full_stack_build(self) -> str:
        build_id = str(uuid.uuid4())
        body = {"specification": "# Salon\n", "app_type": "full_stack_web_app"}
        self.assertEqual(self.call("PUT", f"/builds/{build_id}", body)[0], 202)
        return build_id

    def compose_commands(self, build_id: str) -> list[str]:
        """The docker compose commands of the build's db and cache: up, down."""
        return [call[7] for call in self.calls() if call[0] == "compose" and call[2].endswith(build_id)]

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
            self.assertEqual(self.compose_commands(each), ["up", "down"])
            self.assertTrue(archive["compose.yaml"].decode().startswith(f"name: {name}\nservices:\n"))
            self.assertEqual(archive["README.md"], b"Run docker compose up\n")
            self.assertEqual(archive["app/Dockerfile"].decode(), PYTHON)
            self.assertIn("app/start.sh", archive)
        for run in self.calls():
            if run[0] == "run":
                self.assertIn("DATABASE_URL=postgres://app:app@db:5432/app", run)
                self.assertIn("REDIS_URL=redis://cache:6379", run)

    def test_db_and_cache_are_removed_when_the_build_is_cancelled(self):
        (self.fake / "never").unlink()
        self.start()
        build_id = self.full_stack_build()
        wait_for(lambda: self.workload_runs(FACTORY))
        self.assertEqual(self.call("DELETE", f"/builds/{build_id}")[0], 200)
        wait_for(lambda: self.compose_commands(build_id) == ["up", "down"])

    def test_db_and_cache_are_removed_when_they_cannot_start(self):
        (self.fake / "compose-up-fails").touch()
        self.start()
        build_id = self.full_stack_build()
        view = self.wait_until_finished(build_id)
        self.assertEqual(view["status"], "failed")
        self.assertIn("docker compose failed: dependency failed to start", view["error"])
        self.assertEqual(self.compose_commands(build_id), ["up", "down"])
        self.assertEqual(self.workload_runs(FACTORY), [])


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"Dockerfile": PYTHON + "RUN pip install django\n"}, "its Dockerfile is not one of the runner's templates"),
        ({"Dockerfile": None}, "it has no Dockerfile"),
        ({"requirements.txt": "--index-url https://example.com/simple\nDjango\n"}, "line 1 of requirements.txt"),
        ({"requirements.txt": "Django\ngit+https://example.com/app.git\n"}, "line 2 of requirements.txt"),
        ({"start.sh": None}, "it has no start.sh"),
    ],
)
def test_the_check_refuses_a_project_that_does_not_follow_the_rules(
    tmp_path: Path, change: dict[str, str | None], problem: str
) -> None:
    for name, text in (PYTHON_APP | change).items():
        if text is not None:
            (tmp_path / name).write_text(text)
    assert (apps.problem(tmp_path) or "").startswith(problem)


@pytest.mark.parametrize("project", [PYTHON_APP, NODE_APP], ids=["python", "node"])
def test_the_check_accepts_a_project_of_either_template(tmp_path: Path, project: dict[str, str]) -> None:
    for name, text in project.items():
        (tmp_path / name).write_text(text)
    assert apps.problem(tmp_path) is None
