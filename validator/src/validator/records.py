"""Version-one shared-file records; the host executor consumes their JSON with the stdlib."""

import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from math import fsum
from typing import Annotated, Literal, Self
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from pydantic import (
    UUID4,
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)


def _relative_path(value: str) -> str:
    if "\\" in value or any(ord(c) < 32 for c in value) or any(p in ("", ".", "..") for p in value.split("/")):
        raise ValueError("expected a nonempty relative POSIX path without traversal")
    return value


def _utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


type RelativePath = Annotated[str, AfterValidator(_relative_path)]
type UtcTime = Annotated[AwareDatetime, AfterValidator(_utc)]
type MinerHotkey = Annotated[str, StringConstraints(pattern=r"^[1-9A-HJ-NP-Za-km-z]{48}$")]
type Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
type BlockHash = Annotated[str, StringConstraints(pattern=r"^0x[0-9a-f]{64}$")]
type ImageReference = Annotated[
    str,
    StringConstraints(
        pattern=r"^ghcr\.io/[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)+@sha256:[0-9a-f]{64}\z",
        max_length=1024,
    ),
]
type JobKind = Literal["factory", "judge"]
type JudgeMode = Literal["review", "fixture"]
type Criterion = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
type JudgeModel = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:\[\]-]{0,127}$")]
type Score = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
type Weight = Annotated[int, Field(strict=True, ge=1, le=1000)]
# Check and category names: lowercase words joined by hyphens, such as visual-v1 or functional.
type Name = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")]
type NonnegativeInt = Annotated[int, Field(ge=0)]


# Points of each verdict in a review's score.
POINTS = {"met": 1.0, "partial": 0.5, "unmet": 0.0}


class Record(BaseModel):
    """Strict, immutable in-memory representation with explicit wire version."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, revalidate_instances="always")
    protocol_version: Literal[1] = 1

    @field_validator("protocol_version", mode="before")
    @classmethod
    def _integer_version(cls, value: object) -> int:
        if type(value) is not int:
            raise ValueError("protocol version must be an integer")
        return value


class Deadlines(Record):
    """Absolute wall-clock boundaries, independent of chain epochs."""

    start: UtcTime
    generation_end: UtcTime
    evaluation_start: UtcTime
    judge_end: UtcTime
    round_end: UtcTime

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if not self.start < self.generation_end < self.evaluation_start < self.judge_end < self.round_end:
            raise ValueError("stage deadlines must be strictly increasing")
        return self

    @classmethod
    def defaults(cls, start: datetime) -> Self:
        """Build the 60/5/55-minute schedule with a final five-minute stop reserve."""
        return cls(
            start=start,
            generation_end=start + timedelta(minutes=60),
            evaluation_start=start + timedelta(minutes=65),
            judge_end=start + timedelta(minutes=115),
            round_end=start + timedelta(minutes=120),
        )


class CohortMember(Record):
    """Frozen attribution and both execution IDs, reserved before publication."""

    miner_hotkey: MinerHotkey
    uid: NonnegativeInt
    image: ImageReference
    factory_job_id: UUID4 = Field(default_factory=uuid4)
    judge_job_id: UUID4 = Field(default_factory=uuid4)
    task_id: Sha256 | None = Field(default=None, exclude_if=lambda v: v is None)


class EvaluationPolicy(Record):
    """Operator-selected scoring mode and ordered criteria shared by the whole round."""

    mode: JudgeMode
    requirements: Annotated[tuple[Criterion, ...], Field(min_length=1)]
    # Frozen at admission so every evaluation in a round uses the same grader; absent in older rounds.
    model: JudgeModel | None = Field(default=None, exclude_if=lambda v: v is None)
    # Optional per-requirement weights; absent means equal weighting.
    weights: tuple[Weight, ...] | None = Field(default=None, exclude_if=lambda v: v is None)
    # The judge's checks, in order; the judge adds their criteria and categories. Absent in older rounds.
    checks: Annotated[tuple[Name, ...], Field(min_length=1)] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    # Weight of each category in the score; categories it does not name weigh 1. Absent in older rounds.
    category_weights: dict[Name, Weight] | None = Field(default=None, exclude_if=lambda v: v is None)

    @field_validator("requirements")
    @classmethod
    def _unique_requirements(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("Evaluation requirements must be unique")
        return value

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.weights is not None and len(self.weights) != len(self.requirements):
            raise ValueError("Evaluation weights must match the requirements")
        if self.checks is not None and len(set(self.checks)) != len(self.checks):
            raise ValueError("Evaluation checks must be distinct")
        return self


class FrozenTask(Record):
    """One discovered task, frozen with its source filename and scoring criteria."""

    task_id: Sha256
    filename: str
    specification: Annotated[str, Field(min_length=1)]
    evaluation: EvaluationPolicy

    @property
    def specification_sha256(self) -> str:
        """Hash the exact text supplied to factories and judges."""
        return sha256(self.specification.encode()).hexdigest()


class RoundPlan(Record):
    """Immutable portion of a round; timestamps alone never determine identity."""

    round_id: UUID4 = Field(default_factory=uuid4)
    sequence: NonnegativeInt
    deadlines: Deadlines
    discovery_block: NonnegativeInt
    discovery_block_hash: BlockHash
    membership_snapshot: Literal["commitment_block", "separate_reads"]
    cohort: tuple[CohortMember, ...]
    judge_image: ImageReference
    platform: Literal["linux/amd64"] = "linux/amd64"
    stop_grace_seconds: Annotated[int, Field(ge=0, le=60)] = 60
    specification_sha256: Sha256
    evaluation: EvaluationPolicy | None = Field(default=None, exclude_if=lambda v: v is None)
    tasks: tuple[FrozenTask, ...] = Field(default=(), exclude_if=lambda v: not v)

    @model_validator(mode="after")
    def _unique_membership(self) -> Self:
        hotkeys = [(m.miner_hotkey, m.task_id) for m in self.cohort]
        uids = [(m.uid, m.task_id) for m in self.cohort]
        jobs = [job for m in self.cohort for job in (m.factory_job_id, m.judge_job_id)]
        if len(set(hotkeys)) != len(hotkeys) or len(set(uids)) != len(uids) or len(set(jobs)) != len(jobs):
            raise ValueError("cohort identities, UIDs and job IDs must be unique")
        task_ids = {task.task_id for task in self.tasks}
        if len(task_ids) != len(self.tasks) or len({task.filename for task in self.tasks}) != len(self.tasks):
            raise ValueError("task identities and filenames must be unique")
        if any(m.task_id not in (task_ids or {None}) for m in self.cohort):
            raise ValueError("cohort execution refers to an unknown task")
        for hotkey in {m.miner_hotkey for m in self.cohort}:
            members = [m for m in self.cohort if m.miner_hotkey == hotkey]
            if {m.task_id for m in members} != (task_ids or {None}):
                raise ValueError("every miner must have an execution for every task")
            if len({(m.uid, m.image) for m in members}) != 1:
                raise ValueError("miner identity and image must agree across tasks")
        if self.tasks and (
            self.specification_sha256 != self.tasks[0].specification_sha256
            or self.evaluation != self.tasks[0].evaluation
        ):
            raise ValueError("primary task differs from the round compatibility fields")
        return self

    def task_for(self, member: CohortMember) -> FrozenTask | None:
        """Return task-specific inputs, or None for a legacy single-task round."""
        return next((task for task in self.tasks if task.task_id == member.task_id), None)

    @property
    def directory(self) -> str:
        """Canonical UTC location shared by host and validator mount roots."""
        start = self.deadlines.start
        return f"rounds/{start:%Y-%m-%d}/round-{self.sequence}-{start:%H-%M-%S}-{self.round_id}"


class RoundRecord(Record):
    """Persisted stage and unresolved execution, separate from usable scores."""

    plan: RoundPlan
    stage: Literal["generation", "stopping", "evaluation", "complete"] = "generation"
    unresolved_jobs: tuple[UUID4, ...] = ()
    completed_at: UtcTime | None = None

    @model_validator(mode="after")
    def _consistent_stage(self) -> Self:
        if (self.stage == "complete") != (self.completed_at is not None):
            raise ValueError("only a completed round has a completion time")
        jobs = {job for m in self.plan.cohort for job in (m.factory_job_id, m.judge_job_id)}
        if len(set(self.unresolved_jobs)) != len(self.unresolved_jobs) or not set(self.unresolved_jobs) <= jobs:
            raise ValueError("unresolved jobs must be distinct members of the frozen cohort")
        return self


class RoundLocation(Record):
    """Immutable discovery pointer, preventing reuse of a round ID at another date/path."""

    round_id: UUID4
    directory: RelativePath


class InputManifest(Record):
    """Read-only task.json available to factory and judge at /input/task.json."""

    round_id: UUID4
    miner_hotkey: MinerHotkey
    factory_job_id: UUID4
    judge_job_id: UUID4
    specification_sha256: Sha256


class JobIdentity(Record):
    """Common correlation fields; linkage is checked against a persisted request."""

    round_id: UUID4
    job_id: UUID4
    miner_hotkey: MinerHotkey
    kind: JobKind
    factory_job_id: UUID4

    @model_validator(mode="after")
    def _distinct_executions(self) -> Self:
        if (self.kind == "factory") != (self.job_id == self.factory_job_id):
            raise ValueError("factory identity must match itself; judge identity must differ")
        return self

    def same_job(self, other: JobIdentity) -> bool:
        """Compare all business attribution fields, ignoring observation metadata."""
        return all(
            a == b
            for a, b in zip(
                (self.round_id, self.job_id, self.miner_hotkey, self.kind, self.factory_job_id),
                (other.round_id, other.job_id, other.miner_hotkey, other.kind, other.factory_job_id),
                strict=True,
            )
        )

    @property
    def projection_id(self) -> UUID:
        """Stable Nexus result identity across new runtime contexts and timestamps."""
        return uuid5(NAMESPACE_URL, f"factory-horde:v1:{self.kind}:{self.job_id}")


type SkipReason = Literal[
    "factory_failed", "factory_late", "missing_output", "invalid_output", "evaluation_expired", "factory_not_started"
]


class SkippedEvaluation(JobIdentity):
    """A judge was never authorized; the reason determines eligibility for review weights."""

    reason: SkipReason
    observed_at: UtcTime


class JobRequest(JobIdentity):
    """Immutable authorization with fixed mounts/commands, never arbitrary Docker args."""

    image: ImageReference
    platform: Literal["linux/amd64"]
    contract: Literal["factory-v1", "judge-v1"]
    input_dir: RelativePath
    output_dir: RelativePath
    report_dir: RelativePath | None
    created_at: UtcTime
    deadline: UtcTime
    stop_grace_seconds: Annotated[int, Field(ge=0, le=60)]

    @model_validator(mode="after")
    def _valid_contract(self) -> Self:
        if self.contract != f"{self.kind}-v1" or (self.report_dir is not None) != (self.kind == "judge"):
            raise ValueError("command/mount contract does not match job kind")
        if self.created_at >= self.deadline:
            raise ValueError("request must be created before its execution deadline")
        paths = [self.input_dir, self.output_dir, *([self.report_dir] if self.report_dir else [])]
        if any(a == b or a.startswith(b + "/") for i, a in enumerate(paths) for j, b in enumerate(paths) if i != j):
            raise ValueError("job mounts must be disjoint")
        return self

    @property
    def container_name(self) -> str:
        """Deterministic Docker identity; no timestamps or hotkeys enter the name."""
        return f"factory-horde-{self.job_id}"


class StopRequest(JobIdentity):
    """Permanent cancellation of future startup, retained after terminal confirmation."""

    requested_at: UtcTime
    reason: Literal["deadline", "operator", "recovery"]


class JobStatus(JobIdentity):
    """Executor observation, separating application result from execution safety."""

    state: Literal["pending", "preparing", "running", "stopping", "finished", "failed", "cancelled"]
    observed_at: UtcTime
    execution: Literal["unresolved", "running", "exited", "never_started"]
    startup_forbidden: bool
    container_id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")] | None = None
    container_name: str | None = None
    started_at: UtcTime | None = None
    finished_at: UtcTime | None = None
    exit_code: int | None = None
    forced: bool = False
    oom_killed: bool = False
    reason: Annotated[str, StringConstraints(min_length=1, max_length=512)] | None = None

    @model_validator(mode="after")
    def _consistent_evidence(self) -> Self:
        if (self.container_id is None) != (self.container_name is None):
            raise ValueError("Docker ID and name must appear together")
        if self.container_name is not None and self.container_name != f"factory-horde-{self.job_id}":
            raise ValueError("container name does not match job identity")
        if self.execution in ("running", "exited") and self.container_id is None:
            raise ValueError("running/exited evidence needs Docker identity")
        if self.execution == "exited" and (self.exit_code is None or self.finished_at is None):
            raise ValueError("exited evidence needs finish time and exit code")
        if self.execution != "exited" and (
            self.exit_code is not None or self.finished_at is not None or self.forced or self.oom_killed
        ):
            raise ValueError("process outcome requires inspected exit evidence")
        if self.execution == "never_started" and (self.started_at is not None or self.exit_code is not None):
            raise ValueError("never-started evidence cannot claim a process outcome")
        if self.execution in ("never_started", "exited") and not self.startup_forbidden:
            raise ValueError("confirmed termination must permanently forbid startup")
        if self.state in ("pending", "preparing", "running", "stopping") and self.confirmed_stopped:
            raise ValueError("active state cannot carry terminal execution evidence")
        if self.state == "running" and self.execution != "running":
            raise ValueError("running state requires running Docker evidence")
        if self.state in ("finished", "cancelled") and not self.confirmed_stopped:
            raise ValueError("finished/cancelled requires confirmed stop evidence")
        if self.state == "finished" and not self.application_succeeded:
            raise ValueError("finished requires successful application exit")
        if self.state in ("failed", "cancelled") and self.reason is None:
            raise ValueError("failure/cancellation needs a reason")
        if self.finished_at is not None and self.finished_at > self.observed_at:
            raise ValueError("finish cannot be later than observation")
        if self.started_at is not None and (
            self.started_at > self.observed_at or self.finished_at is not None and self.started_at > self.finished_at
        ):
            raise ValueError("start cannot follow finish or observation")
        return self

    @property
    def confirmed_stopped(self) -> bool:
        """True only with permanent startup closure and terminal executor evidence."""
        return self.startup_forbidden and self.execution in ("exited", "never_started")

    @property
    def application_succeeded(self) -> bool:
        """A clean inspected exit differs from cancellation, timeout and host uncertainty."""
        return (
            self.state == "finished"
            and self.confirmed_stopped
            and self.execution == "exited"
            and self.exit_code == 0
            and not self.forced
            and not self.oom_killed
        )


class JudgeReport(JobIdentity):
    """Untrusted report, structurally parsed before task 9's acceptance gate."""

    kind: JobKind = "judge"
    checked_files: tuple[RelativePath, ...]
    score: Score | None
    failure: Annotated[str, StringConstraints(min_length=1, max_length=512)] | None
    # Score of each category; absent from judges before categories.
    categories: dict[Name, Score] | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def _consistent_score(self) -> Self:
        if self.kind != "judge":
            raise ValueError("only a judge can produce an evaluation report")
        if (self.score is None) != (self.failure is not None):
            raise ValueError("report must contain either a successful score or a failure")
        if len(set(self.checked_files)) != len(self.checked_files):
            raise ValueError("file checks cannot be repeated")
        if self.score is not None and not self.checked_files:
            raise ValueError("successful report requires a nonempty project inventory")
        if self.categories is not None and self.score is None:
            raise ValueError("categories need a score")
        return self


class CriterionVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    id: Annotated[int, Field(ge=1)]
    requirement: Criterion
    verdict: Literal["met", "partial", "unmet"]
    reason: Criterion


class CategoryScore(BaseModel):
    """One scored category of a review, as the judge computed it."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    name: Name
    check: Name | None
    weight: Weight
    requirements: Annotated[tuple[Annotated[int, Field(ge=1)], ...], Field(min_length=1)]
    score: Score


class ReviewEvidence(JobIdentity):
    """The judge's linked, ordered explanation of the protocol-v1 score."""

    model: Criterion
    # Model IDs Claude Code reported using; absent from older judge images.
    resolved_models: tuple[Criterion, ...] | None = Field(default=None, exclude_if=lambda v: v is None)
    score: Score
    requirements: Annotated[tuple[CriterionVerdict, ...], Field(min_length=1)]
    # The scored categories, `functional` first; absent from judges before categories.
    categories: Annotated[tuple[CategoryScore, ...], Field(min_length=1)] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )

    def matches(self, policy: EvaluationPolicy, score: float, categories: Mapping[str, float] | None) -> bool:
        """Reproduce the judge's score and reported categories from its verdicts and the frozen policy."""
        if (policy.model is not None and self.model != policy.model) or any(
            item.id != index for index, item in enumerate(self.requirements, 1)
        ):
            return False
        if self.categories is None:
            # A judge from before categories: the flat weighted mean over the frozen requirements.
            if policy.checks is not None or policy.category_weights is not None or categories is not None:
                return False
            if tuple(item.requirement for item in self.requirements) != policy.requirements:
                return False
            # Integer weights and half-point verdicts keep both sums exact, so the judge's float is reproduced.
            weights = policy.weights or (1,) * len(self.requirements)
            total = sum(w * POINTS[item.verdict] for w, item in zip(weights, self.requirements, strict=True))
            return self.score == score == total / sum(weights)
        return self._categories_match(self.categories, policy, score, categories)

    def _categories_match(
        self,
        scored: tuple[CategoryScore, ...],
        policy: EvaluationPolicy,
        score: float,
        categories: Mapping[str, float] | None,
    ) -> bool:
        written = len(policy.requirements)
        first, *others = scored
        chosen = policy.category_weights or {}
        names = [category.name for category in scored]
        if (
            first.name != "functional"
            or first.check is not None
            or first.requirements != tuple(range(1, written + 1))
            or tuple(item.requirement for item in self.requirements[:written]) != policy.requirements
            or tuple(dict.fromkeys(category.check for category in others)) != (policy.checks or ())
            or len(set(names)) != len(names)
            or not set(chosen) <= set(names)
            or [i for category in scored for i in category.requirements] != list(range(1, len(self.requirements) + 1))
            or any(category.weight != chosen.get(category.name, 1) for category in scored)
        ):
            return False
        points = [POINTS[item.verdict] for item in self.requirements]
        for position, category in enumerate(scored):
            # The task's requirement weights apply to `functional`; check criteria weigh equally.
            used = (policy.weights if position == 0 else None) or (1,) * len(category.requirements)
            expected = fsum(w * points[i - 1] for w, i in zip(used, category.requirements, strict=True)) / sum(used)
            if category.score != expected:
                return False
        total = fsum(c.weight * c.score for c in scored) / sum(c.weight for c in scored)
        return self.score == score == total and categories == {c.name: c.score for c in scored}


class AcceptedResult(JobIdentity):
    """Immutable accepted score and projection metadata; no new randomness on replay."""

    kind: JobKind = "judge"
    score: Score
    # The judge's score of each category; absent for judges before categories.
    categories: dict[Name, Score] | None = Field(default=None, exclude_if=lambda v: v is None)
    accepted_at: UtcTime
    report_sha256: Sha256
    result_id: UUID
    processing_started: UtcTime
    processing_finished: UtcTime
    completion_block: NonnegativeInt
    completion_block_hash: BlockHash

    @model_validator(mode="after")
    def _stable_projection(self) -> Self:
        if self.kind != "judge":
            raise ValueError("only judge results carry an accepted score")
        if self.result_id != self.projection_id:
            raise ValueError("result ID does not match the business job")
        if not self.processing_started <= self.processing_finished <= self.accepted_at:
            raise ValueError("result timestamps are inconsistent")
        return self


def request_for(plan: RoundPlan, member: CohortMember, kind: JobKind) -> JobRequest:
    """Derive the only authorized immutable request for a frozen cohort execution.

    Raises:
        ValueError: If the member is not in the frozen cohort.
    """
    if member not in plan.cohort:
        raise ValueError("member is not in the frozen cohort")
    base = f"{plan.directory}/{member.miner_hotkey}"
    if member.task_id is not None:
        base += f"/tasks/{member.task_id}"
    return JobRequest(
        round_id=plan.round_id,
        job_id=member.factory_job_id if kind == "factory" else member.judge_job_id,
        miner_hotkey=member.miner_hotkey,
        kind=kind,
        factory_job_id=member.factory_job_id,
        image=member.image if kind == "factory" else plan.judge_image,
        platform=plan.platform,
        contract="factory-v1" if kind == "factory" else "judge-v1",
        input_dir=f"{base}/input",
        output_dir=f"{base}/output",
        report_dir=f"{base}/evaluation" if kind == "judge" else None,
        created_at=plan.deadlines.start if kind == "factory" else plan.deadlines.evaluation_start,
        deadline=plan.deadlines.generation_end if kind == "factory" else plan.deadlines.judge_end,
        stop_grace_seconds=plan.stop_grace_seconds,
    )


def is_job_filename(name: str) -> bool:
    """Ignore staging files; only UUID-shaped final JSON names are discoverable."""
    return re.fullmatch(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\.json", name) is not None
