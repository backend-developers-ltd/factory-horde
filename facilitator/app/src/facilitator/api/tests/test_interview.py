import logging
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from django.db import connection
from django.db.models import F
from django.test.utils import CaptureQueriesContext

from facilitator.api.throttles import FactoryTurnThrottle
from facilitator.core.testing import SessionApiClient
from facilitator.factory import providers
from facilitator.factory.errors import (
    FactoryNoInterviewError,
    FactoryOutcomeUnknownError,
    FactoryRejectedError,
    FactoryReplyError,
    FactoryTurnFailedError,
    FactoryUnreachableError,
)
from facilitator.factory.http_contact import HttpFactoryContact, RunnerTimeouts
from facilitator.factory.testing.fake_runner import FakeRunner, serving
from facilitator.factory.testing.mock_contact import InterviewTurnCall, MockFactoryContact
from facilitator.factory.values import ConversationEntry, ConversationId, CustomerMessage, InterviewTurn
from facilitator.projects import turns
from facilitator.projects.interview import CANNOT_SEND, FACTORY_BUSY, FINISH_TEXT, REPLY_LIMIT_REACHED
from facilitator.projects.models import InterviewStatus, Message, MessageKind, Project

from .scenario import (
    BRIEF,
    FIRST_QUESTION,
    OPENING_MESSAGE,
    PROPOSAL,
    REFUSAL,
    SECOND_QUESTION,
    UPDATED_PROPOSAL,
    chat_message,
    expected_interview,
    expected_plan,
    expected_project,
)

ANSWER = "Check opening hours"
REVIEW_STEP = {"step": "review"}


def customer(text: str) -> ConversationEntry:
    return CustomerMessage(text)


def turn(*conversation: ConversationEntry, finish: bool = False, **brief: str) -> InterviewTurn:
    return InterviewTurn(
        experience_level=brief.get("experience_level", "layman"),
        app_type=brief.get("app_type", "static_website"),
        finish=finish,
        conversation=conversation,
        factory=None,
    )


def turn_calls(factory: MockFactoryContact) -> list[InterviewTurnCall]:
    return [call for call in factory.calls if isinstance(call, InterviewTurnCall)]


def post(client: SessionApiClient, action: str, data: dict[str, Any] | None = None) -> Any:
    return client.post(f"/api/v0/project/interview/{action}", data)


@pytest.fixture
def awaiting_reply(questioned: SessionApiClient, ids) -> SessionApiClient:
    """The visitor answered and the factory is still preparing its reply."""
    project = Project.objects.get()
    Message.objects.create(project=project, sequence=3, kind=MessageKind.ANSWER, text=ANSWER)
    Project.objects.filter(pk=ids.project).update(
        interview_status=InterviewStatus.AWAITING_REPLY, pending_turn=F("pending_turn") + 1
    )
    return questioned


def serve_through_contact(runner: FakeRunner, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeRunner]:
    with serving(runner) as url:
        contact = HttpFactoryContact(
            url,
            token="",
            timeouts=RunnerTimeouts(*[timedelta(seconds=5)] * 4),
            turn_poll_interval=timedelta(milliseconds=10),
        )
        monkeypatch.setattr(providers, "factory_contact", lambda: contact)
        yield runner


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeRunner]:
    """A fake runner served in this process, reached through the real HTTP contact."""
    yield from serve_through_contact(FakeRunner(), monkeypatch)


@pytest.fixture
def runner_without_interviews(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeRunner]:
    """A fake runner whose factory image has no interview command, reached through the real HTTP contact."""
    yield from serve_through_contact(FakeRunner(interviews=False), monkeypatch)


@pytest.fixture
def briefed_with_two_turns_an_hour(db, clock, monkeypatch: pytest.MonkeyPatch) -> SessionApiClient:
    """A visitor who filled in the brief from a client address of their own, allowed two factory turns an hour."""
    monkeypatch.setattr(FactoryTurnThrottle, "THROTTLE_RATES", {"factory_turns": "2/hour"})
    visitor = SessionApiClient(REMOTE_ADDR=f"client-{uuid4()}")
    visitor.fetch_csrf_token()
    assert visitor.patch("/api/v0/project/", BRIEF).status_code == 200
    return visitor


@pytest.fixture
def closed(questioned: SessionApiClient, factory: MockFactoryContact) -> SessionApiClient:
    """The factory refused to continue before proposing a plan."""
    factory.queue_interview_replies(REFUSAL)
    assert post(questioned, "messages/", {"text": "Please refuse"}).status_code == 200
    return questioned


def test_submitting_the_brief_starts_the_interview(briefed, factory, ids):
    factory.queue_interview_replies(FIRST_QUESTION)

    submitted = post(briefed, "")
    project = briefed.get("/api/v0/project/").json()

    assert submitted.json() == expected_project(
        ids.project, step="interview", interview=expected_interview(status="awaiting_reply")
    )
    assert project == expected_project(
        ids.project,
        step="interview",
        interview=expected_interview(
            status="question",
            can_send=True,
            can_finish=True,
            messages=[
                chat_message(ids.project, 2, "question", FIRST_QUESTION.text, suggestions=FIRST_QUESTION.suggestions)
            ],
        ),
    )
    assert factory.calls == [InterviewTurnCall(ConversationId(ids.project), turn(customer(OPENING_MESSAGE)))]


def test_each_answer_reaches_the_factory_with_the_whole_conversation(questioned, factory, ids):
    factory.queue_interview_replies(SECOND_QUESTION)

    post(questioned, "messages/", {"text": ANSWER})

    assert questioned.get("/api/v0/project/").json()["interview"]["messages"] == [
        chat_message(ids.project, 2, "question", FIRST_QUESTION.text, suggestions=FIRST_QUESTION.suggestions),
        chat_message(ids.project, 3, "answer", ANSWER),
        chat_message(ids.project, 4, "question", SECOND_QUESTION.text),
    ]
    assert turn_calls(factory)[-1].turn == turn(customer(OPENING_MESSAGE), FIRST_QUESTION, customer(ANSWER))


def test_a_proposal_ends_the_questions_and_becomes_the_plan(proposed, ids):
    project = proposed.get("/api/v0/project/").json()

    assert project == expected_project(
        ids.project,
        step="interview",
        interview=expected_interview(
            status="proposal",
            can_send=True,
            messages=[
                chat_message(ids.project, 2, "question", FIRST_QUESTION.text, suggestions=FIRST_QUESTION.suggestions),
                chat_message(ids.project, 3, "answer", ANSWER),
                chat_message(ids.project, 4, "proposal", PROPOSAL.summary, current=True),
            ],
        ),
        plan=expected_plan(ids.project, 4, PROPOSAL),
        can_review=True,
    )
    assert proposed.patch("/api/v0/project/", REVIEW_STEP).json()["step"] == "review"


def test_the_user_can_stop_the_questions(questioned, factory, ids):
    factory.queue_interview_replies(PROPOSAL)

    response = post(questioned, "finish/")
    project = questioned.get("/api/v0/project/").json()

    assert response.status_code == 200
    assert project["interview"]["messages"][1:] == [
        chat_message(ids.project, 3, "finish", FINISH_TEXT),
        chat_message(ids.project, 4, "proposal", PROPOSAL.summary, current=True),
    ]
    assert (project["interview"]["status"], project["interview"]["can_finish"], project["can_review"]) == (
        "proposal",
        False,
        True,
    )
    assert turn_calls(factory)[-1].turn == turn(
        customer(OPENING_MESSAGE), FIRST_QUESTION, customer(FINISH_TEXT), finish=True
    )


def test_stopping_is_not_offered_after_the_proposal(proposed):
    response = post(proposed, "finish/")

    assert (response.status_code, response.json()) == (
        409,
        {"detail": "The factory can only be told to stop while it is asking a question."},
    )


def test_a_question_in_reply_to_stopping_is_a_failure_that_can_be_retried(questioned, factory, ids):
    factory.queue_interview_replies(SECOND_QUESTION, PROPOSAL)

    post(questioned, "finish/")
    failed = questioned.get("/api/v0/project/").json()["interview"]
    post(questioned, "retry/")
    retried = questioned.get("/api/v0/project/").json()["interview"]

    assert (failed["status"], failed["error"], failed["can_retry"]) == (
        "failed",
        "The factory did not return a plan. Try again.",
        True,
    )
    assert [message["kind"] for message in failed["messages"]] == ["question", "finish"]
    assert (retried["status"], [message["kind"] for message in retried["messages"]]) == (
        "proposal",
        ["question", "finish", "proposal"],
    )
    assert turn_calls(factory)[-1].turn == turn_calls(factory)[-2].turn


def test_messages_after_a_proposal_update_the_plan(proposed, factory, ids):
    factory.queue_interview_replies(UPDATED_PROPOSAL)

    post(proposed, "messages/", {"text": "Add a contact form"})
    project = proposed.get("/api/v0/project/").json()

    assert project["interview"]["messages"][2:] == [
        chat_message(ids.project, 4, "proposal", PROPOSAL.summary, current=False),
        chat_message(ids.project, 5, "answer", "Add a contact form"),
        chat_message(ids.project, 6, "proposal", UPDATED_PROPOSAL.summary, current=True),
    ]
    assert project["plan"] == expected_plan(ids.project, 6, UPDATED_PROPOSAL)


def test_showing_the_project_reads_only_the_current_plans_specification(proposed, factory):
    factory.queue_interview_replies(UPDATED_PROPOSAL)
    post(proposed, "messages/", {"text": "Add a contact form"})

    with CaptureQueriesContext(connection) as queries:
        project = proposed.get("/api/v0/project/").json()

    message_reads = [query["sql"] for query in queries.captured_queries if 'FROM "projects_message"' in query["sql"]]
    # (reads a specification, reads one message by its ID): the list leaves specifications out, then only the
    # current proposal's is loaded
    assert [('"specification"' in sql, '"projects_message"."id" =' in sql) for sql in message_reads] == [
        (False, False),
        (True, True),
    ]
    assert project["plan"]["specification"] == UPDATED_PROPOSAL.specification


def test_follow_up_questions_after_a_proposal_hold_the_review(proposed, factory):
    factory.queue_interview_replies(SECOND_QUESTION)

    post(proposed, "messages/", {"text": "Add a contact form"})
    response = proposed.patch("/api/v0/project/", REVIEW_STEP)

    assert (response.status_code, response.json()) == (
        409,
        {"detail": "The factory's latest plan does not cover your latest message yet. Continue the interview first."},
    )
    assert proposed.get("/api/v0/project/").json()["can_review"] is False


def test_a_refusal_closes_the_chat(closed, ids):
    project = closed.get("/api/v0/project/").json()
    response = post(closed, "messages/", {"text": "Hello?"})

    assert project["interview"] == expected_interview(
        status="closed",
        messages=[
            chat_message(ids.project, 2, "question", FIRST_QUESTION.text, suggestions=FIRST_QUESTION.suggestions),
            chat_message(ids.project, 3, "answer", "Please refuse"),
            chat_message(ids.project, 4, "refusal", REFUSAL.text),
        ],
    )
    assert (project["plan"], project["can_review"]) == (None, False)
    assert (response.status_code, response.json()) == (409, {"detail": CANNOT_SEND[InterviewStatus.CLOSED]})


def test_after_a_refusal_the_latest_proposal_can_still_be_paid_for(closed_after_proposal, ids):
    project = closed_after_proposal.get("/api/v0/project/").json()

    assert (project["interview"]["status"], project["can_review"]) == ("closed", True)
    assert project["plan"] == expected_plan(ids.project, 4, PROPOSAL)


def test_details_added_after_a_refusal_are_recorded_for_the_plan(closed_after_proposal, factory, ids):
    calls_before = len(factory.calls)
    closed_after_proposal.patch("/api/v0/project/", {"description": "Also show our phone number."})

    post(closed_after_proposal, "")
    project = closed_after_proposal.get("/api/v0/project/").json()

    change = "I changed my brief.\nDescription:\nAlso show our phone number."
    assert project["interview"]["messages"][-1] == chat_message(ids.project, 7, "brief_change", change)
    assert project["plan"] == expected_plan(ids.project, 4, PROPOSAL, later_changes=[change])
    assert (project["interview"]["status"], project["can_review"]) == ("closed", True)
    assert len(factory.calls) == calls_before


@pytest.mark.parametrize("change", [{"experience_level": "expert"}, {"app_type": "full_stack_web_app"}])
def test_after_a_refusal_only_the_name_and_description_can_change(closed, change):
    response = closed.patch("/api/v0/project/", change)

    assert (response.status_code, response.json()) == (
        409,
        {
            "detail": "The factory has closed the interview, so the experience level and application type can no "
            "longer change. You can still change the name and the description."
        },
    )


def test_a_changed_brief_reaches_the_factory_as_a_message(proposed, factory, ids):
    factory.queue_interview_replies(UPDATED_PROPOSAL)
    proposed.patch("/api/v0/project/", {"app_type": "full_stack_web_app", "name": "Maple Street Cafe"})

    blocked_review = proposed.patch("/api/v0/project/", REVIEW_STEP)
    post(proposed, "")
    project = proposed.get("/api/v0/project/").json()

    change = (
        "I changed my brief.\n"
        "Application type: Full-stack web app (was: Static website)\n"
        "Application name: Maple Street Cafe (was: Maple Street Bakery)"
    )
    assert (blocked_review.status_code, blocked_review.json()) == (
        409,
        {"detail": "You changed your brief. Go back to the interview so the factory can update the plan."},
    )
    assert project["interview"]["messages"][3:] == [
        chat_message(ids.project, 5, "brief_change", change),
        chat_message(ids.project, 6, "proposal", UPDATED_PROPOSAL.summary, current=True),
    ]
    assert turn_calls(factory)[-1].turn == turn(
        customer(OPENING_MESSAGE),
        FIRST_QUESTION,
        customer(ANSWER),
        PROPOSAL,
        customer(change),
        app_type="full_stack_web_app",
    )
    assert project["can_review"] is True


def test_returning_to_the_interview_with_an_unchanged_brief_changes_nothing(proposed, factory, ids):
    proposed.patch("/api/v0/project/", {"step": "idea", "name": BRIEF["name"]})
    before = proposed.get("/api/v0/project/").json()
    calls_before = len(factory.calls)

    response = post(proposed, "")

    assert response.json() == {**before, "step": "interview"}
    assert len(factory.calls) == calls_before


def test_the_brief_can_be_edited_while_a_reply_is_pending(awaiting_reply):
    edited = awaiting_reply.patch("/api/v0/project/", {"description": "A website for my bakery and cafe."})
    blocked = post(awaiting_reply, "")
    second_message = post(awaiting_reply, "messages/", {"text": "Also, hello"})

    assert edited.status_code == 200
    assert (blocked.status_code, blocked.json()) == (409, {"detail": "Wait for the factory's reply before continuing."})
    assert (second_message.status_code, second_message.json()) == (
        409,
        {"detail": CANNOT_SEND[InterviewStatus.AWAITING_REPLY]},
    )


def test_a_reply_that_arrives_while_the_user_is_away_is_shown_on_return(awaiting_reply, factory, ids):
    factory.queue_interview_replies(SECOND_QUESTION)

    turns.run_turn(ids.project, Project.objects.get().pending_turn)

    assert awaiting_reply.get("/api/v0/project/").json()["interview"]["messages"][-1] == chat_message(
        ids.project, 4, "question", SECOND_QUESTION.text
    )


def test_a_reply_to_a_superseded_turn_is_dropped(awaiting_reply, factory, ids):
    factory.queue_interview_replies(SECOND_QUESTION)

    turns.run_turn(ids.project, Project.objects.get().pending_turn - 1)

    assert factory.calls[1:] == []
    assert Project.objects.get().interview_status == InterviewStatus.AWAITING_REPLY


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (
            FactoryUnreachableError("refused"),
            "We couldn't reach the factory. Your conversation is saved, so you can try again.",
        ),
        (
            FactoryOutcomeUnknownError("timeout"),
            "We couldn't reach the factory. Your conversation is saved, so you can try again.",
        ),
        (FactoryRejectedError("bad request"), "The factory could not process your message. Try again."),
        (FactoryReplyError("not JSON"), "The factory sent a reply we couldn't read. Try again."),
        (
            FactoryTurnFailedError("the interview command exited with code 1"),
            "The factory couldn't answer this time. Your conversation is saved, so you can try again.",
        ),
        (
            FactoryNoInterviewError("this factory does not interview"),
            "The factory can't hold interviews right now. Try again later.",
        ),
    ],
)
def test_a_failed_reply_keeps_the_conversation_and_can_be_retried(questioned, factory, ids, error, message):
    factory.queue_interview_replies(error, SECOND_QUESTION)

    post(questioned, "messages/", {"text": ANSWER})
    failed = questioned.get("/api/v0/project/").json()["interview"]
    post(questioned, "retry/")
    retried = questioned.get("/api/v0/project/").json()["interview"]

    answered = [
        chat_message(ids.project, 2, "question", FIRST_QUESTION.text, suggestions=FIRST_QUESTION.suggestions),
        chat_message(ids.project, 3, "answer", ANSWER),
    ]
    assert failed == expected_interview(status="failed", error=message, can_retry=True, messages=answered)
    assert retried == expected_interview(
        status="question",
        can_send=True,
        can_finish=True,
        messages=[*answered, chat_message(ids.project, 4, "question", SECOND_QUESTION.text)],
    )
    assert turn_calls(factory)[-1].turn == turn_calls(factory)[-2].turn


def test_an_unreachable_factory_at_the_start_keeps_the_brief(briefed, factory, ids):
    factory.queue_interview_replies(FactoryUnreachableError("refused"), FIRST_QUESTION)

    post(briefed, "")
    failed = briefed.get("/api/v0/project/").json()
    post(briefed, "retry/")

    assert failed == expected_project(
        ids.project,
        step="interview",
        interview=expected_interview(
            status="failed",
            error="We couldn't reach the factory. Your conversation is saved, so you can try again.",
            can_retry=True,
        ),
    )
    assert briefed.get("/api/v0/project/").json()["interview"]["status"] == "question"


def test_control_characters_and_unpaired_surrogates_in_a_factory_reply_are_stored_replaced(briefed, runner, ids):
    question = {
        "version": 1,
        "kind": "question",
        "text": "When\x00 are you open? \ud83d",
        "suggestions": ["9\x00-5"],
    }
    runner.factory_outcomes.append(question)

    post(briefed, "")

    assert briefed.get("/api/v0/project/").json()["interview"] == expected_interview(
        status="question",
        can_send=True,
        can_finish=True,
        messages=[
            chat_message(ids.project, 2, "question", "When\ufffd are you open? \ufffd", suggestions=("9\ufffd-5",))
        ],
    )


def test_a_factory_that_cannot_interview_is_logged_as_an_error_for_the_operator(
    briefed, runner_without_interviews, caplog
):
    caplog.set_level(logging.WARNING)

    post(briefed, "")

    assert briefed.get("/api/v0/project/").json()["interview"] == expected_interview(
        status="failed", error="The factory can't hold interviews right now. Try again later.", can_retry=True
    )
    assert [(record.levelname, record.msg["event"], record.msg["runner_explanation"]) for record in caplog.records] == [
        (
            "ERROR",
            "Factory runner's image cannot hold interviews",
            "this factory does not interview, so build straight from the brief",
        )
    ]


def test_only_requests_for_a_factory_reply_count_against_the_turn_limit(briefed_with_two_turns_an_hour, factory):
    visitor = briefed_with_two_turns_an_hour
    factory.queue_interview_replies(FIRST_QUESTION, SECOND_QUESTION)

    started = post(visitor, "").status_code
    reopened = [post(visitor, "").status_code for _ in range(3)]
    answered = post(visitor, "messages/", {"text": ANSWER}).status_code
    over_the_limit = post(visitor, "messages/", {"text": "Order online too"}).status_code
    visitor.patch("/api/v0/project/", {"description": "A website for my bakery and cafe."})
    changed_brief = post(visitor, "").status_code

    assert (started, reopened, answered, over_the_limit, changed_brief) == (200, [200, 200, 200], 200, 429, 429)


def test_retry_needs_a_failed_reply(questioned):
    response = post(questioned, "retry/")

    assert (response.status_code, response.json()) == (409, {"detail": "There is no failed factory reply to retry."})


@pytest.mark.parametrize(
    ("data", "errors"),
    [
        ({"text": "   "}, {"text": ["Write a message before sending it."]}),
        ({}, {"text": ["Write a message before sending it."]}),
        ({"text": "x" * 4_001}, {"text": ["A message can be at most 4000 characters long."]}),
    ],
)
def test_invalid_messages_are_rejected(questioned, factory, data, errors):
    response = post(questioned, "messages/", data)

    assert (response.status_code, response.json()) == (400, errors)
    assert len(factory.calls) == 1


def test_the_interview_ends_after_the_reply_limit(questioned, factory, ids):
    project = Project.objects.get()
    Message.objects.bulk_create(
        Message(project=project, sequence=sequence, kind=MessageKind.QUESTION, text="Another question?")
        for sequence in range(3, 102)
    )

    response = post(questioned, "messages/", {"text": ANSWER})

    assert (response.status_code, response.json()) == (409, {"detail": REPLY_LIMIT_REACHED})
    assert len(factory.calls) == 1


def test_turns_are_refused_while_too_many_wait_for_the_factory(questioned, factory, settings):
    settings.FACTORY_MAX_PENDING_TURNS = 1
    Project.objects.create(id="00000000-0000-4000-8000-0000000000ff", interview_status=InterviewStatus.AWAITING_REPLY)

    response = post(questioned, "messages/", {"text": ANSWER})

    assert (response.status_code, response.json()) == (503, {"detail": FACTORY_BUSY})
    assert Message.objects.filter(kind=MessageKind.ANSWER).count() == 0
    assert len(factory.calls) == 1
