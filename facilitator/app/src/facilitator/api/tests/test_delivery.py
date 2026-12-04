import stat

import pytest

from facilitator.builds.tasks import sync_active_builds
from facilitator.core.testing import SessionApiClient
from facilitator.factory.testing.mock_contact import MockFactoryContact
from facilitator.factory.values import BuildId

from .scenario import ARCHIVE, COMPLETED, DEADLINE_JSON, PROGRESS_JSON, RUN_INSTRUCTIONS, expected_build

SHARE_PAGE = "/api/v0/builds/share-token-1/"
DOWNLOAD = "/api/v0/builds/share-token-1/archive/"
ATTACHMENT = 'attachment; filename="maple-street-bakery.zip"'


@pytest.fixture
def completed(building: SessionApiClient, factory: MockFactoryContact, ids) -> SessionApiClient:
    """The factory finished the build and its files are stored."""
    factory.set_build_state(BuildId(ids.build), COMPLETED)
    factory.set_archive(BuildId(ids.build), ARCHIVE)
    sync_active_builds()
    return building


def test_anyone_with_the_link_sees_the_build_but_not_the_interview(completed, other_api):
    response = other_api.get(SHARE_PAGE)

    assert response.status_code == 200
    assert response.json() == expected_build(
        deadline=DEADLINE_JSON,
        status="completed",
        progress=PROGRESS_JSON,
        finished_at="2026-12-03T10:00:00Z",
        archive={"filename": "maple-street-bakery.zip", "size_bytes": len(ARCHIVE), "download_url": DOWNLOAD},
        run_instructions=RUN_INSTRUCTIONS,
    )


def test_the_link_works_from_the_moment_the_build_starts(building, other_api):
    assert other_api.get(SHARE_PAGE).json() == expected_build(status="waiting")


def test_an_unknown_link_finds_nothing(api):
    response = api.get("/api/v0/builds/not-a-real-token/")

    assert (response.status_code, response.json()) == (404, {"detail": "No build has this link."})


def test_the_stored_files_are_readable_by_the_web_server_that_sends_them(completed, archive_root, ids):
    assert stat.S_IMODE((archive_root / f"{ids.build}.zip").stat().st_mode) == 0o644


def test_the_files_download_as_one_zip_archive_as_often_as_needed(completed, other_api):
    downloads = [other_api.get(DOWNLOAD) for _ in range(2)]

    assert [
        (
            response.status_code,
            response["Content-Type"],
            response["Content-Disposition"],
            b"".join(response.streaming_content),
        )
        for response in downloads
    ] == [(200, "application/zip", ATTACHMENT, ARCHIVE)] * 2


def test_files_of_an_unfinished_build_are_not_available(building):
    response = building.get(DOWNLOAD)

    assert (response.status_code, response.json()) == (404, {"detail": "The application files are not available."})


def test_nginx_sends_the_files_when_configured_to(completed, settings, ids):
    settings.BUILD_ARCHIVE_ACCEL_REDIRECT_PREFIX = "/internal-build-archives/"

    response = completed.get(DOWNLOAD)

    assert (response.status_code, response.content) == (200, b"")
    assert {header: response[header] for header in ("X-Accel-Redirect", "Content-Type", "Content-Disposition")} == {
        "X-Accel-Redirect": f"/internal-build-archives/{ids.build}.zip",
        "Content-Type": "application/zip",
        "Content-Disposition": ATTACHMENT,
    }
