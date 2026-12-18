"""Builds through the runner's HTTP API."""

import json
import threading
import time
import uuid
import zipfile
from collections.abc import Callable
from io import BytesIO
from pathlib import Path

from ..builds import SUBSCRIPTION_TOKEN_REFUSED, Build, Builds
from ..factories import Factories
from ..sandbox import Sandbox
from ..settings import Settings
from .harness import IMAGE, RunnerCase, wait_for


class BuildTests(RunnerCase):
    def test_build_delivers_a_zip_and_keeps_the_log(self):
        files = {"/output/index.html": "<h1>Bakery</h1>", "/output/assets/style.css": "h1 {}"}
        self.plan("build", lines=["planning the project"], files=files)
        self.start(miner_hotkey="5Fminer")
        build_id = self.build()
        view = self.wait_until_finished(build_id)
        self.assertEqual(view["status"], "completed")
        self.assertEqual(view["factory"], {"miner_hotkey": "5Fminer", "image": IMAGE})
        self.assertIn("deadline", view)
        self.assertEqual(view["progress"], [])
        self.assertEqual(
            (self.root / "data" / "builds" / build_id / "factory.log").read_text(), "planning the project\n"
        )
        status, data = self.call("GET", f"/builds/{build_id}/artifact")
        self.assertEqual(status, 200)
        with zipfile.ZipFile(BytesIO(data)) as archive:
            self.assertEqual(archive.read("index.html"), b"<h1>Bakery</h1>")
            self.assertEqual(sorted(archive.namelist()), ["assets/", "assets/style.css", "index.html"])
        task = json.loads((self.root / "data" / "builds" / build_id / "input" / "task.json").read_text())
        self.assertEqual((task["factory_job_id"], task["miner_hotkey"]), (build_id, "5Fminer"))
        self.assertNotIn("app_type", task)
        self.assertNotIn("compose", [call[0] for call in self.calls()])

    def test_repeated_put_starts_no_second_build_and_another_specification_conflicts(self):
        self.start()
        build_id = self.build()
        self.wait_until_finished(build_id)
        self.assertEqual(self.call("PUT", f"/builds/{build_id}", {"specification": "# Bakery\n"})[0], 200)
        self.assertEqual(self.call("PUT", f"/builds/{build_id}", {"specification": "# Café\n"})[0], 409)
        self.assertEqual(len(self.workload_runs("/usr/local/bin/factory-horde-factory")), 1)

    def test_api_key_that_is_not_a_string_is_refused(self):
        self.start()
        build_id = str(uuid.uuid4())
        answer = self.call("PUT", f"/builds/{build_id}", {"specification": "# Bakery\n", "api_key": 7})
        self.assertEqual(answer, (400, {"error": "api_key must be a string"}))
        self.assertEqual(self.call("GET", f"/builds/{build_id}")[0], 404)

    def test_status_says_what_pays_for_the_build(self):
        cases: dict[str, tuple[dict[str, object], str]] = {
            "no key": ({}, "runner"),
            "null key": ({"api_key": None}, "runner"),
            "blank key": ({"api_key": " \n"}, "runner"),
            "openrouter key": ({"api_key": "sk-or-v1-dummy-openrouter-key"}, "openrouter_key"),
            "api key": ({"api_key": "sk-ant-api03-dummy-customer-key"}, "api_key"),
        }
        self.start()
        for name, (key, paid_with) in cases.items():
            with self.subTest(name):
                build_id = str(uuid.uuid4())
                status, started = self.call("PUT", f"/builds/{build_id}", {"specification": "# Bakery\n", **key})
                view = self.wait_until_finished(build_id)
                self.assertEqual((status, started["paid_with"], view["paid_with"]), (202, paid_with, paid_with))

    def test_what_pays_for_a_build_is_kept_after_a_restart(self):
        self.start()
        build_id = self.build(api_key="sk-or-v1-dummy-openrouter-key")
        self.wait_until_finished(build_id)
        self.runner.stop()
        self.start()
        self.assertEqual(self.call("GET", f"/builds/{build_id}")[1]["paid_with"], "openrouter_key")

    def test_build_paid_with_a_subscription_token_is_refused(self):
        self.start()
        build_id = str(uuid.uuid4())
        body = {"specification": "# Bakery\n", "api_key": "  sk-ant-oat01-dummy-subscription-token"}
        self.assertEqual(self.call("PUT", f"/builds/{build_id}", body), (400, {"error": SUBSCRIPTION_TOKEN_REFUSED}))
        self.assertEqual(self.call("GET", f"/builds/{build_id}")[0], 404)
        self.assertEqual(self.workload_runs("/usr/local/bin/factory-horde-factory"), [])

    def test_build_saved_without_what_pays_for_it_is_shown_without_it(self):
        build_id = str(uuid.uuid4())
        folder = self.root / "data" / "builds" / build_id
        folder.mkdir(parents=True)
        record: dict[str, object] = {"id": build_id, "specification_sha256": "0", "status": "completed", "factory": {}}
        (folder / "status.json").write_text(json.dumps(record))
        self.start()
        answer = self.call("GET", f"/builds/{build_id}")
        self.assertEqual(answer, (200, {"status": "completed", "factory": {}, "progress": []}))

    def test_nothing_about_stocks_is_in_the_api(self):
        old = str(uuid.uuid4())
        folder = self.root / "data" / "builds" / old
        folder.mkdir(parents=True)
        # Saved by a runner whose builds had a stock field.
        record: dict[str, object] = {
            "id": old,
            "specification_sha256": "0",
            "status": "completed",
            "factory": {},
            "stock": "pixabay",
        }
        (folder / "status.json").write_text(json.dumps(record))
        self.environment.setenv("STOCK_PIXABAY_API_KEY", "dummy-pixabay-key")
        self.start()
        self.assertEqual(self.call("GET", f"/builds/{old}")[1], {"status": "completed", "factory": {}, "progress": []})
        build_id = str(uuid.uuid4())
        body = {"specification": "# Bakery\n", "stock": {"provider": "pixabay", "api_key": "dummy-customer-stock-key"}}
        status, view = self.call("PUT", f"/builds/{build_id}", body)
        self.assertEqual(status, 202)
        self.assertNotIn("stock", self.wait_until_finished(build_id))
        self.assertNotIn("stock", view)
        self.assertNotIn("stock", json.loads((self.root / "data" / "builds" / build_id / "status.json").read_text()))
        self.assertNotIn("dummy-customer-stock-key", json.dumps(self.calls()))
        [started] = self.log.named("build_started")
        self.assertEqual(started, {"event": "build_started", "build": build_id, "paid_by": "runner"})
        self.assertEqual(self.call("GET", "/stocks")[0], 404)

    def test_build_whose_worker_cannot_start_fails_and_drops_its_key(self):
        refused: list[Build] = []

        class UnstartableWorker(threading.Thread):
            """A build's worker that cannot start, as when the system has no threads left."""

            def __init__(self, *, target: Callable[[Build, str], None], args: tuple[Build, str], daemon: bool):
                super().__init__(target=target, args=args, daemon=daemon)
                refused.append(args[0])

            def start(self) -> None:
                raise RuntimeError("can't start new thread")

        class UnstartableBuilds(Builds):
            def __init__(self, folder: Path, sandbox: Sandbox, factories: Factories, settings: Settings):
                super().__init__(folder, sandbox, factories, settings, UnstartableWorker)

        self.start(builds_type=UnstartableBuilds)
        build_id = str(uuid.uuid4())
        body = {"specification": "# Bakery\n", "api_key": "sk-ant-api03-dummy-customer-key"}
        error = "the runner could not start the build"
        self.assertEqual(self.call("PUT", f"/builds/{build_id}", body), (500, {"error": error}))
        [build] = refused
        self.assertIsNone(build.api_key)
        saved = json.loads((self.root / "data" / "builds" / build_id / "status.json").read_text())
        self.assertEqual((saved["status"], saved["error"]), ("failed", error))
        status, view = self.call("PUT", f"/builds/{build_id}", body)
        self.assertEqual((status, view["status"], view["error"]), (200, "failed", error))
        self.assertEqual(self.workload_runs("/usr/local/bin/factory-horde-factory"), [])

    def test_build_that_cannot_be_delivered_fails(self):
        cases: dict[str, tuple[dict[str, object], str]] = {
            "exit code": ({"exit": 3}, "the factory exited with code 3"),
            "empty output": ({}, "the project cannot be delivered: the factory left no project in /output"),
            "link": (
                {"files": {"/output/index.html": "x"}, "links": {"/output/secret": "/etc/hosts"}},
                "the project cannot be delivered: secret is not a plain file or folder",
            ),
        }
        self.start()
        for name, (plan, error) in cases.items():
            with self.subTest(name):
                self.plan("build", **plan)
                build_id = self.build()
                view = self.wait_until_finished(build_id)
                self.assertEqual((view["status"], view.get("error")), ("failed", error))
                self.assertEqual(self.call("GET", f"/builds/{build_id}/artifact")[0], 409)

    def test_cancel_stops_a_running_build(self):
        self.plan("build", files={"/output/index.html": "x"}, sleep=10)
        self.start()
        build_id = self.build()
        # Its container has started: a build cancelled before that starts none.
        wait_for(lambda: self.workload_runs("/usr/local/bin/factory-horde-factory"))
        status, view = self.call("DELETE", f"/builds/{build_id}")
        self.assertEqual((status, view["status"]), (200, "cancelled"))
        wait_for(lambda: (self.fake / f"removed-{self.runner.sandbox.name('build', build_id)}").exists())
        time.sleep(0.3)
        self.assertEqual(self.call("GET", f"/builds/{build_id}")[1]["status"], "cancelled")

    def test_build_beyond_the_slots_waits(self):
        self.plan("build", files={"/output/index.html": "x"}, sleep=10)
        self.start(max_builds=1)
        first, second = self.build(), self.build()
        wait_for(lambda: self.call("GET", f"/builds/{first}")[1]["status"] == "running")
        self.assertEqual(self.call("GET", f"/builds/{second}")[1]["status"], "waiting")
        self.call("DELETE", f"/builds/{first}")
        wait_for(lambda: self.call("GET", f"/builds/{second}")[1]["status"] == "running")

    def test_build_running_when_the_runner_stopped_fails_after_a_restart(self):
        build_id = str(uuid.uuid4())
        folder = self.root / "data" / "builds" / build_id
        folder.mkdir(parents=True)
        record: dict[str, object] = {"id": build_id, "specification_sha256": "0", "status": "running", "factory": {}}
        (folder / "status.json").write_text(json.dumps(record))
        self.start()
        view = self.call("GET", f"/builds/{build_id}")[1]
        self.assertEqual((view["status"], view["error"]), ("failed", "the runner restarted during the build"))

    def test_unreadable_build_keeps_its_id_and_files_until_its_status_reads_again(self):
        build_id = str(uuid.uuid4())
        folder = self.root / "data" / "builds" / build_id
        folder.mkdir(parents=True)
        (folder / "status.json").write_text("{ damaged")
        (folder / "artifact.zip").write_bytes(b"the customer's project")
        self.start()
        self.assertEqual(self.call("PUT", f"/builds/{build_id}", {"specification": "# Something else\n"})[0], 409)
        self.assertEqual(self.call("GET", f"/builds/{build_id}")[0], 500)
        self.assertEqual(self.call("DELETE", f"/builds/{build_id}")[0], 500)
        self.assertEqual((folder / "artifact.zip").read_bytes(), b"the customer's project")
        self.assertEqual(self.workload_runs("/usr/local/bin/factory-horde-factory"), [])
        record: dict[str, object] = {"id": build_id, "specification_sha256": "0", "status": "completed", "factory": {}}
        (folder / "status.json").write_text(json.dumps(record))
        self.assertEqual(self.call("GET", f"/builds/{build_id}")[1]["status"], "completed")
        self.assertEqual(self.call("GET", f"/builds/{build_id}/artifact"), (200, b"the customer's project"))

    def test_unknown_build_answers_404(self):
        self.start()
        self.assertEqual(self.call("GET", f"/builds/{uuid.uuid4()}")[0], 404)
