"""`HttpFactoryContact` against the real runner from this repository's `runner/`, on the runner's own fake `docker`.

The runner runs in this process with its data in a temporary folder and serves its API on a free port. The fake
`docker` of `runner/tests/harness.py` plays the factory: each test sets what the next interview or build container
does. A runner change that breaks the facilitator fails these tests; the same requests sent to the fake runner
check that it still answers like the real one.
"""

import base64
import http.client
import importlib.util
import io
import json
import os
import stat
import sys
import threading
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import pytest
import requests

from facilitator.factory.errors import (
    FactoryBuildNotFoundError,
    FactoryConversationBusyError,
    FactoryNoChangesError,
    FactoryNoInterviewError,
    FactoryRejectedError,
    FactoryTurnFailedError,
)
from facilitator.factory.http_contact import HttpFactoryContact, RunnerTimeouts
from facilitator.factory.testing.fake_runner import FakeRunner, serving
from facilitator.factory.values import (
    ApiKey,
    BuildCredentials,
    BuildId,
    BuildStatusReport,
    ConversationEntry,
    ConversationId,
    CustomerMessage,
    Factory,
    FactoryOption,
    FactoryProposal,
    FactoryQuestion,
    FactoryReadiness,
    FactoryReadinessStatus,
    InterviewTurn,
    OptionImage,
    PaidWith,
    RunnerBuildStatus,
)

RUNNER_PACKAGE = Path(__file__).resolve().parents[6] / "runner"
CONVERSATION = ConversationId(UUID("00000000-0000-4000-8000-0000000000c1"))
BUILD = BuildId(UUID("00000000-0000-4000-8000-0000000000b1"))
CHANGE = BuildId(UUID("00000000-0000-4000-8000-0000000000b2"))
OTHER_BUILD = BuildId(UUID("00000000-0000-4000-8000-0000000000b9"))
REQUEST = "Make the header navy and add an FAQ section"
CREDENTIALS = BuildCredentials(ApiKey("sk-ant-api03-contract-test-key"))
BRIEF = CustomerMessage("Application name: Maple Street Bakery\n\nA website for my bakery.")
ANSWER = CustomerMessage("Check opening hours")
FINISH = CustomerMessage("That's enough, show me the plan.")
QUESTION_REPLY = {
    "version": 1,
    "kind": "question",
    "text": "What should a visitor be able to do?",
    "suggestions": ["Check opening hours", "Order online"],
}
PROPOSAL_REPLY = {
    "version": 1,
    "kind": "proposal",
    "text": "A one-page site with opening hours.",
    "specification": "# Maple Street Bakery\n\nOpening hours.\n",
}
QUESTION = FactoryQuestion(
    text="What should a visitor be able to do?", suggestions=("Check opening hours", "Order online")
)
PROPOSAL = FactoryProposal(
    summary="A one-page site with opening hours.",
    specification="# Maple Street Bakery\n\nOpening hours.\n",
    estimated_cost=None,
)
SPECIFICATION = "# Maple Street Bakery\n\nOpening hours.\n"
# a picture as a factory writes it: the first bytes of a JPEG file, then some of the picture
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00warm front page"
LOOKS_REPLY = {
    "version": 1,
    "kind": "question",
    "text": "Which of these feels most like your bakery?",
    "suggestions": ["Warm and handmade", "Plain", "Show me others"],
    "options": [
        {
            "label": "Warm and handmade",
            "description": "Calm and homely.",
            "image": {"media_type": "image/jpeg", "data": base64.b64encode(JPEG).decode(), "alt": "a page"},
            "url": "https://example.com",
        },
        {"label": "Plain"},
    ],
}
LOOKS = FactoryQuestion(
    text="Which of these feels most like your bakery?",
    suggestions=("Warm and handmade", "Plain", "Show me others"),
    options=(
        FactoryOption(label="Warm and handmade", description="Calm and homely.", image=OptionImage("image/jpeg", JPEG)),
        FactoryOption(label="Plain", description=None, image=None),
    ),
)
# an image besides the runner's default, which the fake `docker` knows as `OTHER_ID`
OTHER_IMAGE = "ghcr.io/example/other-factory@sha256:" + "1" * 64
OTHER_ID = "second"
MINER = Factory(image=OTHER_IMAGE, miner_hotkey="5F3sa2TJAWMqDhXG6jhV4N8ko9SxwGy8TpaNS1repo5EYjQX")
DIGEST = "@sha256:" + "0" * 64
# the runner's default image in these tests, which it gets ready when it starts
RUNNER_IMAGE = "ghcr.io/example/factory" + DIGEST
BUILD_SECONDS = 3_600
TIMEOUTS = RunnerTimeouts(
    turn=timedelta(seconds=30),
    start_build=timedelta(seconds=10),
    other=timedelta(seconds=10),
    archive=timedelta(seconds=30),
)


@dataclass(frozen=True)
class RunnerPackage:
    """What the tests use from the runner package and its test harness."""

    runner_class: Any
    settings_class: Any
    fake_docker_script: str
    image: str
    wait_for: Callable[..., None]


@cache
def _load_runner_package() -> RunnerPackage:
    """Import `runner` from the repository without putting the repository's other folders on `sys.path`."""
    if "runner" not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            "runner", RUNNER_PACKAGE / "__init__.py", submodule_search_locations=[str(RUNNER_PACKAGE)]
        )
        assert spec is not None and spec.loader is not None
        package = importlib.util.module_from_spec(spec)
        sys.modules["runner"] = package
        spec.loader.exec_module(package)
    app: ModuleType = importlib.import_module("runner.app")
    settings: ModuleType = importlib.import_module("runner.settings")
    harness: ModuleType = importlib.import_module("runner.tests.harness")
    return RunnerPackage(app.Runner, settings.Settings, harness.FAKE_DOCKER, harness.IMAGE, harness.wait_for)


@pytest.fixture(scope="session")
def runner_package() -> RunnerPackage:
    if not (RUNNER_PACKAGE / "__init__.py").is_file():
        pytest.fail(
            f"The runner contract tests need the runner package at {RUNNER_PACKAGE}; run them from a checkout of the"
            " whole factory-horde repository"
        )
    return _load_runner_package()


@dataclass(frozen=True)
class FakeDocker:
    """The harness's fake `docker`: what the next interview or build container does, and what containers saw."""

    directory: Path
    monkeypatch: pytest.MonkeyPatch

    def plan_turn(self, **plan: object) -> None:
        self.monkeypatch.setenv("FAKE_TURN", json.dumps(plan))

    def plan_build(self, **plan: object) -> None:
        self.monkeypatch.setenv("FAKE_BUILD", json.dumps(plan))

    def know_images(self, **images: dict[str, object]) -> None:
        """What the fake `docker` knows of each image reference: its `id`, whether it is `absent` until pulled and
        whether it `interviews`."""
        self.monkeypatch.setenv("FAKE_IMAGES", json.dumps(images))

    def entrypoints(self) -> list[str]:
        """The command each interview, build or change container ran, in order."""
        commands = [json.loads(line) for line in (self.directory / "calls.jsonl").read_text().splitlines()]
        return [
            command[command.index("--entrypoint") + 1]
            for command in commands
            if command[0] == "run" and "--entrypoint" in command
        ]

    def run_images(self) -> list[str]:
        """The image ID each interview or build container ran, in order."""
        commands = [json.loads(line) for line in (self.directory / "calls.jsonl").read_text().splitlines()]
        return [_image_id(command) for command in commands if command[0] == "run" and "--entrypoint" in command]

    def pulls(self) -> list[list[str]]:
        commands = [json.loads(line) for line in (self.directory / "calls.jsonl").read_text().splitlines()]
        return [command for command in commands if command[0] == "pull"]

    def release(self, hold: str) -> None:
        """Let the containers waiting for the file `hold` go on."""
        (self.directory / hold).touch()

    def state_seen(self) -> list[str]:
        """The files the latest interview container found in its `/state` folder."""
        seen: list[str] = json.loads((self.directory / "state-seen.json").read_text())
        return seen

    def interview_runs(self) -> int:
        """How many interview containers have started; each one's plan is fixed when it starts."""
        calls = self.directory / "calls.jsonl"
        if not calls.exists():
            return 0
        commands = [json.loads(line) for line in calls.read_text().splitlines()]
        return sum(1 for command in commands if command[0] == "run" and _runs_interview(command))


def _runs_interview(command: list[str]) -> bool:
    return "--entrypoint" in command and command[command.index("--entrypoint") + 1].endswith("interview")


def _image_id(command: list[str]) -> str:
    return next(argument for argument in command if argument.startswith("sha256:"))


@dataclass(frozen=True)
class RealRunner:
    url: str
    data: Path

    def change_input(self, build_id: BuildId) -> tuple[object, dict[str, str]]:
        """What a change's command got: its `change.json` and the files of the project it changes."""
        given = self.data / "builds" / str(build_id) / "input"
        project = given / "project"
        files = {str(path.relative_to(project)): path.read_text() for path in project.rglob("*") if path.is_file()}
        return json.loads((given / "change.json").read_text()), files

    def conversation_sent(self, conversation_id: ConversationId) -> object:
        """The latest turn's `conversation.json`, as the factory received it."""
        path = self.data / "conversations" / str(conversation_id) / "turn" / "input" / "conversation.json"
        return json.loads(path.read_text())


@pytest.fixture
def fake_docker(runner_package: RunnerPackage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeDocker:
    """The harness's fake `docker` first on `PATH`, with containers that answer a question and build a page."""
    executables, directory = tmp_path / "bin", tmp_path / "docker"
    executables.mkdir()
    directory.mkdir()
    docker = executables / "docker"
    docker.write_text(runner_package.fake_docker_script)
    docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{executables}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_DOCKER_DIR", str(directory))
    fake = FakeDocker(directory, monkeypatch)
    fake.plan_turn(files={"/output/reply.json": QUESTION_REPLY})
    fake.plan_build(files={"/output/index.html": "<h1>Bakery</h1>"})
    return fake


@pytest.fixture
def start_runner(
    runner_package: RunnerPackage, fake_docker: FakeDocker, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[..., RealRunner]]:
    """Starts real runners on the fake `docker`, each with its own data folder, and stops them after the test."""
    # the runner logs every event to stdout
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    stops: list[Callable[[], None]] = []

    def start(**settings: object) -> RealRunner:
        data = tmp_path / f"data-{len(stops)}"
        runner = runner_package.runner_class(
            runner_package.settings_class(image=runner_package.image, data=data, **settings)
        )
        runner.start()
        stops.append(runner.stop)
        server = runner.serve("127.0.0.1", 0)
        stops.append(server.server_close)
        # a short poll interval lets `shutdown` return quickly
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        stops.append(server.shutdown)
        return RealRunner(f"http://127.0.0.1:{server.server_address[1]}", data)

    yield start
    for stop in reversed(stops):
        stop()


@pytest.fixture
def real_runner(start_runner: Callable[..., RealRunner]) -> RealRunner:
    return start_runner()


@pytest.fixture(scope="module")
def fake_runner_url() -> Iterator[str]:
    with serving(FakeRunner()) as url:
        yield url


@pytest.fixture
def contact(real_runner: RealRunner) -> HttpFactoryContact:
    return contact_for(real_runner.url)


def contact_for(url: str) -> HttpFactoryContact:
    return HttpFactoryContact(url, "", TIMEOUTS, turn_poll_interval=timedelta(seconds=0.1))


def turn(*conversation: ConversationEntry, finish: bool = False, factory: Factory | None = None) -> InterviewTurn:
    return InterviewTurn(
        experience_level="layman", app_type="static_website", finish=finish, conversation=conversation, factory=factory
    )


def start_turn_directly(runner: RealRunner, conversation_id: ConversationId, text: str) -> None:
    """Start a turn with the runner's API alone, as an earlier request the facilitator stopped waiting for did."""
    conversation = {"protocol_version": 1, "finish": True, "messages": [{"role": "customer", "text": text}]}
    response = requests.post(f"{runner.url}/conversations/{conversation_id}/turns", json=conversation, timeout=10)
    assert response.status_code == 202


def latest_turn(runner: RealRunner, conversation_id: ConversationId) -> requests.Response:
    return requests.get(f"{runner.url}/conversations/{conversation_id}/turns/latest", timeout=10)


def test_an_interview_keeps_the_factorys_state_while_the_history_is_unchanged(contact, real_runner, fake_docker):
    fake_docker.plan_turn(files={"/output/reply.json": QUESTION_REPLY, "/state/notes.md": "first"})
    question = contact.next_interview_reply(CONVERSATION, turn(BRIEF))
    fake_docker.plan_turn(files={"/output/reply.json": PROPOSAL_REPLY})

    proposal = contact.next_interview_reply(CONVERSATION, turn(BRIEF, question, ANSWER))

    assert (question, proposal, fake_docker.state_seen()) == (QUESTION, PROPOSAL, ["notes.md"])
    assert real_runner.conversation_sent(CONVERSATION) == {
        "protocol_version": 1,
        "finish": False,
        "app_type": "static_website",
        "experience_level": "layman",
        "messages": [
            {"role": "customer", "text": BRIEF.text},
            {"role": "factory", "kind": "question", **{key: QUESTION_REPLY[key] for key in ("text", "suggestions")}},
            {"role": "customer", "text": ANSWER.text},
        ],
    }


def test_options_reach_the_facilitator_with_their_pictures_and_go_back_without_them(contact, real_runner, fake_docker):
    fake_docker.plan_turn(files={"/output/reply.json": LOOKS_REPLY})
    looks = contact.next_interview_reply(CONVERSATION, turn(BRIEF))
    fake_docker.plan_turn(files={"/output/reply.json": PROPOSAL_REPLY})
    with serving(FakeRunner(factory_outcomes=[LOOKS_REPLY])) as fake_runner_url:
        looks_from_the_fake = contact_for(fake_runner_url).next_interview_reply(CONVERSATION, turn(BRIEF))

    contact.next_interview_reply(CONVERSATION, turn(BRIEF, looks, CustomerMessage("Plain")))

    assert (looks, looks_from_the_fake) == (LOOKS, LOOKS)
    assert real_runner.conversation_sent(CONVERSATION)["messages"][1] == {
        "role": "factory",
        "kind": "question",
        "text": LOOKS_REPLY["text"],
        "suggestions": LOOKS_REPLY["suggestions"],
        "options": [{"label": "Warm and handmade", "description": "Calm and homely."}, {"label": "Plain"}],
    }


def _looks_with(*options: object) -> dict[str, object]:
    return {**LOOKS_REPLY, "options": list(options)}


def _looks_with_image(media_type: str, data: str) -> dict[str, object]:
    return _looks_with({"label": "Warm", "image": {"media_type": media_type, "data": data}})


@pytest.mark.parametrize(
    "reply",
    [
        _looks_with(*({"label": f"{index}"} for index in range(7))),
        {**LOOKS_REPLY, "options": "Warm"},
        _looks_with("Warm"),
        _looks_with({"label": " "}),
        _looks_with({"label": "x" * 81}),
        _looks_with({"label": "Warm"}, {"label": "Warm"}),
        _looks_with({"label": "Warm", "description": "d" * 301}),
        _looks_with_image("image/svg+xml", base64.b64encode(b"<svg/>").decode()),
        _looks_with_image("image/png", "iVBORw0KGgo"),
        _looks_with_image("image/png", ""),
        _looks_with_image("image/png", base64.b64encode(JPEG).decode()),
    ],
    ids=[
        "seven",
        "not-a-list",
        "not-an-object",
        "blank-label",
        "long-label",
        "same-label",
        "long-description",
        "svg",
        "unpadded-base64",
        "empty-image",
        "jpeg-called-png",
    ],
)
def test_the_fake_runner_fails_a_turn_with_broken_options_like_the_real_one(contact, fake_docker, reply):
    fake_docker.plan_turn(files={"/output/reply.json": reply})

    with pytest.raises(FactoryTurnFailedError) as real:
        contact.next_interview_reply(CONVERSATION, turn(BRIEF))
    with serving(FakeRunner(factory_outcomes=[reply])) as fake_runner_url:
        with pytest.raises(FactoryTurnFailedError) as fake:
            contact_for(fake_runner_url).next_interview_reply(CONVERSATION, turn(BRIEF))

    assert str(real.value).startswith("reply.json breaks the contract: ")
    assert str(fake.value) == str(real.value)


def test_a_finish_turn_returns_a_proposal(contact, fake_docker):
    fake_docker.plan_turn(files={"/output/reply.json": PROPOSAL_REPLY})

    assert contact.next_interview_reply(CONVERSATION, turn(BRIEF, QUESTION, FINISH, finish=True)) == PROPOSAL


@pytest.mark.parametrize(
    ("plan", "finish", "error"),
    [
        ({"exit": 1}, False, "the interview command exited with code 1"),
        ({"files": {"/output/reply.json": QUESTION_REPLY}}, True, "a question after the customer asked to build"),
    ],
    ids=["exit-code", "question-after-finish"],
)
def test_a_failed_turn_reports_the_runners_reason(contact, fake_docker, plan, finish, error):
    fake_docker.plan_turn(**plan)

    with pytest.raises(FactoryTurnFailedError) as failed:
        contact.next_interview_reply(CONVERSATION, turn(BRIEF, finish=finish))

    assert str(failed.value) == error


def test_a_turn_over_the_runners_time_limit_fails(start_runner, fake_docker):
    fake_docker.plan_turn(hold="never-released")
    contact = contact_for(start_runner(turn_seconds=1).url)

    with pytest.raises(FactoryTurnFailedError) as failed:
        contact.next_interview_reply(CONVERSATION, turn(BRIEF))

    assert str(failed.value) == "no reply within 1 s"


def test_a_conversation_that_breaks_the_contract_is_rejected(contact):
    with pytest.raises(FactoryRejectedError) as rejected:
        contact.next_interview_reply(CONVERSATION, turn(QUESTION, BRIEF))

    assert str(rejected.value) == "the first message must be the customer's brief"


def test_a_turn_sent_while_an_earlier_one_runs_is_sent_again_once_it_ends(contact, real_runner, fake_docker):
    fake_docker.plan_turn(files={"/output/reply.json": PROPOSAL_REPLY}, hold="release-earlier")
    start_turn_directly(real_runner, CONVERSATION, "An earlier brief")
    wait_for(lambda: fake_docker.interview_runs() == 1)
    fake_docker.plan_turn(files={"/output/reply.json": QUESTION_REPLY})
    threading.Timer(0.5, fake_docker.release, args=("release-earlier",)).start()

    reply = contact.next_interview_reply(CONVERSATION, turn(BRIEF))

    assert (reply, fake_docker.interview_runs()) == (QUESTION, 2)
    assert real_runner.conversation_sent(CONVERSATION) == {
        "protocol_version": 1,
        "finish": False,
        "app_type": "static_website",
        "experience_level": "layman",
        "messages": [{"role": "customer", "text": BRIEF.text}],
    }


def test_a_conversation_is_forgotten_once_its_turn_has_ended(contact, real_runner, fake_docker):
    fake_docker.plan_turn(files={"/output/reply.json": QUESTION_REPLY}, hold="release-turn")
    start_turn_directly(real_runner, CONVERSATION, "A brief")
    wait_for(lambda: fake_docker.interview_runs() == 1)

    with pytest.raises(FactoryConversationBusyError) as busy:
        contact.forget_conversation(CONVERSATION)
    fake_docker.release("release-turn")
    wait_for(lambda: latest_turn(real_runner, CONVERSATION).json()["status"] != "running")
    contact.forget_conversation(CONVERSATION)
    contact.forget_conversation(ConversationId(UUID("00000000-0000-4000-8000-0000000000c2")))

    assert (str(busy.value), latest_turn(real_runner, CONVERSATION).status_code) == (
        "a turn of this conversation is still running",
        404,
    )


def test_a_factory_without_an_interview_command_cannot_interview(start_runner, monkeypatch):
    monkeypatch.setenv("FAKE_NO_INTERVIEW", "1")
    contact = contact_for(start_runner().url)

    with pytest.raises(FactoryNoInterviewError) as refused:
        contact.next_interview_reply(CONVERSATION, turn(BRIEF))

    assert str(refused.value) == "this factory does not interview, so build straight from the brief"


def test_a_wrong_runner_path_is_read_as_a_factory_that_cannot_interview(real_runner):
    contact = contact_for(f"{real_runner.url}/runner")

    with pytest.raises(FactoryNoInterviewError) as refused:
        contact.next_interview_reply(CONVERSATION, turn(BRIEF))

    assert str(refused.value) == "no such endpoint"


def test_a_build_reports_its_progress_and_deadline_and_delivers_its_archive(contact, fake_docker):
    fake_docker.plan_build(
        lines=[_progress_line("  Planning the project  "), "a plain log line", _progress_line("Writing the code")],
        hold="release-build",
        after=[_progress_line("Finishing the project")],
        files={"/output/index.html": "<h1>Bakery</h1>", "/output/README.md": "Open index.html"},
    )
    started_at = datetime.now(UTC)
    contact.start_build(BUILD, SPECIFICATION, CREDENTIALS, None)
    contact.start_build(BUILD, SPECIFICATION, CREDENTIALS, None)
    with pytest.raises(FactoryRejectedError) as other_specification:
        contact.start_build(BUILD, "# Another application\n", CREDENTIALS, None)
    wait_for(lambda: len(contact.get_build_status(BUILD).progress) == 2)
    running = contact.get_build_status(BUILD)
    with pytest.raises(FactoryRejectedError) as early_download:
        contact.download_build_archive(BUILD, io.BytesIO(), max_bytes=100_000)
    fake_docker.release("release-build")
    wait_for(lambda: contact.get_build_status(BUILD).status == RunnerBuildStatus.COMPLETED)
    completed = contact.get_build_status(BUILD)
    archive = io.BytesIO()
    contact.download_build_archive(BUILD, archive, max_bytes=100_000)
    checked_at = datetime.now(UTC)

    assert (str(other_specification.value), str(early_download.value)) == (
        "another specification was already built under this id",
        "the build is running",
    )
    assert _without_times(running) == (
        RunnerBuildStatus.RUNNING,
        ("Planning the project", "Writing the code"),
        None,
        None,
    )
    assert _without_times(completed) == (
        RunnerBuildStatus.COMPLETED,
        ("Planning the project", "Writing the code", "Finishing the project"),
        None,
        None,
    )
    # the runner's times are whole seconds, moved onto this clock by a `Date` header that is also whole seconds
    window = (started_at - timedelta(seconds=2), checked_at + timedelta(seconds=2))
    assert all(window[0] <= entry.time <= window[1] for entry in completed.progress)
    assert running.deadline is not None
    assert (
        window[0] + timedelta(seconds=BUILD_SECONDS) <= running.deadline <= window[1] + timedelta(seconds=BUILD_SECONDS)
    )
    with zipfile.ZipFile(archive) as files:
        assert {name: files.read(name) for name in files.namelist()} == {
            "index.html": b"<h1>Bakery</h1>",
            "README.md": b"Open index.html",
        }


def test_a_change_runs_the_change_command_on_the_project_of_a_completed_build(contact, real_runner, fake_docker):
    contact.start_build(BUILD, SPECIFICATION, CREDENTIALS, None)
    wait_for(lambda: contact.get_build_status(BUILD).status == RunnerBuildStatus.COMPLETED)
    fake_docker.plan_build(files={"/output/index.html": "<h1>Navy bakery</h1>"})

    contact.start_change(CHANGE, BUILD, REQUEST, CREDENTIALS, None)
    contact.start_change(CHANGE, BUILD, REQUEST, CREDENTIALS, None)
    with pytest.raises(FactoryRejectedError) as other_change:
        contact.start_change(CHANGE, BUILD, "Add a map", CREDENTIALS, None)
    wait_for(lambda: contact.get_build_status(CHANGE).status == RunnerBuildStatus.COMPLETED)
    archive = io.BytesIO()
    contact.download_build_archive(CHANGE, archive, max_bytes=100_000)

    assert str(other_change.value) == "another change was already built under this id"
    assert fake_docker.entrypoints() == ["/usr/local/bin/factory-horde-factory", "/usr/local/bin/factory-horde-change"]
    assert real_runner.change_input(CHANGE) == (
        {"version": 1, "request": REQUEST, "earlier_requests": []},
        {"index.html": "<h1>Bakery</h1>"},
    )
    assert requests.get(f"{real_runner.url}/builds/{CHANGE}", timeout=10).json()["base"] == str(BUILD)
    with zipfile.ZipFile(archive) as files:
        assert {name: files.read(name) for name in files.namelist()} == {"index.html": b"<h1>Navy bakery</h1>"}


def test_the_fake_runner_refuses_a_change_without_a_completed_base_like_the_real_one(contact, real_runner, fake_docker):
    fake_docker.plan_build(hold="release-build")
    contact.start_build(BUILD, SPECIFICATION, CREDENTIALS, None)
    with serving(FakeRunner(build_duration=timedelta(hours=1))) as fake_runner_url:
        fake = contact_for(fake_runner_url)
        fake.start_build(BUILD, SPECIFICATION, CREDENTIALS, None)
        refusals = [
            _refusal(lambda: started.start_change(CHANGE, base, REQUEST, CREDENTIALS, None))
            for started in (contact, fake)
            for base in (BUILD, OTHER_BUILD)
        ]
    fake_docker.release("release-build")

    assert refusals == [(FactoryRejectedError, "the base build is not available")] * 4


def test_the_fake_runner_refuses_a_change_on_a_factory_that_cannot_change_like_the_real_one(start_runner, monkeypatch):
    monkeypatch.setenv("FAKE_NO_CHANGE", "1")
    contact = contact_for(start_runner().url)
    with serving(FakeRunner(changes=False)) as fake_runner_url:
        fake = contact_for(fake_runner_url)
        refusals = [
            _refusal(lambda: started.start_change(CHANGE, BUILD, REQUEST, CREDENTIALS, None))
            for started in (contact, fake)
        ]
        readiness = [started.prepare_factory(RUNNER_IMAGE) for started in (contact, fake)]

    assert refusals == [(FactoryNoChangesError, "this factory does not change projects")] * 2
    assert readiness == [FactoryReadiness(FactoryReadinessStatus.READY, interviews=True, error=None, changes=False)] * 2


def test_a_factory_is_prepared_until_it_is_ready(contact: HttpFactoryContact, fake_docker: FakeDocker) -> None:
    fake_docker.know_images(**{OTHER_IMAGE: {"id": OTHER_ID, "absent": True}})
    answers = [contact.prepare_factory(OTHER_IMAGE)]

    def settled() -> bool:
        answers.append(contact.prepare_factory(OTHER_IMAGE))
        return answers[-1].status != FactoryReadinessStatus.PREPARING

    wait_for(settled)

    assert (answers[0], answers[-1]) == (
        FactoryReadiness(FactoryReadinessStatus.PREPARING, interviews=None, error=None),
        FactoryReadiness(FactoryReadinessStatus.READY, interviews=True, error=None, changes=True),
    )
    assert fake_docker.pulls() == [["pull", "--platform", "linux/amd64", OTHER_IMAGE]]


def test_a_turn_and_a_build_run_on_the_factory_they_name(contact, real_runner, fake_docker):
    fake_docker.know_images(**{OTHER_IMAGE: {"id": OTHER_ID, "absent": True}})

    reply = contact.next_interview_reply(CONVERSATION, turn(BRIEF, factory=MINER))
    contact.start_build(BUILD, SPECIFICATION, CREDENTIALS, MINER)
    wait_for(lambda: contact.get_build_status(BUILD).status == RunnerBuildStatus.COMPLETED)
    build = requests.get(f"{real_runner.url}/builds/{BUILD}", timeout=10).json()

    assert reply == QUESTION
    assert real_runner.conversation_sent(CONVERSATION) == {
        "protocol_version": 1,
        "finish": False,
        "app_type": "static_website",
        "experience_level": "layman",
        "messages": [{"role": "customer", "text": BRIEF.text}],
    }
    assert build["factory"] == {"miner_hotkey": MINER.miner_hotkey, "image": OTHER_IMAGE}
    assert fake_docker.run_images() == [f"sha256:{OTHER_ID}"] * 2


def test_an_unknown_build_is_not_found(contact):
    with pytest.raises(FactoryBuildNotFoundError):
        contact.get_build_status(BUILD)
    with pytest.raises(FactoryBuildNotFoundError):
        contact.download_build_archive(BUILD, io.BytesIO(), max_bytes=100_000)


@pytest.mark.parametrize(
    ("key", "paid_with"),
    [
        ({}, PaidWith.RUNNER),
        ({"api_key": "sk-or-v1-contract-test-key"}, PaidWith.OPENROUTER_KEY),
        ({"api_key": CREDENTIALS.api_key.secret}, PaidWith.API_KEY),
    ],
    ids=["no-key", "openrouter-key", "api-key"],
)
def test_the_fake_runner_reports_what_pays_for_a_build_like_the_real_one(real_runner, key, paid_with):
    with serving(FakeRunner()) as fake_runner_url:
        reported = [_paid_with_reported(url, key) for url in (real_runner.url, fake_runner_url)]

    assert reported == [(paid_with, paid_with)] * 2


@pytest.mark.parametrize(
    ("method", "path", "body", "sends_length"),
    [
        ("POST", f"/conversations/{CONVERSATION}/turns", None, False),
        ("POST", f"/conversations/{CONVERSATION}/turns", b'{"protocol_version": 1, "messages": "\xff"}', True),
        ("POST", f"/conversations/{CONVERSATION}/turns", '{"protocol_version": 1}'.encode("utf-16"), True),
        ("POST", f"/conversations/{CONVERSATION}/turns", b"{not json", True),
        ("POST", f"/conversations/{CONVERSATION}/turns", b"", True),
        ("PUT", f"/builds/{BUILD}", b"[1, 2", True),
        ("PUT", f"/builds/{BUILD}", b'{"specification": "# x", "api_key": 1}', True),
        ("PUT", f"/builds/{BUILD}", b'{"specification": "# x", "api_key": " sk-ant-oat01-contract-test-token"}', True),
        (
            "PUT",
            f"/builds/{BUILD}",
            json.dumps(
                {"specification": "# x", "factory": {"image": "ghcr.io/a/b" + DIGEST, "miner_hotkey": 5}}
            ).encode(),
            True,
        ),
        (
            "POST",
            f"/conversations/{CONVERSATION}/turns",
            json.dumps({"protocol_version": 1, "messages": [], "factory": {"image": "fh-miner-pipeline:dev"}}).encode(),
            True,
        ),
        ("POST", f"/conversations/{CONVERSATION}/turns", b'{"factory": null}', True),
        ("POST", "/factories", None, False),
        ("POST", "/factories", b"{not json", True),
        ("POST", "/factories", b"[]", True),
        ("POST", "/factories", json.dumps({"image": "ghcr.io/example/factory:latest"}).encode(), True),
        ("POST", "/factories", json.dumps({"image": "ghcr.io/example/factory" + DIGEST + "\n"}).encode(), True),
        ("GET", "/factories", None, False),
        ("POST", "/factories", json.dumps({"image": RUNNER_IMAGE}).encode(), True),
        (
            "PUT",
            f"/builds/{BUILD}",
            json.dumps({"specification": "# x", "change": "y", "base": str(CHANGE)}).encode(),
            True,
        ),
        ("PUT", f"/builds/{BUILD}", json.dumps({"base": str(CHANGE)}).encode(), True),
        ("PUT", f"/builds/{BUILD}", json.dumps({"change": " \n", "base": str(CHANGE)}).encode(), True),
        ("PUT", f"/builds/{BUILD}", json.dumps({"change": "y"}).encode(), True),
        ("PUT", f"/builds/{BUILD}", json.dumps({"change": "y", "base": str(CHANGE).upper()}).encode(), True),
        ("PUT", f"/builds/{BUILD}", json.dumps({"change": "y", "base": str(CHANGE), "api_key": 1}).encode(), True),
        ("PUT", f"/builds/{BUILD}", json.dumps({"change": "y", "base": str(CHANGE)}).encode(), True),
        ("POST", "/conversations/not-a-uuid/turns", b"{}", True),
        ("POST", f"/runner/conversations/{CONVERSATION}/turns", b"{}", True),
        ("GET", f"/builds/{BUILD}", None, False),
    ],
    ids=[
        "no-content-length",
        "not-utf-8",
        "utf-16",
        "not-json",
        "empty-body",
        "build-not-json",
        "build-key-not-a-string",
        "build-key-a-subscription-token",
        "build-factory-hotkey-not-a-string",
        "turn-factory-not-pinned",
        "turn-factory-null",
        "factories-no-content-length",
        "factories-not-json",
        "factories-not-an-object",
        "factories-image-not-pinned",
        "factories-image-with-newline",
        "factories-get",
        "factories-ready-default",
        "change-and-specification",
        "change-missing",
        "change-blank",
        "base-missing",
        "base-not-canonical",
        "change-key-not-a-string",
        "change-on-an-unknown-base",
        "id-not-canonical",
        "unknown-path",
        "unknown-build",
    ],
)
def test_the_fake_runner_answers_requests_like_the_real_one(
    real_runner, fake_runner_url, method, path, body, sends_length
):
    assert _raw_request(fake_runner_url, method, path, body, sends_length=sends_length) == _raw_request(
        real_runner.url, method, path, body, sends_length=sends_length
    )


def wait_for(condition: Callable[[], object]) -> None:
    """Wait for `condition` with the runner harness's `wait_for`, which fails the test after 10 seconds."""
    _load_runner_package().wait_for(condition)


def _refusal(start: Callable[[], None]) -> tuple[type[Exception], str]:
    """The class and message of the error a start that must be refused raises."""
    with pytest.raises(FactoryRejectedError) as refused:
        start()
    return type(refused.value), str(refused.value)


def _progress_line(text: str) -> str:
    return json.dumps({"event": "progress", "text": text})


def _paid_with_reported(url: str, key: dict[str, str]) -> tuple[object, PaidWith | None]:
    """What a runner says pays for a new build started with `key`: in its answer to the start, and in the build's
    status as the contact reads it."""
    started = requests.put(f"{url}/builds/{BUILD}", json={"specification": SPECIFICATION, **key}, timeout=10)
    return started.json().get("paid_with"), contact_for(url).get_build_status(BUILD).paid_with


def _without_times(report: BuildStatusReport) -> tuple[object, ...]:
    return report.status, tuple(entry.text for entry in report.progress), report.error, report.run_instructions


def _raw_request(url: str, method: str, path: str, body: bytes | None, *, sends_length: bool) -> tuple[int, object]:
    """Send a request byte for byte, with `Content-Length` only when `sends_length` is set; returns the status and
    the decoded JSON answer."""
    address = urlsplit(url)
    connection = http.client.HTTPConnection(address.hostname or "", address.port, timeout=10)
    try:
        connection.putrequest(method, path)
        if sends_length:
            connection.putheader("Content-Length", str(len(body or b"")))
        connection.endheaders(body if sends_length else None)
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()
