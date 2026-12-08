"""Encoding and decoding the runner protocol's JSON documents and the facilitator's extensions to them."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from facilitator.factory.errors import FactoryReplyError
from facilitator.factory.values import (
    BuildStatusReport,
    CustomerMessage,
    Factory,
    FactoryProposal,
    FactoryQuestion,
    FactoryReadiness,
    FactoryReadinessStatus,
    FactoryRefusal,
    InterviewTurn,
    Money,
    PaidWith,
    ProgressEntry,
    RunnerBuildStatus,
    TurnCompleted,
    TurnFailed,
    TurnRunning,
)
from facilitator.factory.wire import (
    decode_build_status,
    decode_factory_readiness,
    decode_interview_reply,
    decode_turn_status,
    encode_build_request,
    encode_factory_request,
    encode_turn,
)

QUESTION = {"version": 1, "kind": "question", "text": "What do you sell?", "suggestions": ["Bread"]}
IMAGE = "ghcr.io/example/factory@sha256:" + "0" * 64
FACTORY = Factory(image=IMAGE, miner_hotkey="5F3sa2TJAWMqDhXG6jhV4N8ko9SxwGy8TpaNS1repo5EYjQX")


def test_a_turn_carries_each_factory_message_as_the_reply_it_was():
    turn = InterviewTurn(
        experience_level="expert",
        app_type="full_stack_web_app",
        finish=True,
        conversation=(
            CustomerMessage("A shop"),
            FactoryQuestion(text="What do you sell?", suggestions=("Bread", "Cakes")),
            CustomerMessage("Bread"),
            FactoryProposal(
                summary="A shop for bread.",
                specification="# Shop\n",
                estimated_cost=Money(amount=Decimal("5.00"), currency="USD"),
            ),
            CustomerMessage("Add cakes"),
            FactoryRefusal(text="No budget left."),
        ),
        factory=None,
    )

    assert encode_turn(turn) == {
        "protocol_version": 1,
        "finish": True,
        "app_type": "full_stack_web_app",
        "experience_level": "expert",
        "messages": [
            {"role": "customer", "text": "A shop"},
            {"role": "factory", "kind": "question", "text": "What do you sell?", "suggestions": ["Bread", "Cakes"]},
            {"role": "customer", "text": "Bread"},
            {"role": "factory", "kind": "proposal", "text": "A shop for bread.", "specification": "# Shop\n"},
            {"role": "customer", "text": "Add cakes"},
            {"role": "factory", "kind": "refusal", "text": "No budget left."},
        ],
    }


def test_a_turn_that_names_a_factory_carries_it_beside_the_conversation():
    turn = InterviewTurn(
        experience_level="layman",
        app_type="static_website",
        finish=False,
        conversation=(CustomerMessage("A shop"),),
        factory=FACTORY,
    )

    assert encode_turn(turn) == {
        "protocol_version": 1,
        "finish": False,
        "app_type": "static_website",
        "experience_level": "layman",
        "messages": [{"role": "customer", "text": "A shop"}],
        "factory": {"image": IMAGE, "miner_hotkey": FACTORY.miner_hotkey},
    }


@pytest.mark.parametrize(
    ("factory", "request_body"),
    [
        (None, {"specification": "# Shop\n", "api_key": "sk-ant-api03-key"}),
        (
            FACTORY,
            {
                "specification": "# Shop\n",
                "api_key": "sk-ant-api03-key",
                "factory": {"image": IMAGE, "miner_hotkey": FACTORY.miner_hotkey},
            },
        ),
    ],
    ids=["default-factory", "named-factory"],
)
def test_a_build_request_names_its_factory_only_when_it_has_one(factory, request_body):
    assert encode_build_request("# Shop\n", "sk-ant-api03-key", factory) == request_body


def test_a_factory_is_prepared_by_its_image():
    assert encode_factory_request(IMAGE) == {"image": IMAGE}


@pytest.mark.parametrize(
    ("document", "readiness"),
    [
        (
            {"image": IMAGE, "status": "preparing"},
            FactoryReadiness(FactoryReadinessStatus.PREPARING, interviews=None, error=None),
        ),
        (
            {"image": IMAGE, "status": "ready", "interviews": True},
            FactoryReadiness(FactoryReadinessStatus.READY, interviews=True, error=None),
        ),
        (
            {"image": IMAGE, "status": "ready", "interviews": False},
            FactoryReadiness(FactoryReadinessStatus.READY, interviews=False, error=None),
        ),
        (
            {"image": IMAGE, "status": "failed", "error": "manifest\x00 unknown"},
            FactoryReadiness(FactoryReadinessStatus.FAILED, interviews=None, error="manifest\ufffd unknown"),
        ),
        (
            {"image": IMAGE, "status": "failed", "error": "x" * 2_001},
            FactoryReadiness(FactoryReadinessStatus.FAILED, interviews=None, error="x" * 1_999 + "\u2026"),
        ),
        (
            {"image": IMAGE, "status": "failed"},
            FactoryReadiness(FactoryReadinessStatus.FAILED, interviews=None, error=None),
        ),
    ],
    ids=["preparing", "ready", "ready-without-interview", "failed", "long-error", "failed-without-error"],
)
def test_a_factory_readiness_is_decoded(document, readiness):
    assert decode_factory_readiness(document) == readiness


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ([], "factory readiness is not a JSON object"),
        ({"status": "pulling"}, "factory readiness has unknown status 'pulling'"),
        ({"status": "ready"}, "factory readiness field 'interviews' must be true or false"),
        ({"status": "ready", "interviews": 1}, "factory readiness field 'interviews' must be true or false"),
        ({"status": "failed", "error": 3}, "factory readiness field 'error' is not a string"),
    ],
)
def test_a_factory_readiness_outside_the_protocol_is_refused(document, message):
    with pytest.raises(FactoryReplyError) as refused:
        decode_factory_readiness(document)

    assert str(refused.value) == message


@pytest.mark.parametrize("version", [True, 1.0, "1", 2, None])
def test_a_reply_needs_the_integer_version_1(version):
    with pytest.raises(FactoryReplyError) as refused:
        decode_interview_reply({**QUESTION, "version": version})

    assert str(refused.value) == f"interview reply has unsupported version {version!r}"


def test_a_reply_with_the_conversations_protocol_version_instead_of_its_own_version_is_refused():
    reply = {"protocol_version": 1, "kind": "question", "text": "Why?"}

    with pytest.raises(FactoryReplyError) as refused:
        decode_interview_reply(reply)

    assert str(refused.value) == "interview reply has unsupported version None"


def test_a_question_without_suggestions_has_none():
    assert decode_interview_reply({"version": 1, "kind": "question", "text": "Why?"}) == FactoryQuestion(
        text="Why?", suggestions=()
    )


def test_a_proposal_may_carry_the_estimated_cost_extension():
    reply = {
        "version": 1,
        "kind": "proposal",
        "text": "A shop.",
        "specification": "# Shop\n",
        "estimated_cost": {"amount": "5.00", "currency": "USD"},
    }

    assert decode_interview_reply(reply) == FactoryProposal(
        summary="A shop.", specification="# Shop\n", estimated_cost=Money(amount=Decimal("5.00"), currency="USD")
    )


def test_an_estimated_cost_extension_with_more_than_two_decimal_places_is_refused():
    reply = {
        "version": 1,
        "kind": "proposal",
        "text": "A shop.",
        "specification": "# Shop\n",
        "estimated_cost": {"amount": "4.995", "currency": "USD"},
    }

    with pytest.raises(FactoryReplyError) as refused:
        decode_interview_reply(reply)

    assert str(refused.value) == "estimated cost amount '4.995' has more than two decimal places"


def test_the_refusal_extension_is_read_as_a_refusal():
    reply = {"version": 1, "kind": "refusal", "text": "No budget left."}

    assert decode_interview_reply(reply) == FactoryRefusal(text="No budget left.")


@pytest.mark.parametrize(
    ("document", "status"),
    [
        (
            {"status": "running", "deadline": "2026-12-03T11:15:00Z"},
            TurnRunning(deadline=datetime(2026, 12, 3, 11, 15, tzinfo=UTC)),
        ),
        ({"status": "running", "deadline": "2026-12-03T11:15:00"}, TurnRunning(deadline=None)),
        ({"status": "running", "deadline": "in three minutes"}, TurnRunning(deadline=None)),
        ({"status": "running"}, TurnRunning(deadline=None)),
        (
            {"status": "completed", "reply": QUESTION},
            TurnCompleted(reply=FactoryQuestion(text="What do you sell?", suggestions=("Bread",))),
        ),
        ({"status": "failed", "error": "no reply within 180 s"}, TurnFailed(error="no reply within 180 s")),
        ({"status": "failed", "error": "x" * 2_500}, TurnFailed(error="x" * 1_999 + "…")),
        ({"status": "failed"}, TurnFailed(error=None)),
    ],
    ids=[
        "running",
        "deadline-without-time-zone",
        "unreadable-deadline",
        "no-deadline",
        "completed",
        "failed",
        "long-error",
        "failed-without-error",
    ],
)
def test_a_turn_status_is_decoded(document, status):
    assert decode_turn_status(document) == status


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ({"status": "completed"}, "interview reply is not a JSON object"),
        ({"status": "waiting"}, "turn status has unknown status 'waiting'"),
        ({"status": "failed", "error": 3}, "turn status field 'error' is not a string"),
    ],
)
def test_a_turn_status_outside_the_protocol_is_refused(document, message):
    with pytest.raises(FactoryReplyError) as refused:
        decode_turn_status(document)

    assert str(refused.value) == message


def test_a_build_status_carries_the_runners_deadline_and_progress_in_utc():
    document = {
        "status": "running",
        "factory": {"miner_hotkey": None, "image": "factory:dev"},
        "deadline": "2026-12-03T12:15:00+02:00",
        "progress": [
            {"time": "2026-12-03T10:15:00Z", "text": "Planning the project"},
            {"time": "2026-12-03T12:21:30+02:00", "text": "Writing the code"},
        ],
    }

    assert decode_build_status(document) == BuildStatusReport(
        status=RunnerBuildStatus.RUNNING,
        progress=(
            ProgressEntry(time=datetime(2026, 12, 3, 10, 15, tzinfo=UTC), text="Planning the project"),
            ProgressEntry(time=datetime(2026, 12, 3, 10, 21, 30, tzinfo=UTC), text="Writing the code"),
        ),
        error=None,
        run_instructions=None,
        deadline=datetime(2026, 12, 3, 10, 15, tzinfo=UTC),
    )


def test_a_completed_build_status_may_carry_the_run_instructions_extension():
    document = {"status": "completed", "progress": [], "run_instructions": "Unzip it."}

    assert decode_build_status(document) == BuildStatusReport(
        status=RunnerBuildStatus.COMPLETED, progress=(), error=None, run_instructions="Unzip it.", deadline=None
    )


@pytest.mark.parametrize("time", ["0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-14:00"])
def test_a_progress_time_outside_the_utc_range_is_refused(time):
    with pytest.raises(FactoryReplyError) as refused:
        decode_build_status({"status": "running", "progress": [{"time": time, "text": "Planning"}]})

    assert str(refused.value) == f"progress entry time {time!r} is out of range"


def test_a_deadline_outside_the_utc_range_counts_as_none():
    assert decode_build_status({"status": "running", "deadline": "9999-12-31T23:59:59-14:00"}) == BuildStatusReport(
        status=RunnerBuildStatus.RUNNING, progress=(), error=None, run_instructions=None, deadline=None
    )


def test_a_build_status_is_read_without_control_characters_or_unpaired_surrogates():
    document = {
        "status": "failed",
        "progress": [{"time": "2026-12-03T12:15:00+02:00", "text": "Planning\x00 \ud83d"}],
        "error": "Out of\x00 credit \udc00",
        "run_instructions": "Unzip\x0c it 😀",
    }

    assert decode_build_status(document) == BuildStatusReport(
        status=RunnerBuildStatus.FAILED,
        progress=(ProgressEntry(time=datetime(2026, 12, 3, 10, 15, tzinfo=UTC), text="Planning� �"),),
        error="Out of� credit �",
        run_instructions="Unzip� it \U0001f600",
        deadline=None,
    )


@pytest.mark.parametrize(
    ("fields", "paid_with"),
    [
        ({"paid_with": "runner"}, PaidWith.RUNNER),
        ({"paid_with": "subscription_token"}, PaidWith.SUBSCRIPTION_TOKEN),
        ({"paid_with": "openrouter_key"}, PaidWith.OPENROUTER_KEY),
        ({"paid_with": "api_key"}, PaidWith.API_KEY),
        ({}, None),
        ({"paid_with": None}, None),
        ({"paid_with": "customer"}, None),
        ({"paid_with": ["api_key"]}, None),
    ],
    ids=["runner", "subscription-token", "openrouter-key", "api-key", "missing", "null", "unknown", "not-a-string"],
)
def test_a_build_status_says_what_paid_for_the_build_and_anything_else_counts_as_none(fields, paid_with):
    assert decode_build_status({"status": "waiting", **fields}) == BuildStatusReport(
        status=RunnerBuildStatus.WAITING,
        progress=(),
        error=None,
        run_instructions=None,
        deadline=None,
        paid_with=paid_with,
    )


def test_a_status_outside_the_protocol_is_refused():
    with pytest.raises(FactoryReplyError) as refused:
        decode_build_status({"status": "baking"})

    assert str(refused.value) == "build status has unknown status 'baking'"
