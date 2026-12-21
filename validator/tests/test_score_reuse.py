"""Rounds on an interval longer than a round, and unchanged submissions counted again instead of rerun."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import structlog.testing
from pydantic import ValidationError

from validator.coordinator import RoundCoordinator, RoundTiming, Schedule
from validator.main import Settings
from validator.record_files import RecordConflictError
from validator.records import CohortMember, ReusedScore, RoundPlan, request_for
from validator.result_repository import ResultRepository
from validator.round_repository import RoundRepository

from .test_coordinator import BEAT, IMAGE, JUDGE, START, TIMING, Fixture

SPACED = RoundTiming.model_validate(TIMING.model_dump() | {"round_interval": timedelta(seconds=400)})
REUSE = timedelta(seconds=1000)
FIRST, SECOND = "5" + "a" * 47, "5" + "b" * 47


def finish(
    fixture: Fixture, coordinator: RoundCoordinator, plan: RoundPlan, failing: frozenset[str] = frozenset()
) -> None:
    """Complete the round early, before the next back-to-back slot; judges of the named miners are unavailable."""
    running = [member for member in plan.cohort if member.reused is None]
    for member in running:
        fixture.status(request_for(plan, member, "factory"))
    assert not coordinator.tick(plan.deadlines.evaluation_start, BEAT).errors
    for member in running:
        fixture.status(request_for(plan, member, "judge"), code=75 if member.miner_hotkey in failing else 0)
    assert not coordinator.tick(plan.deadlines.evaluation_start + timedelta(seconds=5), BEAT).errors
    assert fixture.repository.rounds.rounds()[-1].stage == "complete"


def admit(coordinator: RoundCoordinator, repository: ResultRepository, now: datetime) -> RoundPlan:
    assert not coordinator.tick(now, BEAT).errors
    plan = repository.rounds.rounds()[-1].plan
    assert plan.deadlines.start == now
    return plan


def reused(plan: RoundPlan) -> set[tuple[str, str]]:
    return {
        (m.miner_hotkey, task.filename)
        for m in plan.cohort
        if m.reused is not None and (task := plan.task_for(m)) is not None
    }


@pytest.fixture
def fixture(tmp_path: Path) -> Fixture:
    return Fixture(ResultRepository(RoundRepository(tmp_path), "fixture"))


@pytest.fixture
def tasks(tmp_path: Path) -> Path:
    directory = tmp_path / "tasks"
    directory.mkdir()
    (directory / "a.json").write_text(json.dumps({"specification": "Build A"}))
    (directory / "b.json").write_text(json.dumps({"specification": "Build B"}))
    (tmp_path / "data").mkdir()
    return directory


def reusing(tasks: Path, judge: str = JUDGE, model: str | None = None) -> tuple[Fixture, RoundCoordinator]:
    repository = ResultRepository(RoundRepository(tasks.parent / "data"), "fixture")
    fixture = Fixture(repository)
    return fixture, coordinator_for(fixture, tasks, judge, model)


def coordinator_for(fixture: Fixture, tasks: Path, judge: str = JUDGE, model: str | None = None) -> RoundCoordinator:
    return RoundCoordinator(
        fixture.repository,
        SPACED,
        judge,
        fixture.discovery,
        task_directory=tasks,
        judge_model=model,
        reuse_window=REUSE,
    )


def test_rounds_start_on_the_interval_with_idle_time_between(fixture: Fixture) -> None:
    coordinator = RoundCoordinator(fixture.repository, SPACED, JUDGE, fixture.discovery)
    plan = admit(coordinator, fixture.repository, START)
    assert plan.deadlines.round_end == START + TIMING.length
    finish(fixture, coordinator, plan)
    coordinator.tick(plan.deadlines.round_end + timedelta(seconds=1), BEAT)
    assert len(fixture.repository.rounds.rounds()) == 1
    assert fixture.repository.files.read("control/schedule.json", Schedule).next_start == START + SPACED.interval
    admit(coordinator, fixture.repository, START + SPACED.interval)


@pytest.mark.parametrize("timing", [TIMING, SPACED], ids=["back-to-back", "spaced"])
def test_a_slot_is_admitted_late_only_while_its_factories_can_run(fixture: Fixture, timing: RoundTiming) -> None:
    coordinator = RoundCoordinator(fixture.repository, timing, JUDGE, fixture.discovery)
    first = admit(coordinator, fixture.repository, START)
    finish(fixture, coordinator, first)
    slot = START + timing.interval
    with structlog.testing.capture_logs() as logs:
        coordinator.tick(slot + timing.generation, BEAT)
    assert [entry["event"] for entry in logs] == ["round_slot_missed"]
    assert len(fixture.repository.rounds.rounds()) == 1
    # The previous round keeps supplying weights instead of an empty round.
    usable = fixture.repository.latest_usable_round()
    assert usable is not None and usable[0] == first
    late = slot + timing.interval + timing.generation - timedelta(microseconds=1)
    assert not coordinator.tick(late, BEAT).errors
    assert fixture.repository.rounds.rounds()[-1].plan.deadlines.start == slot + timing.interval


def test_unchanged_submission_counts_its_accepted_score_until_the_window_ends(tasks: Path) -> None:
    fixture, coordinator = reusing(tasks)
    repository = fixture.repository
    first = admit(coordinator, repository, START)
    assert not reused(first)
    finish(fixture, coordinator, first)
    scores = repository.round_outcome(first).scores
    assert len(scores) == 4
    for sequence in (1, 2):
        plan = admit(coordinator, repository, START + sequence * SPACED.interval)
        # Every reuse names the evaluation that actually ran, so the window counts from there.
        assert all(
            m.reused == ReusedScore(round_id=first.round_id, judge_job_id=original.judge_job_id, evaluated_at=START)
            for m, original in zip(plan.cohort, first.cohort, strict=True)
        )
        assert not [request for request in repository.rounds.requests() if request.round_id == plan.round_id]
        assert not (repository.files.root / plan.directory / FIRST).exists()
        with pytest.raises(RecordConflictError):
            repository.rounds.publish_request(plan, request_for(plan, plan.cohort[0], "factory"))
        finish(fixture, coordinator, plan)
        assert repository.rounds.rounds()[-1].completed_at == plan.deadlines.evaluation_start
        outcome = repository.round_outcome(plan)
        assert outcome.scores == scores and not outcome.excluded and not outcome.pending
        usable = repository.latest_usable_round()
        assert usable is not None and usable[0] == plan and usable[1] == scores
    rerun = admit(coordinator, repository, START + 3 * SPACED.interval)
    assert not reused(rerun)
    assert len([request for request in repository.rounds.requests() if request.round_id == rerun.round_id]) == 4


def test_a_reused_member_reports_the_run_that_produced_its_score(tasks: Path) -> None:
    fixture, coordinator = reusing(tasks)
    repository = fixture.repository
    first = admit(coordinator, repository, START)
    finish(fixture, coordinator, first)
    plan = admit(coordinator, repository, START + SPACED.interval)
    member, original = plan.cohort[0], first.cohort[0]
    assert member.reused is not None
    assert repository.run_seconds(plan, member) == repository.run_seconds(first, original) == 2.0
    assert repository.solo_judge(plan, member)[0] == original.judge_job_id


@pytest.mark.parametrize("change", ["image", "task", "judge", "model", "disabled"])
def test_a_changed_image_task_or_judge_runs_again(tasks: Path, change: str) -> None:
    fixture, coordinator = reusing(tasks)
    first = admit(coordinator, fixture.repository, START)
    finish(fixture, coordinator, first)
    match change:
        case "image":
            fixture.images[FIRST] = IMAGE.replace("factory", "renamed")
        case "task":
            (tasks / "a.json").write_text(json.dumps({"specification": "Build A", "requirements": ["fast"]}))
        case "judge":
            coordinator = coordinator_for(fixture, tasks, judge=IMAGE)
        case "model":
            coordinator = coordinator_for(fixture, tasks, model="claude-test-1")
        case _:
            coordinator = RoundCoordinator(fixture.repository, SPACED, JUDGE, fixture.discovery, task_directory=tasks)
    second = admit(coordinator, fixture.repository, START + SPACED.interval)
    assert reused(second) == {
        "image": {(SECOND, "a.json"), (SECOND, "b.json")},
        "task": {(FIRST, "b.json"), (SECOND, "b.json")},
    }.get(change, set())


def test_only_accepted_scores_are_reused(tasks: Path) -> None:
    fixture, coordinator = reusing(tasks)
    repository = fixture.repository
    first = admit(coordinator, repository, START)
    finish(fixture, coordinator, first, failing=frozenset({FIRST}))
    assert repository.round_outcome(first).excluded == {FIRST: "evaluation_unavailable"}
    second = admit(coordinator, repository, START + SPACED.interval)
    assert reused(second) == {(SECOND, "a.json"), (SECOND, "b.json")}
    finish(fixture, coordinator, second, failing=frozenset({FIRST}))
    outcome = repository.round_outcome(second)
    assert outcome.excluded == {FIRST: "evaluation_unavailable"}
    assert {score.miner_hotkey for score in outcome.scores} == {SECOND}


def test_a_broken_reused_score_excludes_only_its_miner_and_runs_again(tasks: Path) -> None:
    fixture, coordinator = reusing(tasks)
    repository = fixture.repository
    first = admit(coordinator, repository, START)
    finish(fixture, coordinator, first)
    second = admit(coordinator, repository, START + SPACED.interval)
    finish(fixture, coordinator, second)
    judge = request_for(first, first.cohort[0], "judge")
    path = repository.result_path(judge)
    result = repository.read(judge)
    assert result is not None
    for broken in (None, result.model_copy(update={"accepted": None, "failure": "lost"})):
        if broken is None:
            (repository.files.root / path).unlink()
        else:
            repository.files.replace(path, broken)
        restarted = ResultRepository(RoundRepository(repository.files.root), "fixture")
        with structlog.testing.capture_logs() as logs:
            for _ in range(2):
                outcome = restarted.round_outcome(second)
                assert outcome.excluded == {FIRST: "evaluation_unavailable"}
                assert {score.miner_hotkey for score in outcome.scores} == {SECOND}
            usable = restarted.latest_usable_round()
            assert usable is not None and {score.miner_hotkey for score in usable[1]} == {SECOND}
        # Logged once per process, although outcomes are read on every poll.
        assert [entry["event"] for entry in logs] == ["reused_score_unavailable"]
    # The next round does not copy the broken reuse forward; only that execution runs again.
    third = admit(coordinator, repository, START + 2 * SPACED.interval)
    assert reused(third) == {(FIRST, "b.json"), (SECOND, "a.json"), (SECOND, "b.json")}
    rerun = [request for request in repository.rounds.requests() if request.round_id == third.round_id]
    assert [(request.miner_hotkey, request.kind) for request in rerun] == [(FIRST, "factory")]
    repository.files.replace(path, result)
    assert len(repository.round_outcome(second).scores) == 4


@pytest.mark.parametrize("field", ["evaluated_at", "judge_job_id"])
def test_a_reused_score_must_name_its_evaluation_exactly(tasks: Path, field: str) -> None:
    fixture, coordinator = reusing(tasks)
    first = admit(coordinator, fixture.repository, START)
    finish(fixture, coordinator, first)
    second = admit(coordinator, fixture.repository, START + SPACED.interval)
    member = second.cohort[0]
    assert member.reused is not None
    wrong = {"evaluated_at": START - timedelta(seconds=1), "judge_job_id": uuid4()}[field]
    changed = CohortMember.model_validate(
        member.model_dump() | {"reused": member.reused.model_copy(update={field: wrong})}
    )
    plan = RoundPlan.model_validate(second.model_dump() | {"cohort": (changed, *second.cohort[1:])})
    assert fixture.repository.round_outcome(plan).excluded == {FIRST: "evaluation_unavailable"}


def test_plan_rejects_a_reuse_that_is_not_earlier(tasks: Path) -> None:
    fixture, coordinator = reusing(tasks)
    plan = admit(coordinator, fixture.repository, START)
    member = plan.cohort[0]
    for source in (
        ReusedScore(round_id=plan.round_id, judge_job_id=uuid4(), evaluated_at=START - timedelta(hours=1)),
        ReusedScore(round_id=uuid4(), judge_job_id=uuid4(), evaluated_at=START),
    ):
        changed = CohortMember.model_validate(member.model_dump() | {"reused": source})
        with pytest.raises(ValidationError, match="reuse a score"):
            RoundPlan.model_validate(plan.model_dump() | {"cohort": (changed, *plan.cohort[1:])})


def test_compose_interval_and_reuse_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    required = {"NETUID": 2, "pylon_service_address": "http://pylon.test", "pylon_open_access_token": "test"}
    for interval, window in (("", ""), ("86400", "604800")):
        monkeypatch.setenv("VALIDATOR_ROUND_INTERVAL", interval)
        monkeypatch.setenv("VALIDATOR_SCORE_REUSE_WINDOW", window)
        settings = Settings.model_validate(required)
        timing = settings.round_timing()
        if interval:
            assert timing.interval == timedelta(days=1) and settings.score_reuse_window == timedelta(weeks=1)
        else:
            assert timing.interval == timing.length and settings.score_reuse_window is None
    monkeypatch.setenv("VALIDATOR_ROUND_INTERVAL", "60")
    with pytest.raises(ValidationError):
        Settings.model_validate(required)
