import json
import zlib
from datetime import timedelta
from uuid import uuid4

import pytest
from rest_framework.test import APIClient

from facilitator.api.throttles import ProjectCreationThrottle
from facilitator.builds.models import Build
from facilitator.core.testing import SessionApiClient
from facilitator.factory.testing.mock_contact import ForgetConversationCall
from facilitator.factory.values import ConversationId
from facilitator.projects.models import Message, Project
from facilitator.projects.state import NO_PLAN
from facilitator.projects.tasks import delete_abandoned_drafts

from .scenario import BRIEF, expected_interview, expected_project

NO_PROJECT = {"detail": "You have no project yet."}


def test_a_new_visitor_has_no_project(api):
    response = api.get("/api/v0/project/")

    assert (response.status_code, response["Content-Type"], response.json()) == (200, "application/json", None)


@pytest.mark.parametrize(
    "path",
    [
        "/api/v0/project/interview/",
        "/api/v0/project/interview/messages/",
        "/api/v0/project/interview/finish/",
        "/api/v0/project/interview/retry/",
        "/api/v0/project/build/",
    ],
)
def test_actions_need_a_project(api, path):
    response = api.post(path, {"text": "Hello", "payment_method": "byok"})

    assert (response.status_code, response.json()) == (404, NO_PROJECT)


def test_first_edit_creates_the_project(api, ids):
    response = api.patch("/api/v0/project/", {"experience_level": "layman"})

    assert response.status_code == 200
    assert response.json() == expected_project(
        ids.project, experience_level="layman", app_type=None, name="", description=""
    )
    assert api.get("/api/v0/project/").json() == response.json()


def test_brief_edits_are_kept_as_typed(briefed, ids):
    response = briefed.patch(
        "/api/v0/project/", {"experience_level": "expert", "name": "Maple Street ", "description": "Line one\n"}
    )

    assert response.json() == expected_project(
        ids.project, experience_level="expert", name="Maple Street ", description="Line one\n"
    )


def test_wizard_steps_before_the_interview_can_be_opened(briefed):
    steps = [briefed.patch("/api/v0/project/", {"step": step}).json()["step"] for step in ("app_type", "idea")]

    assert steps == ["app_type", "idea"]


@pytest.mark.parametrize(
    ("change", "errors"),
    [
        ({"experience_level": "guru"}, {"experience_level": ["Choose one of the listed experience levels."]}),
        ({"app_type": "mobile_app"}, {"app_type": ["Choose one of the listed application types."]}),
        ({"name": "x" * 121}, {"name": ["The name can be at most 120 characters long."]}),
        ({"description": "x" * 10_001}, {"description": ["The description can be at most 10000 characters long."]}),
        ({"step": "interview"}, {"step": ["This step cannot be opened directly."]}),
    ],
)
def test_invalid_edits_are_rejected(briefed, ids, change, errors):
    response = briefed.patch("/api/v0/project/", change)

    assert (response.status_code, response.json()) == (400, errors)
    assert briefed.get("/api/v0/project/").json() == expected_project(ids.project)


@pytest.mark.parametrize(
    ("step", "detail"),
    [("review", NO_PLAN), ("build", "No build has been started yet.")],
)
def test_later_steps_need_a_plan_or_a_build(briefed, step, detail):
    response = briefed.patch("/api/v0/project/", {"step": step})

    assert (response.status_code, response.json()) == (409, {"detail": detail})


def test_starting_the_interview_needs_a_complete_brief(api, factory):
    api.patch("/api/v0/project/", {"experience_level": "layman", "name": "  "})

    response = api.post("/api/v0/project/interview/")

    assert (response.status_code, response.json()) == (
        400,
        {
            "app_type": ["Choose the type of application."],
            "name": ["Give your application a name."],
            "description": ["Describe what you want to build."],
        },
    )
    assert factory.calls == []


def test_projects_are_isolated_between_sessions(briefed, other_api, ids):
    assert other_api.get("/api/v0/project/").json() is None

    response = other_api.patch("/api/v0/project/", {"name": "Another app"})

    assert response.json()["id"] == str(ids.second_project)
    assert briefed.get("/api/v0/project/").json() == expected_project(ids.project)


def test_a_visit_keeps_the_project_for_another_session_lifetime(briefed, clock, ids):
    clock.tick(timedelta(days=20))
    first_visit_of_the_day = briefed.get("/api/v0/project/")
    later_poll = briefed.get("/api/v0/project/")
    clock.tick(timedelta(days=11))
    delete_abandoned_drafts()

    assert briefed.get("/api/v0/project/").json() == expected_project(ids.project)
    assert (first_visit_of_the_day.cookies["sessionid"]["max-age"], "sessionid" in later_poll.cookies) == (
        2_592_000,
        False,
    )


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("patch", "/api/v0/project/"),
        ("delete", "/api/v0/project/"),
        ("post", "/api/v0/project/interview/"),
        ("post", "/api/v0/project/build/"),
    ],
)
def test_unsafe_requests_without_the_csrf_token_are_refused(briefed, method, path):
    briefed.credentials()

    response = getattr(briefed, method)(path, {"name": "Changed"})

    assert (response.status_code, response.json()) == (403, {"detail": "CSRF Failed: CSRF token missing."})
    assert Project.objects.get().name == BRIEF["name"]


def test_a_body_in_a_compression_codec_is_refused_unread(briefed, ids):
    compressed = zlib.compress(json.dumps({"name": "x" * 1_000_000}).encode())

    response = briefed.generic(
        "PATCH", "/api/v0/project/", compressed, content_type="application/json; charset=zlib_codec"
    )

    assert (response.status_code, response.json()) == (
        400,
        {"detail": 'Unsupported charset "zlib_codec" in request Content-Type header.'},
    )
    assert briefed.get("/api/v0/project/").json() == expected_project(ids.project)


def test_a_body_over_the_upload_limit_is_refused_unread(briefed, ids, settings):
    # the serializer ignores unknown fields, so only a refusal to read the body gives HTTP 400
    body = json.dumps({"padding": "x" * settings.DATA_UPLOAD_MAX_MEMORY_SIZE, "step": "idea"})

    response = briefed.patch("/api/v0/project/", body, content_type="application/json")

    assert response.status_code == 400
    assert briefed.get("/api/v0/project/").json() == expected_project(ids.project)


def test_a_cross_site_request_cannot_create_a_project(db):
    response = APIClient(enforce_csrf_checks=True).patch("/api/v0/project/", {"name": "Spam"}, format="json")

    assert response.status_code == 403
    assert Project.objects.count() == 0


def test_polling_an_unchanged_project_answers_not_modified(briefed):
    etag = briefed.get("/api/v0/project/")["ETag"]

    unchanged = briefed.get("/api/v0/project/", HTTP_IF_NONE_MATCH=etag)
    briefed.patch("/api/v0/project/", {"name": "Maple Street Bakery and Cafe"})
    changed = briefed.get("/api/v0/project/", HTTP_IF_NONE_MATCH=etag)

    assert (unchanged.status_code, changed.status_code) == (304, 200)


def test_project_creation_is_limited_per_client(db, monkeypatch):
    monkeypatch.setattr(ProjectCreationThrottle, "THROTTLE_RATES", {"project_create": "2/hour"})
    address = f"client-{uuid4()}"
    visitors = [SessionApiClient(REMOTE_ADDR=address) for _ in range(3)]
    for visitor in visitors:
        visitor.fetch_csrf_token()

    created = [visitor.patch("/api/v0/project/", {"name": "Spam"}).status_code for visitor in visitors]
    edited = visitors[0].patch("/api/v0/project/", {"name": "Still editing"}).status_code

    assert (created, edited) == ([200, 200, 429], 200)
    assert Project.objects.count() == 2


def test_start_over_deletes_an_unpaid_project_and_its_conversation(questioned, factory, ids):
    response = questioned.delete("/api/v0/project/")

    assert response.status_code == 204
    assert (Project.objects.count(), Message.objects.count()) == (0, 0)
    assert factory.calls[-1] == ForgetConversationCall(ConversationId(ids.project))
    assert questioned.get("/api/v0/project/").json() is None


def test_start_over_opens_an_empty_wizard(questioned, ids):
    questioned.delete("/api/v0/project/")

    response = questioned.patch("/api/v0/project/", {"experience_level": "expert"})

    assert response.json() == expected_project(
        ids.second_project,
        experience_level="expert",
        app_type=None,
        name="",
        description="",
        interview=expected_interview(),
    )


def test_start_over_before_the_interview_does_not_contact_the_factory(briefed, factory):
    assert briefed.delete("/api/v0/project/").status_code == 204
    assert factory.calls == []


def test_start_over_without_a_project_succeeds(api):
    assert api.delete("/api/v0/project/").status_code == 204


def test_start_over_after_paying_keeps_the_build_reachable_by_its_link(building, ids):
    response = building.delete("/api/v0/project/")

    assert response.status_code == 204
    assert building.get("/api/v0/project/").json() is None
    assert Build.objects.get().project_id == ids.project
    assert building.get(f"/api/v0/builds/{ids.share_token}/").status_code == 200
