"""Protocol boundaries and Linux publication/recovery checks; no Docker proof is claimed here."""

import json
import os
import stat
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from math import fsum
from pathlib import Path
from typing import Literal
from uuid import uuid4

import pytest
from prometheus_client import REGISTRY
from pydantic import ValidationError

from validator.record_files import RecordConflictError, RecordFiles, RecordFormatError, decode_record, encode_record
from validator.records import (
    POINTS,
    AcceptedResult,
    CategoryScore,
    CriterionVerdict,
    EvaluationPolicy,
    InputManifest,
    JobIdentity,
    JobRequest,
    JobStatus,
    JudgeReport,
    Record,
    ReviewEvidence,
    RoundPlan,
    RoundRecord,
    StopRequest,
    request_for,
)
from validator.round_repository import RoundRepository

FIXTURES = Path(__file__).resolve().parents[2] / "spec/fixtures/protocol-v1"


@pytest.fixture
def plan() -> RoundPlan:
    return decode_record((FIXTURES / "round.json").read_bytes(), RoundRecord).plan


@pytest.fixture
def repository(tmp_path: Path, plan: RoundPlan) -> RoundRepository:
    repo = RoundRepository(tmp_path)
    repo.prepare_round(plan, (FIXTURES / "specification.md").read_text())
    return repo


@pytest.mark.parametrize(
    ("name", "model"),
    [
        ("round", RoundRecord),
        ("factory-request", JobRequest),
        ("judge-request", JobRequest),
        ("input-manifest", InputManifest),
        ("stop", StopRequest),
        ("status", JobStatus),
        ("report", JudgeReport),
        ("accepted", AcceptedResult),
    ],
)
def test_valid_fixtures_round_trip(name: str, model: type[Record]) -> None:
    parsed = decode_record((FIXTURES / f"{name}.json").read_bytes(), model)
    assert decode_record(encode_record(parsed), model) == parsed


@pytest.mark.parametrize("fixture", sorted(FIXTURES.glob("invalid-request-*.json")), ids=lambda p: p.stem)
def test_invalid_request_fixtures(fixture: Path) -> None:
    with pytest.raises(ValidationError):
        decode_record(fixture.read_bytes(), JobRequest)


def test_round_identity_is_not_a_timestamp(plan: RoundPlan) -> None:
    fields = plan.model_dump(exclude={"round_id"})
    rounds = [RoundPlan.model_validate(fields) for _ in range(64)]
    assert len({r.round_id for r in rounds}) == 64
    assert len({r.directory for r in rounds}) == 64
    assert all(r.deadlines.start == plan.deadlines.start for r in rounds)
    assert plan.deadlines.generation_end - plan.deadlines.start == timedelta(minutes=60)
    assert plan.deadlines.evaluation_start - plan.deadlines.generation_end == timedelta(minutes=5)
    assert plan.deadlines.round_end - plan.deadlines.evaluation_start == timedelta(minutes=55)
    assert plan.deadlines.round_end - plan.deadlines.judge_end == timedelta(minutes=5)


def test_inputs_precede_publication_and_survive_restart(repository: RoundRepository, plan: RoundPlan) -> None:
    request = request_for(plan, plan.cohort[0], "factory")
    repository.publish_request(plan, request)
    repository.publish_request(plan, request)
    assert repository.requests() == (request,)
    assert repository.files.read(f"{request.input_dir}/task.json", InputManifest).factory_job_id == request.job_id
    output = repository.files.root / request.output_dir / "main.py"
    output.write_text("persisted output")
    resumed = RoundRepository(repository.files.root)
    assert resumed.rounds() == (RoundRecord(plan=plan),)
    resumed.prepare_round(plan, (FIXTURES / "specification.md").read_text())
    assert output.read_text() == "persisted output"
    assert resumed.status(request) is None
    assert resumed.requests()[0].projection_id == request.projection_id


def test_changed_or_incomplete_inputs_never_publish(repository: RoundRepository, plan: RoundPlan) -> None:
    request = request_for(plan, plan.cohort[0], "factory")
    specification = repository.files.root / request.input_dir / "specification.md"
    specification.write_text("incomplete")
    with pytest.raises(RecordConflictError, match="specification"):
        repository.publish_request(plan, request)
    specification.unlink()
    with pytest.raises(FileNotFoundError):
        repository.publish_request(plan, request)
    assert repository.requests() == ()


def test_round_and_job_conflicts(repository: RoundRepository, plan: RoundPlan) -> None:
    spec = (FIXTURES / "specification.md").read_text()
    request = request_for(plan, plan.cohort[0], "factory")
    repository.publish_request(plan, request)
    altered = request.model_copy(update={"image": plan.judge_image})
    with pytest.raises(RecordConflictError):
        repository.publish_request(plan, altered)
    with pytest.raises(RecordConflictError):
        repository.prepare_round(plan.model_copy(update={"sequence": 2}), spec)
    with pytest.raises(RecordConflictError):
        repository.save_round(RoundRecord(plan=plan.model_copy(update={"judge_image": request.image})))


@pytest.mark.parametrize("path", ["../escape", "/tmp/escape", "a/../../escape", "a//b", "a/./b", "a\\b", "a/", ""])
def test_paths_reject_escape(tmp_path: Path, path: str) -> None:
    files = RecordFiles(tmp_path)
    with pytest.raises(ValidationError):
        files.write_bytes(path, b"{}", immutable=True)
    with pytest.raises(ValidationError):
        files.read_bytes(path)


def test_symlinks_cannot_escape_reads_or_writes(tmp_path: Path) -> None:
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    victim = outside / "data.json"
    victim.write_bytes(b"original")
    files = RecordFiles(root)
    (root / "linked").symlink_to(outside, target_is_directory=True)
    (root / "file.json").symlink_to(victim)
    for path in ("linked/data.json", "file.json"):
        with pytest.raises(OSError):
            files.read_bytes(path)
        with pytest.raises((OSError, RecordFormatError)):
            files.write_bytes(path, b"changed", immutable=False)
        with pytest.raises(OSError):
            files.write_bytes(path, b"changed", immutable=True)
    with pytest.raises(OSError):
        RecordFiles(root / "linked")
    assert victim.read_bytes() == b"original"


def test_nonregular_files_fail_without_blocking(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "fifo")
    with pytest.raises(RecordFormatError, match="regular"):
        RecordFiles(tmp_path).read_bytes("fifo")


def test_temporary_and_partial_records(repository: RoundRepository, plan: RoundPlan) -> None:
    request = request_for(plan, plan.cohort[0], "factory")
    directory = repository.files.root / "control/requests"
    (directory / f".{request.job_id}.json.staging.tmp").write_text('{"protocol_version":')
    assert repository.requests() == ()
    committed = directory / f"{request.job_id}.json"
    committed.write_text('{"protocol_version":')
    with pytest.raises(RecordFormatError):
        repository.requests()
    committed.write_bytes(
        encode_record(
            request.model_copy(
                update={"job_id": uuid4(), "kind": "judge", "contract": "judge-v1", "report_dir": "reports/judge"}
            )
        )
    )
    with pytest.raises(RecordFormatError, match="filename"):
        repository.requests()


def test_concurrent_immutable_publication_across_repository_instances(tmp_path: Path, plan: RoundPlan) -> None:
    def publish(index: int) -> bool:
        try:
            RecordFiles(tmp_path).publish("round.json", RoundRecord(plan=plan.model_copy(update={"sequence": index})))
        except RecordConflictError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(publish, range(16))) == 1
    winner = RecordFiles(tmp_path).read("round.json", RoundRecord)
    RecordFiles(tmp_path).publish("round.json", winner)
    assert list(tmp_path.iterdir()) == [tmp_path / "round.json"]


def test_atomic_replacement_never_exposes_partial_json(tmp_path: Path, plan: RoundPlan) -> None:
    writer = RecordFiles(tmp_path)
    reader = RecordFiles(tmp_path)
    writer.publish("round.json", RoundRecord(plan=plan))

    def write() -> None:
        for _ in range(40):
            writer.replace("round.json", RoundRecord(plan=plan))

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(write)
        while not pending.done():
            assert reader.read("round.json", RoundRecord).plan == plan
        pending.result()


def test_failed_fsync_never_reports_success(tmp_path: Path, plan: RoundPlan) -> None:
    def fail_file(fd: int) -> None:
        if stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("injected file fsync failure")
        os.fsync(fd)

    with pytest.raises(OSError, match="injected"):
        RecordFiles(tmp_path, fsync=fail_file).publish("round.json", RoundRecord(plan=plan))
    assert not (tmp_path / "round.json").exists()

    def fail_after_publish(fd: int) -> None:
        if (tmp_path / "round.json").exists() and stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError("injected directory fsync failure")
        os.fsync(fd)

    with pytest.raises(OSError, match="injected"):
        RecordFiles(tmp_path, fsync=fail_after_publish).publish("round.json", RoundRecord(plan=plan))
    files = RecordFiles(tmp_path)
    assert files.read("round.json", RoundRecord).plan == plan
    files.publish("round.json", RoundRecord(plan=plan))
    assert REGISTRY.get_sample_value(
        "factory_horde_record_operations_total", {"operation": "publish", "outcome": "error"}
    )
    assert REGISTRY.get_sample_value("factory_horde_record_operation_seconds_count", {"operation": "publish"})


def test_status_identity_and_stop_intent(repository: RoundRepository, plan: RoundPlan) -> None:
    request = request_for(plan, plan.cohort[0], "judge")
    repository.publish_request(plan, request)
    stop = decode_record((FIXTURES / "stop.json").read_bytes(), StopRequest)
    repository.publish_stop(request, stop)
    repository.publish_stop(request, stop)
    with pytest.raises(RecordConflictError):
        repository.publish_stop(request, stop.model_copy(update={"reason": "operator"}))
    status = decode_record((FIXTURES / "status.json").read_bytes(), JobStatus)
    repository.files.replace(f"control/statuses/{request.job_id}.json", status)
    assert repository.status(request) == status
    assert status.confirmed_stopped and status.application_succeeded
    wrong = status.model_copy(update={"round_id": uuid4()})
    repository.files.replace(f"control/statuses/{request.job_id}.json", wrong)
    with pytest.raises(RecordFormatError, match="attribution"):
        repository.status(request)


@pytest.mark.parametrize(
    ("changes", "stopped", "succeeded"),
    [
        (
            {
                "state": "failed",
                "execution": "unresolved",
                "startup_forbidden": False,
                "exit_code": None,
                "finished_at": None,
                "reason": "Docker unavailable",
            },
            False,
            False,
        ),
        ({"state": "failed", "exit_code": 7, "reason": "nonzero exit"}, True, False),
        ({"state": "failed", "exit_code": 137, "forced": True, "reason": "forced stop"}, True, False),
        (
            {
                "state": "cancelled",
                "execution": "never_started",
                "started_at": None,
                "finished_at": None,
                "exit_code": None,
                "reason": "cancelled before start",
            },
            True,
            False,
        ),
    ],
)
def test_failure_safety_is_separate_from_success(changes: dict[str, object], stopped: bool, succeeded: bool) -> None:
    original = decode_record((FIXTURES / "status.json").read_bytes(), JobStatus)
    status = JobStatus.model_validate(original.model_dump() | changes)
    assert status.confirmed_stopped is stopped
    assert status.application_succeeded is succeeded


def test_terminal_label_without_evidence_rejected() -> None:
    status = decode_record((FIXTURES / "status.json").read_bytes(), JobStatus)
    with pytest.raises(ValidationError):
        JobStatus.model_validate(status.model_dump() | {"execution": "unresolved"})
    with pytest.raises(ValidationError):
        JobStatus.model_validate(status.model_dump() | {"startup_forbidden": False})


def test_reports_and_results_keep_original_identity(repository: RoundRepository, plan: RoundPlan) -> None:
    request = request_for(plan, plan.cohort[0], "judge")
    report_path = f"{request.report_dir}/report.json"
    repository.files.write_bytes(report_path, (FIXTURES / "mismatched-report.json").read_bytes(), immutable=True)
    with pytest.raises(RecordFormatError):
        repository.report(request)
    accepted = decode_record((FIXTURES / "accepted.json").read_bytes(), AcceptedResult)
    assert accepted.score == 0
    assert accepted.result_id == request.projection_id
    with pytest.raises(ValidationError):
        AcceptedResult.model_validate(accepted.model_dump() | {"result_id": uuid4()})


@pytest.mark.parametrize("score", [float("nan"), float("inf"), -float("inf"), -0.1, 1.1])
def test_invalid_score(score: float) -> None:
    report = decode_record((FIXTURES / "report.json").read_bytes(), JudgeReport)
    with pytest.raises(ValidationError):
        JudgeReport.model_validate(report.model_dump() | {"score": score})


def test_strict_version_and_ambiguous_json() -> None:
    request = (FIXTURES / "factory-request.json").read_bytes()
    with pytest.raises(RecordFormatError, match="duplicate"):
        decode_record(
            request.replace(b'"protocol_version": 1', b'"protocol_version": 1, "protocol_version": 1'), JobRequest
        )
    with pytest.raises(ValidationError):
        decode_record(request.replace(b'"protocol_version": 1', b'"protocol_version": true'), JobRequest)
    report = (FIXTURES / "report.json").read_bytes().replace(b'"score": 0.0', b'"score": NaN')
    with pytest.raises(RecordFormatError, match="non-finite"):
        decode_record(report, JudgeReport)


def test_weighted_policy_and_review_arithmetic(plan: RoundPlan) -> None:
    policy = EvaluationPolicy(mode="review", requirements=("Add", "Remove"), weights=(3, 1))
    assert policy.model_dump(mode="json")["weights"] == [3, 1]
    assert "weights" not in EvaluationPolicy(mode="review", requirements=("Add",)).model_dump(mode="json")
    for weights in ((1,), (0, 1), (1, 1001)):
        with pytest.raises(ValidationError):
            EvaluationPolicy(mode="review", requirements=("Add", "Remove"), weights=weights)
    verdicts = (
        CriterionVerdict(id=1, requirement="Add", verdict="met", reason="ok"),
        CriterionVerdict(id=2, requirement="Remove", verdict="unmet", reason="no"),
    )
    identity = request_for(plan, plan.cohort[0], "judge").model_dump(include=set(JobIdentity.model_fields))
    evidence = ReviewEvidence(**identity, model="claude-test-1", score=0.75, requirements=verdicts)
    assert evidence.matches(policy, 0.75, None)
    assert not evidence.matches(EvaluationPolicy(mode="review", requirements=("Add", "Remove")), 0.75, None)
    staged = EvaluationPolicy(
        mode="review", requirements=("Add",), checks=("visual-v1",), category_weights={"functional": 2}
    )
    assert staged.model_dump(mode="json")["checks"] == ["visual-v1"]
    for bad in ({"checks": ()}, {"checks": ("a", "a")}, {"category_weights": {"x": 0}}, {"checks": ("A",)}):
        with pytest.raises(ValidationError):
            EvaluationPolicy.model_validate({"mode": "review", "requirements": ("Add",), **bad})


def _verdict(index: int, requirement: str, verdict: Verdict) -> CriterionVerdict:
    return CriterionVerdict(id=index, requirement=requirement, verdict=verdict, reason="seen")


def test_category_review_arithmetic(plan: RoundPlan) -> None:
    policy = EvaluationPolicy(
        mode="review",
        requirements=("Add", "Remove"),
        weights=(3, 1),
        checks=("visual-v1",),
        category_weights={"functional": 2},
    )
    requirements = (_verdict(1, "Add", "met"), _verdict(2, "Remove", "unmet"), _verdict(3, "Renders", "partial"))
    categories = (
        CategoryScore(name="functional", check=None, weight=2, requirements=(1, 2), score=0.75),
        CategoryScore(name="render", check="visual-v1", weight=1, requirements=(3,), score=0.5),
    )
    score = (2 * 0.75 + 0.5) / 3
    identity = request_for(plan, plan.cohort[0], "judge").model_dump(include=set(JobIdentity.model_fields))
    evidence = ReviewEvidence(
        **identity, model="claude-test-1", score=score, requirements=requirements, categories=categories
    )
    reported = {"functional": 0.75, "render": 0.5}
    assert evidence.matches(policy, score, reported)
    assert not evidence.matches(policy, score, {**reported, "render": 1.0})
    assert not evidence.matches(policy.model_copy(update={"category_weights": None}), score, reported)
    assert not evidence.matches(policy.model_copy(update={"category_weights": {"imagery": 2}}), score, reported)
    assert not evidence.matches(policy.model_copy(update={"checks": None}), score, reported)
    assert not evidence.matches(policy.model_copy(update={"requirements": ("Add", "Delete")}), score, reported)
    wrong = categories[0].model_copy(update={"score": 1.0})
    assert not evidence.model_copy(update={"categories": (wrong, categories[1])}).matches(policy, score, reported)
    # A review without categories is the flat rule of a judge from before categories, for older policies only.
    flat = ReviewEvidence(**identity, model="claude-test-1", score=0.75, requirements=requirements[:2])
    legacy = EvaluationPolicy(mode="review", requirements=("Add", "Remove"), weights=(3, 1))
    assert flat.matches(legacy, 0.75, None)
    assert not flat.matches(policy, 0.75, None)
    assert not flat.matches(legacy.model_copy(update={"checks": ("visual-v1",)}), 0.75, None)
    assert not flat.matches(legacy.model_copy(update={"category_weights": {"functional": 2}}), 0.75, None)
    assert not flat.matches(legacy, 0.75, {"functional": 0.75})


type Verdict = Literal["met", "partial", "unmet"]
type Group = tuple[str, str | None, tuple[int, ...]]
type Case = tuple[ReviewEvidence, EvaluationPolicy, float, dict[str, float] | None]

VERDICTS: tuple[Verdict, ...] = ("met", "unmet", "partial", "met")
GROUPS: tuple[Group, ...] = (
    ("functional", None, (1, 2)),
    ("render", "visual-v1", (3,)),
    ("secure", "security-v1", (4,)),
)
TWO_CHECKS = EvaluationPolicy(
    mode="review",
    requirements=("Add", "Remove"),
    weights=(3, 1),
    checks=("visual-v1", "security-v1"),
    category_weights={"functional": 2},
)


def _case(
    identity: dict[str, object],
    policy: EvaluationPolicy = TWO_CHECKS,
    groups: Sequence[Group] = GROUPS,
    verdicts: Sequence[Verdict] = VERDICTS,
    changed: Mapping[str, Mapping[str, object]] | None = None,
) -> Case:
    """A review whose arithmetic holds after `changed`, so each case breaks exactly one rule."""
    points = [POINTS[verdict] for verdict in verdicts]
    chosen = policy.category_weights or {}
    categories: list[CategoryScore] = []
    for position, (name, check, ids) in enumerate(groups):
        used = (policy.weights if position == 0 else None) or (1,) * len(ids)
        value = fsum(w * points[i - 1] for w, i in zip(used, ids, strict=True)) / sum(used)
        category = CategoryScore(name=name, check=check, weight=chosen.get(name, 1), requirements=ids, score=value)
        categories.append(category.model_copy(update=(changed or {}).get(name, {})))
    total = fsum(c.weight * c.score for c in categories) / sum(c.weight for c in categories)
    texts = (*policy.requirements, *(f"Check {i}" for i in range(len(policy.requirements) + 1, len(verdicts) + 1)))
    verdict_items = tuple(_verdict(i, text, v) for i, (text, v) in enumerate(zip(texts, verdicts, strict=True), 1))
    evidence = ReviewEvidence.model_validate(
        identity
        | {"model": "claude-test-1", "score": total, "requirements": verdict_items, "categories": tuple(categories)}
    )
    return evidence, policy, total, {c.name: c.score for c in categories}


def test_category_review_rejects_each_broken_rule(plan: RoundPlan) -> None:
    identity = request_for(plan, plan.cohort[0], "judge").model_dump(include=set(JobIdentity.model_fields))
    evidence, policy, score, reported = _case(identity)
    assert reported is not None and evidence.matches(policy, score, reported)
    renumbered = (*evidence.requirements[:3], evidence.requirements[3].model_copy(update={"id": 5}))
    reordered = ("security-v1", "visual-v1")
    cases: dict[str, Case] = {
        "verdict ids": (evidence.model_copy(update={"requirements": renumbered}), policy, score, reported),
        "functional first": _case(
            identity,
            policy.model_copy(update={"category_weights": {"core": 2}}),
            (("core", None, (1, 2)), *GROUPS[1:]),
        ),
        "functional has no check": _case(identity, groups=(("functional", "visual-v1", (1, 2)), *GROUPS[1:])),
        "functional ids": _case(
            identity,
            policy.model_copy(update={"weights": None}),
            (("functional", None, (1,)), ("render", "visual-v1", (2, 3)), GROUPS[2]),
        ),
        "written requirements": (
            evidence,
            policy.model_copy(update={"requirements": ("Add", "Delete")}),
            score,
            reported,
        ),
        "check order": (evidence, policy.model_copy(update={"checks": reordered}), score, reported),
        "check without category": _case(identity, groups=GROUPS[:2], verdicts=VERDICTS[:3]),
        "later category without check": _case(identity, groups=(*GROUPS[:2], ("secure", None, (4,)))),
        "unique names": _case(identity, groups=(*GROUPS[:2], ("render", "security-v1", (4,)))),
        "weighted names exist": (
            evidence,
            policy.model_copy(update={"category_weights": {"functional": 2, "imagery": 3}}),
            score,
            reported,
        ),
        "ids once": _case(identity, groups=(*GROUPS[:2], ("secure", "security-v1", (3,))), verdicts=VERDICTS[:3]),
        "ids complete": _case(identity, policy.model_copy(update={"checks": ("visual-v1",)}), GROUPS[:2]),
        "ids in order": _case(
            identity, groups=(GROUPS[0], ("render", "visual-v1", (4,)), ("secure", "security-v1", (3,)))
        ),
        "category weight": _case(identity, changed={"render": {"weight": 2}}),
        "category score": _case(identity, changed={"functional": {"score": 1.0}}),
        "overall score": (evidence.model_copy(update={"score": score / 2}), policy, score / 2, reported),
        "report score": (evidence, policy, score / 2, reported),
        "review score": (evidence.model_copy(update={"score": score / 2}), policy, score, reported),
        "reported categories": (evidence, policy, score, {**reported, "secure": 0.5}),
        "categories reported": (evidence, policy, score, None),
    }
    accepted = [name for name, (review, frozen, value, named) in cases.items() if review.matches(frozen, value, named)]
    assert accepted == []


def test_report_categories_fixture_decodes() -> None:
    report = decode_record((FIXTURES / "report-categories.json").read_bytes(), JudgeReport)
    assert report.categories == {"functional": 0.75, "render": 1.0, "layout": 0.5, "finish": 1.0, "imagery": 1.0}
    failed = report.model_dump(mode="json") | {"score": None, "failure": "Review unavailable: x"}
    with pytest.raises(ValidationError):
        JudgeReport.model_validate(failed)
    for name, model in (("report", JudgeReport), ("accepted", AcceptedResult)):
        raw = (FIXTURES / f"{name}.json").read_bytes()
        canonical = json.dumps(json.loads(raw), sort_keys=True, separators=(",", ":")) + "\n"
        assert encode_record(decode_record(raw, model)) == canonical.encode(), name
