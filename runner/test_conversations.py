"""Interview turns through the runner's HTTP API."""

import json
import os
import threading
import uuid

from .harness import BRIEF, QUESTION, RunnerCase, wait_for


class ConversationTests(RunnerCase):
    def test_turn_runs_the_interview_command_with_the_executor_flags(self):
        self.start()
        status, reply = self.call("POST", self.turn_path(), self.conversation())
        self.assertEqual(status, 200)
        self.assertEqual(reply, QUESTION)
        [run] = self.workload_runs("/usr/local/bin/factory-horde-interview")
        network = self.runner.sandbox.name("turn", self.conversation_id, "net")
        for flag in ("--read-only", "--network", network, "ALL", "no-new-privileges", "sha256:first"):
            self.assertIn(flag, run)
        self.assertTrue(any(arg.endswith("dst=/input,readonly") for arg in run))
        sent = self.root / "data" / "conversations" / self.conversation_id / "turn" / "input" / "conversation.json"
        self.assertEqual(json.loads(sent.read_text()), self.conversation())

    def test_reply_keeps_only_the_contract_fields(self):
        self.plan("turn", files={"/output/reply.json": {**QUESTION, "role": "customer", "specification": "x"}})
        self.start()
        self.assertEqual(self.call("POST", self.turn_path(), self.conversation()), (200, QUESTION))

    def test_state_is_handed_back_on_the_next_turn(self):
        self.plan("turn", files={"/output/reply.json": QUESTION, "/state/notes.md": "first"})
        self.start()
        path = self.turn_path()
        self.call("POST", path, self.conversation())
        answer = {"role": "customer", "text": "Hours"}
        self.assertEqual(self.call("POST", path, self.conversation({**QUESTION, "role": "factory"}, answer))[0], 200)
        self.assertEqual(self.state_seen(), ["notes.md"])

    def test_failed_turn_leaves_the_kept_state_as_it_was(self):
        self.plan("turn", files={"/output/reply.json": QUESTION, "/state/notes.md": "first"})
        self.start()
        path = self.turn_path()
        self.call("POST", path, self.conversation())
        self.plan("turn", files={"/state/notes.md": "second"}, exit=1)
        status, body = self.call("POST", path, self.conversation({**QUESTION, "role": "factory"}, BRIEF))
        self.assertEqual((status, body), (502, {"error": "the interview command exited with code 1"}))
        kept = self.root / "data" / "conversations" / self.conversation_id / "state" / "notes.md"
        self.assertEqual(kept.read_text(), "first")

    def test_changed_history_or_image_starts_from_an_empty_state(self):
        self.plan("turn", files={"/output/reply.json": QUESTION, "/state/notes.md": "first"})
        self.start()
        path = self.turn_path()
        self.call("POST", path, self.conversation())
        edited = {"protocol_version": 1, "messages": [{"role": "customer", "text": "A website for my café"}]}
        self.call("POST", path, edited)
        self.assertEqual(self.state_seen(), [])
        self.runner.sandbox.image_id = "sha256:second"
        self.call("POST", path, edited)
        self.assertEqual(self.state_seen(), [])

    def test_unusable_replies_and_state_fail_the_turn(self):
        cases: dict[str, tuple[dict[str, object], str]] = {
            "no reply": ({}, "reply.json is missing or not a regular file"),
            "linked reply": (
                {"links": {"/output/reply.json": "/etc/hosts"}},
                "reply.json is missing or not a regular file",
            ),
            "no kind": (
                {"files": {"/output/reply.json": {"protocol_version": 1, "text": "hi"}}},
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
                self.assertEqual(self.call("POST", self.turn_path(), self.conversation()), (502, {"error": error}))

    def test_question_after_finish_fails_the_turn(self):
        self.start()
        status, body = self.call("POST", self.turn_path(), self.conversation(finish=True))
        self.assertEqual((status, body), (502, {"error": "a question after the customer asked to build"}))

    def test_turn_over_time_fails_and_removes_the_container(self):
        self.plan("turn", files={"/output/reply.json": QUESTION}, sleep=10)
        self.start(turn_seconds=0.3)
        status, body = self.call("POST", self.turn_path(), self.conversation())
        self.assertEqual((status, body), (502, {"error": "no reply within 0.3 s"}))
        self.assertIn(["rm", "--force", self.runner.sandbox.name("turn", self.conversation_id)], self.calls())

    def test_second_turn_of_a_conversation_at_the_same_time_is_refused(self):
        self.plan("turn", files={"/output/reply.json": QUESTION}, sleep=1)
        self.start()
        path = self.turn_path()
        results: list[tuple[int, object]] = []
        first = threading.Thread(target=lambda: results.append(self.call("POST", path, self.conversation())))
        first.start()
        wait_for(lambda: self.workload_runs("/usr/local/bin/factory-horde-interview"))
        self.assertEqual(self.call("POST", path, self.conversation())[0], 409)
        first.join()
        self.assertEqual(results[0][0], 200)

    def test_malformed_conversation_is_refused_without_running_anything(self):
        self.start()
        status, _ = self.call("POST", self.turn_path(), {"protocol_version": 1, "messages": []})
        self.assertEqual(status, 400)
        self.assertEqual(self.workload_runs("/usr/local/bin/factory-horde-interview"), [])

    def test_factory_without_interview_command_answers_404(self):
        os.environ["FAKE_NO_INTERVIEW"] = "1"
        self.start()
        self.assertEqual(self.call("POST", self.turn_path(), self.conversation())[0], 404)

    def test_forgetting_a_conversation_removes_its_folder(self):
        self.start()
        path = self.turn_path()
        self.call("POST", path, self.conversation())
        self.assertEqual(self.call("DELETE", f"/conversations/{self.conversation_id}")[0], 204)
        self.assertFalse((self.root / "data" / "conversations" / self.conversation_id).exists())

    def test_ids_must_be_canonical_uuids(self):
        self.start()
        for path in ("/conversations/..%2F..%2Fetc/turns", f"/conversations/{str(uuid.uuid4()).upper()}/turns"):
            with self.subTest(path):
                self.assertEqual(self.call("POST", path, self.conversation())[0], 400)
