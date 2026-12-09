"""Questions whose answers carry a picture: what the visitor sees, the pictures they load and what the factory gets
back."""

import base64
from collections.abc import Iterator
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from facilitator.core.testing import SessionApiClient
from facilitator.factory.testing.fake_runner import FakeRunner
from facilitator.factory.testing.mock_contact import InterviewTurnCall, MockFactoryContact
from facilitator.factory.values import CustomerMessage, FactoryOption, FactoryQuestion
from facilitator.projects.models import MessageOption

from .conftest import fill_brief, start_interview
from .scenario import (
    CLEAN_PICTURE,
    FIRST_QUESTION,
    LOOK_QUESTION,
    OPENING_MESSAGE,
    WARM_PICTURE,
    chat_message,
)
from .test_interview import serve_through_contact

ANSWER = "Check opening hours"
PICTURE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "private, max-age=31536000, immutable",
}
# the picture's own policy, in place of the site's: it may load and run nothing, even when opened on its own
PICTURE_POLICY = {"default-src 'none'", "frame-ancestors 'none'", "sandbox"}


@pytest.fixture
def shown_looks(questioned: SessionApiClient, factory: MockFactoryContact) -> SessionApiClient:
    """The visitor answered the first question; the factory showed three looks to choose from."""
    factory.queue_interview_replies(LOOK_QUESTION)
    assert questioned.post("/api/v0/project/interview/messages/", {"text": ANSWER}).status_code == 200
    return questioned


def picture_urls(client: SessionApiClient) -> list[str | None]:
    options = client.get("/api/v0/project/").json()["interview"]["messages"][-1]["options"]
    return [option["image_url"] for option in options]


def picture_answer(response: Any) -> tuple[int, bytes, dict[str, str], set[str]]:
    """The status, body, headers and policy directives of a picture's answer as the browser gets them."""
    headers = {name: response.headers.get(name) for name in ("Content-Type", *PICTURE_HEADERS)}
    policy = set(response.headers.get("Content-Security-Policy", "").split("; "))
    return response.status_code, response.getvalue(), headers, policy


def test_a_question_shows_its_options_with_the_addresses_of_their_pictures(shown_looks, ids):
    messages = shown_looks.get("/api/v0/project/").json()["interview"]["messages"]

    assert messages[-1] == chat_message(
        ids.project,
        4,
        "question",
        LOOK_QUESTION.text,
        suggestions=LOOK_QUESTION.suggestions,
        options=LOOK_QUESTION.options,
    )
    ids_in_order = list(MessageOption.objects.order_by("position").values_list("id", flat=True))
    assert [option["image_url"] for option in messages[-1]["options"]] == [
        f"/api/v0/project/interview/options/{ids_in_order[0]}/image/",
        f"/api/v0/project/interview/options/{ids_in_order[1]}/image/",
        None,
    ]
    assert messages[0]["options"] == []


def test_each_picture_is_served_as_the_picture_it_is_and_nothing_else(shown_looks):
    warm, clean, _ = picture_urls(shown_looks)

    assert [picture_answer(shown_looks.get(url)) for url in (warm, clean)] == [
        (200, WARM_PICTURE.data, {"Content-Type": "image/jpeg", **PICTURE_HEADERS}, PICTURE_POLICY),
        (200, CLEAN_PICTURE.data, {"Content-Type": "image/png", **PICTURE_HEADERS}, PICTURE_POLICY),
    ]


def test_a_browser_revalidating_a_picture_gets_it_again_with_its_own_policy(shown_looks):
    warm, _, _ = picture_urls(shown_looks)
    first = shown_looks.get(warm)

    # what a browser sends when it revalidates a cached picture, whatever validators it may have kept
    again = shown_looks.get(
        warm, HTTP_IF_NONE_MATCH=first.headers.get("ETag", "*"), HTTP_IF_MODIFIED_SINCE="Thu, 03 Dec 2026 10:00:00 GMT"
    )

    assert (first.headers.get("ETag"), first.headers.get("Last-Modified")) == (None, None)
    assert picture_answer(again) == (
        200,
        WARM_PICTURE.data,
        {"Content-Type": "image/jpeg", **PICTURE_HEADERS},
        PICTURE_POLICY,
    )


def test_a_picture_is_served_only_to_the_session_whose_conversation_holds_it(shown_looks, other_api, factory):
    warm, _, _ = picture_urls(shown_looks)
    without_project = other_api.get(warm)
    start_interview(fill_brief(other_api), factory)

    with_other_project = other_api.get(warm)

    assert (without_project.status_code, without_project.json()) == (404, {"detail": "You have no project yet."})
    assert (with_other_project.status_code, with_other_project.json()) == (
        404,
        {"detail": "Your conversation has no such picture."},
    )


def test_an_option_without_a_picture_or_an_unknown_option_has_no_picture(shown_looks):
    plain = MessageOption.objects.get(label="Plain")

    answers = [
        shown_looks.get(f"/api/v0/project/interview/options/{option_id}/image/") for option_id in (plain.id, 999)
    ]

    assert [(answer.status_code, answer.json()) for answer in answers] == [
        (404, {"detail": "Your conversation has no such picture."})
    ] * 2


def test_showing_the_conversation_never_loads_a_picture(shown_looks):
    warm, _, _ = picture_urls(shown_looks)

    with CaptureQueriesContext(connection) as listing:
        shown_looks.get("/api/v0/project/")
    with CaptureQueriesContext(connection) as serving_picture:
        shown_looks.get(warm)

    def picture_reads(queries: CaptureQueriesContext) -> int:
        return sum('"projects_messageoption"."image"' in query["sql"] for query in queries.captured_queries)

    option_reads = sum('FROM "projects_messageoption"' in query["sql"] for query in listing.captured_queries)
    assert (option_reads, picture_reads(listing), picture_reads(serving_picture)) == (1, 0, 1)


def test_the_factory_gets_its_earlier_options_back_without_their_pictures(shown_looks, factory, ids):
    factory.queue_interview_replies(FIRST_QUESTION)

    shown_looks.post("/api/v0/project/interview/messages/", {"text": "Warm and handmade"})

    calls = [call for call in factory.calls if isinstance(call, InterviewTurnCall)]
    assert calls[-1].turn.conversation == (
        CustomerMessage(OPENING_MESSAGE),
        FIRST_QUESTION,
        CustomerMessage(ANSWER),
        FactoryQuestion(
            text=LOOK_QUESTION.text,
            suggestions=LOOK_QUESTION.suggestions,
            options=(
                FactoryOption(label="Warm and handmade", description="Calm and homely.", image=None),
                FactoryOption(label="Clean and modern", description="Lots of white, big letters.", image=None),
                FactoryOption(label="Plain", description=None, image=None),
            ),
        ),
        CustomerMessage("Warm and handmade"),
    )


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeRunner]:
    """A fake runner served in this process, reached through the real HTTP contact."""
    yield from serve_through_contact(FakeRunner(), monkeypatch)


def test_options_travel_through_the_runner_and_go_back_without_their_pictures(briefed, runner, ids):
    warm = base64.b64encode(WARM_PICTURE.data).decode()
    runner.factory_outcomes.append(
        {
            "version": 1,
            "kind": "question",
            "text": "Which of these feels \x00 most like your bakery?",
            "suggestions": ["Warm and handmade", "Plain"],
            "options": [
                {
                    "label": "Warm and handmade",
                    "description": "Calm\x00 and homely.",
                    "image": {"media_type": "image/jpeg", "data": warm},
                },
                {"label": "Plain", "description": ""},
            ],
        }
    )
    briefed.post("/api/v0/project/interview/")
    shown = briefed.get("/api/v0/project/").json()["interview"]["messages"][-1]

    briefed.post("/api/v0/project/interview/messages/", {"text": "Plain"})

    assert [(option["label"], option["description"]) for option in shown["options"]] == [
        ("Warm and handmade", "Calm\ufffd and homely."),
        ("Plain", None),
    ]
    assert picture_answer(briefed.get(shown["options"][0]["image_url"])) == (
        200,
        WARM_PICTURE.data,
        {"Content-Type": "image/jpeg", **PICTURE_HEADERS},
        PICTURE_POLICY,
    )
    assert runner.turns[str(ids.project)].conversation["messages"][1:] == [
        {
            "role": "factory",
            "kind": "question",
            "text": "Which of these feels \ufffd most like your bakery?",
            "suggestions": ["Warm and handmade", "Plain"],
            "options": [{"label": "Warm and handmade", "description": "Calm\ufffd and homely."}, {"label": "Plain"}],
        },
        {"role": "customer", "text": "Plain"},
    ]


def test_options_are_deleted_with_their_project(shown_looks):
    response = shown_looks.delete("/api/v0/project/")

    assert (response.status_code, MessageOption.objects.count()) == (204, 0)
