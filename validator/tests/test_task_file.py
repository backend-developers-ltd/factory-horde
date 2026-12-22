"""Admission freezes operator task files before discovery and survives replacement."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
import structlog.testing
from nexus.v1 import Hotkey

from validator.coordinator import RoundCoordinator, Schedule
from validator.records import EvaluationPolicy, JobRequest, RoundPlan, request_for
from validator.result_repository import ResultRepository
from validator.result_store import FileTaskResultStore
from validator.round_repository import RoundRepository
from validator.weighing import Membership, Weigher

from .test_coordinator import BEAT, JUDGE, START, TIMING, Fixture


def test_task_file_freezes_before_interrupted_discovery(tmp_path: Path) -> None:
    source = tmp_path / "task.json"
    source.write_text(json.dumps({"specification": "first", "requirements": ["persist data"]}))
    (tmp_path / "data").mkdir()
    fixture = Fixture(ResultRepository(RoundRepository(tmp_path / "data")))

    def interrupted(_: UUID):
        raise OSError("discovery interrupted")

    coordinator = RoundCoordinator(fixture.repository, TIMING, JUDGE, interrupted, task_directory=source.parent)
    with pytest.raises(OSError):
        coordinator.tick(START, BEAT)
    seed = fixture.repository.files.read("control/schedule.json", Schedule).pending
    assert seed is not None and seed.specification == "first"
    source.write_text('{"specification":"second"}')
    resumed = RoundCoordinator(fixture.repository, TIMING, JUDGE, fixture.discovery, task_directory=source.parent)
    resumed.tick(START, BEAT)
    plan = fixture.repository.rounds.rounds()[0].plan
    assert plan.round_id == seed.round_id and plan.evaluation == seed.evaluation
    assert (
        fixture.repository.files.read_bytes(
            f"{request_for(plan, plan.cohort[0], 'factory').input_dir}/specification.md"
        )
        == b"first"
    )


@pytest.mark.parametrize(
    "content",
    [
        "{",
        '{"specification":" "}',
        '{"specification":"ok","mode":"fixture"}',
        '{"specification":"ok","model":"sonnet"}',
        '{"specification":"ok","specification":"dup"}',
        '{"specification":"ok","n":NaN}',
        '{"specification":"ok","app_type":"mobile_app"}',
    ],
)
def test_invalid_file_blocks_new_admission(tmp_path: Path, content: str) -> None:
    source = tmp_path / "task.json"
    source.write_text(content)
    (tmp_path / "data").mkdir()
    fixture = Fixture(ResultRepository(RoundRepository(tmp_path / "data")))
    coordinator = RoundCoordinator(fixture.repository, TIMING, JUDGE, fixture.discovery, task_directory=source.parent)
    with pytest.raises(ValueError):
        coordinator.tick(START, BEAT)
    assert not fixture.repository.rounds.rounds() and fixture.discoveries == 0
    source.write_text('{"specification":"repaired"}')
    coordinator.tick(START, BEAT)
    plan = fixture.repository.rounds.rounds()[0].plan
    assert plan.specification_sha256 == fixture.repository.rounds.rounds()[0].plan.tasks[0].specification_sha256


def test_scoring_fields_are_frozen_verbatim(tmp_path: Path) -> None:
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    (tmp_path / "data").mkdir()
    (tasks / "plain.json").write_text(json.dumps({"specification": "plain", "requirements": ["a", "b"]}))
    (tasks / "weighted.json").write_text(
        json.dumps({"specification": "weighted", "requirements": ["a", "b"], "weights": [3, 1]})
    )
    fixture = Fixture(ResultRepository(RoundRepository(tmp_path / "data")))
    coordinator = RoundCoordinator(fixture.repository, TIMING, JUDGE, fixture.discovery, task_directory=tasks)
    coordinator.tick(START, BEAT)
    plan = fixture.repository.rounds.rounds()[0].plan
    for member in plan.cohort:
        task = plan.task_for(member)
        assert task is not None
        assert task.evaluation.model_dump().get("weights") == ([3, 1] if task.filename == "weighted.json" else None)


def test_factories_never_see_how_they_are_scored(tmp_path: Path) -> None:
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    (tmp_path / "data").mkdir()
    goal = {"id": "runtime", "goal": "Find it.", "expected_fact": "14 hours", "topic_terms": ["TrailPro"]}
    scoring = {"requirements": ["Shows specs"], "check_weight": {"wayfinding-v1": 1}, "wayfinding_goals": [goal]}
    (tasks / "shop.json").write_text(json.dumps({"specification": "Build a shop.", **scoring}))
    fixture = Fixture(ResultRepository(RoundRepository(tmp_path / "data"), "review", JUDGE), count=1)
    files = fixture.repository.files

    def tick(now: datetime) -> None:
        # A fresh coordinator each time, as after a restart.
        coordinator = RoundCoordinator(fixture.repository, TIMING, JUDGE, fixture.discovery, task_directory=tasks)
        assert not coordinator.tick(now, BEAT).errors

    tick(START)
    plan = fixture.repository.rounds.rounds()[0].plan
    factory, judge = (request_for(plan, plan.cohort[0], kind) for kind in ("factory", "judge"))
    mounted = files.root / factory.input_dir
    assert files.read(f"control/requests/{factory.job_id}.json", JobRequest) == factory
    assert sorted(path.name for path in mounted.iterdir()) == ["specification.md", "task.json"]
    assert b"14 hours" not in b"".join(path.read_bytes() for path in mounted.iterdir())
    # Still hidden while the factory has not confirmed its stop, even once evaluation may start.
    tick(plan.deadlines.evaluation_start)
    assert not (mounted / "evaluation.json").exists()
    fixture.status(factory)
    tick(plan.deadlines.evaluation_start + timedelta(seconds=1))
    assert files.read(f"control/requests/{judge.job_id}.json", JobRequest) == judge
    policy = files.read(f"{judge.input_dir}/evaluation.json", EvaluationPolicy)
    assert policy == plan.tasks[0].evaluation and policy.model_dump()["wayfinding_goals"] == [goal]


def test_task_replacement_changes_only_next_round(tmp_path: Path) -> None:
    source = tmp_path / "task.json"
    source.write_text('{"specification":"first"}')
    fixture = Fixture(ResultRepository(RoundRepository(tmp_path)), count=0)
    coordinator = RoundCoordinator(fixture.repository, TIMING, JUDGE, fixture.discovery, task_directory=source.parent)
    coordinator.tick(START, BEAT)
    first = fixture.repository.rounds.rounds()[0].plan
    source.write_text('{"specification":"second"}')
    coordinator.tick(START + TIMING.interval, BEAT)
    second = fixture.repository.rounds.rounds()[-1].plan
    assert second.sequence == 2 and first.specification_sha256 != second.specification_sha256
    assert first.tasks[0].specification == "first"
    assert second.tasks[0].specification == "second"


@pytest.mark.parametrize("failure", [None, "factory", "judge"])
def test_every_task_runs_for_every_miner_and_scores_are_averaged(tmp_path: Path, failure: str | None) -> None:
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    (tmp_path / "data").mkdir()
    for name in ("alpha", "beta"):
        (tasks / f"{name}.json").write_text(json.dumps({"specification": name}))
    (tasks / "ignored.md").write_text("not a task")
    (tasks / ".pending.json").write_text("incomplete")
    fixture = Fixture(ResultRepository(RoundRepository(tmp_path / "data"), "review", JUDGE))
    coordinator = RoundCoordinator(fixture.repository, TIMING, JUDGE, fixture.discovery, task_directory=tasks)
    assert len(coordinator.tick(START, BEAT).jobs) == 4
    plan = fixture.repository.rounds.rounds()[0].plan
    assert [task.filename for task in plan.tasks] == ["alpha.json", "beta.json"]
    assert len({m.factory_job_id for m in plan.cohort}) == 4
    for member in plan.cohort:
        factory = request_for(plan, member, "factory")
        task = plan.task_for(member)
        assert task is not None
        assert (
            fixture.repository.files.read_bytes(f"{factory.input_dir}/specification.md") == task.specification.encode()
        )
        failed = failure == "factory" and member == plan.cohort[0]
        fixture.status(factory, code=1 if failed else 0)
    assert not coordinator.tick(START + timedelta(seconds=10), BEAT).errors
    assert not coordinator.tick(plan.deadlines.evaluation_start, BEAT).errors
    for member in plan.cohort:
        judge = request_for(plan, member, "judge")
        if failure == "factory" and member == plan.cohort[0]:
            continue
        fixture.status(judge, code=75 if failure == "judge" and member == plan.cohort[0] else 0)
        report_path = tmp_path / "data" / str(judge.report_dir) / "report.json"
        report = json.loads(report_path.read_text())
        report["score"] = 0.0 if member.task_id == plan.tasks[0].task_id else 1.0
        report_path.write_text(json.dumps(report))
    assert not coordinator.tick(plan.deadlines.evaluation_start + timedelta(seconds=5), BEAT).errors
    usable = fixture.repository.latest_usable_round()
    # A factory or judge failure on one task excludes only that miner from the round.
    assert usable is not None and len(usable[1]) == (2 if failure else 4)
    membership = Membership(1000, {Hotkey(m.miner_hotkey): m.uid for m in plan.cohort})
    weigher = Weigher(FileTaskResultStore(fixture.repository), lambda: membership)
    assert weigher.select()[2] == {
        hotkey: 0.5 for hotkey in membership.uids if not failure or hotkey != plan.cohort[0].miner_hotkey
    }


def test_task_set_and_execution_ids_survive_interrupted_publication(tmp_path: Path) -> None:
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    (tmp_path / "data").mkdir()
    for name in ("alpha", "beta"):
        (tasks / f"{name}.json").write_text(json.dumps({"specification": name}))
    fixture = Fixture(ResultRepository(RoundRepository(tmp_path / "data")))
    # Round publication starts with its pointer, which a read-only directory refuses.
    pointers = tmp_path / "data/control/rounds"
    pointers.mkdir(parents=True)
    pointers.chmod(0o500)
    coordinator = RoundCoordinator(fixture.repository, TIMING, JUDGE, fixture.discovery, task_directory=tasks)
    try:
        with pytest.raises(PermissionError):
            coordinator.tick(START, BEAT)
    finally:
        pointers.chmod(0o750)
    assert not any(pointers.iterdir())
    seed = fixture.repository.files.read("control/schedule.json", Schedule).pending
    assert seed is not None and seed.plan is not None
    (tasks / "alpha.json").unlink()
    (tasks / "beta.json").write_text("broken update")
    (tasks / "new.json").write_text('{"specification":"new"}')
    resumed = RoundCoordinator(fixture.repository, TIMING, JUDGE, fixture.discovery, task_directory=tasks)
    resumed.tick(START, BEAT)
    assert fixture.repository.rounds.rounds()[0].plan == seed.plan


def test_empty_directory_never_falls_back_to_environment_text(tmp_path: Path) -> None:
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    (tmp_path / "data").mkdir()
    fixture = Fixture(ResultRepository(RoundRepository(tmp_path / "data")))
    coordinator = RoundCoordinator(fixture.repository, TIMING, JUDGE, fixture.discovery, task_directory=tasks)
    with pytest.raises(ValueError, match="no JSON tasks"):
        coordinator.tick(START, BEAT)
    assert fixture.discoveries == 0


def test_non_file_entries_are_ignored_and_a_broken_task_is_logged_once(tmp_path: Path) -> None:
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    (tasks / "alpha.json").write_text(json.dumps({"specification": "alpha"}))
    (tasks / "nested.json").mkdir()
    (tasks / "beta.json").write_text("{half written")
    (tmp_path / "data").mkdir()
    fixture = Fixture(ResultRepository(RoundRepository(tmp_path / "data")))
    coordinator = RoundCoordinator(fixture.repository, TIMING, JUDGE, fixture.discovery, task_directory=tasks)
    with structlog.testing.capture_logs() as logs:
        for _ in range(3):
            with pytest.raises(ValueError):
                coordinator.tick(START, BEAT)
    assert sum(log["event"] == "task_directory_admission_blocked" for log in logs) == 1
    (tasks / "beta.json").write_text(json.dumps({"specification": "beta"}))
    coordinator.tick(START, BEAT)
    assert [task.filename for task in fixture.repository.rounds.rounds()[0].plan.tasks] == ["alpha.json", "beta.json"]


def _admit(tmp_path: Path, task: dict[str, object]) -> RoundPlan:
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    (tmp_path / "data").mkdir()
    (tasks / "task.json").write_text(json.dumps(task))
    fixture = Fixture(ResultRepository(RoundRepository(tmp_path / "data")))
    RoundCoordinator(fixture.repository, TIMING, JUDGE, fixture.discovery, task_directory=tasks).tick(START, BEAT)
    plan = fixture.repository.rounds.rounds()[0].plan
    return plan


def test_check_weight_is_frozen_as_written(tmp_path: Path) -> None:
    task: dict[str, object] = {
        "specification": "bakery",
        "requirements": ["a", "b"],
        "weights": [3, 2],
        "check_weight": {"task-requirements": 4, "visual-v1": 2},
    }
    dumped = _admit(tmp_path, task).tasks[0].evaluation.model_dump(mode="json")
    assert dumped["requirements"] == ["a", "b"]
    assert dumped["weights"] == [3, 2]
    assert dumped["check_weight"] == {"task-requirements": 4, "visual-v1": 2}


def test_a_task_without_checks_freezes_no_check_fields(tmp_path: Path) -> None:
    dumped = (
        _admit(tmp_path, {"specification": "cli", "requirements": ["a"]}).tasks[0].evaluation.model_dump(mode="json")
    )
    assert "check_weight" not in dumped


def test_app_type_reaches_the_factory_and_stays_out_of_the_scoring_policy(tmp_path: Path) -> None:
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    (tmp_path / "data").mkdir()
    scoring = {"requirements": ["Saves a booking"], "check_weight": {"visual-v1": 1}}
    app = {"specification": "Build a booking app.", "app_type": "full_stack_web_app", **scoring}
    (tasks / "app.json").write_text(json.dumps(app))
    (tasks / "cli.json").write_text(json.dumps({"specification": "Build a CLI."}))
    (tasks / "site.json").write_text(json.dumps({"specification": "Build a site.", "app_type": "static_website"}))
    fixture = Fixture(ResultRepository(RoundRepository(tmp_path / "data")), count=1)
    RoundCoordinator(fixture.repository, TIMING, JUDGE, fixture.discovery, task_directory=tasks).tick(START, BEAT)
    plan = fixture.repository.rounds.rounds()[0].plan
    frozen = {task.filename: task for task in plan.tasks}
    assert frozen["app.json"].app_type == "full_stack_web_app" and frozen["cli.json"].app_type is None
    assert frozen["site.json"].app_type == "static_website"
    assert "app_type" not in frozen["app.json"].evaluation.model_dump()
    for member in plan.cohort:
        task = plan.task_for(member)
        assert task is not None
        request = request_for(plan, member, "factory")
        manifest = json.loads(fixture.repository.files.read_bytes(f"{request.input_dir}/task.json"))
        assert manifest.get("app_type") == task.app_type
        # Records of other tasks stay byte-identical to those of earlier releases.
        assert ("app_type" in manifest) == (task.filename != "cli.json")
    stored = json.loads(fixture.repository.files.read_bytes(f"{plan.directory}/round.json"))["plan"]["tasks"]
    assert ["app_type" in task for task in stored] == [True, False, True]
