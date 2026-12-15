"""Changes: the owner of a finished build asks the factory for a change, which becomes the project's next version."""

from datetime import timedelta
from typing import Any

import pytest

from facilitator.builds.starting import OUTDATED_PAGE
from facilitator.builds.tasks import sync_active_builds
from facilitator.core.testing import SessionApiClient
from facilitator.factory.errors import FactoryNoChangesError
from facilitator.factory.testing.mock_contact import MockFactoryContact, StartChangeCall
from facilitator.factory.values import ApiKey, BuildCredentials, BuildId, BuildStatusReport, RunnerBuildStatus

from .scenario import API_KEY, ARCHIVE, COMPLETED

CHANGES = "/api/v0/project/changes/"
PROJECT = "/api/v0/project/"
NAVY = "Make the header navy and add an FAQ section"


def change(base: str, text: str = NAVY) -> dict[str, Any]:
    return {"text": text, "base": base, "payment_method": "byok", "api_key": API_KEY}


def finish(factory: MockFactoryContact, build_id: Any) -> None:
    factory.set_build_state(BuildId(build_id), COMPLETED)
    factory.set_archive(BuildId(build_id), ARCHIVE)
    sync_active_builds()


@pytest.fixture
def finished(building: SessionApiClient, factory: MockFactoryContact, ids, clock) -> SessionApiClient:
    """The first build is finished and its files are stored: version 1. A minute has passed since."""
    finish(factory, ids.build)
    clock.tick(timedelta(minutes=1))
    return building


def test_the_owner_starts_a_change_of_the_current_version(finished, factory, ids):
    response = finished.post(CHANGES, change(ids.share_token))
    again = finished.post(CHANGES, change(ids.share_token))

    assert response.status_code == 201
    project = response.json()
    assert (project["can_change"], project["build"]["change_request"], project["build"]["version"]) == (
        False,
        NAVY,
        None,
    )
    assert [version["number"] for version in project["versions"]] == [1]
    credentials = BuildCredentials(ApiKey(API_KEY))
    assert factory.calls[-1] == StartChangeCall(BuildId(ids.second_build), BuildId(ids.build), NAVY, credentials, None)
    assert (again.status_code, again.json()) == (409, {"detail": "The latest build is not finished yet."})


def test_a_change_asked_from_another_build_s_page_starts_nothing(finished, other_building, factory, ids):
    response = finished.post(CHANGES, change(ids.second_share_token))

    assert (response.status_code, response.json()) == (409, {"detail": OUTDATED_PAGE})
    assert not [call for call in factory.calls if isinstance(call, StartChangeCall)]
    project = finished.get(PROJECT).json()
    assert (project["build"]["share_token"], project["can_change"]) == (ids.share_token, True)


def test_a_change_the_runner_refuses_starts_nothing(finished, factory, ids):
    factory.start_change_error = FactoryNoChangesError("this factory does not change projects")

    response = finished.post(CHANGES, change(ids.share_token))

    assert response.status_code == 502
    assert "can't change an existing project" in response.json()["detail"]
    project = finished.get(PROJECT).json()
    assert (project["build"]["share_token"], project["can_change"]) == (ids.share_token, True)


def test_a_failed_change_leaves_the_version_and_the_lock(finished, factory, ids):
    finished.post(CHANGES, change(ids.share_token))
    report = BuildStatusReport(RunnerBuildStatus.FAILED, (), "the change command exited with code 1", None, None)
    factory.set_build_state(BuildId(ids.second_build), report)
    sync_active_builds()

    failed = finished.get(PROJECT).json()
    edit = finished.patch(PROJECT, {"name": "Changed"})

    assert (failed["locked"], failed["can_change"], [version["number"] for version in failed["versions"]]) == (
        True,
        True,
        [1],
    )
    assert edit.status_code == 409
