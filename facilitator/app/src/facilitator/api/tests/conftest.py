"""Projects at successive stages, each reached through the API as a visitor would."""

from datetime import timedelta
from typing import Any

import pytest
from django.contrib.auth.models import User
from freezegun.api import FrozenDateTimeFactory

from facilitator.core.testing import SessionApiClient
from facilitator.factory.testing.mock_contact import MockFactoryContact

from .scenario import API_KEY, BRIEF, FIRST_QUESTION, FREE_BUILD_API_KEY, PROPOSAL, REFUSAL


def fill_brief(client: SessionApiClient) -> SessionApiClient:
    assert client.patch("/api/v0/project/", BRIEF).status_code == 200
    return client


def start_interview(client: SessionApiClient, factory: MockFactoryContact) -> SessionApiClient:
    factory.queue_interview_replies(FIRST_QUESTION)
    assert client.post("/api/v0/project/interview/").status_code == 200
    return client


def receive_proposal(client: SessionApiClient, factory: MockFactoryContact) -> SessionApiClient:
    factory.queue_interview_replies(PROPOSAL)
    assert client.post("/api/v0/project/interview/messages/", {"text": "Check opening hours"}).status_code == 200
    return client


@pytest.fixture
def briefed(api: SessionApiClient) -> SessionApiClient:
    """A visitor who filled in the first three wizard steps."""
    return fill_brief(api)


@pytest.fixture
def questioned(briefed: SessionApiClient, factory: MockFactoryContact) -> SessionApiClient:
    """A visitor whose interview started; the factory asked its first question."""
    return start_interview(briefed, factory)


@pytest.fixture
def proposed(questioned: SessionApiClient, factory: MockFactoryContact) -> SessionApiClient:
    """A visitor who answered the question; the factory proposed a plan."""
    return receive_proposal(questioned, factory)


@pytest.fixture
def closed_after_proposal(proposed: SessionApiClient, factory: MockFactoryContact) -> SessionApiClient:
    """A visitor whose follow-up message the factory answered by closing the interview."""
    factory.queue_interview_replies(REFUSAL)
    assert proposed.post("/api/v0/project/interview/messages/", {"text": "Add a contact form"}).status_code == 200
    return proposed


@pytest.fixture
def building(proposed: SessionApiClient) -> SessionApiClient:
    """A visitor who paid for the plan with their own key; the factory accepted the build."""
    response = proposed.post("/api/v0/project/build/", {"payment_method": "byok", "api_key": API_KEY})
    assert response.status_code == 201
    return proposed


@pytest.fixture
def other_building(
    building: SessionApiClient, other_api: SessionApiClient, factory: MockFactoryContact, clock: FrozenDateTimeFactory
) -> SessionApiClient:
    """A second visitor who paid for the same design a minute after the first one."""
    clock.tick(timedelta(minutes=1))
    visitor = receive_proposal(start_interview(fill_brief(other_api), factory), factory)
    assert visitor.post("/api/v0/project/build/", {"payment_method": "byok", "api_key": API_KEY}).status_code == 201
    return visitor


@pytest.fixture
def staff_api(other_api: SessionApiClient) -> SessionApiClient:
    """A team member logged in through the admin, in a session of their own."""
    other_api.force_login(User.objects.create_user("tester", is_staff=True))
    other_api.fetch_csrf_token()
    return other_api


@pytest.fixture
def staff_proposed(staff_api: SessionApiClient, factory: MockFactoryContact) -> SessionApiClient:
    """A team member whose own project has a proposed plan."""
    return receive_proposal(start_interview(fill_brief(staff_api), factory), factory)


@pytest.fixture
def free_builds_enabled(settings: Any) -> None:
    settings.PAYMENT_METHODS = ["byok", "free"]
    settings.FREE_BUILD_API_KEY = FREE_BUILD_API_KEY
