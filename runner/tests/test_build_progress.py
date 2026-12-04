"""A build's progress: the factory's progress lines, as GET /builds/{id} shows them."""

import io
import json
import re
import sys
import uuid
from datetime import UTC, datetime
from typing import Any, cast
from unittest.mock import patch

from ..builds import Build
from .harness import RunnerCase, wait_for

UTC_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


def progress(text: object) -> str:
    """A progress line as a factory prints it."""
    return json.dumps({"event": "progress", "text": text})


class BuildProgressTests(RunnerCase):
    def texts(self, view: dict[str, Any]) -> list[str]:
        """The texts of a build view's progress, in order."""
        return [entry["text"] for entry in view["progress"]]

    def logged(self, event: str) -> list[dict[str, object]]:
        """The runner's log lines with this event so far."""
        # The harness puts a StringIO in place of stdout, where the runner logs.
        lines = cast(io.StringIO, sys.stdout).getvalue().splitlines()
        records = [cast(dict[str, object], json.loads(line)) for line in lines if line.startswith("{")]
        return [record for record in records if record["event"] == event]

    def test_progress_shows_while_the_build_runs_and_after_it_completed(self):
        before = datetime.now(UTC).replace(microsecond=0)
        self.plan(
            "build",
            lines=["Starting", progress("Planning the project"), progress("Writing the code")],
            hold="release",
            after=[progress("Checking the project")],
            files={"/output/index.html": "x"},
        )
        self.start()
        build_id = self.build()
        views: list[dict[str, Any]] = []
        wait_for(lambda: views.append(self.call("GET", f"/builds/{build_id}")[1]) or len(views[-1]["progress"]) == 2)
        self.assertEqual(views[-1]["status"], "running")
        self.assertEqual(self.texts(views[-1]), ["Planning the project", "Writing the code"])
        (self.fake / "release").touch()
        view = self.wait_until_finished(build_id)
        after = datetime.now(UTC)
        self.assertEqual(view["status"], "completed")
        self.assertEqual(self.texts(view), ["Planning the project", "Writing the code", "Checking the project"])
        times = [entry["time"] for entry in view["progress"]]
        self.assertTrue(all(UTC_TIME.fullmatch(moment) for moment in times), times)
        self.assertEqual(times, sorted(times))
        moments = [datetime.strptime(moment, "%Y-%m-%dT%H:%M:%S%z") for moment in times]
        self.assertTrue(all(before <= moment <= after for moment in moments), times)
        self.assertEqual(sorted(view["progress"][0]), ["text", "time"])
        log = (self.root / "data" / "builds" / build_id / "factory.log").read_text()
        self.assertIn(progress("Checking the project"), log)

    def test_only_well_formed_progress_lines_count(self):
        deep = '{"a":' * 5000 + "1" + "}" * 5000
        ignored = {
            "plain text": "Planning the project",
            "other event": json.dumps({"event": "log", "text": "x"}),
            "no event": json.dumps({"text": "x"}),
            "broken json": '{"event": "progress", "text": "x"',
            "array": json.dumps([{"event": "progress", "text": "x"}]),
            "string": json.dumps("progress"),
            "text after the object": progress("x") + " trailing",
            "missing text": json.dumps({"event": "progress"}),
            "number text": progress(3),
            "list text": progress(["x"]),
            "empty text": progress(""),
            "blank text": progress(" \t\n "),
            "too deep": deep,
        }
        lines = [progress("first")]
        for name, line in ignored.items():
            lines += [line, progress(f"after {name}")]
        lines.append("  " + json.dumps({"text": "  padded  ", "event": "progress", "extra": 1}) + "  ")
        last = [[progress("no newline at the end"), 1]]
        self.plan("build", lines=lines, write=last, files={"/output/index.html": "x"})
        self.start()
        view = self.wait_until_finished(self.build())
        self.assertEqual(view["status"], "completed")
        expected = ["first", *(f"after {name}" for name in ignored), "padded", "no newline at the end"]
        self.assertEqual(self.texts(view), expected)

    def test_long_text_is_cut_to_500_characters(self):
        self.plan("build", lines=[progress("  " + "a" * 499 + "bcd  ")], files={"/output/index.html": "x"})
        self.start()
        view = self.wait_until_finished(self.build())
        self.assertEqual(self.texts(view), ["a" * 499 + "b"])

    def test_progress_stops_at_500_entries(self):
        lines = [progress(f"step {number}") for number in range(520)]
        self.plan("build", lines=lines, files={"/output/index.html": "x"})
        self.start()
        build_id = self.build()
        view = self.wait_until_finished(build_id)
        self.assertEqual(view["status"], "completed")
        self.assertEqual(self.texts(view), [f"step {number}" for number in range(500)])
        self.assertEqual(len(self.logged("progress_limit")), 1)

    def test_endless_line_breaks_neither_the_build_nor_the_progress_after_it(self):
        hidden = progress("inside the long line")
        write = [["x" * 1000, 3000], [hidden, 1], ["\n", 1]]
        cases = {
            "ended by a newline": ({"after": [progress("after the long line")]}, ["before", "after the long line"]),
            "never ended": ({"write": [*write[:2], ["y" * 1000, 3000]]}, ["before"]),
        }
        self.start()
        for name, (plan, expected) in cases.items():
            with self.subTest(name):
                self.plan("build", **{"lines": [progress("before")], "write": write, **plan}, files={"/output/a": "x"})
                build_id = self.build()
                view = self.wait_until_finished(build_id)
                self.assertEqual(view["status"], "completed")
                self.assertEqual(self.texts(view), expected)
                size = (self.root / "data" / "builds" / build_id / "factory.log").stat().st_size
                self.assertGreater(size, 3_000_000)

    def test_progress_is_kept_after_the_runner_restarts(self):
        self.plan("build", lines=[progress("Planning"), progress("Writing")], files={"/output/index.html": "x"})
        self.start()
        build_id = self.build()
        view = self.wait_until_finished(build_id)
        self.assertEqual(self.texts(view), ["Planning", "Writing"])
        self.runner.stop()
        self.start()
        self.assertEqual(self.call("GET", f"/builds/{build_id}"), (200, view))

    def test_status_saved_without_progress_reads_as_an_empty_list(self):
        build_id = str(uuid.uuid4())
        folder = self.root / "data" / "builds" / build_id
        folder.mkdir(parents=True)
        record: dict[str, object] = {"id": build_id, "specification_sha256": "0", "status": "completed", "factory": {}}
        (folder / "status.json").write_text(json.dumps(record))
        self.start()
        self.assertEqual(
            self.call("GET", f"/builds/{build_id}"), (200, {"status": "completed", "factory": {}, "progress": []})
        )

    def test_progress_that_cannot_be_saved_is_logged_and_the_build_goes_on(self):
        self.plan("build", lines=[progress("Planning")], files={"/output/index.html": "x"})
        self.start()
        save = Build.save

        def failing_save(build: Build) -> None:
            if build.status == "running" and build.progress:
                raise OSError("the disk is full")
            save(build)

        with patch.object(Build, "save", failing_save):
            view = self.wait_until_finished(self.build())
        self.assertEqual((view["status"], view["progress"]), ("completed", []))
        self.assertTrue(self.logged("progress_not_saved"))
