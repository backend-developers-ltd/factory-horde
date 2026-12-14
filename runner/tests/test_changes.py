"""Changes: PUT /builds/{id} with a change on an earlier build, which runs the image's change command."""

import hashlib
import json
import uuid
from pathlib import Path
from typing import Any

from .harness import IMAGE, RunnerCase, wait_for

FACTORY = "/usr/local/bin/factory-horde-factory"
CHANGE = "/usr/local/bin/factory-horde-change"
OTHER = "ghcr.io/example/other-factory@sha256:" + "1" * 64
SPECIFICATION = "# Bakery\n"
FIRST = "Make the header navy and add an FAQ section"
SECOND = "Add a map under the contact section"
BOTH = "send either a specification or a change with its base, not both"
CHANGE_ERROR = "change must be a non-empty string"
BASE_ERROR = "base must be the id of a build, a canonical UUID"
SPECIFICATION_ERROR = "expected an object with a non-empty specification"
BASE_UNAVAILABLE = "the base build is not available"
NO_CHANGE = "this factory does not change projects"
CHANGE_CONFLICT = "another change was already built under this id"
SPECIFICATION_CONFLICT = "another specification was already built under this id"


class ChangeTests(RunnerCase):
    def folder(self, build_id: str) -> Path:
        return self.root / "data" / "builds" / build_id

    def completed(self, build_id: str) -> dict[str, Any]:
        view = self.wait_until_finished(build_id)
        self.assertEqual(view["status"], "completed", view)
        return view

    def finished_build(self) -> str:
        """A completed ordinary build of SPECIFICATION."""
        build_id = self.build(SPECIFICATION)
        self.completed(build_id)
        return build_id

    def test_a_request_carries_a_specification_or_a_change_with_its_base(self):
        self.start()
        base = str(uuid.uuid4())
        bodies: list[tuple[object, str]] = [
            ({}, SPECIFICATION_ERROR),
            ({"specification": SPECIFICATION, "change": SECOND, "base": base}, BOTH),
            ({"specification": SPECIFICATION, "base": base}, BOTH),
            ({"specification": SPECIFICATION, "change": SECOND}, BOTH),
            ({"base": base}, CHANGE_ERROR),
            ({"change": " \n", "base": base}, CHANGE_ERROR),
            ({"change": 7, "base": base}, CHANGE_ERROR),
            ({"change": None, "base": base}, CHANGE_ERROR),
            ({"change": SECOND}, BASE_ERROR),
            ({"change": SECOND, "base": None}, BASE_ERROR),
            ({"change": SECOND, "base": 7}, BASE_ERROR),
            ({"change": SECOND, "base": "not-a-uuid"}, BASE_ERROR),
            ({"change": SECOND, "base": base.upper()}, BASE_ERROR),
            ({"change": SECOND, "base": base, "api_key": 7}, "api_key must be a string"),
            (
                {"change": SECOND, "base": base, "factory": {"image": "fh-miner-pipeline:dev"}},
                "factory must be an object with a ghcr.io image pinned by sha256 digest",
            ),
        ]
        for body, error in bodies:
            with self.subTest(body=body):
                build_id = str(uuid.uuid4())
                self.assertEqual(self.call("PUT", f"/builds/{build_id}", body), (400, {"error": error}))
                self.assertEqual(self.call("GET", f"/builds/{build_id}")[0], 404)
        self.assertEqual(self.workload_runs(CHANGE), [])

    def test_a_base_that_is_not_a_completed_build_with_its_files_is_not_available(self):
        self.start()
        self.plan("build", exit=3)
        failed = self.build()
        self.wait_until_finished(failed)
        self.plan("build", files={"/output/index.html": "x"}, sleep=10)
        running = self.build()
        # Its container has started, so it has read its plan.
        wait_for(lambda: any(self.runner.sandbox.name("build", running) in run for run in self.workload_runs(FACTORY)))
        self.plan("build", files={"/output/index.html": "<h1>Bakery</h1>"})
        gone = self.finished_build()
        (self.folder(gone) / "output" / "index.html").unlink()
        (self.folder(gone) / "output").rmdir()
        cases = {"missing": str(uuid.uuid4()), "failed": failed, "running": running, "files gone": gone}
        for name, base in cases.items():
            with self.subTest(name):
                build_id = str(uuid.uuid4())
                answer = self.call("PUT", f"/builds/{build_id}", {"change": SECOND, "base": base})
                self.assertEqual(answer, (409, {"error": BASE_UNAVAILABLE}))
                self.assertEqual(self.call("GET", f"/builds/{build_id}")[0], 404)
                self.assertFalse(self.folder(build_id).exists())
        build_id = str(uuid.uuid4())
        answer = self.call("PUT", f"/builds/{build_id}", {"change": SECOND, "base": build_id})
        self.assertEqual(answer, (409, {"error": BASE_UNAVAILABLE}))
        self.assertEqual(self.workload_runs(CHANGE), [])

    def test_a_change_gets_the_project_the_specification_and_the_earlier_requests(self):
        self.plan("build", files={"/output/index.html": "<h1>Bakery</h1>", "/output/assets/style.css": "h1 {}"})
        self.start(miner_hotkey="5Fminer")
        base = self.finished_build()
        self.plan("build", files={"/output/index.html": "<h1 class=navy>Bakery</h1>", "/output/faq.html": "FAQ"})
        first = self.change(base, FIRST)
        first_view = self.completed(first)
        self.plan("build", files={"/output/index.html": "<h1 class=navy>Bakery</h1><iframe></iframe>"})
        second = self.change(first, SECOND)
        second_view = self.completed(second)

        self.assertEqual((first_view["base"], second_view["base"]), (base, first))
        self.assertNotIn("base", self.call("GET", f"/builds/{base}")[1])
        self.assertEqual(len(self.workload_runs(FACTORY)), 1)
        runs = self.workload_runs(CHANGE)
        self.assertEqual(len(runs), 2)
        for run, build_id in zip(runs, (first, second), strict=True):
            self.assertIn(f"type=bind,src={self.folder(build_id) / 'input'},dst=/input,readonly", run)

        expected: dict[str, tuple[dict[str, str], list[str]]] = {
            first: ({"index.html": "<h1>Bakery</h1>", "assets/style.css": "h1 {}"}, []),
            second: ({"index.html": "<h1 class=navy>Bakery</h1>", "faq.html": "FAQ"}, [FIRST]),
        }
        request = {first: FIRST, second: SECOND}
        for build_id, (project, earlier) in expected.items():
            with self.subTest(build=build_id):
                given = self.folder(build_id) / "input"
                copied = {
                    str(path.relative_to(given / "project")): path.read_text()
                    for path in (given / "project").rglob("*")
                    if path.is_file()
                }
                self.assertEqual(copied, project)
                self.assertEqual((given / "specification.md").read_text(), SPECIFICATION)
                change = json.loads((given / "change.json").read_text())
                self.assertEqual(change, {"version": 1, "request": request[build_id], "earlier_requests": earlier})
                task = json.loads((given / "task.json").read_text())
                self.assertEqual(task["factory_job_id"], build_id)
                self.assertEqual(task["miner_hotkey"], "5Fminer")
                self.assertEqual(task["specification_sha256"], hashlib.sha256(SPECIFICATION.encode()).hexdigest())
        # The base keeps its own project.
        self.assertEqual((self.folder(base) / "output" / "index.html").read_text(), "<h1>Bakery</h1>")
        self.assertEqual(
            sorted(path.name for path in self.folder(base).glob("input/*")), ["specification.md", "task.json"]
        )
        self.assertEqual(self.call("GET", f"/builds/{second}/artifact")[0], 200)

    def test_the_same_change_again_starts_nothing_and_another_one_conflicts(self):
        self.start()
        base, other = self.finished_build(), self.finished_build()
        build_id = self.change(base, SECOND)
        self.completed(build_id)
        again = {"change": SECOND, "base": base, "api_key": "sk-ant-api03-dummy-key", "factory": {"image": OTHER}}
        status, view = self.call("PUT", f"/builds/{build_id}", again)
        self.assertEqual((status, view["status"], view["base"], view["paid_with"]), (200, "completed", base, "runner"))
        conflicts: list[tuple[dict[str, object], str]] = [
            ({"change": FIRST, "base": base}, CHANGE_CONFLICT),
            ({"change": SECOND, "base": other}, CHANGE_CONFLICT),
            ({"specification": SPECIFICATION}, SPECIFICATION_CONFLICT),
        ]
        for body, error in conflicts:
            with self.subTest(body=body):
                self.assertEqual(self.call("PUT", f"/builds/{build_id}", body), (409, {"error": error}))
        answer = self.call("PUT", f"/builds/{base}", {"change": SECOND, "base": other})
        self.assertEqual(answer, (409, {"error": CHANGE_CONFLICT}))
        self.assertEqual(len(self.workload_runs(CHANGE)), 1)

    def test_a_change_on_an_image_known_not_to_change_answers_404(self):
        self.environment.setenv("FAKE_NO_CHANGE", "1")
        self.start()
        base = self.finished_build()
        build_id = str(uuid.uuid4())
        answer = self.call("PUT", f"/builds/{build_id}", {"change": SECOND, "base": base})
        self.assertEqual(answer, (404, {"error": NO_CHANGE}))
        self.assertEqual(self.call("GET", f"/builds/{build_id}")[0], 404)
        self.assertFalse(self.folder(build_id).exists())
        self.assertEqual(self.workload_runs(CHANGE), [])

    def test_a_change_on_an_image_found_not_to_change_fails(self):
        self.environment.setenv("FAKE_IMAGES", json.dumps({OTHER: {"id": "second", "absent": True, "changes": False}}))
        self.start()
        base = self.finished_build()
        build_id = self.change(base, SECOND, factory={"image": OTHER})
        view = self.wait_until_finished(build_id)
        self.assertEqual((view["status"], view["error"], view["base"]), ("failed", NO_CHANGE, base))
        self.assertEqual(view["factory"], {"miner_hotkey": None, "image": OTHER})
        self.assertEqual(self.workload_runs(CHANGE), [])

    def test_factories_say_whether_an_image_changes_projects(self):
        self.environment.setenv("FAKE_IMAGES", json.dumps({OTHER: {"id": "second", "changes": False}}))
        self.start()
        answers: list[tuple[int, dict[str, Any]]] = []
        for image in (IMAGE, OTHER):
            wait_for(
                lambda image=image: (
                    answers.append(self.call("POST", "/factories", {"image": image}))
                    or answers[-1][1]["status"] != "preparing"
                )
            )
        self.assertEqual(answers[0], (200, {"image": IMAGE, "status": "ready", "interviews": True, "changes": True}))
        ready = {"image": OTHER, "status": "ready", "interviews": True, "changes": False}
        self.assertEqual(answers[-1], (200, ready))
        self.assertEqual(self.log.named("runner_started")[-1]["changes"], True)
        [prepared] = self.log.named("factory_ready")
        self.assertEqual((prepared["interviews"], prepared["changes"]), (True, False))

    def test_a_change_is_read_back_after_a_restart(self):
        self.start()
        base = self.finished_build()
        first = self.change(base, FIRST)
        self.completed(first)
        self.runner.stop()
        self.start()
        view = self.call("GET", f"/builds/{first}")[1]
        self.assertEqual((view["status"], view["base"]), ("completed", base))
        self.assertEqual(self.call("PUT", f"/builds/{first}", {"change": FIRST, "base": base})[0], 200)
        self.assertEqual(self.call("PUT", f"/builds/{first}", {"change": SECOND, "base": base})[0], 409)
        second = self.change(first, SECOND)
        self.completed(second)
        change = json.loads((self.folder(second) / "input" / "change.json").read_text())
        self.assertEqual(change["earlier_requests"], [FIRST])
        self.assertEqual(len(self.workload_runs(CHANGE)), 2)
