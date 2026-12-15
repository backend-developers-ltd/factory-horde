"""Changes: PUT /builds/{id} with a change on an earlier build, which runs the image's change command."""

import json
import shutil
import uuid

from .harness import RunnerCase

CHANGE = "/usr/local/bin/factory-horde-change"
SPECIFICATION = "# Bakery\n"
REQUEST = "Make the header navy"


class ChangeTests(RunnerCase):
    def finished_build(self) -> str:
        self.plan("build", files={"/output/index.html": "<h1>Bakery</h1>"})
        build_id = self.build(SPECIFICATION)
        self.assertEqual(self.wait_until_finished(build_id)["status"], "completed")
        return build_id

    def test_a_change_runs_the_change_command_on_a_copy_of_the_base_project(self):
        self.start()
        base = self.finished_build()
        build_id = self.change(base, REQUEST)
        self.assertEqual(self.wait_until_finished(build_id)["status"], "completed")
        given = self.root / "data" / "builds" / build_id / "input"
        self.assertEqual((given / "project" / "index.html").read_text(), "<h1>Bakery</h1>")
        self.assertEqual((given / "specification.md").read_text(), SPECIFICATION)
        change = json.loads((given / "change.json").read_text())
        self.assertEqual(change, {"version": 1, "request": REQUEST, "earlier_requests": []})
        self.assertEqual(len(self.workload_runs(CHANGE)), 1)

    def test_a_change_on_a_missing_base_is_refused(self):
        self.start()
        answer = self.call("PUT", f"/builds/{uuid.uuid4()}", {"change": REQUEST, "base": str(uuid.uuid4())})
        self.assertEqual(answer, (409, {"error": "the base build is not available"}))

    def test_a_change_on_a_base_whose_files_are_gone_is_refused_and_leaves_no_folder(self):
        self.start()
        base = self.finished_build()
        shutil.rmtree(self.root / "data" / "builds" / base / "output")
        build_id = str(uuid.uuid4())
        answer = self.call("PUT", f"/builds/{build_id}", {"change": REQUEST, "base": base})
        self.assertEqual(answer, (409, {"error": "the base build is not available"}))
        self.assertFalse((self.root / "data" / "builds" / build_id).exists())

    def test_a_change_on_a_base_with_an_unreadable_file_is_refused_and_leaves_no_folder(self):
        self.start()
        base = self.finished_build()
        page = self.root / "data" / "builds" / base / "output" / "index.html"
        page.chmod(0)
        self.addCleanup(page.chmod, 0o644)
        build_id = str(uuid.uuid4())
        answer = self.call("PUT", f"/builds/{build_id}", {"change": REQUEST, "base": base})
        self.assertEqual(answer, (409, {"error": "the base build is not available"}))
        self.assertFalse((self.root / "data" / "builds" / build_id).exists())

    def test_a_change_on_an_image_without_the_change_command_answers_404(self):
        self.environment.setenv("FAKE_NO_CHANGE", "1")
        self.start()
        base = self.finished_build()
        answer = self.call("PUT", f"/builds/{uuid.uuid4()}", {"change": REQUEST, "base": base})
        self.assertEqual(answer, (404, {"error": "this factory does not change projects"}))

    def test_the_same_change_again_starts_nothing_and_another_one_conflicts(self):
        self.start()
        base = self.finished_build()
        build_id = self.change(base, REQUEST)
        self.assertEqual(self.call("PUT", f"/builds/{build_id}", {"change": REQUEST, "base": base})[0], 200)
        answer = self.call("PUT", f"/builds/{build_id}", {"change": "Add a map", "base": base})
        self.assertEqual(answer, (409, {"error": "another change was already built under this id"}))
