"""`HttpFactoryContact` against a fake runner served in this process over real HTTP.

The contact and the runner share a `ManualClock`, so a turn's polling takes no real time.
"""

import io
import json
import socket
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from prometheus_client import REGISTRY

from facilitator.factory.errors import (
    FactoryArchiveTooLargeError,
    FactoryBuildNotFoundError,
    FactoryConversationBusyError,
    FactoryNoChangesError,
    FactoryNoInterviewError,
    FactoryOutcomeUnknownError,
    FactoryRejectedError,
    FactoryReplyError,
    FactoryTurnFailedError,
    FactoryUnreachableError,
)
from facilitator.factory.http_contact import HttpFactoryContact, RunnerTimeouts
from facilitator.factory.testing.clock import ManualClock
from facilitator.factory.testing.fake_runner import (
    FACTORY,
    FACTORY_ERROR,
    IMAGE_ERROR,
    PROGRESS_STEPS,
    QUESTIONS,
    README,
    CannedResponse,
    Disconnect,
    Endpoint,
    FactoryRunFailure,
    FakeRunner,
    RecordedRequest,
    serving,
)
from facilitator.factory.values import (
    ApiKey,
    BuildCredentials,
    BuildId,
    BuildStatusReport,
    ConversationEntry,
    ConversationId,
    CustomerMessage,
    Factory,
    FactoryProposal,
    FactoryQuestion,
    FactoryReadiness,
    FactoryReadinessStatus,
    FactoryRefusal,
    InterviewTurn,
    PaidWith,
    ProgressEntry,
    RunnerBuildStatus,
)

TOKEN = "runner-test-token"
CONVERSATION = ConversationId(UUID("00000000-0000-4000-8000-0000000000c1"))
BUILD = BuildId(UUID("00000000-0000-4000-8000-0000000000b1"))
CHANGE = BuildId(UUID("00000000-0000-4000-8000-0000000000b2"))
REQUEST = "Make the header navy and add an FAQ section"
BRIEF = "Application name: Maple Street Bakery\n\nA website for my bakery."
SPECIFICATION = "# Maple Street Bakery\n\nOpening hours and today's offer."
API_KEY = "sk-ant-api03-runner-test-key"
IMAGE = "ghcr.io/example/factory@sha256:" + "0" * 64
MINER = Factory(image=IMAGE, miner_hotkey="5F3sa2TJAWMqDhXG6jhV4N8ko9SxwGy8TpaNS1repo5EYjQX")
MINER_VIEW = {"miner_hotkey": MINER.miner_hotkey, "image": IMAGE}
# well-formed but not pinned by digest, so the runner refuses it
UNPINNED = Factory(image="ghcr.io/example/factory:latest", miner_hotkey=MINER.miner_hotkey)
START = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
TIMEOUTS = RunnerTimeouts(
    turn=timedelta(seconds=200),
    start_build=timedelta(seconds=2),
    other=timedelta(seconds=2),
    archive=timedelta(seconds=2),
)
POLL_INTERVAL = timedelta(seconds=2)
REPLY_DURATION = timedelta(seconds=5)
FIRST_QUESTION = FactoryQuestion(text=QUESTIONS[0][0], suggestions=tuple(QUESTIONS[0][1]))
LATEST_TURN = f"/conversations/{CONVERSATION}/turns/latest"
# what the fake runner reports for a build that ended at once
SCRIPTED_PROGRESS = tuple(ProgressEntry(START, text) for _, text in PROGRESS_STEPS)
# Python's parser refuses integers of over 4_300 digits and runs out of stack on deep nesting
UNPARSABLE_JSON = [
    pytest.param(b'{"error": "Not now.", "retry_after": ' + b"9" * 5_000 + b"}", id="huge-integer"),
    pytest.param(b"[" * 1_000_000 + b"]" * 1_000_000, id="deep-nesting"),
]


@dataclass(frozen=True)
class RunnerEnvironment:
    runner: FakeRunner
    url: str
    clock: ManualClock


def turn(*conversation: ConversationEntry | str, finish: bool = False, factory: Factory | None = None) -> InterviewTurn:
    """A turn of the given messages on the runner's default factory, unless it names one; a string is a customer
    message."""
    return InterviewTurn(
        experience_level="layman",
        app_type="static_website",
        finish=finish,
        conversation=tuple(CustomerMessage(entry) if isinstance(entry, str) else entry for entry in conversation),
        factory=factory,
    )


def serve(runner: FakeRunner, clock: ManualClock) -> Iterator[RunnerEnvironment]:
    with serving(runner) as url:
        yield RunnerEnvironment(runner, url, clock)


def json_response(document: dict[str, Any]) -> CannedResponse:
    return CannedResponse(200, json.dumps(document).encode())


def completed_with(reply: dict[str, Any]) -> CannedResponse:
    return json_response({"status": "completed", "reply": reply})


def requests_total(operation: str, outcome: str) -> float:
    labels = {"operation": operation, "outcome": outcome}
    return REGISTRY.get_sample_value("facilitator_factory_requests_total", labels) or 0.0


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(START)


@pytest.fixture
def environment(clock: ManualClock) -> Iterator[RunnerEnvironment]:
    """A runner on the test's clock whose factory answers a turn in 5 seconds and whose builds finish at once."""
    runner = FakeRunner(clock=clock.now, reply_duration=REPLY_DURATION, build_duration=timedelta(0))
    yield from serve(runner, clock)


@pytest.fixture
def slow_environment(clock: ManualClock) -> Iterator[RunnerEnvironment]:
    """A runner whose builds take an hour."""
    yield from serve(FakeRunner(clock=clock.now, build_duration=timedelta(hours=1)), clock)


@pytest.fixture
def stuck_environment(clock: ManualClock) -> Iterator[RunnerEnvironment]:
    """A runner whose own clock stands still, so its turns, with a 30-second limit, never end."""
    runner = FakeRunner(clock=ManualClock(START).now, reply_duration=REPLY_DURATION, turn_seconds=30)
    yield from serve(runner, clock)


@pytest.fixture(params=[timedelta(hours=-1), timedelta(hours=1)], ids=["runner-behind", "runner-ahead"])
def skewed_stuck_environment(request: pytest.FixtureRequest, clock: ManualClock) -> Iterator[RunnerEnvironment]:
    """A stuck runner, as in `stuck_environment`, whose clock is an hour behind or ahead of the facilitator's."""
    runner = FakeRunner(clock=ManualClock(START + request.param).now, reply_duration=REPLY_DURATION, turn_seconds=30)
    yield from serve(runner, clock)


@pytest.fixture
def undated_lagging_environment(clock: ManualClock) -> Iterator[RunnerEnvironment]:
    """A stuck runner, as in `stuck_environment`, whose clock is 10 seconds behind and whose answers carry no
    `Date` header."""
    runner = FakeRunner(
        clock=ManualClock(START - timedelta(seconds=10)).now,
        reply_duration=REPLY_DURATION,
        turn_seconds=30,
        sends_date=False,
    )
    yield from serve(runner, clock)


@pytest.fixture(params=[timedelta(hours=-1), timedelta(hours=1)], ids=["runner-behind", "runner-ahead"])
def skewed_slow_environment(request: pytest.FixtureRequest, clock: ManualClock) -> Iterator[RunnerEnvironment]:
    """A runner whose builds take an hour and whose clock runs an hour behind or ahead of the facilitator's."""
    skew: timedelta = request.param
    runner = FakeRunner(clock=lambda: clock.now() + skew, build_duration=timedelta(hours=1))
    yield from serve(runner, clock)


@pytest.fixture
def lagging_environment(clock: ManualClock) -> Iterator[RunnerEnvironment]:
    """A runner whose clock runs an hour behind the facilitator's."""
    yield from serve(FakeRunner(clock=lambda: clock.now() - timedelta(hours=1)), clock)


@pytest.fixture
def undated_lagging_slow_environment(clock: ManualClock) -> Iterator[RunnerEnvironment]:
    """A runner whose builds take an hour, whose clock is 10 seconds behind and whose answers carry no `Date`
    header."""
    runner = FakeRunner(
        clock=ManualClock(START - timedelta(seconds=10)).now, build_duration=timedelta(hours=1), sends_date=False
    )
    yield from serve(runner, clock)


@pytest.fixture
def silent_environment(clock: ManualClock) -> Iterator[RunnerEnvironment]:
    """A runner whose factory image has no interview command."""
    yield from serve(FakeRunner(clock=clock.now, interviews=False), clock)


@pytest.fixture
def unchanging_environment(clock: ManualClock) -> Iterator[RunnerEnvironment]:
    """A runner whose factory image has no change command and whose builds finish at once."""
    yield from serve(FakeRunner(clock=clock.now, build_duration=timedelta(0), changes=False), clock)


@pytest.fixture
def other_host(clock: ManualClock) -> Iterator[RunnerEnvironment]:
    """A second server, standing for any address other than the runner's."""
    yield from serve(FakeRunner(), clock)


@pytest.fixture
def runner(environment: RunnerEnvironment) -> FakeRunner:
    assert environment.runner.requests == []
    return environment.runner


def contact_for(environment: RunnerEnvironment, timeouts: RunnerTimeouts = TIMEOUTS) -> HttpFactoryContact:
    return HttpFactoryContact(
        environment.url, TOKEN, timeouts, turn_poll_interval=POLL_INTERVAL, clock=environment.clock
    )


@pytest.fixture
def contact(environment: RunnerEnvironment) -> HttpFactoryContact:
    return contact_for(environment)


@pytest.fixture
def unreachable_contact(clock: ManualClock) -> HttpFactoryContact:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    return HttpFactoryContact(
        f"http://127.0.0.1:{port}", TOKEN, TIMEOUTS, turn_poll_interval=POLL_INTERVAL, clock=clock
    )


def test_a_turn_is_started_then_polled_until_the_factorys_reply_is_ready(contact, runner, clock):
    reply = contact.next_interview_reply(CONVERSATION, turn(BRIEF))

    assert reply == FIRST_QUESTION
    assert runner.requests == [
        RecordedRequest(
            method="POST",
            path=f"/conversations/{CONVERSATION}/turns",
            authorization=f"Bearer {TOKEN}",
            body={
                "protocol_version": 1,
                "finish": False,
                "app_type": "static_website",
                "experience_level": "layman",
                "messages": [{"role": "customer", "text": BRIEF}],
            },
        ),
        *[RecordedRequest("GET", LATEST_TURN, f"Bearer {TOKEN}", None)] * 3,
    ]
    assert clock.sleeps == [2.0, 2.0, 2.0]


def test_a_turn_names_its_factory_beside_the_conversation(contact, runner):
    reply = contact.next_interview_reply(CONVERSATION, turn(BRIEF, factory=MINER))

    conversation = {
        "protocol_version": 1,
        "finish": False,
        "app_type": "static_website",
        "experience_level": "layman",
        "messages": [{"role": "customer", "text": BRIEF}],
    }
    assert reply == FIRST_QUESTION
    assert runner.requests[0] == RecordedRequest(
        "POST", f"/conversations/{CONVERSATION}/turns", f"Bearer {TOKEN}", {**conversation, "factory": MINER_VIEW}
    )
    assert runner.turns[str(CONVERSATION)].conversation == conversation


def test_a_malformed_factory_is_rejected_with_the_runners_explanation(contact, runner):
    with pytest.raises(FactoryRejectedError) as rejected_turn:
        contact.next_interview_reply(CONVERSATION, turn(BRIEF, factory=UNPINNED))
    with pytest.raises(FactoryRejectedError) as rejected_build:
        contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), UNPINNED)

    assert [str(rejected_turn.value), str(rejected_build.value)] == [FACTORY_ERROR] * 2
    assert (runner.turns, runner.builds) == ({}, {})


def test_factory_messages_go_back_to_the_factory_as_the_replies_they_were(contact, runner):
    proposal = FactoryProposal(summary="A one-page site.", specification="# Bakery\n", estimated_cost=None)
    refusal = FactoryRefusal(text="The factory has no budget left.")

    contact.next_interview_reply(
        CONVERSATION, turn(BRIEF, FIRST_QUESTION, "Check opening hours", proposal, "Add a map", refusal, "Please go on")
    )

    assert runner.turns[str(CONVERSATION)].conversation == {
        "protocol_version": 1,
        "finish": False,
        "app_type": "static_website",
        "experience_level": "layman",
        "messages": [
            {"role": "customer", "text": BRIEF},
            {
                "role": "factory",
                "kind": "question",
                "text": FIRST_QUESTION.text,
                "suggestions": list(FIRST_QUESTION.suggestions),
            },
            {"role": "customer", "text": "Check opening hours"},
            {"role": "factory", "kind": "proposal", "text": "A one-page site.", "specification": "# Bakery\n"},
            {"role": "customer", "text": "Add a map"},
            {"role": "factory", "kind": "refusal", "text": "The factory has no budget left."},
            {"role": "customer", "text": "Please go on"},
        ],
    }


def test_finishing_returns_a_proposal(contact):
    reply = contact.next_interview_reply(CONVERSATION, turn(BRIEF, finish=True))

    assert reply == FactoryProposal(
        summary="A static website for Maple Street Bakery.",
        specification=(
            "# Maple Street Bakery\n\n"
            "A static website built from the customer's brief.\n\n"
            f"## Brief\n\n{BRIEF}\n\n"
            "## Answers\n\n- Nothing more\n\n"
            "## Not included\n\n- Anything the brief and the answers do not mention\n"
        ),
        estimated_cost=None,
    )


def test_a_verbose_reply_with_untidy_suggestions_is_accepted_and_tidied(contact, runner):
    text = "Tell me more. " * 1_000
    suggestions = ["", "   ", "x" * 250, *[f"Option {number}" for number in range(12)]]
    runner.factory_outcomes.append({"version": 1, "kind": "question", "text": text, "suggestions": suggestions})

    reply = contact.next_interview_reply(CONVERSATION, turn(BRIEF))

    assert reply == FactoryQuestion(
        text=text, suggestions=("x" * 199 + "…", *[f"Option {number}" for number in range(9)])
    )


def test_a_failed_turn_reports_the_runners_reason(contact, runner):
    failed_before = requests_total("interview_turn", "turn_failed")
    runner.factory_outcomes.append(FactoryRunFailure("the interview command exited with code 1"))

    with pytest.raises(FactoryTurnFailedError) as failed:
        contact.next_interview_reply(CONVERSATION, turn(BRIEF))

    assert (str(failed.value), requests_total("interview_turn", "turn_failed")) == (
        "the interview command exited with code 1",
        failed_before + 1,
    )


def test_a_refusal_fails_the_turn_because_the_runner_accepts_only_questions_and_proposals(contact, runner):
    runner.factory_outcomes.append({"version": 1, "kind": "refusal", "text": "No budget left."})

    with pytest.raises(FactoryTurnFailedError) as failed:
        contact.next_interview_reply(CONVERSATION, turn(BRIEF))

    assert str(failed.value) == "reply.json breaks the contract"


def test_a_turn_is_waited_for_until_its_deadline_and_a_grace_period(stuck_environment, clock):
    contact = contact_for(stuck_environment)

    with pytest.raises(FactoryOutcomeUnknownError) as unknown:
        contact.next_interview_reply(CONVERSATION, turn(BRIEF))

    assert str(unknown.value) == "The factory's turn did not end in time; last seen: the turn was still running"
    assert (clock.monotonic(), clock.sleeps) == (45.0, [2.0] * 22 + [1.0])


def test_a_turn_deadline_is_measured_on_the_runners_clock(skewed_stuck_environment, clock):
    contact = contact_for(skewed_stuck_environment)

    with pytest.raises(FactoryOutcomeUnknownError) as unknown:
        contact.next_interview_reply(CONVERSATION, turn(BRIEF))

    assert str(unknown.value) == "The factory's turn did not end in time; last seen: the turn was still running"
    assert (clock.monotonic(), clock.sleeps) == (45.0, [2.0] * 22 + [1.0])


def test_a_turn_deadline_without_the_runners_time_is_measured_on_the_facilitators_clock(
    undated_lagging_environment, clock
):
    contact = contact_for(undated_lagging_environment)

    with pytest.raises(FactoryOutcomeUnknownError):
        contact.next_interview_reply(CONVERSATION, turn(BRIEF))

    assert (clock.monotonic(), clock.sleeps) == (35.0, [2.0] * 17 + [1.0])


def test_a_turn_is_waited_for_no_longer_than_the_turn_timeout(stuck_environment, clock):
    contact = contact_for(stuck_environment, replace(TIMEOUTS, turn=timedelta(seconds=9)))

    with pytest.raises(FactoryOutcomeUnknownError):
        contact.next_interview_reply(CONVERSATION, turn(BRIEF))

    assert (clock.monotonic(), clock.sleeps) == (9.0, [2.0, 2.0, 2.0, 2.0, 1.0])


def test_a_runner_that_cannot_be_asked_for_a_while_does_not_end_the_turn(contact, runner):
    runner.interrupt(Endpoint.LATEST_TURN, CannedResponse(503, b"Service Unavailable", "text/plain"), Disconnect())

    reply = contact.next_interview_reply(CONVERSATION, turn(BRIEF))

    assert reply == FIRST_QUESTION
    assert [request.method for request in runner.requests] == ["POST", "GET", "GET", "GET"]


def test_a_runner_that_cannot_be_asked_until_the_wait_ends_leaves_the_outcome_unknown(environment, runner):
    contact = contact_for(environment, replace(TIMEOUTS, turn=timedelta(seconds=6)))
    runner.interrupt(Endpoint.LATEST_TURN, *[CannedResponse(503, b"", "text/plain")] * 3)

    with pytest.raises(FactoryOutcomeUnknownError) as unknown:
        contact.next_interview_reply(CONVERSATION, turn(BRIEF))

    assert (
        str(unknown.value) == "The factory's turn did not end in time; last seen: The factory runner answered HTTP 503"
    )


def test_a_turn_still_running_is_waited_out_and_the_conversation_sent_again(contact, runner, clock):
    runner.start_turn(
        str(CONVERSATION), {"protocol_version": 1, "finish": True, "messages": [{"role": "customer", "text": BRIEF}]}
    )

    reply = contact.next_interview_reply(CONVERSATION, turn(BRIEF))

    assert reply == FIRST_QUESTION
    assert [(request.method, request.path) for request in runner.requests] == [
        ("POST", f"/conversations/{CONVERSATION}/turns"),
        *[("GET", LATEST_TURN)] * 3,
        ("POST", f"/conversations/{CONVERSATION}/turns"),
        *[("GET", LATEST_TURN)] * 3,
    ]
    assert clock.monotonic() == 12.0


@pytest.mark.parametrize(
    ("turn_timeout", "last_seen"),
    [
        (timedelta(seconds=4), "an earlier turn of the conversation was still running"),
        (timedelta(seconds=6), "the earlier turn of the conversation was no longer running"),
    ],
    ids=["earlier-turn-running", "earlier-turn-ended"],
)
def test_a_wait_that_ends_behind_an_earlier_turn_says_how_that_turn_was_last_seen(
    environment, runner, turn_timeout, last_seen
):
    runner.start_turn(str(CONVERSATION), {"protocol_version": 1, "messages": [{"role": "customer", "text": BRIEF}]})
    contact = contact_for(environment, replace(TIMEOUTS, turn=turn_timeout))

    with pytest.raises(FactoryOutcomeUnknownError) as unknown:
        contact.next_interview_reply(CONVERSATION, turn(BRIEF))

    assert str(unknown.value) == f"The factory's turn did not end in time; last seen: {last_seen}"


def test_a_turn_accepted_after_its_deadline_says_the_runner_accepted_it(contact, runner):
    runner.interrupt(
        Endpoint.START_TURN,
        CannedResponse(202, json.dumps({"status": "running", "deadline": "2026-12-03T09:59:30Z"}).encode()),
    )

    with pytest.raises(FactoryOutcomeUnknownError) as unknown:
        contact.next_interview_reply(CONVERSATION, turn(BRIEF))

    assert str(unknown.value) == "The factory's turn did not end in time; last seen: the runner accepted the turn"


def test_a_factory_that_cannot_interview_is_reported_as_such(silent_environment):
    contact = contact_for(silent_environment)
    refused_before = requests_total("interview_turn", "no_interview")

    with pytest.raises(FactoryNoInterviewError) as refused:
        contact.next_interview_reply(CONVERSATION, turn(BRIEF))

    assert (str(refused.value), requests_total("interview_turn", "no_interview")) == (
        "this factory does not interview, so build straight from the brief",
        refused_before + 1,
    )


def test_a_turn_the_runner_no_longer_knows_has_an_unknown_outcome(contact, runner):
    runner.interrupt(Endpoint.LATEST_TURN, CannedResponse(404, b'{"error": "this conversation has no turn"}'))

    with pytest.raises(FactoryOutcomeUnknownError) as unknown:
        contact.next_interview_reply(CONVERSATION, turn(BRIEF))

    assert str(unknown.value) == "The factory runner has no turn of the conversation any more"


def test_a_conversation_the_runner_refuses_is_rejected_with_its_explanation(contact):
    with pytest.raises(FactoryRejectedError) as rejected:
        contact.next_interview_reply(CONVERSATION, turn(FIRST_QUESTION, BRIEF))

    assert str(rejected.value) == "the first message must be the customer's brief"


def test_forgetting_a_conversation_also_succeeds_when_the_runner_does_not_know_it(contact, runner):
    contact.forget_conversation(CONVERSATION)
    runner.canned_response = CannedResponse(404, b'{"error": "no such endpoint"}')
    contact.forget_conversation(CONVERSATION)

    assert runner.forgotten_conversations == [str(CONVERSATION)]
    assert [(request.method, request.path) for request in runner.requests] == [
        ("DELETE", f"/conversations/{CONVERSATION}")
    ] * 2


def test_a_conversation_cannot_be_forgotten_while_a_turn_runs(contact, runner):
    busy_before = requests_total("forget_conversation", "conversation_busy")
    runner.start_turn(str(CONVERSATION), {"protocol_version": 1, "messages": [{"role": "customer", "text": BRIEF}]})

    with pytest.raises(FactoryConversationBusyError) as busy:
        contact.forget_conversation(CONVERSATION)

    assert (str(busy.value), requests_total("forget_conversation", "conversation_busy")) == (
        "a turn of this conversation is still running",
        busy_before + 1,
    )
    assert runner.forgotten_conversations == []


def test_a_build_runs_to_completion_and_its_archive_can_be_downloaded(contact, runner):
    contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None)
    status = contact.get_build_status(BUILD)
    archive = io.BytesIO()
    contact.download_build_archive(BUILD, archive, max_bytes=100_000)

    assert runner.requests[0] == RecordedRequest(
        "PUT", f"/builds/{BUILD}", f"Bearer {TOKEN}", {"specification": SPECIFICATION, "api_key": API_KEY}
    )
    assert status == BuildStatusReport(
        status=RunnerBuildStatus.COMPLETED,
        progress=SCRIPTED_PROGRESS,
        error=None,
        run_instructions=None,
        deadline=datetime(2026, 12, 3, 11, 0, tzinfo=UTC),
        paid_with=PaidWith.API_KEY,
    )
    with zipfile.ZipFile(archive) as files:
        assert {name: files.read(name).decode() for name in files.namelist()} == {
            "README.md": README,
            "index.html": "<!doctype html><title>Built by the fake factory</title><h1>Hello</h1>\n",
        }


def test_a_build_runs_on_the_factory_its_first_request_names(contact, runner):
    contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), MINER)
    contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None)

    assert runner.requests[0] == RecordedRequest(
        "PUT",
        f"/builds/{BUILD}",
        f"Bearer {TOKEN}",
        {"specification": SPECIFICATION, "api_key": API_KEY, "factory": MINER_VIEW},
    )
    assert runner.build_status(str(BUILD))[1]["factory"] == MINER_VIEW


def test_a_build_that_names_no_factory_runs_on_the_runners_default(contact, runner):
    contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None)

    assert runner.build_status(str(BUILD))[1]["factory"] == FACTORY


def test_preparing_a_factory_answers_where_its_image_stands(contact, runner):
    runner.interrupt(
        Endpoint.PREPARE_FACTORY,
        CannedResponse(202, json.dumps({"image": IMAGE, "status": "preparing"}).encode()),
        json_response({"image": IMAGE, "status": "failed", "error": "manifest unknown"}),
    )

    answers = [contact.prepare_factory(IMAGE) for _ in range(3)]

    assert answers == [
        FactoryReadiness(FactoryReadinessStatus.PREPARING, interviews=None, error=None),
        FactoryReadiness(FactoryReadinessStatus.FAILED, interviews=None, error="manifest unknown"),
        FactoryReadiness(FactoryReadinessStatus.READY, interviews=True, error=None, changes=True),
    ]
    assert runner.requests == [RecordedRequest("POST", "/factories", f"Bearer {TOKEN}", {"image": IMAGE})] * 3


def test_a_factory_that_cannot_interview_is_ready_without_interviews(silent_environment):
    contact = contact_for(silent_environment)

    assert contact.prepare_factory(IMAGE) == FactoryReadiness(
        FactoryReadinessStatus.READY, interviews=False, error=None, changes=True
    )


def test_an_image_the_runner_refuses_to_prepare_is_rejected_with_its_explanation(contact):
    rejected_before = requests_total("prepare_factory", "rejected")

    with pytest.raises(FactoryRejectedError) as rejected:
        contact.prepare_factory(UNPINNED.image)

    assert (str(rejected.value), requests_total("prepare_factory", "rejected")) == (IMAGE_ERROR, rejected_before + 1)


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (CannedResponse(200, b"<html>"), "The factory runner answered with invalid JSON"),
        (json_response({"image": IMAGE, "status": "pulling"}), "factory readiness has unknown status 'pulling'"),
        (
            json_response({"image": IMAGE, "status": "ready"}),
            "factory readiness field 'interviews' must be true or false",
        ),
    ],
    ids=["not-json", "unknown-status", "ready-without-interviews"],
)
def test_a_factory_readiness_outside_the_protocol_is_an_invalid_reply(contact, runner, answer, message):
    invalid_before = requests_total("prepare_factory", "invalid_reply")
    runner.interrupt(Endpoint.PREPARE_FACTORY, answer)

    with pytest.raises(FactoryReplyError) as invalid:
        contact.prepare_factory(IMAGE)

    assert (str(invalid.value), requests_total("prepare_factory", "invalid_reply")) == (message, invalid_before + 1)


def test_a_runner_that_cannot_be_reached_prepares_no_factory(unreachable_contact):
    unreachable_before = requests_total("prepare_factory", "unreachable")

    with pytest.raises(FactoryUnreachableError):
        unreachable_contact.prepare_factory(IMAGE)

    assert requests_total("prepare_factory", "unreachable") == unreachable_before + 1


def test_starting_the_same_build_again_starts_nothing_new(contact, runner):
    contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None)
    first_start = runner.builds[str(BUILD)]
    contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None)

    assert runner.builds == {str(BUILD): first_start}


def test_another_specification_under_a_started_build_is_refused(contact):
    contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None)

    with pytest.raises(FactoryRejectedError) as rejected:
        contact.start_build(BUILD, "# Another plan\n", BuildCredentials(ApiKey(API_KEY)), None)

    assert str(rejected.value) == "another specification was already built under this id"


def test_a_change_on_a_completed_build_runs_to_completion_on_the_factory_it_names(contact, runner):
    started_before = requests_total("start_change", "ok")
    contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None)

    contact.start_change(CHANGE, BUILD, REQUEST, BuildCredentials(ApiKey(API_KEY)), MINER)
    contact.start_change(CHANGE, BUILD, REQUEST, BuildCredentials(ApiKey(API_KEY)), None)
    status = contact.get_build_status(CHANGE)

    assert runner.requests[1] == RecordedRequest(
        "PUT",
        f"/builds/{CHANGE}",
        f"Bearer {TOKEN}",
        {"change": REQUEST, "base": str(BUILD), "api_key": API_KEY, "factory": MINER_VIEW},
    )
    assert (status.status, status.paid_with) == (RunnerBuildStatus.COMPLETED, PaidWith.API_KEY)
    assert {key: runner.build_status(str(CHANGE))[1][key] for key in ("base", "factory")} == {
        "base": str(BUILD),
        "factory": MINER_VIEW,
    }
    assert requests_total("start_change", "ok") == started_before + 2


def test_a_change_on_a_build_that_is_not_completed_is_refused(slow_environment):
    contact = contact_for(slow_environment)
    contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None)
    unknown_base = BuildId(UUID("00000000-0000-4000-8000-0000000000b9"))

    refusals = []
    for base in (BUILD, unknown_base):
        with pytest.raises(FactoryRejectedError) as rejected:
            contact.start_change(CHANGE, base, REQUEST, BuildCredentials(ApiKey(API_KEY)), None)
        refusals.append((type(rejected.value), str(rejected.value)))

    assert refusals == [(FactoryRejectedError, "the base build is not available")] * 2
    assert list(slow_environment.runner.builds) == [str(BUILD)]


def test_another_change_under_a_started_change_is_refused(contact):
    contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None)
    contact.start_change(CHANGE, BUILD, REQUEST, BuildCredentials(ApiKey(API_KEY)), None)

    with pytest.raises(FactoryRejectedError) as rejected:
        contact.start_change(CHANGE, BUILD, "Something else", BuildCredentials(ApiKey(API_KEY)), None)

    assert str(rejected.value) == "another change was already built under this id"


def test_a_factory_that_cannot_change_projects_refuses_changes(unchanging_environment):
    contact = contact_for(unchanging_environment)
    refused_before = requests_total("start_change", "no_changes")
    contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None)
    readiness = contact.prepare_factory(IMAGE)

    with pytest.raises(FactoryNoChangesError) as refused:
        contact.start_change(CHANGE, BUILD, REQUEST, BuildCredentials(ApiKey(API_KEY)), None)

    assert readiness == FactoryReadiness(FactoryReadinessStatus.READY, interviews=True, error=None, changes=False)
    assert (str(refused.value), requests_total("start_change", "no_changes")) == (
        "this factory does not change projects",
        refused_before + 1,
    )


def test_a_failed_build_reports_the_runners_error(contact, runner):
    runner.build_error = "the factory exited with code 1"
    contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None)

    status = contact.get_build_status(BUILD)

    assert (status.status, status.error) == (RunnerBuildStatus.FAILED, "the factory exited with code 1")


def test_an_unfinished_build_reports_its_state_and_deadline_and_has_no_archive(slow_environment):
    contact = contact_for(slow_environment)
    contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None)

    status = contact.get_build_status(BUILD)
    with pytest.raises(FactoryRejectedError) as rejected:
        contact.download_build_archive(BUILD, io.BytesIO(), max_bytes=100_000)

    assert status == BuildStatusReport(
        RunnerBuildStatus.RUNNING,
        progress=(ProgressEntry(START, "Writing the specification"),),
        error=None,
        run_instructions=None,
        deadline=datetime(2026, 12, 3, 11, 0, tzinfo=UTC),
        paid_with=PaidWith.API_KEY,
    )
    assert str(rejected.value) == "the build is running"


def test_a_running_build_reports_the_progress_its_factory_has_printed_so_far(slow_environment, clock):
    contact = contact_for(slow_environment)
    contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None)
    clock.advance(timedelta(minutes=30))

    assert contact.get_build_status(BUILD).progress == (
        ProgressEntry(START, "Writing the specification"),
        ProgressEntry(START + timedelta(minutes=12), "Planning the project"),
        ProgressEntry(START + timedelta(minutes=24), "Writing the code"),
    )


def test_a_builds_times_are_moved_from_the_runners_clock_to_the_facilitators(skewed_slow_environment, clock):
    contact = contact_for(skewed_slow_environment)
    contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None)
    clock.advance(timedelta(minutes=30))

    assert contact.get_build_status(BUILD) == BuildStatusReport(
        RunnerBuildStatus.RUNNING,
        progress=(
            ProgressEntry(START, "Writing the specification"),
            ProgressEntry(START + timedelta(minutes=12), "Planning the project"),
            ProgressEntry(START + timedelta(minutes=24), "Writing the code"),
        ),
        error=None,
        run_instructions=None,
        deadline=START + timedelta(hours=1),
        paid_with=PaidWith.API_KEY,
    )


def test_a_builds_times_without_the_runners_time_are_kept_as_the_runner_sent_them(
    undated_lagging_slow_environment,
):
    contact = contact_for(undated_lagging_slow_environment)
    contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None)

    assert contact.get_build_status(BUILD) == BuildStatusReport(
        RunnerBuildStatus.RUNNING,
        progress=(ProgressEntry(START - timedelta(seconds=10), "Writing the specification"),),
        error=None,
        run_instructions=None,
        deadline=START + timedelta(hours=1) - timedelta(seconds=10),
        paid_with=PaidWith.API_KEY,
    )


def test_a_build_time_that_cannot_be_moved_is_kept_as_the_runner_sent_it(lagging_environment):
    lagging_environment.runner.canned_response = json_response(
        {"status": "running", "factory": FACTORY, "deadline": "9999-12-31T23:59:59Z", "progress": []}
    )

    status = contact_for(lagging_environment).get_build_status(BUILD)

    assert status.deadline == datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC)


def test_build_progress_is_kept_within_the_runners_limits(contact, runner):
    runner.progress_steps = (
        (0.0, "  Drawing the logo\n"),
        (0.0, "   "),
        (0.0, "x" * 499 + "\U0001f44d\U0001f3fd and more"),
        *[(1.0, f"Step {number}") for number in range(600)],
    )
    contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None)

    assert contact.get_build_status(BUILD).progress == (
        ProgressEntry(START, "Drawing the logo"),
        ProgressEntry(START, "x" * 499 + "\U0001f44d"),
        *[ProgressEntry(START, f"Step {number}") for number in range(498)],
    )


def test_a_long_build_error_is_cut_short_and_an_unreadable_deadline_ignored(contact, runner):
    runner.canned_response = json_response(
        {"status": "failed", "factory": FACTORY, "deadline": "soon", "error": "Traceback\n" + "x" * 5_000}
    )

    assert contact.get_build_status(BUILD) == BuildStatusReport(
        status=RunnerBuildStatus.FAILED,
        progress=(),
        error="Traceback\n" + "x" * 1_989 + "…",
        run_instructions=None,
        deadline=None,
    )


def test_an_unknown_build_is_reported_as_not_found(contact):
    with pytest.raises(FactoryBuildNotFoundError):
        contact.get_build_status(BUILD)
    with pytest.raises(FactoryBuildNotFoundError):
        contact.download_build_archive(BUILD, io.BytesIO(), max_bytes=100_000)


def test_an_archive_over_the_limit_is_refused(contact):
    contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None)
    refused_before = requests_total("build_archive", "archive_too_large")

    with pytest.raises(FactoryArchiveTooLargeError) as refused:
        contact.download_build_archive(BUILD, io.BytesIO(), max_bytes=100)

    assert (str(refused.value), requests_total("build_archive", "archive_too_large")) == (
        "The build archive is larger than 100 bytes",
        refused_before + 1,
    )


def test_a_refused_request_carries_the_runners_explanation(contact):
    with pytest.raises(FactoryRejectedError) as rejected:
        contact.start_build(BUILD, "", BuildCredentials(ApiKey(API_KEY)), None)

    assert str(rejected.value) == "expected an object with a non-empty specification"


def test_the_runners_explanation_is_read_without_control_characters_or_unpaired_surrogates(contact, runner):
    runner.canned_response = CannedResponse(409, json.dumps({"error": "Key\x00 rejected \ud83d"}).encode())

    with pytest.raises(FactoryRejectedError) as rejected:
        contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None)

    assert str(rejected.value) == "Key� rejected �"


@pytest.mark.parametrize("body", UNPARSABLE_JSON)
def test_a_refusal_whose_json_cannot_be_parsed_gets_a_general_explanation(contact, runner, body):
    runner.canned_response = CannedResponse(409, body)

    with pytest.raises(FactoryRejectedError) as rejected:
        contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None)

    assert str(rejected.value) == "The factory runner answered HTTP 409"


def test_a_runner_that_cannot_be_reached_never_received_the_request(unreachable_contact):
    with pytest.raises(FactoryUnreachableError):
        unreachable_contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None)
    with pytest.raises(FactoryUnreachableError):
        unreachable_contact.next_interview_reply(CONVERSATION, turn(BRIEF))


def test_a_reply_that_comes_too_late_has_an_unknown_outcome(environment, runner):
    runner.response_delay = timedelta(seconds=0.5)
    contact = contact_for(environment, RunnerTimeouts(*[timedelta(seconds=0.1)] * 4))

    with pytest.raises(FactoryOutcomeUnknownError):
        contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None)


def test_an_archive_download_over_its_time_limit_has_an_unknown_outcome(environment, runner):
    contact = contact_for(environment, replace(TIMEOUTS, archive=timedelta(seconds=0.2)))
    contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None)
    runner.response_delay = timedelta(seconds=0.5)

    with pytest.raises(FactoryOutcomeUnknownError) as unknown:
        contact.download_build_archive(BUILD, io.BytesIO(), max_bytes=100_000)

    assert str(unknown.value) == "The build archive download took longer than its time limit"


def test_a_redirect_is_not_followed_so_the_key_reaches_no_other_host(contact, runner, other_host):
    runner.canned_response = CannedResponse(307, b"", headers={"Location": f"{other_host.url}/builds/{BUILD}"})

    with pytest.raises(FactoryReplyError) as refused:
        contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None)

    assert str(refused.value) == "The factory runner answered with a redirect (HTTP 307)"
    assert other_host.runner.requests == []


def test_a_server_error_has_an_unknown_outcome(contact, runner):
    runner.canned_response = CannedResponse(503, b"Service Unavailable", "text/plain")

    with pytest.raises(FactoryOutcomeUnknownError) as unknown:
        contact.start_build(BUILD, SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None)

    assert str(unknown.value) == "The factory runner answered HTTP 503"


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (CannedResponse(200, b"<html>"), "The factory runner answered with invalid JSON"),
        (json_response({"status": "baking"}), "turn status has unknown status 'baking'"),
        (
            completed_with({"version": 2, "kind": "question", "text": "Why?"}),
            "interview reply has unsupported version 2",
        ),
        (
            completed_with({"version": True, "kind": "question", "text": "Why?"}),
            "interview reply has unsupported version True",
        ),
        (
            completed_with({"protocol_version": 1, "kind": "question", "text": "Why?"}),
            "interview reply has unsupported version None",
        ),
        (
            completed_with({"version": 1, "kind": "poem", "text": "Roses"}),
            "interview reply has unknown kind 'poem'",
        ),
        (
            completed_with({"version": 1, "kind": "question", "text": "x" * 20_001}),
            "interview reply field 'text' is longer than 20000 characters",
        ),
        (
            completed_with({"version": 1, "kind": "question", "text": "Pick one", "suggestions": [1]}),
            "interview reply field 'suggestions' holds an item that is not a string",
        ),
        (
            completed_with({"version": 1, "kind": "proposal", "text": "A site", "specification": ""}),
            "interview reply field 'specification' must be a non-empty string",
        ),
    ],
)
def test_a_reply_outside_the_protocol_is_refused(contact, runner, status, message):
    runner.interrupt(Endpoint.LATEST_TURN, status)

    with pytest.raises(FactoryReplyError) as refused:
        contact.next_interview_reply(CONVERSATION, turn(BRIEF))

    assert str(refused.value) == message


@pytest.mark.parametrize("body", UNPARSABLE_JSON)
def test_json_that_cannot_be_parsed_is_an_invalid_reply(contact, runner, body):
    runner.interrupt(Endpoint.LATEST_TURN, CannedResponse(200, body))
    runner.interrupt(Endpoint.BUILD_STATUS, CannedResponse(200, body))

    with pytest.raises(FactoryReplyError) as invalid_turn:
        contact.next_interview_reply(CONVERSATION, turn(BRIEF))
    with pytest.raises(FactoryReplyError) as invalid_status:
        contact.get_build_status(BUILD)

    assert [str(invalid_turn.value), str(invalid_status.value)] == ["The factory runner answered with invalid JSON"] * 2


# The factory's replies are encoded by `json.dumps`, which writes the surrogates of these Python strings as
# `\uXXXX` escapes; a valid pair of escapes decodes to one character, an unpaired one stays a surrogate.
@pytest.mark.parametrize(
    ("document", "reply"),
    [
        (
            {
                "version": 1,
                "kind": "question",
                "text": "Your shop\x00s name?\r\n\tOr\x1b[31m logo \ud83d",
                "suggestions": ["No\x07", "Yes 😀"],
            },
            FactoryQuestion(text="Your shop�s name?\r\n\tOr�[31m logo �", suggestions=("No�", "Yes \U0001f600")),
        ),
        (
            {
                "version": 1,
                "kind": "proposal",
                "text": "A site \udc00",
                "specification": "# Site 😀\n\nLogo \ud83d",
            },
            FactoryProposal(summary="A site �", specification="# Site \U0001f600\n\nLogo �", estimated_cost=None),
        ),
    ],
    ids=["question", "proposal"],
)
def test_control_characters_and_unpaired_surrogates_in_reply_texts_are_replaced(contact, runner, document, reply):
    runner.factory_outcomes.append(document)

    assert contact.next_interview_reply(CONVERSATION, turn(BRIEF)) == reply


def test_requests_are_counted_by_operation_and_outcome(contact, runner):
    before = (requests_total("interview_turn", "ok"), requests_total("interview_turn", "invalid_reply"))

    contact.next_interview_reply(CONVERSATION, turn(BRIEF))
    runner.interrupt(Endpoint.LATEST_TURN, json_response({}))
    with pytest.raises(FactoryReplyError):
        contact.next_interview_reply(CONVERSATION, turn(BRIEF, FIRST_QUESTION, "Check opening hours"))

    after = (requests_total("interview_turn", "ok"), requests_total("interview_turn", "invalid_reply"))
    assert after == (before[0] + 1, before[1] + 1)
