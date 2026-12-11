"""Durable application rounds, driven only by the owning Nexus actor's wall-clock ticks."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal, Self
from uuid import UUID, uuid4

import structlog
from nexus.v1 import BlockBeat
from prometheus_client import Counter, Histogram
from pydantic import UUID4, Field, model_validator

from validator.discovery import DiscoverySnapshot
from validator.records import (
    CohortMember,
    Criterion,
    Deadlines,
    EvaluationPolicy,
    FrozenTask,
    ImageReference,
    JobIdentity,
    JobRequest,
    JudgeMode,
    Record,
    RoundPlan,
    RoundRecord,
    SkippedEvaluation,
    SkipReason,
    StopRequest,
    UtcTime,
    Weight,
    request_for,
)
from validator.result_records import ResultProjection
from validator.result_repository import ResultRepository

_logger = structlog.get_logger(__name__)
_events = Counter("factory_horde_coordinator_total", "Round coordinator events", ("event",))
_latency = Histogram("factory_horde_coordinator_seconds", "Round reconciliation latency")
SPECIFICATION = "Produce the fixed FactoryHorde greeting project. No model inference.\n"
# The judge's fixed checks a task can list, with the requirements each appends at admission. The judge grades them by
# their tags and never reads the text after a tag.
CHECKS: dict[str, tuple[str, ...]] = {
    "visual-v1": (
        "[visual-v1:render] The site renders without failed assets, horizontal overflow, overlapping text, illegibly "
        "small text or low-contrast text at desktop and mobile widths.",
        "[visual-v1:layout] The page has a clear visual hierarchy and an orderly layout on desktop and mobile.",
        "[visual-v1:finish] Colour, typography and component styling are coherent and look finished.",
        "[visual-v1:imagery] The page shows imagery that fits the brief and is well integrated.",
    ),
}
CHECK_TAG = re.compile(r"\[[a-z0-9-]+:")


class RoundTiming(Record):
    """Defaults preserve 60/5/55-minute stages and a final five-minute judge stop reserve."""

    generation: Annotated[timedelta, Field(gt=timedelta())] = timedelta(hours=1)
    confirmation: Annotated[timedelta, Field(gt=timedelta())] = timedelta(minutes=5)
    evaluation: Annotated[timedelta, Field(gt=timedelta())] = timedelta(minutes=55)
    judge_reserve: Annotated[timedelta, Field(gt=timedelta())] = timedelta(minutes=5)
    stop_grace_seconds: Annotated[int, Field(ge=0, le=60)] = 60

    @model_validator(mode="after")
    def _windows(self) -> Self:
        if self.judge_reserve >= self.evaluation:
            raise ValueError("Judge stop reserve must be shorter than evaluation")
        grace = timedelta(seconds=self.stop_grace_seconds)
        if grace > min(self.confirmation, self.judge_reserve):
            raise ValueError("Stop windows must accommodate the configured grace")
        return self

    @property
    def interval(self) -> timedelta:
        """Application cadence; never derived from chain tempo."""
        return self.generation + self.confirmation + self.evaluation

    def deadlines(self, start: datetime) -> Deadlines:
        """Freeze all absolute boundaries before discovery or external execution."""
        evaluation_start = start + self.generation + self.confirmation
        return Deadlines(
            start=start,
            generation_end=start + self.generation,
            evaluation_start=evaluation_start,
            judge_end=evaluation_start + self.evaluation - self.judge_reserve,
            round_end=start + self.interval,
        )


class TaskDefinition(Record):
    """Operator task data read once before admission intent is persisted."""

    specification: Annotated[str, Field(min_length=1, max_length=200_000)]
    requirements: tuple[Criterion, ...] = ()
    weights: tuple[Weight, ...] | None = None
    checks: Annotated[tuple[str, ...], Field(min_length=1)] | None = None
    check_weights: dict[str, Weight] | None = None

    @model_validator(mode="after")
    def _nonempty(self) -> Self:
        if not self.specification.strip():
            raise ValueError("Task specification is empty")
        if self.weights is not None and len(self.weights) != len(self.requirements):
            raise ValueError("Task weights must match its requirements")
        if any(CHECK_TAG.match(requirement) for requirement in self.requirements):
            raise ValueError("Task requirements must not start with a check tag")
        checks = self.checks or ()
        if any(name not in CHECKS for name in checks) or len(set(checks)) != len(checks):
            raise ValueError("Task checks must be distinct known checks")
        if not set(self.check_weights or ()) <= set(checks):
            raise ValueError("Task check_weights must name listed checks")
        if checks and not self.requirements:
            raise ValueError("Tasks with checks need written requirements")
        return self

    def policy(self, mode: JudgeMode, model: str | None) -> EvaluationPolicy:
        """Freeze the written requirements, followed by those of each listed check."""
        if self.checks is None:
            return EvaluationPolicy(
                mode=mode, model=model, requirements=self.requirements or (self.specification,), weights=self.weights
            )
        appended = tuple(requirement for name in self.checks for requirement in CHECKS[name])
        weights = None
        if self.weights is not None or self.check_weights is not None:
            check_weights = self.check_weights or {}
            weights = (
                *(self.weights or (1,) * len(self.requirements)),
                *(check_weights.get(name, 1) for name in self.checks for _ in CHECKS[name]),
            )
        return EvaluationPolicy(mode=mode, model=model, requirements=(*self.requirements, *appended), weights=weights)


class RoundSeed(Record):
    """Retained admission intent lets partial discovery/input publication resume with the same IDs."""

    round_id: UUID4 = Field(default_factory=uuid4)
    sequence: Annotated[int, Field(ge=1)]
    deadlines: Deadlines
    judge_image: ImageReference
    stop_grace_seconds: Annotated[int, Field(ge=0, le=60)]
    specification: Annotated[str, Field(min_length=1)] = SPECIFICATION
    evaluation: EvaluationPolicy | None = Field(default=None, exclude_if=lambda v: v is None)
    tasks: tuple[FrozenTask, ...] = Field(default=(), exclude_if=lambda v: not v)
    plan: RoundPlan | None = Field(default=None, exclude_if=lambda v: v is None)


class Schedule(Record):
    """One coordinator writer; a pending admission is persisted before discovery."""

    next_start: UtcTime
    next_sequence: Annotated[int, Field(ge=1)]
    pending: RoundSeed | None = None


class FactoryEligibility(JobIdentity):
    """Persist the fixed finish cutoff; pending evidence cannot extend it after restart."""

    cutoff: UtcTime
    decision: Literal["pending", "timely", "late", "failed"]
    observed_at: UtcTime
    finished_at: UtcTime | None = None


@dataclass(frozen=True)
class RoundTick:
    """Disposable observations; authoritative round/job state remains in the shared tree."""

    jobs: tuple[JobRequest, ...]
    unresolved: tuple[UUID, ...]
    errors: tuple[str, ...]


class RoundCoordinator:
    """Reconcile files without Docker calls, waits or dependency on Nexus task delivery."""

    def __init__(
        self,
        repository: ResultRepository,
        timing: RoundTiming,
        judge_image: str,
        discover: Callable[[UUID], DiscoverySnapshot],
        specification: str = SPECIFICATION,
        requirements: tuple[str, ...] = (),
        task_directory: Path | None = None,
        judge_model: str | None = None,
    ):
        self.repository = repository
        self.rounds = repository.rounds
        # Finished rounds whose jobs are all terminal and projected; reconciling them again changes nothing.
        self.settled: set[UUID] = set()
        self.timing = timing
        self.judge_image = judge_image
        self.discover = discover
        self.task_directory = task_directory
        self._task_error: str | None = None
        self.specification = specification
        self.judge_model = judge_model
        self.evaluation = EvaluationPolicy(
            mode=repository.judge_mode, requirements=requirements or (specification,), model=judge_model
        )

    def _save_schedule(self, schedule: Schedule) -> None:
        self.repository.files.replace("control/schedule.json", schedule)

    def _schedule(self, now: datetime, records: tuple[RoundRecord, ...]) -> Schedule:
        try:
            return self.repository.files.read("control/schedule.json", Schedule)
        except FileNotFoundError:
            schedule = Schedule(next_start=now, next_sequence=max((r.plan.sequence for r in records), default=0) + 1)
            self._save_schedule(schedule)
            return schedule

    def _admit(self, schedule: Schedule) -> RoundRecord:
        seed = schedule.pending
        if seed is None:
            specification, evaluation = self.specification, self.evaluation
            tasks: list[FrozenTask] = []
            if self.task_directory is not None:
                try:
                    sources = sorted(
                        path
                        for path in self.task_directory.iterdir()
                        if path.suffix == ".json" and not path.name.startswith(".") and path.is_file()
                    )
                    if not sources:
                        raise ValueError("Task directory contains no JSON tasks")
                    for path in sources:
                        with path.open("rb") as source:
                            content = source.read(1_048_577)
                        if len(content) > 1_048_576:
                            raise ValueError("Task file exceeds one MiB")
                        task = TaskDefinition.model_validate_json(content)
                        tasks.append(
                            FrozenTask(
                                task_id=sha256(path.name.encode()).hexdigest(),
                                filename=path.name,
                                specification=task.specification,
                                evaluation=task.policy(self.repository.judge_mode, self.judge_model),
                            )
                        )
                    specification, evaluation = tasks[0].specification, tasks[0].evaluation
                except (OSError, ValueError) as error:
                    _events.labels("invalid_task_file").inc()
                    # Admission retries every poll; repeat the traceback only when the problem changes.
                    if str(error) != self._task_error:
                        self._task_error = str(error)
                        _logger.exception("task_directory_admission_blocked", path=str(self.task_directory))
                    raise
                self._task_error = None
            seed = RoundSeed(
                sequence=schedule.next_sequence,
                deadlines=self.timing.deadlines(schedule.next_start),
                judge_image=self.judge_image,
                stop_grace_seconds=self.timing.stop_grace_seconds,
                specification=specification,
                evaluation=evaluation,
                tasks=tuple(tasks),
            )
            schedule = schedule.model_copy(update={"pending": seed})
            self._save_schedule(schedule)
        plan = seed.plan
        if plan is None:
            snapshot = self.discover(seed.round_id)
            cohort = snapshot.cohort
            if seed.tasks:
                cohort = tuple(
                    CohortMember(
                        miner_hotkey=member.miner_hotkey, uid=member.uid, image=member.image, task_id=task.task_id
                    )
                    for member in snapshot.cohort
                    for task in seed.tasks
                )
            plan = RoundPlan(
                round_id=seed.round_id,
                sequence=seed.sequence,
                deadlines=seed.deadlines,
                discovery_block=snapshot.block,
                discovery_block_hash=snapshot.block_hash,
                membership_snapshot="commitment_block",
                cohort=cohort,
                judge_image=seed.judge_image,
                evaluation=seed.evaluation,
                tasks=seed.tasks,
                stop_grace_seconds=seed.stop_grace_seconds,
                specification_sha256=sha256(seed.specification.encode()).hexdigest(),
            )
            seed = seed.model_copy(update={"plan": plan})
            self._save_schedule(schedule.model_copy(update={"pending": seed}))
        record = self.rounds.prepare_round(plan, seed.specification)
        self._save_schedule(Schedule(next_start=plan.deadlines.round_end, next_sequence=seed.sequence + 1))
        _events.labels("admitted").inc()
        _logger.info("round_admitted", round_id=str(plan.round_id), cohort=len(plan.cohort))
        return record

    def _stop(self, request: JobRequest) -> None:
        try:
            stop = self.repository.files.read(f"control/stops/{request.job_id}.json", StopRequest)
        except FileNotFoundError:
            stop = StopRequest(
                round_id=request.round_id,
                job_id=request.job_id,
                miner_hotkey=request.miner_hotkey,
                kind=request.kind,
                factory_job_id=request.factory_job_id,
                requested_at=request.deadline,
                reason="deadline",
            )
        self.rounds.publish_stop(request, stop)

    def _observe(self, request: JobRequest, now: datetime, beat: BlockBeat | None) -> bool:
        try:
            retained = self.repository.read(request)
            status = retained.status if retained is not None else self.rounds.status(request)
        except OSError, ValueError:
            if now >= request.deadline:
                self._stop(request)
            raise
        if now >= request.deadline and (status is None or not status.confirmed_stopped):
            self._stop(request)
        if status is None or not status.confirmed_stopped:
            return False
        if beat is not None and retained is None:
            self.repository.finalize(request, beat)
        return True

    def _factory_eligibility(self, factory: JobRequest, cutoff: datetime, now: datetime) -> FactoryEligibility:
        relative = f"control/factory-eligibility/{factory.job_id}.json"
        try:
            eligibility = self.repository.files.read(relative, FactoryEligibility)
        except FileNotFoundError:
            eligibility = FactoryEligibility(
                **factory.model_dump(include=set(JobIdentity.model_fields)),
                cutoff=cutoff,
                decision="pending",
                observed_at=now,
            )
            self.repository.files.replace(relative, eligibility)
        if not factory.same_job(eligibility) or eligibility.cutoff != cutoff:
            raise ValueError("Factory eligibility differs from the frozen job/cutoff")
        if eligibility.decision != "pending":
            return eligibility
        result = self.repository.read(factory)
        status = result.status if result is not None else self.rounds.status(factory)
        if status is None or not status.confirmed_stopped:
            return eligibility
        decision = (
            "failed"
            if not status.application_succeeded
            else "timely"
            if status.finished_at is not None and status.finished_at <= cutoff
            else "late"
        )
        eligibility = eligibility.model_copy(
            update={"decision": decision, "observed_at": now, "finished_at": status.finished_at}
        )
        self.repository.files.replace(relative, eligibility)
        _events.labels("factory_" + decision).inc()
        return eligibility

    def _judge_ready(self, factory: JobRequest, judge: JobRequest, now: datetime) -> bool:
        if now >= judge.created_at:
            eligibility = self._factory_eligibility(factory, judge.created_at, now)
        else:
            eligibility = None
        relative = f"control/skipped-evaluations/{judge.job_id}.json"
        try:
            skipped = self.repository.files.read(relative, SkippedEvaluation)
        except FileNotFoundError:
            pass
        else:
            if not judge.same_job(skipped):
                raise ValueError("Skipped evaluation attribution differs")
            return False
        result = self.repository.read(factory)
        reason: SkipReason | None = None
        if now >= judge.deadline:
            reason = "evaluation_expired"
        elif eligibility is not None and eligibility.decision == "late":
            reason = "factory_late"
        elif (eligibility is not None and eligibility.decision == "failed") or (
            result is not None and result.failure is not None
        ):
            status = result.status if result is not None else self.rounds.status(factory)
            # The window closed before the executor could run the factory (capacity, preparation or
            # executor downtime); the miner is not at fault.
            cancelled = status is not None and status.execution == "never_started" and status.state == "cancelled"
            reason = "factory_not_started" if cancelled else "factory_failed"
        elif result is None:
            return False
        elif eligibility is None or eligibility.decision != "timely":
            return False
        else:
            try:
                if not self.repository.files.list_names(factory.output_dir):
                    reason = "missing_output"
            except FileNotFoundError:
                reason = "missing_output"
        if reason is None:
            return True
        self.repository.files.publish(
            relative,
            SkippedEvaluation(
                round_id=judge.round_id,
                job_id=judge.job_id,
                miner_hotkey=judge.miner_hotkey,
                kind="judge",
                factory_job_id=judge.factory_job_id,
                reason=reason,
                observed_at=now,
            ),
        )
        _events.labels("evaluation_skipped").inc()
        return False

    def _projected(self, request: JobRequest) -> bool:
        try:
            reference = self.repository.files.read(
                f"control/projections/{request.projection_id}.json", ResultProjection
            )
        except FileNotFoundError:
            return False
        if reference.result_id != request.projection_id or reference.result_path != self.repository.result_path(
            request
        ):
            raise ValueError("Task projection differs from the expected job")
        return True

    def _log_outcome(self, plan: RoundPlan) -> None:
        """Report once per round which miners count; validator-side gaps are errors to act on."""
        outcome = self.repository.round_outcome(plan)
        scored = sorted({score.miner_hotkey for score in outcome.scores})
        _logger.info("round_outcome", round_id=str(plan.round_id), scored=scored, excluded=outcome.excluded)
        for hotkey, reason in sorted(outcome.excluded.items()):
            if reason != "submission_rejected":
                _logger.error("miner_excluded", round_id=str(plan.round_id), miner_hotkey=hotkey, reason=reason)
        if not outcome.scores:
            _logger.error("round_without_weights", round_id=str(plan.round_id), cohort=len(plan.cohort))

    def _reconcile(
        self, record: RoundRecord, now: datetime, beat: BlockBeat | None, requests: dict[UUID, JobRequest]
    ) -> RoundTick:
        plan = record.plan
        unresolved: set[UUID] = set()
        subscriptions: list[JobRequest] = []
        errors: list[str] = []
        settled = True
        for member in plan.cohort:
            factory, judge = (request_for(plan, member, kind) for kind in ("factory", "judge"))
            for job in (factory, judge):
                try:
                    if job.job_id not in requests:
                        if job.kind == "factory":
                            if now < job.created_at or beat is None and now < job.deadline:
                                unresolved.add(job.job_id)
                                continue
                        else:
                            if not self._judge_ready(factory, judge, now) or beat is None:
                                continue
                        self.rounds.publish_request(plan, job)
                        requests[job.job_id] = job
                    if not self._observe(job, now, beat):
                        unresolved.add(job.job_id)
                    if self.repository.read(job) is None:
                        settled = False
                    if not self._projected(job):
                        subscriptions.append(job)
                except (OSError, ValueError) as error:
                    # One unreadable factory must not prevent stopping its judge or another miner.
                    unresolved.add(job.job_id)
                    errors.append(f"{job.job_id}: {error}")
            if judge.job_id not in requests:
                try:
                    self.repository.files.read(f"control/skipped-evaluations/{judge.job_id}.json", SkippedEvaluation)
                except FileNotFoundError:
                    settled = False
        complete = now >= plan.deadlines.round_end or (
            now >= plan.deadlines.evaluation_start and settled and not unresolved and not errors
        )
        stage = (
            "complete"
            if complete
            else "evaluation"
            if now >= plan.deadlines.evaluation_start
            else "stopping"
            if now >= plan.deadlines.generation_end
            else "generation"
        )
        stages = ("generation", "stopping", "evaluation", "complete")
        if stages.index(stage) < stages.index(record.stage):
            stage = record.stage
        updated = RoundRecord(
            plan=plan,
            stage=stage,
            unresolved_jobs=tuple(sorted(unresolved)),
            completed_at=record.completed_at or now if stage == "complete" else None,
        )
        if updated != record:
            self.rounds.save_round(updated)
            _events.labels("reconciled").inc()
            _logger.info("round_reconciled", round_id=str(plan.round_id), stage=stage, unresolved=len(unresolved))
            if stage == "complete" and record.stage != "complete":
                self._log_outcome(plan)
        return RoundTick(tuple(subscriptions), tuple(sorted(unresolved)), tuple(errors))

    def tick(self, now: datetime, beat: BlockBeat | None) -> RoundTick:
        """Enforce old-work safety first, then resume/admit at most one application round.

        Raises:
            OSError: Durable state cannot be read or published; no admission follows that failure.
            ValueError: State or chain attribution is inconsistent.
        """
        with _latency.time():
            records = self.rounds.rounds()
            self.rounds.files.mkdir("control/requests")
            requests = {request.job_id: request for request in self.rounds.requests()}
            known = {job for r in records for m in r.plan.cohort for job in (m.factory_job_id, m.judge_job_id)}
            if set(requests) - known:
                raise ValueError("Published jobs lack a recoverable round; refusing new admission")
            schedule = self._schedule(now, records) if beat is not None else None
            jobs: list[JobRequest] = []
            unresolved: set[UUID] = set()
            errors: list[str] = []
            for record in records:
                if record.plan.round_id in self.settled or (
                    schedule is not None
                    and schedule.pending is not None
                    and record.plan.round_id == schedule.pending.round_id
                ):
                    continue
                result = self._reconcile(record, now, beat, requests)
                if record.stage == "complete" and not (result.jobs or result.unresolved or result.errors):
                    self.settled.add(record.plan.round_id)
                jobs.extend(result.jobs)
                unresolved.update(result.unresolved)
                errors.extend(result.errors)
            if beat is None or schedule is None:
                _events.labels("awaiting_chain").inc()
                return RoundTick(tuple(jobs), tuple(sorted(unresolved)), tuple(errors))
            active = any(r.stage != "complete" and now < r.plan.deadlines.round_end for r in records)
            if schedule.pending is not None:
                # A partially prepared round is the same admission, never a second active round.
                other_active = any(
                    r.plan.round_id != schedule.pending.round_id
                    and r.stage != "complete"
                    and now < r.plan.deadlines.round_end
                    for r in records
                )
                other_unresolved = unresolved - {
                    job
                    for r in records
                    if r.plan.round_id == schedule.pending.round_id
                    for m in r.plan.cohort
                    for job in (m.factory_job_id, m.judge_job_id)
                }
                if not other_active and not other_unresolved and not errors:
                    record = self._admit(schedule)
                    result = self._reconcile(record, now, beat, requests)
                    jobs.extend(result.jobs)
                    unresolved.update(result.unresolved)
                    errors.extend(result.errors)
            elif now >= schedule.next_start:
                if active or unresolved or errors:
                    skipped = (now - schedule.next_start) // self.timing.interval + 1
                    self._save_schedule(
                        schedule.model_copy(update={"next_start": schedule.next_start + skipped * self.timing.interval})
                    )
                    _events.labels("slot_held").inc()
                else:
                    # Missed whole slots are skipped. A partial slot keeps its original deadline.
                    skipped = (now - schedule.next_start) // self.timing.interval
                    schedule = schedule.model_copy(
                        update={"next_start": schedule.next_start + skipped * self.timing.interval}
                    )
                    record = self._admit(schedule)
                    result = self._reconcile(record, now, beat, requests)
                    jobs.extend(result.jobs)
                    unresolved.update(result.unresolved)
                    errors.extend(result.errors)
            for error in errors:
                _events.labels("error").inc()
                _logger.warning("round_observation_failed", error=error)
            return RoundTick(tuple(dict.fromkeys(jobs)), tuple(sorted(unresolved)), tuple(errors))
