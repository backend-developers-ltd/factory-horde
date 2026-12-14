"""The owner's private link: opening it in another browser makes that browser the project's owner."""

from datetime import timedelta

import pytest
from freezegun.api import FrozenDateTimeFactory

from facilitator.core.testing import SessionApiClient
from facilitator.factory.testing.mock_contact import MockFactoryContact
from facilitator.projects.models import Project

from .test_changes import CHANGES, change, finish
from .test_site import SITE_URL, site_address

PROJECT = "/api/v0/project/"
NO_STORE = "no-store"
UNKNOWN = "This link is not known"


@pytest.fixture
def finished(
    building: SessionApiClient, factory: MockFactoryContact, ids, clock: FrozenDateTimeFactory
) -> SessionApiClient:
    """The first build is finished and its website stored: version 1. Five minutes have passed since."""
    finish(factory, ids.build)
    clock.tick(timedelta(minutes=5))
    return building


def test_a_draft_has_no_private_link(proposed):
    assert proposed.get(PROJECT).json()["private_token"] is None


def test_the_private_link_comes_with_the_first_build_and_stays(building, ids):
    assert building.get(PROJECT).json()["private_token"] == ids.private_token
    assert Project.objects.get().private_token == ids.private_token


def test_a_project_whose_builds_started_before_private_links_gets_one_at_the_next_visit(building, ids):
    Project.objects.update(private_token=None)

    tokens = [building.get(PROJECT).json()["private_token"] for _ in range(2)]

    assert tokens == [ids.second_private_token] * 2
    assert Project.objects.get().private_token == ids.second_private_token


def test_the_private_link_makes_another_browser_the_owner(finished, other_api, factory, ids):
    response = other_api.get(f"/p/{ids.private_token}")

    assert (response.status_code, response["Location"], response["Cache-Control"]) == (302, "/try", NO_STORE)
    project = other_api.get(PROJECT).json()
    assert (project["id"], project["private_token"], project["build"]["share_token"]) == (
        str(ids.project),
        ids.private_token,
        ids.share_token,
    )
    assert site_address(other_api, ids.build).startswith("/site/")
    assert other_api.post(CHANGES, change()).status_code == 201
    # the browser that built it stays an owner too
    assert finished.get(PROJECT).json()["build"]["share_token"] == ids.second_share_token


def test_the_link_works_with_a_trailing_slash(building, other_api, ids):
    assert other_api.get(f"/p/{ids.private_token}/")["Location"] == "/try"
    assert other_api.get(PROJECT).json()["id"] == str(ids.project)


def test_a_browser_with_another_project_switches_to_the_linked_one(building, other_api, ids):
    other_api.patch(PROJECT, {"name": "Corner Cafe"})

    other_api.get(f"/p/{ids.private_token}")

    assert other_api.get(PROJECT).json()["id"] == str(ids.project)
    # the draft it held before is no longer attached, but nothing deletes it here
    assert Project.objects.get(pk=ids.second_project).name == "Corner Cafe"


def test_an_unknown_link_finds_nothing_and_changes_nothing(building, other_api, ids):
    other_api.patch(PROJECT, {"name": "Corner Cafe"})

    responses = [other_api.get(path) for path in ("/p/no-such-token", "/p/%25zz", f"/p/{ids.share_token}")]

    assert [(response.status_code, response["Cache-Control"]) for response in responses] == [(404, NO_STORE)] * 3
    page = responses[0].content.decode()
    assert f"<title>{UNKNOWN}</title>" in page
    assert '<a href="/">Go to FactoryHorde</a>' in page
    assert other_api.get(PROJECT).json()["id"] == str(ids.second_project)


def test_the_link_answers_only_reads(building, other_api, ids):
    response = other_api.post(f"/p/{ids.private_token}")

    assert response.status_code == 405
    assert other_api.get(PROJECT).json() is None


def test_the_shared_page_never_holds_the_private_token(finished, other_api, ids):
    response = other_api.get(f"/api/v0/builds/{ids.share_token}/")

    assert response.status_code == 200
    assert "private_token" not in response.json()
    assert ids.private_token not in response.content.decode()
    assert other_api.get(SITE_URL.format(build_id=ids.build)).status_code == 404
