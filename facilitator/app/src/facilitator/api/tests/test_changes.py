"""Changes: the owner of a finished build asks the factory for a change, which becomes the project's next version."""

from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from freezegun.api import FrozenDateTimeFactory

from facilitator.api.throttles import BuildStartThrottle
from facilitator.builds.models import Build
from facilitator.builds.tasks import sync_active_builds
from facilitator.chain import tasks as chain_tasks
from facilitator.chain.testing.mock_contact import MockChainContact
from facilitator.core.testing import SessionApiClient
from facilitator.factory.errors import (
    FactoryArchiveTooLargeError,
    FactoryError,
    FactoryNoChangesError,
    FactoryOutcomeUnknownError,
    FactoryRejectedError,
    FactoryUnreachableError,
)
from facilitator.factory.testing.mock_contact import MockFactoryContact, StartBuildCall, StartChangeCall
from facilitator.factory.values import (
    ApiKey,
    BuildCredentials,
    BuildId,
    BuildStatusReport,
    Factory,
    FactoryReadiness,
    FactoryReadinessStatus,
    RunnerBuildStatus,
)

from .conftest import fill_brief, receive_proposal, start_interview
from .scenario import (
    API_KEY,
    ARCHIVE,
    COMPLETED,
    DEADLINE_JSON,
    PROGRESS_JSON,
    RUN_INSTRUCTIONS,
    expected_build,
)
from .test_chain import BOB, PIPELINE, THREE_FACTORIES

CHANGES = "/api/v0/project/changes/"
PROJECT = "/api/v0/project/"
NAVY = "Make the header navy and add an FAQ section"
MAP = "Add a map under the contact section"
CREDENTIALS = BuildCredentials(ApiKey(API_KEY))
NOT_STARTED = "We couldn't start the change: {reason}. Nothing was started, so you can try again."
CANNOT_CHANGE = "The factory in use right now can't change an existing project. Check back later."
CANNOT_CHANGE_NOT_STARTED = (
    "The factory in use right now can't change an existing project, so nothing was started. Check back later."
)
FINISHED_AT = "2026-12-03T10:00:00Z"
CHANGED_AT = "2026-12-03T10:05:00Z"


def change(text: str = NAVY, **fields: Any) -> dict[str, Any]:
    return {"text": text, "payment_method": "byok", "api_key": API_KEY, **fields}


def finish(factory: MockFactoryContact, build_id: Any, archive: bytes | FactoryError = ARCHIVE) -> None:
    """The factory completes the build and the sync stores its files."""
    factory.set_build_state(BuildId(build_id), COMPLETED)
    factory.set_archive(BuildId(build_id), archive)
    sync_active_builds()


def fail(factory: MockFactoryContact, build_id: Any, error: str = "the change command exited with code 1") -> None:
    factory.set_build_state(BuildId(build_id), BuildStatusReport(RunnerBuildStatus.FAILED, (), error, None, None))
    sync_active_builds()


def archive_of(token: str) -> dict[str, Any]:
    return {
        "filename": "maple-street-bakery.zip",
        "size_bytes": len(ARCHIVE),
        "download_url": f"/api/v0/builds/{token}/archive/",
    }


def version(number: int, token: str, build_id: Any, request: str | None, *, current: bool, finished_at: str) -> dict:
    return {
        "number": number,
        "share_token": token,
        "change_request": request,
        "finished_at": finished_at,
        "archive": archive_of(token),
        "site_url": f"/api/v0/project/builds/{build_id}/site/",
        "current": current,
    }


@pytest.fixture
def finished(
    building: SessionApiClient, factory: MockFactoryContact, ids, clock: FrozenDateTimeFactory
) -> SessionApiClient:
    """The first build is finished and its files are stored: version 1. Five minutes have passed since."""
    finish(factory, ids.build)
    clock.tick(timedelta(minutes=5))
    return building


@pytest.fixture
def changing(finished: SessionApiClient) -> SessionApiClient:
    """The owner asked for a change, which the factory accepted."""
    assert finished.post(CHANGES, change()).status_code == 201
    return finished


def test_the_owner_asks_for_a_change_of_the_current_version(finished, factory, ids):
    response = finished.post(CHANGES, change(f"  {NAVY}\n"))

    assert response.status_code == 201
    project = response.json()
    assert (project["step"], project["locked"], project["can_change"], project["change_blocker"]) == (
        "build",
        True,
        False,
        "A change is already being made.",
    )
    assert project["build"] == expected_build(
        share_token=ids.second_share_token,
        estimated_cost=None,
        created_at=CHANGED_AT,
        base_version=1,
        change_request=NAVY,
    )
    assert project["versions"] == [version(1, ids.share_token, ids.build, None, current=True, finished_at=FINISHED_AT)]
    assert factory.calls[-1] == StartChangeCall(BuildId(ids.second_build), BuildId(ids.build), NAVY, CREDENTIALS, None)
    stored = Build.objects.get(pk=ids.second_build)
    assert (stored.base_id, stored.archive_filename, stored.image) == (ids.build, "maple-street-bakery.zip", "")


def test_a_change_whose_files_are_stored_becomes_the_current_version(changing, factory, ids):
    finish(factory, ids.second_build)

    project = changing.get(PROJECT).json()

    assert (project["can_change"], project["change_blocker"]) == (True, None)
    assert project["build"] == expected_build(
        share_token=ids.second_share_token,
        status="completed",
        estimated_cost=None,
        created_at=CHANGED_AT,
        finished_at=CHANGED_AT,
        progress=PROGRESS_JSON,
        deadline=DEADLINE_JSON,
        archive=archive_of(ids.second_share_token),
        run_instructions=RUN_INSTRUCTIONS,
        site_url=f"/api/v0/project/builds/{ids.second_build}/site/",
        version=2,
        base_version=1,
        change_request=NAVY,
    )
    assert project["versions"] == [
        version(2, ids.second_share_token, ids.second_build, NAVY, current=True, finished_at=CHANGED_AT),
        version(1, ids.share_token, ids.build, None, current=False, finished_at=FINISHED_AT),
    ]


def test_the_next_change_starts_from_the_newest_version(changing, factory, ids, clock):
    finish(factory, ids.second_build)
    clock.tick(timedelta(minutes=5))

    changing.post(CHANGES, change(MAP))

    assert factory.calls[-1] == StartChangeCall(
        BuildId(ids.third_build), BuildId(ids.second_build), MAP, CREDENTIALS, None
    )
    assert changing.get(PROJECT).json()["build"]["base_version"] == 2


def test_a_failed_change_leaves_the_previous_version_current_and_the_design_locked(changing, factory, ids):
    fail(factory, ids.second_build)

    project = changing.get(PROJECT).json()
    edits = [
        changing.patch(PROJECT, {"name": "Changed"}),
        changing.patch(PROJECT, {"step": "review"}),
        changing.post("/api/v0/project/interview/"),
        changing.post("/api/v0/project/build/", {"payment_method": "byok", "api_key": API_KEY}),
    ]

    assert (project["step"], project["locked"], project["can_review"]) == ("build", True, False)
    assert (project["can_change"], project["change_blocker"]) == (True, None)
    assert {key: project["build"][key] for key in ("status", "error", "version", "base_version", "change_request")} == {
        "status": "failed",
        "error": "the change command exited with code 1",
        "version": None,
        "base_version": 1,
        "change_request": NAVY,
    }
    assert project["versions"] == [version(1, ids.share_token, ids.build, None, current=True, finished_at=FINISHED_AT)]
    assert [(response.status_code, response.json()) for response in edits] == [
        (409, {"detail": "The build has started, so the design can no longer change."}),
        (409, {"detail": "The build has started, so the design can no longer change."}),
        (409, {"detail": "The build has started, so the design can no longer change."}),
        (409, {"detail": "The build has already started."}),
    ]


def test_versions_are_numbered_without_the_failed_changes_in_between(changing, factory, ids, clock):
    fail(factory, ids.second_build)
    clock.tick(timedelta(minutes=5))
    changing.post(CHANGES, change(MAP))
    finish(factory, ids.third_build)

    project = changing.get(PROJECT).json()

    assert (project["build"]["version"], project["build"]["base_version"]) == (2, 1)
    assert [(entry["number"], entry["share_token"], entry["change_request"]) for entry in project["versions"]] == [
        (2, ids.third_share_token, MAP),
        (1, ids.share_token, None),
    ]
    assert factory.calls[-3] == StartChangeCall(BuildId(ids.third_build), BuildId(ids.build), MAP, CREDENTIALS, None)


def test_a_change_whose_files_cannot_be_stored_is_no_version(changing, factory, ids):
    finish(factory, ids.second_build, FactoryArchiveTooLargeError("The build archive is larger than 200 bytes"))

    project = changing.get(PROJECT).json()

    assert (project["build"]["status"], project["build"]["version"], project["can_change"]) == ("failed", None, True)
    assert [entry["number"] for entry in project["versions"]] == [1]


def test_the_shared_page_of_a_change_never_shows_the_request(changing, factory, other_api, ids):
    finish(factory, ids.second_build)

    pages = [other_api.get(f"/api/v0/builds/{token}/").json() for token in (ids.share_token, ids.second_share_token)]

    assert [
        (page["status"], page["site_url"], page["version"], page["base_version"], page["change_request"])
        for page in pages
    ] == [("completed", None, None, None, None)] * 2


# when a change may not start


@pytest.mark.parametrize(
    ("stage", "blocker"),
    [
        ("proposed", "There is no finished version to change yet."),
        ("building", "The build is still running."),
        ("changing", "A change is already being made."),
    ],
)
def test_a_change_waits_for_a_version_and_for_the_build_under_way(request, factory, stage, blocker):
    client = request.getfixturevalue(stage)
    calls_before, builds_before = len(factory.calls), Build.objects.count()

    shown = client.get(PROJECT).json()
    response = client.post(CHANGES, change())

    assert (shown["can_change"], shown["change_blocker"]) == (False, blocker)
    assert (response.status_code, response.json()) == (409, {"detail": blocker})
    assert (len(factory.calls), Build.objects.count()) == (calls_before, builds_before)


def test_a_failed_first_build_is_no_version_to_change(building, factory, ids):
    fail(factory, ids.build, "Out of credit")

    response = building.post(CHANGES, change())

    assert (response.status_code, response.json()) == (409, {"detail": "There is no finished version to change yet."})


def test_a_change_waits_until_the_files_are_stored(building, factory, ids):
    factory.set_build_state(BuildId(ids.build), COMPLETED)
    factory.set_archive(BuildId(ids.build), FactoryUnreachableError("Could not connect"))
    sync_active_builds()

    shown = building.get(PROJECT).json()
    response = building.post(CHANGES, change())

    assert (shown["build"]["status"], shown["change_blocker"]) == ("finishing", "The build's files are not stored yet.")
    assert (response.status_code, response.json()) == (409, {"detail": "The build's files are not stored yet."})


@pytest.fixture
def pipeline_in_use(following_chain, chain: MockChainContact, db, clock) -> None:
    """The chain sync chose Bob's pipeline factory, the best on the chain."""
    chain.set_subnet(THREE_FACTORIES)
    chain_tasks.sync_chain()


@pytest.fixture
def pipeline_finished(pipeline_in_use, finished: SessionApiClient) -> SessionApiClient:
    """Bob's pipeline factory built version 1."""
    return finished


@pytest.mark.parametrize(
    ("readiness", "blocker"),
    [
        (FactoryReadiness(FactoryReadinessStatus.READY, interviews=True, error=None, changes=False), CANNOT_CHANGE),
        (FactoryReadiness(FactoryReadinessStatus.READY, interviews=True, error=None, changes=True), None),
        (FactoryReadiness(FactoryReadinessStatus.READY, interviews=True, error=None), None),
        (FactoryReadiness(FactoryReadinessStatus.PREPARING, interviews=None, error=None), None),
    ],
    ids=["cannot-change", "changes", "runner-did-not-say", "preparing"],
)
def test_a_change_needs_a_factory_in_use_not_known_to_lack_the_change_command(
    pipeline_finished, factory, readiness, blocker
):
    factory.set_factory_readiness(PIPELINE, readiness)
    chain_tasks.sync_chain()
    calls_before = len(factory.calls)

    shown = pipeline_finished.get(PROJECT).json()
    response = pipeline_finished.post(CHANGES, change())

    assert (shown["can_change"], shown["change_blocker"]) == (blocker is None, blocker)
    if blocker is None:
        assert response.status_code == 201
        assert factory.calls[-1].factory == Factory(image=PIPELINE, miner_hotkey=BOB)
    else:
        assert (response.status_code, response.json(), len(factory.calls)) == (409, {"detail": blocker}, calls_before)


# what the runner answers


@pytest.mark.parametrize(
    ("error", "detail"),
    [
        (
            FactoryRejectedError("the base build is not available"),
            NOT_STARTED.format(reason="the base build is not available"),
        ),
        (FactoryUnreachableError("Could not connect"), NOT_STARTED.format(reason="the factory could not be reached")),
        (FactoryNoChangesError("this factory does not change projects"), CANNOT_CHANGE_NOT_STARTED),
    ],
    ids=["rejected", "unreachable", "factory-cannot-change"],
)
def test_a_change_the_factory_did_not_start_can_be_asked_for_again(finished, factory, ids, error, detail):
    factory.start_change_error = error

    refused = finished.post(CHANGES, change())
    after_refusal = finished.get(PROJECT).json()
    factory.start_change_error = None
    retried = finished.post(CHANGES, change())

    assert (refused.status_code, refused.json()) == (502, {"detail": detail})
    assert (after_refusal["build"]["share_token"], after_refusal["can_change"]) == (ids.share_token, True)
    assert after_refusal["step"] == "build"
    assert retried.status_code == 201
    assert list(Build.objects.order_by("created_at").values_list("id", flat=True)) == [ids.build, ids.third_build]


def test_a_change_with_an_unknown_start_outcome_waits_for_the_sync(finished, factory, ids):
    factory.start_change_error = FactoryOutcomeUnknownError("Read timed out")

    response = finished.post(CHANGES, change())

    assert response.status_code == 201
    assert (response.json()["build"]["status"], response.json()["change_blocker"]) == (
        "starting",
        "A change is already being made.",
    )
    assert Build.objects.get(pk=ids.second_build).status == "starting"


def test_a_change_the_runner_cannot_make_fails_like_a_build(changing, factory, ids):
    fail(factory, ids.second_build, "this factory does not change projects")

    assert changing.get(PROJECT).json()["build"]["error"] == "this factory does not change projects"


# the request


@pytest.mark.parametrize(
    ("data", "errors"),
    [
        ({"payment_method": "byok", "api_key": API_KEY}, {"text": ["Write what should change."]}),
        (change(" \n "), {"text": ["Write what should change."]}),
        (change("x" * 4_001), {"text": ["A change request can be at most 4000 characters long."]}),
        (change("Make it\x00 navy"), {"text": ["Null characters are not allowed."]}),
        (change(api_key=" "), {"api_key": ["Enter your API key."]}),
        (change(payment_method="free"), {"payment_method": ["This payment method is not available."]}),
        ({"text": NAVY, "api_key": API_KEY}, {"payment_method": ["Choose a payment method."]}),
    ],
    ids=["no-text", "blank-text", "long-text", "null-character", "blank-key", "free-for-a-visitor", "no-method"],
)
def test_a_change_request_is_checked_before_anything_starts(finished, factory, data, errors):
    calls_before = len(factory.calls)

    response = finished.post(CHANGES, data)

    assert (response.status_code, response.json()) == (400, errors)
    assert (Build.objects.count(), len(factory.calls)) == (1, calls_before)


def test_a_request_of_the_longest_length_is_sent_as_it_is(finished, factory):
    response = finished.post(CHANGES, change("x" * 4_000))

    assert response.status_code == 201
    assert factory.calls[-1].request == "x" * 4_000


@pytest.mark.usefixtures("free_builds_enabled")
def test_staff_change_for_free_with_the_facilitators_key(staff_proposed, factory, ids):
    assert staff_proposed.post("/api/v0/project/build/", {"payment_method": "free"}).status_code == 201
    finish(factory, ids.build)

    response = staff_proposed.post(CHANGES, {"text": NAVY, "payment_method": "free"})

    assert (response.status_code, response.json()["build"]["payment_method"]) == (201, "free")
    assert [call.credentials for call in factory.calls if isinstance(call, StartBuildCall | StartChangeCall)] == [
        BuildCredentials(ApiKey("sk-facilitator-own-test-key"))
    ] * 2


def test_a_visitor_without_a_project_cannot_ask_for_a_change(api):
    response = api.post(CHANGES, change())

    assert response.status_code == 404


def test_changes_count_against_the_limit_on_starting_builds(db, clock, monkeypatch, factory, ids):
    monkeypatch.setattr(BuildStartThrottle, "THROTTLE_RATES", {"build_start": "2/hour"})
    visitor = SessionApiClient(REMOTE_ADDR=f"client-{uuid4()}")
    visitor.fetch_csrf_token()
    receive_proposal(start_interview(fill_brief(visitor), factory), factory)
    built = visitor.post("/api/v0/project/build/", {"payment_method": "byok", "api_key": API_KEY}).status_code
    finish(factory, ids.build)
    clock.tick(timedelta(minutes=5))
    changed = visitor.post(CHANGES, change()).status_code
    finish(factory, ids.second_build)

    over_the_limit = visitor.post(CHANGES, change(MAP))

    assert (built, changed, over_the_limit.status_code) == (201, 201, 429)
    assert Build.objects.count() == 2
