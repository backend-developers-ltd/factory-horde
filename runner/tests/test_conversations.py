"""Interview turns through the runner's HTTP API."""

import base64
import json
import threading
import uuid
from pathlib import Path
from typing import Any

from .. import files
from .harness import BRIEF, QUESTION, Gate, RunnerCase, wait_for


class ConversationTests(RunnerCase):
    def test_turn_runs_the_interview_command_with_the_executor_flags(self):
        self.start()
        self.assertEqual(
            self.take_turn(self.turn_path(), self.conversation()), {"status": "completed", "reply": QUESTION}
        )
        [run] = self.workload_runs("/usr/local/bin/factory-horde-interview")
        network = self.runner.sandbox.name("turn", self.conversation_id, "net")
        for flag in ("--read-only", "--network", network, "ALL", "no-new-privileges", "sha256:first"):
            self.assertIn(flag, run)
        self.assertTrue(any(arg.endswith("dst=/input,readonly") for arg in run))
        sent = self.root / "data" / "conversations" / self.conversation_id / "turn" / "input" / "conversation.json"
        self.assertEqual(json.loads(sent.read_text()), self.conversation())

    def test_post_answers_at_once_and_the_reply_is_polled(self):
        self.plan("turn", files={"/output/reply.json": QUESTION}, sleep=1)
        self.start(turn_seconds=60)
        path = self.turn_path()
        status, view = self.call("POST", path, self.conversation())
        self.assertEqual((status, view["status"]), (202, "running"))
        self.assertRegex(view["deadline"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(self.call("GET", f"{path}/latest"), (200, view))
        wait_for(lambda: self.call("GET", f"{path}/latest")[1]["status"] != "running")
        self.assertEqual(self.call("GET", f"{path}/latest"), (200, {"status": "completed", "reply": QUESTION}))

    def test_new_turn_is_known_as_running_before_its_status_reaches_the_disk(self):
        self.plan("turn", files={"/output/reply.json": QUESTION}, sleep=10)
        path = self.turn_path()
        folder = self.root / "data" / "conversations" / self.conversation_id / "turn"
        gate = Gate()

        def held_remove(target: Path) -> None:
            # The admission clears the turn's folder before it writes the folder and the status.
            if target == folder:
                gate.hold()
            files.remove(target)

        self.start(remove=held_remove)
        answers: dict[str, Any] = {}
        posting = threading.Thread(
            target=lambda: answers.setdefault("post", self.call("POST", path, self.conversation()))
        )
        posting.start()
        gate.wait()
        self.assertFalse((folder / "status.json").exists())
        reading = threading.Thread(target=lambda: answers.setdefault("get", self.call("GET", f"{path}/latest")))
        reading.start()
        # Bounded: the GET waits for the admission, which holds the turn's lock.
        reading.join(1)
        gate.opened.set()
        posting.join(10)
        reading.join(10)
        status, view = answers["post"]
        self.assertEqual(status, 202)
        self.assertEqual(answers["get"], (200, view))

    def test_reply_carries_version_not_protocol_version(self):
        self.start()
        path = self.turn_path()
        self.take_turn(path, self.conversation())
        self.assertEqual(self.call("GET", f"{path}/latest"), (200, {"status": "completed", "reply": QUESTION}))
        self.assertEqual(QUESTION["version"], 1)
        old = {"protocol_version": 1, **{key: value for key, value in QUESTION.items() if key != "version"}}
        self.plan("turn", files={"/output/reply.json": old})
        view = self.take_turn(self.turn_path(), self.conversation())
        self.assertEqual(view, {"status": "failed", "error": "reply.json breaks the contract"})

    def test_reply_keeps_only_the_contract_fields(self):
        self.plan("turn", files={"/output/reply.json": {**QUESTION, "role": "customer", "specification": "x"}})
        self.start()
        self.assertEqual(self.take_turn(self.turn_path(), self.conversation())["reply"], QUESTION)

    def test_state_is_handed_back_on_the_next_turn(self):
        self.plan("turn", files={"/output/reply.json": QUESTION, "/state/notes.md": "first"})
        self.start()
        path = self.turn_path()
        self.take_turn(path, self.conversation())
        answer = {"role": "customer", "text": "Hours"}
        view = self.take_turn(path, self.conversation({**QUESTION, "role": "factory"}, answer))
        self.assertEqual(view["status"], "completed")
        self.assertEqual(self.state_seen(), ["notes.md"])

    def test_failed_turn_leaves_the_kept_state_as_it_was(self):
        self.plan("turn", files={"/output/reply.json": QUESTION, "/state/notes.md": "first"})
        self.start()
        path = self.turn_path()
        self.take_turn(path, self.conversation())
        self.plan("turn", files={"/state/notes.md": "second"}, exit=1)
        view = self.take_turn(path, self.conversation({**QUESTION, "role": "factory"}, BRIEF))
        self.assertEqual(view, {"status": "failed", "error": "the interview command exited with code 1"})
        kept = self.root / "data" / "conversations" / self.conversation_id / "state" / "notes.md"
        self.assertEqual(kept.read_text(), "first")

    def test_changed_history_or_image_starts_from_an_empty_state(self):
        self.plan("turn", files={"/output/reply.json": QUESTION, "/state/notes.md": "first"})
        self.start()
        path = self.turn_path()
        self.take_turn(path, self.conversation())
        brief = {"role": "customer", "text": "A website for my café"}
        edited = {"protocol_version": 1, "messages": [brief]}
        self.take_turn(path, edited)
        self.assertEqual(self.state_seen(), [])
        self.runner.stop()
        self.environment.setenv("FAKE_IMAGE_ID", "second")
        self.start()
        self.assertEqual(self.log.named("runner_started")[-1]["image_id"], "sha256:second")
        # The history still fits, so only the other image empties the state.
        answered = {"protocol_version": 1, "messages": [brief, {**QUESTION, "role": "factory"}, BRIEF]}
        self.take_turn(path, answered)
        self.assertEqual(self.state_seen(), [])

    def test_unusable_replies_and_state_fail_the_turn(self):
        cases: dict[str, tuple[dict[str, object], str]] = {
            "no reply": ({}, "reply.json is missing or not a regular file"),
            "linked reply": (
                {"links": {"/output/reply.json": "/etc/hosts"}},
                "reply.json is missing or not a regular file",
            ),
            "no kind": (
                {"files": {"/output/reply.json": {"version": 1, "text": "hi"}}},
                "reply.json breaks the contract",
            ),
            "linked state": (
                {"files": {"/output/reply.json": QUESTION}, "links": {"/state/link": "/etc/hosts"}},
                "the state folder holds something other than plain files and folders",
            ),
        }
        self.start()
        for name, (plan, error) in cases.items():
            with self.subTest(name):
                self.plan("turn", **plan)
                view = self.take_turn(self.turn_path(), self.conversation())
                self.assertEqual(view, {"status": "failed", "error": error})

    def test_question_after_finish_fails_the_turn(self):
        self.start()
        view = self.take_turn(self.turn_path(), self.conversation(finish=True))
        self.assertEqual(view, {"status": "failed", "error": "a question after the customer asked to build"})

    def test_turn_over_time_fails_and_removes_the_container(self):
        self.plan("turn", files={"/output/reply.json": QUESTION}, sleep=10)
        # Long enough for the container to start on a slow machine: the limit also covers the network setup.
        self.start(turn_seconds=3)
        view = self.take_turn(self.turn_path(), self.conversation())
        self.assertEqual(view, {"status": "failed", "error": "no reply within 3 s"})
        self.assertIn(["rm", "--force", self.runner.sandbox.name("turn", self.conversation_id)], self.calls())

    def test_second_turn_of_a_conversation_at_the_same_time_is_refused(self):
        self.plan("turn", files={"/output/reply.json": QUESTION}, sleep=1)
        self.start()
        path = self.turn_path()
        self.assertEqual(self.call("POST", path, self.conversation())[0], 202)
        self.assertEqual(self.call("POST", path, self.conversation())[0], 409)
        self.assertEqual(self.call("DELETE", f"/conversations/{self.conversation_id}")[0], 409)
        wait_for(lambda: self.call("GET", f"{path}/latest")[1]["status"] != "running")
        self.assertEqual(self.call("GET", f"{path}/latest")[1]["status"], "completed")
        self.assertEqual(len(self.workload_runs("/usr/local/bin/factory-horde-interview")), 1)

    def test_malformed_conversation_is_refused_without_running_anything(self):
        self.start()
        path = self.turn_path()
        status, _ = self.call("POST", path, {"protocol_version": 1, "messages": []})
        self.assertEqual(status, 400)
        self.assertEqual(self.workload_runs("/usr/local/bin/factory-horde-interview"), [])
        self.assertEqual(self.call("GET", f"{path}/latest")[0], 404)

    def test_factory_without_interview_command_answers_404(self):
        self.environment.setenv("FAKE_NO_INTERVIEW", "1")
        self.start()
        self.assertEqual(self.call("POST", self.turn_path(), self.conversation())[0], 404)

    def test_conversation_without_a_turn_answers_404(self):
        self.start()
        status, body = self.call("GET", f"{self.turn_path()}/latest")
        self.assertEqual((status, body), (404, {"error": "this conversation has no turn"}))

    def test_forgetting_a_conversation_removes_its_folder_and_its_turn(self):
        self.start()
        path = self.turn_path()
        self.take_turn(path, self.conversation())
        self.assertEqual(self.call("DELETE", f"/conversations/{self.conversation_id}")[0], 204)
        self.assertFalse((self.root / "data" / "conversations" / self.conversation_id).exists())
        self.assertEqual(self.call("GET", f"{path}/latest")[0], 404)

    def test_completed_reply_is_still_answered_after_a_restart(self):
        self.start()
        path = self.turn_path()
        self.take_turn(path, self.conversation())
        self.runner.stop()
        self.start()
        self.assertEqual(self.call("GET", f"{path}/latest"), (200, {"status": "completed", "reply": QUESTION}))

    def test_options_are_served_with_the_reply_also_after_a_restart(self):
        picture = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0" * 8).decode()
        option = {
            "label": "Hours",
            "description": "When it is open.",
            "image": {"media_type": "image/png", "data": picture},
        }
        question = {**QUESTION, "options": [option]}
        self.plan("turn", files={"/output/reply.json": {**question, "options": [{**option, "extra": 1}]}})
        self.start()
        path = self.turn_path()
        self.assertEqual(self.take_turn(path, self.conversation()), {"status": "completed", "reply": question})
        self.runner.stop()
        self.start()
        self.assertEqual(self.call("GET", f"{path}/latest"), (200, {"status": "completed", "reply": question}))

    def test_broken_options_fail_the_turn(self):
        self.plan("turn", files={"/output/reply.json": {**QUESTION, "options": [{"label": ""}]}})
        self.start()
        view = self.take_turn(self.turn_path(), self.conversation())
        error = "reply.json breaks the contract: every option needs a label of at most 80 characters"
        self.assertEqual(view, {"status": "failed", "error": error})

    def test_turn_running_when_the_runner_stopped_fails_after_a_restart(self):
        conversation_id = str(uuid.uuid4())
        folder = self.root / "data" / "conversations" / conversation_id / "turn"
        folder.mkdir(parents=True)
        (folder / "status.json").write_text(json.dumps({"status": "running", "deadline": "2026-12-03T11:15:00Z"}))
        self.start()
        view = self.call("GET", f"/conversations/{conversation_id}/turns/latest")
        self.assertEqual(view, (200, {"status": "failed", "error": "the runner restarted during the turn"}))
        self.assertEqual(json.loads((folder / "status.json").read_text())["status"], "failed")

    def test_stopping_the_runner_fails_a_running_turn_and_removes_its_container(self):
        self.plan("turn", files={"/output/reply.json": QUESTION}, sleep=10)
        self.start()
        path = self.turn_path()
        self.assertEqual(self.call("POST", path, self.conversation())[0], 202)
        wait_for(lambda: self.workload_runs("/usr/local/bin/factory-horde-interview"))
        self.runner.stop()
        self.assertEqual(
            self.call("GET", f"{path}/latest"),
            (200, {"status": "failed", "error": "the runner stopped during the turn"}),
        )
        wait_for(lambda: (self.fake / f"removed-{self.runner.sandbox.name('turn', self.conversation_id)}").exists())
        record = self.root / "data" / "conversations" / self.conversation_id / "turn" / "status.json"
        self.assertEqual(json.loads(record.read_text())["error"], "the runner stopped during the turn")

    def test_ids_must_be_canonical_uuids(self):
        self.start()
        for path in ("/conversations/..%2F..%2Fetc/turns", f"/conversations/{str(uuid.uuid4()).upper()}/turns"):
            with self.subTest(path):
                self.assertEqual(self.call("POST", path, self.conversation())[0], 400)
                self.assertEqual(self.call("GET", f"{path}/latest")[0], 400)
