"""How a turn begins and ends next to a stop, a DELETE or a GET: each test holds one thread at a chosen point."""

import fcntl
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

from .. import conversations, files, sandbox
from ..conversations import Turn
from .harness import QUESTION, RunnerCase, wait_for

INTERVIEW = "/usr/local/bin/factory-horde-interview"
FACTORY_QUESTION = {**QUESTION, "role": "factory"}
ANSWER = {"role": "customer", "text": "Hours"}


class Gate:
    """Holds the thread that reaches it until the test opens it."""

    def __init__(self) -> None:
        self.reached = threading.Event()
        self.opened = threading.Event()

    def hold(self) -> None:
        """Called by the held thread.

        Raises:
            AssertionError: The test never opened the gate.
        """
        self.reached.set()
        if not self.opened.wait(10):
            raise AssertionError("the gate was never opened")

    def wait(self) -> None:
        """Called by the test: wait until a thread is held.

        Raises:
            AssertionError: Nothing reached the gate.
        """
        if not self.reached.wait(10):
            raise AssertionError("nothing reached the gate")


class LifecycleTests(RunnerCase):
    def kept(self) -> Path:
        """The current conversation's folder."""
        return self.root / "data" / "conversations" / self.conversation_id

    def in_thread(self, answers: dict[str, Any], name: str, method: str, path: str, body: object = None):
        """Make one API call in a thread of its own; its answer lands in answers[name]."""

        def call() -> None:
            answers[name] = self.call(method, path, body)

        thread = threading.Thread(target=call)
        thread.start()
        return thread

    def assert_data_folder_free(self) -> None:
        with (self.root / "data" / "runner.lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_turn_stopped_before_its_state_is_kept_leaves_the_state_as_it_was(self):
        self.plan("turn", files={"/output/reply.json": QUESTION, "/state/notes.md": "first"})
        self.start()
        path = self.turn_path()
        self.take_turn(path, self.conversation())
        folder = self.kept()
        record = (folder / "state.json").read_text()
        events: list[str] = []
        log = conversations.log

        def recorded(event: str, **fields: object) -> None:
            events.append(event)
            log(event, **fields)

        gate = Gate()
        unlock = files.unlock

        def held_unlock(target: Path) -> None:
            # Right after the container exited, before the worker decides how the turn ended.
            if target == folder / "turn" / "state":
                gate.hold()
            unlock(target)

        self.plan("turn", files={"/output/reply.json": QUESTION, "/state/notes.md": "second"})
        retry = self.conversation(FACTORY_QUESTION, ANSWER)
        with patch.object(files, "unlock", held_unlock), patch.object(conversations, "log", recorded):
            self.assertEqual(self.call("POST", path, retry)[0], 202)
            gate.wait()
            self.runner.conversations.stop()
            gate.opened.set()
            wait_for(lambda: {"turn", "turn_failed"} & set(events))
        self.assertEqual(self.call("GET", f"{path}/latest")[1]["status"], "failed")
        self.assertEqual((folder / "state" / "notes.md").read_text(), "first")
        self.assertEqual((folder / "state.json").read_text(), record)
        self.runner.stop()
        self.start()
        self.assertEqual(self.take_turn(path, retry)["status"], "completed")
        self.assertEqual(self.state_seen(), ["notes.md"])

    def test_turn_read_while_its_conversation_is_deleted_is_gone_once_delete_answers(self):
        self.start()
        path = self.turn_path()
        self.take_turn(path, self.conversation())
        folder = self.kept()
        gate = Gate()
        remove = files.remove

        def held_remove(target: Path) -> None:
            if target == folder:
                gate.hold()
            remove(target)

        answers: dict[str, Any] = {}
        with patch.object(files, "remove", held_remove):
            deleting = self.in_thread(answers, "delete", "DELETE", f"/conversations/{self.conversation_id}")
            gate.wait()
            reading = self.in_thread(answers, "racing", "GET", f"{path}/latest")
            # Bounded: before the fix the GET answers at once; after it, it waits for the DELETE.
            reading.join(1)
            gate.opened.set()
            deleting.join(10)
            reading.join(10)
        self.assertEqual(answers["delete"][0], 204)
        self.assertFalse(folder.exists())
        self.assertEqual(self.call("GET", f"{path}/latest")[0], 404)

    def test_stop_during_admission_waits_for_the_turn_and_runs_every_cleanup(self):
        self.plan("build", files={"/output/index.html": "x"}, sleep=10)
        self.start()
        build_id = self.build()
        wait_for(lambda: self.workload_runs("/usr/local/bin/factory-horde-factory"))
        path = self.turn_path()
        turn_folder = self.kept() / "turn"
        gate = Gate()
        remove = files.remove

        def held_remove(target: Path) -> None:
            # Admission clears an earlier turn's folder before it writes the new one.
            if target == turn_folder:
                gate.hold()
            remove(target)

        errors: list[BaseException] = []

        def stop() -> None:
            try:
                self.runner.stop()
            except BaseException as error:  # noqa: BLE001 - the test reports it
                errors.append(error)

        answers: dict[str, Any] = {}
        with patch.object(files, "remove", held_remove):
            posting = self.in_thread(answers, "post", "POST", path, self.conversation())
            gate.wait()
            stopping = threading.Thread(target=stop)
            stopping.start()
            # Bounded: after the fix stop() waits for the admission to finish.
            stopping.join(1)
            gate.opened.set()
            posting.join(10)
            stopping.join(10)
        self.assertEqual(errors, [])
        status, view = answers["post"]
        self.assertEqual((status, view["status"]), (202, "running"))
        self.assert_data_folder_free()
        self.assertEqual(self.call("GET", f"/builds/{build_id}")[1]["error"], "the runner stopped during the build")
        self.assertEqual(
            self.call("GET", f"{path}/latest"),
            (200, {"status": "failed", "error": "the runner stopped during the turn"}),
        )

    def test_turn_posted_after_the_runner_began_stopping_is_refused(self):
        self.start()
        self.runner.conversations.stop()
        path = self.turn_path()
        self.assertEqual(self.call("POST", path, self.conversation()), (503, {"error": "the runner is stopping"}))
        self.assertEqual(self.workload_runs(INTERVIEW), [])
        self.assertEqual(self.call("GET", f"{path}/latest")[0], 404)

    def test_runner_stop_runs_every_cleanup_step_when_one_fails(self):
        self.start()

        def broken() -> None:
            raise OSError("the disk is gone")

        cleanups = len([call for call in self.calls() if call[:2] == ["ps", "--all"]])
        with patch.object(self.runner.builds, "stop", broken):
            self.runner.stop()
        self.assertEqual(len([call for call in self.calls() if call[:2] == ["ps", "--all"]]), cleanups + 1)
        self.assert_data_folder_free()

    def test_slow_network_setup_counts_against_the_turn_deadline(self):
        self.start(turn_seconds=1)
        gate = Gate()
        docker = sandbox.docker

        def held_docker(*arguments: str, check: bool = True, timeout: float = 600):
            if arguments[:2] == ("network", "create"):
                gate.hold()
            return docker(*arguments, check=check, timeout=timeout)

        path = self.turn_path()
        with patch.object(sandbox, "docker", held_docker):
            status, view = self.call("POST", path, self.conversation())
            self.assertEqual(status, 202)
            gate.wait()
            # The shown deadline drops the fraction of a second, so the enforced one is less than 1 s later.
            shown = datetime.fromisoformat(view["deadline"])
            wait_for(lambda: datetime.now(UTC) > shown + timedelta(seconds=1), seconds=5)
            gate.opened.set()
            views: list[dict[str, Any]] = []
            wait_for(lambda: views.append(self.call("GET", f"{path}/latest")[1]) or views[-1]["status"] != "running")
        self.assertEqual(views[-1], {"status": "failed", "error": "no reply within 1 s"})
        self.assertEqual(self.workload_runs(INTERVIEW), [])

    def test_turn_whose_completion_cannot_be_saved_fails_and_keeps_the_old_state(self):
        self.plan("turn", files={"/output/reply.json": QUESTION, "/state/notes.md": "first"})
        self.start()
        path = self.turn_path()
        self.take_turn(path, self.conversation())
        folder = self.kept()
        record = (folder / "state.json").read_text()
        self.plan("turn", files={"/output/reply.json": QUESTION, "/state/notes.md": "second"})
        save = Turn.save

        def failing_save(turn: Turn) -> None:
            if turn.status != "running":
                raise OSError("the disk is full")
            save(turn)

        with patch.object(Turn, "save", failing_save):
            view = self.take_turn(path, self.conversation(FACTORY_QUESTION, ANSWER))
        self.assertEqual(view, {"status": "failed", "error": "the turn's status could not be saved: the disk is full"})
        self.assertEqual((folder / "state" / "notes.md").read_text(), "first")
        self.assertEqual((folder / "state.json").read_text(), record)
        self.runner.stop()
        self.start()
        self.assertEqual(self.call("GET", f"{path}/latest")[1]["status"], "failed")

    def test_conversation_is_free_once_its_turn_shows_as_ended(self):
        self.start()
        gate = Gate()
        log = conversations.log

        def held_log(event: str, **fields: object) -> None:
            if event == "turn" and not gate.reached.is_set():
                gate.hold()
            log(event, **fields)

        path = self.turn_path()
        with patch.object(conversations, "log", held_log):
            self.assertEqual(self.call("POST", path, self.conversation())[0], 202)
            gate.wait()
            self.assertEqual(self.call("GET", f"{path}/latest")[1]["status"], "completed")
            status = self.call("POST", path, self.conversation(FACTORY_QUESTION, ANSWER))[0]
            gate.opened.set()
            self.assertEqual(status, 202)
            wait_for(lambda: self.call("GET", f"{path}/latest")[1]["status"] != "running")

    def test_state_kept_before_the_latest_factory_reply_is_not_used(self):
        self.plan("turn", files={"/output/reply.json": QUESTION, "/state/notes.md": "first"})
        self.start()
        path = self.turn_path()
        self.take_turn(path, self.conversation())
        # As if the runner died after saving the next turn's completion but before keeping its state.
        later = self.conversation(
            FACTORY_QUESTION,
            ANSWER,
            {"role": "factory", "text": "Which days?"},
            {"role": "customer", "text": "Weekdays"},
        )
        self.assertEqual(self.take_turn(path, later)["status"], "completed")
        self.assertEqual(self.state_seen(), [])
