import logging
import os
import zipfile
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import pytest
from django.utils import timezone
from prometheus_client import REGISTRY

from facilitator.builds import sync
from facilitator.builds.archives import ATTEMPT_TIME_LIMIT, MAX_ARCHIVE_ATTEMPTS, RETRY_DELAYS
from facilitator.builds.models import Build, BuildStatus
from facilitator.builds.tasks import sync_active_builds
from facilitator.core.testing import SessionApiClient
from facilitator.factory import providers
from facilitator.factory.errors import (
    FactoryOutcomeUnknownError,
    FactoryRejectedError,
    FactoryReplyError,
    FactoryUnreachableError,
)
from facilitator.factory.http_contact import HttpFactoryContact, RunnerTimeouts
from facilitator.factory.testing import fake_runner
from facilitator.factory.testing.fake_runner import FakeRunner, serving
from facilitator.factory.testing.mock_contact import ArchiveDownloadCall, BuildStatusCall, MockFactoryContact
from facilitator.factory.values import BuildId, BuildStatusReport, PaidWith, ProgressEntry, RunnerBuildStatus

from .scenario import (
    API_KEY,
    ARCHIVE,
    COMPLETED,
    DEADLINE,
    DEADLINE_JSON,
    PLANNING,
    PROGRESS_JSON,
    RUN_INSTRUCTIONS,
    RUNNING,
    expected_build,
    with_central_directory_offset_too_large,
    with_damaged_first_member,
    with_deflate64_first_member,
    with_encrypted_first_member,
    with_undecodable_readme_name,
    with_unsupported_zip_version,
    zip_archive,
)

FILES_UNAVAILABLE = "The build finished, but its files could not be retrieved."
# seconds after the build completed at which the syncs of the retry test run; attempts are due at 0, 30,
# 150, 750 and 4_350 s
ARCHIVE_SYNC_TIMES = (0, 29, 30, 149, 150, 749, 750, 4_349, 4_350)


def build_shown(client: SessionApiClient) -> Any:
    return client.get("/api/v0/project/").json()["build"]


def finished_builds(status: str) -> float:
    return REGISTRY.get_sample_value("facilitator_builds_finished_total", {"status": status}) or 0.0


def archive_downloads(factory: MockFactoryContact) -> int:
    return sum(isinstance(call, ArchiveDownloadCall) for call in factory.calls)


def site_url(build_id: Any) -> str:
    return f"/api/v0/project/builds/{build_id}/site/"


def archive_json(size: int, share_token: str) -> dict:
    return {
        "filename": "maple-street-bakery.zip",
        "size_bytes": size,
        "download_url": f"/api/v0/builds/{share_token}/archive/",
    }


@pytest.fixture
def build_id(ids) -> BuildId:
    return BuildId(ids.build)


@pytest.fixture
def runner(proposed: SessionApiClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeRunner]:
    """From the proposed plan on, a fake runner reached through the real HTTP contact; its builds complete at once."""
    runner = FakeRunner(build_duration=timedelta(0))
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
def start_unconfirmed(proposed: SessionApiClient, factory: MockFactoryContact) -> SessionApiClient:
    """The start request timed out, so nobody knows whether the runner started the build."""
    factory.start_build_error = FactoryOutcomeUnknownError("Read timed out")
    assert proposed.post("/api/v0/project/build/", {"payment_method": "byok", "api_key": API_KEY}).status_code == 201
    factory.start_build_error = None
    return proposed


def test_progress_reported_by_the_factory_is_shown_in_order(building, factory, build_id):
    factory.set_build_state(build_id, RUNNING)

    sync_active_builds()

    assert build_shown(building) == expected_build(status="running", progress=PROGRESS_JSON, deadline=DEADLINE_JSON)


def test_what_paid_for_the_build_is_shown_once_reported_and_kept_while_unreported(building, factory, build_id):
    before_reported = build_shown(building)["paid_with"]
    factory.set_build_state(build_id, replace(RUNNING, paid_with=PaidWith.SUBSCRIPTION_TOKEN))
    sync_active_builds()
    reported = build_shown(building)["paid_with"]
    factory.set_build_state(build_id, RUNNING)
    sync_active_builds()

    assert (before_reported, reported, build_shown(building)["paid_with"]) == (
        None,
        "subscription_token",
        "subscription_token",
    )


def test_the_state_is_unknown_while_the_factory_cannot_be_asked(building, factory, build_id, clock):
    factory.set_build_state(build_id, FactoryUnreachableError("Could not connect"))

    clock.tick(timedelta(seconds=60))
    sync_active_builds()
    known = build_shown(building)
    clock.tick(timedelta(seconds=1))
    unknown = build_shown(building)

    assert (known["status"], known["status_known"]) == ("waiting", True)
    assert (unknown["status"], unknown["status_known"]) == ("waiting", False)


def test_a_failed_build_shows_the_factory_error_without_secrets(building, factory, build_id, clock):
    failed_before = finished_builds("failed")
    error = "The AI provider rejected the API key sk-ant-api03-abcdef."
    factory.set_build_state(
        build_id,
        BuildStatusReport(
            RunnerBuildStatus.FAILED, progress=(PLANNING,), error=error, run_instructions=None, deadline=DEADLINE
        ),
    )
    clock.tick(timedelta(minutes=5))

    sync_active_builds()

    assert build_shown(building) == expected_build(
        deadline=DEADLINE_JSON,
        status="failed",
        error="The AI provider rejected the API key [redacted].",
        progress=PROGRESS_JSON[:1],
        finished_at="2026-12-03T10:05:00Z",
    )
    assert finished_builds("failed") == failed_before + 1


def test_a_sync_that_runs_out_of_time_leaves_the_other_builds_to_the_next_one(
    building, other_building, factory, ids, settings, clock
):
    settings.BUILD_SYNC_INTERVAL = timedelta(0)
    factory.set_build_state(BuildId(ids.build), FactoryOutcomeUnknownError("Read timed out"))
    factory.set_build_state(BuildId(ids.second_build), RUNNING)
    calls_before = len(factory.calls)

    for _ in range(3):
        sync_active_builds()
        clock.tick(timedelta(seconds=10))

    assert factory.calls[calls_before:] == [
        BuildStatusCall(BuildId(ids.build)),
        BuildStatusCall(BuildId(ids.second_build)),
        BuildStatusCall(BuildId(ids.build)),
    ]


def test_a_build_whose_report_cannot_be_stored_does_not_hold_up_the_others(building, other_building, factory, ids):
    year_one = ProgressEntry(time=datetime.fromisoformat("0001-01-01T00:00:00+14:00"), text="Planning the project")
    factory.set_build_state(BuildId(ids.build), replace(RUNNING, progress=(year_one,)))
    factory.set_build_state(BuildId(ids.second_build), COMPLETED)
    factory.set_archive(BuildId(ids.second_build), ARCHIVE)

    sync_active_builds()

    assert [build_shown(building), build_shown(other_building)] == [
        expected_build(status="waiting"),
        expected_build(
            deadline=DEADLINE_JSON,
            share_token=ids.second_share_token,
            status="completed",
            progress=PROGRESS_JSON,
            created_at="2026-12-03T10:01:00Z",
            finished_at="2026-12-03T10:01:00Z",
            archive=archive_json(len(ARCHIVE), ids.second_share_token),
            run_instructions=RUN_INSTRUCTIONS,
            site_url=site_url(ids.second_build),
            version=1,
        ),
    ]


def test_a_build_through_the_runner_shows_its_progress_and_deadline_and_delivers_its_files(proposed, runner, ids):
    assert proposed.post("/api/v0/project/build/", {"payment_method": "byok", "api_key": API_KEY}).status_code == 201

    sync_active_builds()

    assert build_shown(proposed) == expected_build(
        status="completed",
        paid_with="api_key",
        progress=[{"time": "2026-12-03T10:00:00Z", "text": text} for _, text in fake_runner.PROGRESS_STEPS],
        finished_at="2026-12-03T10:00:00Z",
        deadline=DEADLINE_JSON,
        archive=archive_json(len(fake_runner.ARCHIVE), ids.share_token),
        run_instructions=fake_runner.README,
        site_url=site_url(ids.build),
        version=1,
    )


def test_progress_lines_cut_in_the_middle_of_an_emoji_are_stored_and_shown_readable(proposed, runner, ids):
    runner.progress_steps = (
        # the factory's JSON line escapes half of a surrogate pair, which the runner passes on as it is
        (0.0, "Drawing the logo \ud83d"),
        # the runner cuts a text after 500 characters, here between a thumbs-up and its skin tone
        (0.5, "x" * 499 + "\U0001f44d\U0001f3fd done"),
    )
    assert proposed.post("/api/v0/project/build/", {"payment_method": "byok", "api_key": API_KEY}).status_code == 201

    sync_active_builds()

    assert build_shown(proposed) == expected_build(
        status="completed",
        paid_with="api_key",
        progress=[
            {"time": "2026-12-03T10:00:00Z", "text": "Drawing the logo \ufffd"},
            {"time": "2026-12-03T10:00:00Z", "text": "x" * 499 + "\U0001f44d"},
        ],
        finished_at="2026-12-03T10:00:00Z",
        deadline=DEADLINE_JSON,
        archive=archive_json(len(fake_runner.ARCHIVE), ids.share_token),
        run_instructions=fake_runner.README,
        site_url=site_url(ids.build),
        version=1,
    )


# An OpenRouter key's shape, built at run time: written out in full, secret scanners take it for a real key.
FAKE_OPENROUTER_KEY = "sk-or-v1-" + "0123456789abcdef" * 4


def test_ordinary_words_and_paths_in_factory_texts_are_kept_and_keys_are_not(building, factory, build_id):
    instructions = (
        "pip install flask-sqlalchemy flask-login && npm run task-runner\n"
        "Read https://example.com/docs/getting-started-with-the-application first.\n"
        "Set OPENAI_API_KEY=sk-proj-0123456789abcdef and GITHUB_TOKEN=ghp_0123456789abcdefABCDEF0123456789abcd.\n"
        f"Set OPENROUTER_API_KEY={FAKE_OPENROUTER_KEY}.\n"
    )
    factory.set_build_state(build_id, replace(COMPLETED, run_instructions=instructions))

    sync_active_builds()

    assert build_shown(building)["run_instructions"] == (
        "pip install flask-sqlalchemy flask-login && npm run task-runner\n"
        "Read https://example.com/docs/getting-started-with-the-application first.\n"
        "Set OPENAI_API_KEY=[redacted] and GITHUB_TOKEN=ghp_[redacted].\n"
        "Set OPENROUTER_API_KEY=[redacted].\n"
    )


def test_progress_texts_are_stored_without_secrets(building, factory, build_id):
    leaky = replace(PLANNING, text=f"Calling the API with {API_KEY}")
    factory.set_build_state(build_id, replace(RUNNING, progress=(leaky,)))

    sync_active_builds()

    assert build_shown(building)["progress"] == [
        {"time": "2026-12-03T10:15:00Z", "text": "Calling the API with [redacted]"}
    ]
    assert API_KEY not in str(Build.objects.values_list("progress", flat=True).get())


def test_keys_quoted_by_the_runner_about_a_build_are_not_logged(building, factory, build_id, caplog):
    caplog.set_level(logging.WARNING)
    factory.set_build_state(build_id, FactoryRejectedError(f"No status for the key {API_KEY}"))
    sync_active_builds()
    factory.set_build_state(build_id, COMPLETED)
    factory.set_archive(build_id, FactoryRejectedError(f"No files for the key {API_KEY}"))
    sync_active_builds()

    assert API_KEY not in caplog.text
    assert "FactoryRejectedError('No status for the key [redacted]')" in caplog.text
    assert "FactoryRejectedError('No files for the key [redacted]')" in caplog.text


def test_after_a_failure_the_plan_can_be_paid_for_again(building, factory, build_id, ids, clock):
    factory.set_build_state(build_id, BuildStatusReport(RunnerBuildStatus.FAILED, (), "Out of credit", None, None))
    sync_active_builds()
    clock.tick(timedelta(minutes=1))

    project = building.get("/api/v0/project/").json()
    back_to_plan = building.patch("/api/v0/project/", {"step": "review"})
    paid_again = building.post("/api/v0/project/build/", {"payment_method": "byok", "api_key": API_KEY})

    assert (project["locked"], project["step"], project["can_review"]) == (False, "build", True)
    assert back_to_plan.json()["step"] == "review"
    assert paid_again.json()["build"] == expected_build(
        share_token=ids.second_share_token, created_at="2026-12-03T10:01:00Z"
    )


def test_a_cancelled_build_unlocks_the_project(building, factory, build_id):
    factory.set_build_state(build_id, BuildStatusReport(RunnerBuildStatus.CANCELLED, (), None, None, None))

    sync_active_builds()

    project = building.get("/api/v0/project/").json()
    assert (project["build"]["status"], project["locked"]) == ("cancelled", False)


def test_a_build_the_runner_forgot_fails(building, factory, build_id):
    del factory.build_states[build_id]

    sync_active_builds()

    shown = build_shown(building)
    assert (shown["status"], shown["error"]) == ("failed", "The factory has no record of this build.")


def test_an_unconfirmed_start_is_not_checked_right_away(start_unconfirmed, factory):
    calls_before = len(factory.calls)

    sync_active_builds()

    assert len(factory.calls) == calls_before
    assert build_shown(start_unconfirmed) == expected_build(status="starting")


def test_an_unconfirmed_start_the_runner_never_received_fails(start_unconfirmed, factory, build_id, clock):
    clock.tick(timedelta(seconds=71))

    sync_active_builds()

    assert factory.calls[-1] == BuildStatusCall(build_id)
    shown = build_shown(start_unconfirmed)
    assert (shown["status"], shown["error"]) == ("failed", "The build could not be started.")
    assert start_unconfirmed.get("/api/v0/project/").json()["locked"] is False


def test_an_unconfirmed_start_the_runner_received_goes_on(start_unconfirmed, factory, build_id, clock):
    factory.set_build_state(build_id, RUNNING)
    clock.tick(timedelta(seconds=71))

    sync_active_builds()

    assert build_shown(start_unconfirmed) == expected_build(
        status="running", progress=PROGRESS_JSON, deadline=DEADLINE_JSON
    )


def test_the_sync_never_overwrites_a_newer_status(building, factory, build_id):
    seen_by_sync = Build.objects.get()
    Build.objects.filter(pk=build_id).update(status=BuildStatus.RUNNING)
    factory.set_build_state(build_id, replace(RUNNING, status=RunnerBuildStatus.WAITING))

    sync.sync_build(seen_by_sync)

    assert Build.objects.get().status == BuildStatus.RUNNING


def test_a_completed_build_offers_its_files_and_the_factorys_instructions(building, factory, build_id, ids, clock):
    completed_before = finished_builds("completed")
    factory.set_build_state(build_id, COMPLETED)
    factory.set_archive(build_id, ARCHIVE)
    clock.tick(timedelta(minutes=37))

    sync_active_builds()

    assert build_shown(building) == expected_build(
        deadline=DEADLINE_JSON,
        status="completed",
        progress=PROGRESS_JSON,
        finished_at="2026-12-03T10:37:00Z",
        archive=archive_json(len(ARCHIVE), ids.share_token),
        run_instructions=RUN_INSTRUCTIONS,
        site_url=site_url(ids.build),
        version=1,
    )
    assert finished_builds("completed") == completed_before + 1


@pytest.mark.parametrize(
    ("archive", "instructions"),
    [
        (zip_archive({"README.md": "Open index.html.", "index.html": "<h1>Hi</h1>"}), "Open index.html."),
        (zip_archive({"bakery/ReadMe.md": "Run it.", "bakery/index.html": "<h1>Hi</h1>"}), "Run it."),
        (zip_archive({"docs/README.md": "Not at the root.", "index.html": "<h1>Hi</h1>"}), None),
        (zip_archive({"index.html": "<h1>Hi</h1>"}), None),
        (zip_archive({"README.md": "Open\x00 it.", "index.html": "<h1>Hi</h1>"}), "Open\ufffd it."),
        (with_encrypted_first_member(zip_archive({"README.md": "Run it.", "index.html": "<h1>Hi</h1>"})), None),
        (with_deflate64_first_member(zip_archive({"README.md": "Run it.", "index.html": "<h1>Hi</h1>"})), None),
        *[
            (
                with_damaged_first_member(
                    zip_archive({"README.md": "Run it.", "index.html": "<h1>Hi</h1>"}, method), offset
                ),
                None,
            )
            # the offsets hit each stream's header: the bzip2 and Zstandard magic numbers, the LZMA properties
            for method, offset in ((zipfile.ZIP_BZIP2, 0), (zipfile.ZIP_LZMA, 4), (zipfile.ZIP_ZSTANDARD, 0))
        ],
    ],
    ids=[
        "root",
        "single-directory",
        "nested",
        "missing",
        "control-character",
        "encrypted",
        "deflate64",
        "damaged-bzip2",
        "damaged-lzma",
        "damaged-zstandard",
    ],
)
def test_without_instructions_from_the_factory_the_archive_readme_is_used(
    building, factory, build_id, ids, archive, instructions
):
    factory.set_build_state(build_id, replace(COMPLETED, run_instructions=None))
    factory.set_archive(build_id, archive)

    sync_active_builds()

    shown = build_shown(building)
    assert (shown["status"], shown["archive"], shown["run_instructions"]) == (
        "completed",
        archive_json(len(archive), ids.share_token),
        instructions,
    )


@pytest.mark.parametrize(
    "archive",
    [
        FactoryOutcomeUnknownError("Connection broke"),
        FactoryReplyError("The factory runner answered with a redirect (HTTP 307)"),
    ],
)
def test_files_that_cannot_be_retrieved_are_retried_ever_later_then_fail_the_build(
    building, factory, build_id, archive, clock
):
    factory.set_build_state(build_id, COMPLETED)
    factory.set_archive(build_id, archive)

    seen = []
    elapsed = 0
    for seconds in ARCHIVE_SYNC_TIMES:
        clock.tick(timedelta(seconds=seconds - elapsed))
        elapsed = seconds
        sync_active_builds()
        seen.append((archive_downloads(factory), build_shown(building)["status"]))

    assert seen == [
        (1, "finishing"),
        (1, "finishing"),
        (2, "finishing"),
        (2, "finishing"),
        (3, "finishing"),
        (3, "finishing"),
        (4, "finishing"),
        (4, "finishing"),
        (5, "failed"),
    ]
    project = building.get("/api/v0/project/").json()
    assert (project["build"]["error"], project["locked"]) == (FILES_UNAVAILABLE, False)
    assert list(Build.objects.values_list("archive_size", flat=True)) == [None]


def test_a_last_fetch_attempt_that_never_reports_back_fails_the_build(building, factory, build_id, clock):
    factory.set_build_state(build_id, COMPLETED)
    factory.set_archive(build_id, FactoryOutcomeUnknownError("Connection broke"))
    sync_active_builds()
    # the last attempt started, and its worker was killed before it could record the outcome
    Build.objects.filter(pk=build_id).update(
        archive_attempts=MAX_ARCHIVE_ATTEMPTS, archive_next_attempt_at=timezone.now() + ATTEMPT_TIME_LIMIT
    )

    clock.tick(ATTEMPT_TIME_LIMIT - timedelta(seconds=1))
    sync_active_builds()
    while_it_may_run = build_shown(building)["status"]
    clock.tick(timedelta(seconds=1))
    sync_active_builds()
    shown = build_shown(building)

    assert (while_it_may_run, shown["status"], shown["error"]) == ("finishing", "failed", FILES_UNAVAILABLE)


def test_files_of_downloads_killed_midway_are_deleted(db, clock, archive_root):
    archive_root.mkdir()
    now = timezone.now().timestamp()
    ages = {
        "stored.zip": timedelta(days=1),
        "abandoned.part": ATTEMPT_TIME_LIMIT + timedelta(seconds=1),
        "running.part": ATTEMPT_TIME_LIMIT - timedelta(seconds=1),
    }
    for name, age in ages.items():
        path = archive_root / name
        path.write_bytes(ARCHIVE)
        os.utime(path, (now - age.total_seconds(),) * 2)

    sync_active_builds()

    assert sorted(path.name for path in archive_root.iterdir()) == ["running.part", "stored.zip"]


def test_a_build_whose_files_are_being_fetched_is_not_shown_as_unknown(building, factory, build_id, clock, settings):
    factory.set_build_state(build_id, COMPLETED)
    factory.set_archive(build_id, FactoryOutcomeUnknownError("Connection broke"))
    sync_active_builds()

    clock.tick(settings.BUILD_STATUS_STALE_AFTER + timedelta(seconds=1))

    assert build_shown(building) == expected_build(
        deadline=DEADLINE_JSON,
        status="finishing",
        progress=PROGRESS_JSON,
        finished_at="2026-12-03T10:00:00Z",
        run_instructions=RUN_INSTRUCTIONS,
    )


@pytest.mark.parametrize(
    ("archive", "max_bytes"),
    [
        (ARCHIVE, len(ARCHIVE) - 1),
        (b"not a zip archive", len(ARCHIVE)),
        (with_undecodable_readme_name(ARCHIVE), len(ARCHIVE)),
        (with_unsupported_zip_version(ARCHIVE), len(ARCHIVE)),
        (with_central_directory_offset_too_large(ARCHIVE), len(ARCHIVE)),
    ],
    ids=[
        "over-the-size-limit",
        "not-a-zip-archive",
        "undecodable-entry-name",
        "unsupported-zip-version",
        "entries-before-the-archive",
    ],
)
def test_files_no_retry_can_fix_fail_the_build_at_once(
    building, factory, build_id, clock, settings, archive, max_bytes
):
    settings.FACTORY_ARCHIVE_MAX_BYTES = max_bytes
    factory.set_build_state(build_id, COMPLETED)
    factory.set_archive(build_id, archive)

    sync_active_builds()
    clock.tick(sum(RETRY_DELAYS, timedelta()))
    sync_active_builds()

    project = building.get("/api/v0/project/").json()
    assert (archive_downloads(factory), project["locked"], project["build"]) == (
        1,
        False,
        expected_build(
            deadline=DEADLINE_JSON,
            status="failed",
            error=FILES_UNAVAILABLE,
            progress=PROGRESS_JSON,
            finished_at="2026-12-03T10:00:00Z",
            run_instructions=RUN_INSTRUCTIONS,
        ),
    )
