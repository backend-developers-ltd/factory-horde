"""Factories named per call: POST /factories, and turns and builds that name the image they run."""

import json
import time
import uuid
from typing import Any

from ..builds import PLACEHOLDER_HOTKEY
from .harness import IMAGE, QUESTION, RunnerCase, wait_for

INTERVIEW = "/usr/local/bin/factory-horde-interview"
FACTORY = "/usr/local/bin/factory-horde-factory"
OTHER = "ghcr.io/example/other-factory@sha256:" + "1" * 64
THIRD = "ghcr.io/example/third-factory@sha256:" + "2" * 64
IMAGE_ERROR = "image must be a ghcr.io reference pinned by sha256 digest"
FACTORY_ERROR = "factory must be an object with a ghcr.io image pinned by sha256 digest"
NO_DEFAULT = "no factory named and the runner has no default"
NO_INTERVIEW = "this factory does not interview, so build straight from the brief"


class FactoryTests(RunnerCase):
    def images(self, other: dict[str, object], third: dict[str, object] | None = None) -> None:
        """What the fake docker knows of OTHER and THIRD, the images these tests name besides IMAGE."""
        self.environment.setenv("FAKE_IMAGES", json.dumps({OTHER: other, THIRD: third or {}}))

    def factory(self, image: str = OTHER) -> tuple[int, dict[str, Any]]:
        return self.call("POST", "/factories", {"image": image})

    def settled(self, image: str = OTHER) -> dict[str, Any]:
        """POST /factories until the image is no longer preparing, and return the last answer."""
        answers: list[tuple[int, dict[str, Any]]] = []
        wait_for(lambda: answers.append(self.factory(image)) or answers[-1][1]["status"] != "preparing")
        self.assertEqual(answers[-1][0], 200)
        return answers[-1][1]

    def pulls(self) -> list[list[str]]:
        return [call for call in self.calls() if call[0] == "pull"]

    def named(self, image: str = OTHER, **fields: object) -> dict[str, object]:
        """A conversation that names a factory with this image."""
        return self.conversation(factory={"image": image, **fields})

    def test_image_is_preparing_then_ready_with_whether_it_interviews(self):
        self.images(other={"id": "second", "absent": True}, third={"id": "third", "absent": True, "interviews": False})
        self.start()
        for image, interviews in ((OTHER, True), (THIRD, False)):
            with self.subTest(interviews=interviews):
                hold = self.hold_docker("pull", "--platform")
                self.assertEqual(self.factory(image), (202, {"image": image, "status": "preparing"}))
                hold.wait()
                self.assertEqual(self.factory(image), (202, {"image": image, "status": "preparing"}))
                hold.release()
                ready = {"image": image, "status": "ready", "interviews": interviews, "changes": True}
                self.assertEqual(self.settled(image), ready)
                self.assertEqual(self.factory(image), (200, ready))
                self.assertEqual(self.pulls()[-1], ["pull", "--platform", "linux/amd64", image])

    def test_only_a_ghcr_reference_pinned_by_digest_is_accepted(self):
        self.start()
        digest = "@sha256:" + "a" * 64
        bodies: list[object] = [
            [],
            {},
            {"image": 7},
            {"image": "fh-miner-pipeline:dev"},
            {"image": "docker.io/example/factory" + digest},
            {"image": "ghcr.io/example/factory:latest"},
            {"image": "ghcr.io/Example/factory" + digest},
            {"image": "ghcr.io/factory" + digest},
            {"image": "ghcr.io/example/factory@sha256:" + "A" * 64},
            {"image": "ghcr.io/example/factory" + digest + "\n"},
            {"image": "ghcr.io/" + "a/" * 500 + "factory" + digest},
        ]
        for body in bodies:
            with self.subTest(body=str(body)[:80]):
                self.assertEqual(self.call("POST", "/factories", body), (400, {"error": IMAGE_ERROR}))
        self.assertEqual(self.pulls(), [])

    def test_stopping_runner_answers_503(self):
        self.start()
        self.runner.stop()
        self.assertEqual(self.factory(), (503, {"error": "the runner is stopping"}))

    def test_failed_attempt_is_answered_once_and_tried_again(self):
        self.images(other={"id": "second", "absent": True})
        self.start()
        (self.fake / "pull-fails").touch()
        failed = self.settled()
        self.assertEqual(
            failed,
            {
                "image": OTHER,
                "status": "failed",
                "error": "docker pull failed: Error response from daemon: manifest unknown",
            },
        )
        (self.fake / "pull-fails").unlink()
        self.assertEqual(self.settled(), {"image": OTHER, "status": "ready", "interviews": True, "changes": True})
        self.assertEqual(len(self.pulls()), 2)

    def test_stop_does_not_wait_for_a_pull(self):
        self.images(other={"id": "second", "absent": True})
        self.start()
        hold = self.hold_docker("pull", "--platform")
        self.assertEqual(self.factory()[0], 202)
        hold.wait()
        started = time.monotonic()
        self.runner.stop()
        self.assertLess(time.monotonic() - started, 5)

    def test_calls_at_the_same_moment_pull_the_image_once(self):
        self.images(other={"id": "second", "absent": True})
        self.start()
        hold = self.hold_docker("pull", "--platform")
        path = self.turn_path()
        self.assertEqual(self.call("POST", path, self.named())[0], 202)
        hold.wait()
        self.assertEqual(self.factory()[0], 202)
        self.assertEqual(self.call("POST", self.turn_path(), self.named())[0], 202)
        hold.release()
        self.assertEqual(self.turn_ended(path)["status"], "completed")
        self.assertEqual(self.settled()["status"], "ready")
        self.assertEqual(len(self.pulls()), 1)

    def test_turn_runs_the_image_it_names_and_never_passes_the_factory_on(self):
        self.images(other={"id": "second"})
        self.start()
        view = self.take_turn(self.turn_path(), self.named(miner_hotkey="5Fminer"))
        self.assertEqual(view, {"status": "completed", "reply": QUESTION})
        [run] = self.workload_runs(INTERVIEW)
        self.assertEqual(run[-1], "sha256:second")
        sent = self.root / "data" / "conversations" / self.conversation_id / "turn" / "input" / "conversation.json"
        self.assertEqual(json.loads(sent.read_text()), self.conversation())

    def test_turn_on_an_image_not_ready_yet_gets_it_ready_first(self):
        self.images(other={"id": "second", "absent": True})
        self.start()
        view = self.take_turn(self.turn_path(), self.named(miner_hotkey=None))
        self.assertEqual(view, {"status": "completed", "reply": QUESTION})
        self.assertEqual(self.pulls(), [["pull", "--platform", "linux/amd64", OTHER]])
        self.assertEqual(self.workload_runs(INTERVIEW)[0][-1], "sha256:second")

    def test_turn_whose_image_cannot_be_prepared_fails(self):
        self.images(other={"id": "second", "absent": True})
        self.start()
        (self.fake / "pull-fails").touch()
        view = self.take_turn(self.turn_path(), self.named())
        error = (
            "the factory image could not be prepared: docker pull failed: Error response from daemon: manifest unknown"
        )
        self.assertEqual(view, {"status": "failed", "error": error})
        self.assertEqual(self.workload_runs(INTERVIEW), [])

    def test_turn_on_an_image_found_not_to_interview_fails(self):
        self.images(other={"id": "second", "absent": True, "interviews": False})
        self.start()
        self.assertEqual(self.take_turn(self.turn_path(), self.named()), {"status": "failed", "error": NO_INTERVIEW})
        self.assertEqual(self.workload_runs(INTERVIEW), [])

    def test_turn_on_a_ready_image_without_an_interview_command_answers_404(self):
        self.images(other={"id": "second", "interviews": False})
        self.start()
        self.assertEqual(self.settled()["interviews"], False)
        path = self.turn_path()
        self.assertEqual(self.call("POST", path, self.named()), (404, {"error": NO_INTERVIEW}))
        # The image's 404 comes before the conversation's own checks.
        broken: dict[str, object] = {"protocol_version": 1, "messages": [], "factory": {"image": OTHER}}
        self.assertEqual(self.call("POST", path, broken), (404, {"error": NO_INTERVIEW}))
        self.assertEqual(self.call("GET", f"{path}/latest")[0], 404)

    def test_malformed_factory_is_refused_first(self):
        self.start()
        factories: list[object] = [
            None,
            "ghcr.io/example/factory",
            {},
            {"image": "fh-miner-pipeline:dev"},
            {"image": OTHER, "miner_hotkey": 7},
        ]
        for factory in factories:
            with self.subTest(factory=factory):
                broken: dict[str, object] = {"protocol_version": 1, "messages": [], "factory": factory}
                self.assertEqual(self.call("POST", self.turn_path(), broken), (400, {"error": FACTORY_ERROR}))
                build_id = str(uuid.uuid4())
                body = {"specification": "# Bakery\n", "factory": factory}
                self.assertEqual(self.call("PUT", f"/builds/{build_id}", body), (400, {"error": FACTORY_ERROR}))
                self.assertEqual(self.call("GET", f"/builds/{build_id}")[0], 404)
        self.assertEqual([call for call in self.calls() if call[0] == "run"], [])

    def test_without_a_default_a_call_must_name_its_factory(self):
        self.start(image=None)
        self.assertEqual(self.log.named("runner_started")[-1], {"event": "runner_started", "image": None, "stocks": []})
        self.assertEqual([call for call in self.calls() if call[0] in ("image", "pull")], [])
        self.assertEqual(self.call("POST", self.turn_path(), self.conversation()), (400, {"error": NO_DEFAULT}))
        broken: dict[str, object] = {"protocol_version": 1, "messages": []}
        self.assertEqual(self.call("POST", self.turn_path(), broken), (400, {"error": NO_DEFAULT}))
        build_id = str(uuid.uuid4())
        answer = self.call("PUT", f"/builds/{build_id}", {"specification": "# Bakery\n"})
        self.assertEqual(answer, (400, {"error": NO_DEFAULT}))
        self.assertEqual(self.call("GET", f"/builds/{build_id}")[0], 404)
        self.assertEqual(self.take_turn(self.turn_path(), self.named(image=IMAGE))["status"], "completed")

    def test_state_belongs_to_the_image_that_kept_it(self):
        self.images(other={"id": "second"})
        self.plan("turn", files={"/output/reply.json": QUESTION, "/state/notes.md": "kept by IMAGE"})
        self.start()
        path = self.turn_path()
        self.take_turn(path, self.named(image=IMAGE))
        record = self.root / "data" / "conversations" / self.conversation_id / "state.json"
        self.assertEqual(json.loads(record.read_text())["image"], "sha256:first")
        answered = self.conversation({**QUESTION, "role": "factory"}, {"role": "customer", "text": "Hours"})
        # The history fits, but OTHER did not keep the state; its turn fails, so the state stays IMAGE's.
        self.plan("turn", exit=1)
        self.take_turn(path, {**answered, "factory": {"image": OTHER}})
        self.assertEqual(self.state_seen(), [])
        self.plan("turn", files={"/output/reply.json": QUESTION})
        self.assertEqual(self.take_turn(path, {**answered, "factory": {"image": IMAGE}})["status"], "completed")
        self.assertEqual(self.state_seen(), ["notes.md"])
        # A completed turn on OTHER keeps the state for OTHER.
        again = self.conversation({**QUESTION, "role": "factory"}, {"role": "customer", "text": "Weekdays"})
        self.take_turn(path, {**again, "factory": {"image": OTHER}})
        self.assertEqual(json.loads(record.read_text())["image"], "sha256:second")

    def build_with(self, build_id: str, factory: object, specification: str = "# Bakery\n") -> tuple[int, Any]:
        return self.call("PUT", f"/builds/{build_id}", {"specification": specification, "factory": factory})

    def test_build_runs_the_factory_it_names_and_keeps_it(self):
        self.images(other={"id": "second", "absent": True})
        self.start(miner_hotkey="5Fdefault")
        build_id = str(uuid.uuid4())
        self.assertEqual(self.build_with(build_id, {"image": OTHER, "miner_hotkey": "5Fminer"})[0], 202)
        view = self.wait_until_finished(build_id)
        self.assertEqual((view["status"], view["factory"]), ("completed", {"miner_hotkey": "5Fminer", "image": OTHER}))
        task = json.loads((self.root / "data" / "builds" / build_id / "input" / "task.json").read_text())
        self.assertEqual(task["miner_hotkey"], "5Fminer")
        [run] = self.workload_runs(FACTORY)
        self.assertEqual(run[-1], "sha256:second")
        # The same PUT again, with another factory, changes nothing.
        status, again = self.build_with(build_id, {"image": IMAGE, "miner_hotkey": "5Fother"})
        self.assertEqual((status, again), (200, view))
        self.assertEqual(self.build_with(build_id, {"image": IMAGE}, "# Café\n")[0], 409)
        self.assertEqual(len(self.workload_runs(FACTORY)), 1)

    def test_build_naming_a_factory_without_a_hotkey_gets_the_placeholder(self):
        self.images(other={"id": "second"})
        self.start(miner_hotkey="5Fdefault")
        build_id = str(uuid.uuid4())
        self.assertEqual(self.build_with(build_id, {"image": OTHER, "miner_hotkey": None})[0], 202)
        self.assertEqual(self.wait_until_finished(build_id)["factory"], {"miner_hotkey": None, "image": OTHER})
        task = json.loads((self.root / "data" / "builds" / build_id / "input" / "task.json").read_text())
        self.assertEqual(task["miner_hotkey"], PLACEHOLDER_HOTKEY)

    def test_build_whose_image_cannot_be_prepared_fails(self):
        self.images(other={"id": "second", "absent": True})
        self.start()
        (self.fake / "pull-fails").touch()
        build_id = str(uuid.uuid4())
        self.assertEqual(self.build_with(build_id, {"image": OTHER})[0], 202)
        view = self.wait_until_finished(build_id)
        error = (
            "the factory image could not be prepared: docker pull failed: Error response from daemon: manifest unknown"
        )
        self.assertEqual((view["status"], view["error"]), ("failed", error))
        self.assertEqual(self.workload_runs(FACTORY), [])
