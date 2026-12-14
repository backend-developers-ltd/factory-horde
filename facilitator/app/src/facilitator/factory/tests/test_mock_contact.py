"""`MockFactoryContact`, which other packages' tests configure in domain terms and inspect through its calls."""

from uuid import UUID

import pytest

from facilitator.factory.errors import FactoryOutcomeUnknownError, FactoryRejectedError
from facilitator.factory.testing.mock_contact import (
    WAITING,
    InterviewTurnCall,
    MockFactoryContact,
    PrepareFactoryCall,
    StartBuildCall,
)
from facilitator.factory.values import (
    ApiKey,
    BuildCredentials,
    BuildId,
    ConversationId,
    CustomerMessage,
    Factory,
    FactoryQuestion,
    FactoryReadiness,
    FactoryReadinessStatus,
    InterviewTurn,
)

PREPARING = "ghcr.io/example/preparing@sha256:" + "1" * 64
FAILED = "ghcr.io/example/failed@sha256:" + "2" * 64
UNREACHABLE = "ghcr.io/example/unreachable@sha256:" + "3" * 64
UNSCRIPTED = "ghcr.io/example/unscripted@sha256:" + "4" * 64
BUILD = BuildId(UUID("00000000-0000-4000-8000-0000000000b1"))
OTHER_BUILD = BuildId(UUID("00000000-0000-4000-8000-0000000000b2"))
CREDENTIALS = BuildCredentials(ApiKey("sk-ant-api03-mock-test-key"))
MINER = Factory(image=UNSCRIPTED, miner_hotkey="5F3sa2TJAWMqDhXG6jhV4N8ko9SxwGy8TpaNS1repo5EYjQX")


def test_preparing_a_factory_answers_from_the_script_and_records_every_call():
    contact = MockFactoryContact()
    preparing = FactoryReadiness(FactoryReadinessStatus.PREPARING, interviews=None, error=None)
    failed = FactoryReadiness(FactoryReadinessStatus.FAILED, interviews=None, error="manifest unknown")
    contact.set_factory_readiness(PREPARING, preparing)
    contact.set_factory_readiness(FAILED, failed)
    contact.set_factory_readiness(UNREACHABLE, FactoryOutcomeUnknownError("The factory runner answered HTTP 503"))

    answers = [contact.prepare_factory(PREPARING), contact.prepare_factory(FAILED), contact.prepare_factory(UNSCRIPTED)]
    with pytest.raises(FactoryOutcomeUnknownError) as unknown:
        contact.prepare_factory(UNREACHABLE)
    contact.set_factory_readiness(
        PREPARING, FactoryReadiness(FactoryReadinessStatus.READY, interviews=False, error=None)
    )
    ready = contact.prepare_factory(PREPARING)

    assert answers == [preparing, failed, FactoryReadiness(FactoryReadinessStatus.READY, interviews=True, error=None)]
    assert str(unknown.value) == "The factory runner answered HTTP 503"
    assert ready == FactoryReadiness(FactoryReadinessStatus.READY, interviews=False, error=None)
    assert contact.calls == [
        PrepareFactoryCall(PREPARING),
        PrepareFactoryCall(FAILED),
        PrepareFactoryCall(UNSCRIPTED),
        PrepareFactoryCall(UNREACHABLE),
        PrepareFactoryCall(PREPARING),
    ]


def test_a_recorded_build_start_carries_the_factory_it_named():
    contact = MockFactoryContact()

    contact.start_build(BUILD, "# Bakery\n", CREDENTIALS, MINER)
    contact.start_build(OTHER_BUILD, "# Bakery\n", CREDENTIALS, None)
    contact.start_build_error = FactoryRejectedError(
        "factory must be an object with a ghcr.io image pinned by sha256 digest"
    )
    with pytest.raises(FactoryRejectedError):
        contact.start_build(BuildId(UUID("00000000-0000-4000-8000-0000000000b3")), "# Bakery\n", CREDENTIALS, MINER)

    assert contact.calls == [
        StartBuildCall(BUILD, "# Bakery\n", CREDENTIALS, MINER),
        StartBuildCall(OTHER_BUILD, "# Bakery\n", CREDENTIALS, None),
        StartBuildCall(BuildId(UUID("00000000-0000-4000-8000-0000000000b3")), "# Bakery\n", CREDENTIALS, MINER),
    ]
    assert contact.build_states == {BUILD: WAITING, OTHER_BUILD: WAITING}


def test_a_recorded_turn_carries_the_factory_it_named():
    contact = MockFactoryContact()
    question = FactoryQuestion(text="What do you sell?", suggestions=("Bread",))
    contact.queue_interview_replies(question)
    conversation_id = ConversationId(UUID("00000000-0000-4000-8000-0000000000c1"))
    turn = InterviewTurn(
        experience_level="layman",
        app_type="static_website",
        finish=False,
        conversation=(CustomerMessage("A bakery website"),),
        factory=MINER,
    )

    assert contact.next_interview_reply(conversation_id, turn) == question
    assert contact.calls == [InterviewTurnCall(conversation_id, turn)]
