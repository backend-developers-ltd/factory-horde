"""Accept terminal evidence once; rebuild queries from the shared tree without rerunning work."""

import json
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from typing import Literal
from uuid import UUID

import structlog
from nexus.v1 import BlockBeat
from prometheus_client import Counter, Histogram
from pydantic import ValidationError

from validator.record_files import RecordConflictError, RecordFormatError, encode_record
from validator.records import (
    AcceptedResult,
    CohortMember,
    JobRequest,
    JobStatus,
    JudgeMode,
    PairVerdict,
    ReusedScore,
    RoundLocation,
    RoundPlan,
    RoundRanking,
    SkippedEvaluation,
    request_for,
)
from validator.result_records import CompletionBlock, JobResult
from validator.round_repository import RoundRepository

_logger = structlog.get_logger(__name__)
_events = Counter("factory_horde_result_operations_total", "Business result operations", ("operation", "outcome"))
_latency = Histogram("factory_horde_result_operation_seconds", "Business result operation latency", ("operation",))


class ResultNotReady(ValueError):
    """Missing or unresolved execution cannot become an immutable application outcome."""


class ResultRejected(ValueError):
    """A confirmed execution does not qualify as a successful task or accepted score."""


@contextmanager
def result_operation(operation: Literal["finalize", "query", "project", "rebuild"]) -> Generator[None]:
    """Measure result operations using bounded labels and explicit failure logging.

    Raises:
        ResultNotReady: The enclosed operation still awaits terminal evidence.
    """
    with _latency.labels(operation).time():
        try:
            yield
        except ResultNotReady:
            _events.labels(operation, "pending").inc()
            raise
        except Exception:
            _events.labels(operation, "error").inc()
            _logger.exception("result_operation_failed", operation=operation)
            raise
        else:
            _events.labels(operation, "ok").inc()


@dataclass(frozen=True)
class RoundOutcome:
    """Accepted scores of fully evaluated miners and the reason each other miner is excluded."""

    scores: tuple[AcceptedResult, ...]
    excluded: dict[str, str] = field(default_factory=dict)
    # Published judges without a retained result; their scores may still be accepted.
    pending: bool = False


class ResultRepository:
    """One actor-shared repository; immutable decisions are the only source of accepted scores."""

    def __init__(self, rounds: RoundRepository, judge_mode: JudgeMode = "review", judge_image: str | None = None):
        self.rounds = rounds
        self.files = rounds.files
        self.judge_mode: JudgeMode = judge_mode
        self.judge_image = judge_image
        # Round outcomes are read on every poll: plans never change once written, so earlier ones are read once,
        # and each broken reused score is logged once.
        self._earlier: dict[UUID, RoundPlan] = {}
        self._broken: set[UUID] = set()

    def _plan(self, round_id: UUID) -> RoundPlan:
        location = self.files.read(f"control/rounds/{round_id}.json", RoundLocation)
        return self.rounds.read_round(location.directory).plan

    def authorize(self, request: JobRequest) -> RoundPlan:
        """Require the exact published request and frozen round attribution.

        Raises:
            RecordConflictError: The business request differs from durable authorization.
        """
        plan = self._plan(request.round_id)
        member = next((m for m in plan.cohort if m.factory_job_id == request.factory_job_id), None)
        if (
            plan.round_id != request.round_id
            or member is None
            or request != request_for(plan, member, request.kind)
            or self.files.read(f"control/requests/{request.job_id}.json", JobRequest) != request
        ):
            raise RecordConflictError("Result request differs from the frozen published execution")
        return plan

    @staticmethod
    def result_path(request: JobRequest) -> str:
        """Place factory outcomes beside the judge's canonical result.json."""
        base = request.input_dir.rsplit("/", 1)[0]
        return f"{base}/" + ("factory-result.json" if request.kind == "factory" else "result.json")

    def read(self, request: JobRequest) -> JobResult | None:
        """Read one retained decision without re-evaluating mutable raw evidence.

        Raises:
            RecordConflictError: A retained result belongs to a different request.
        """
        try:
            result = self.files.read(self.result_path(request), JobResult)
        except FileNotFoundError:
            return None
        if result.request != request:
            raise RecordConflictError("Retained result conflicts with the immutable request")
        return result

    def _terminal(self, request: JobRequest) -> JobStatus:
        status = self.rounds.status(request)
        if status is None or not status.confirmed_stopped:
            raise ResultNotReady(f"Execution is not confirmed stopped: {request.job_id}")
        return status

    def _accept(
        self, request: JobRequest, plan: RoundPlan, status: JobStatus, block: CompletionBlock
    ) -> tuple[AcceptedResult, str | None]:
        member = next(m for m in plan.cohort if m.factory_job_id == request.factory_job_id)
        factory = request_for(plan, member, "factory")
        self.authorize(factory)
        factory_status = self._terminal(factory)
        if not factory_status.application_succeeded:
            raise ResultRejected("Factory did not exit successfully")
        if factory_status.finished_at is None or factory_status.finished_at > plan.deadlines.evaluation_start:
            raise ResultRejected("Factory finished after the confirmation cutoff")
        if (
            status.started_at is None
            or status.finished_at is None
            or factory_status.finished_at > status.started_at
            or status.started_at < request.created_at
        ):
            raise ResultRejected("Judge did not follow confirmed factory completion and evaluation start")
        if status.finished_at > plan.deadlines.round_end:
            raise ResultRejected("Judge finished after the evaluation window")
        try:
            report = self.rounds.report(request)
        except (FileNotFoundError, RecordFormatError, ValidationError, json.JSONDecodeError) as error:
            raise ResultRejected(f"Judge report rejected: {type(error).__name__}") from error
        if report.score is None:
            raise ResultRejected("Judge reported failure: " + (report.failure or "missing score"))
        return (
            AcceptedResult(
                round_id=request.round_id,
                job_id=request.job_id,
                miner_hotkey=request.miner_hotkey,
                kind="judge",
                factory_job_id=request.factory_job_id,
                score=report.score,
                categories=report.categories,
                category_weights=report.category_weights,
                accepted_at=datetime.now(UTC),
                report_sha256=sha256(encode_record(report)).hexdigest(),
                result_id=request.projection_id,
                processing_started=status.started_at,
                processing_finished=status.finished_at,
                completion_block=block.number,
                completion_block_hash=block.hash,
            ),
            report.alert,
        )

    def finalize(self, request: JobRequest, beat: BlockBeat) -> JobResult:
        """Persist one decision atomically; replay returns original timing, block and score.

        Raises:
            ResultNotReady: Terminal execution evidence is absent or unresolved.
        """
        with self.files.lock, result_operation("finalize"):
            plan = self.authorize(request)
            existing = self.read(request)
            if existing is not None:
                # Re-fsync identical publication after an earlier ambiguous durability failure.
                self.files.publish(self.result_path(request), existing)
                return existing
            status = self._terminal(request)
            completion = CompletionBlock.from_beat(beat)
            accepted = None
            alert: str | None = None
            submission_rejected = False
            failure = None if status.application_succeeded else status.reason or "Execution failed"
            if failure is None and request.kind == "judge":
                try:
                    accepted, alert = self._accept(request, plan, status, completion)
                except ResultRejected as error:
                    failure = str(error)
            elif (
                request.kind == "judge"
                and plan.evaluation is not None
                and plan.evaluation.mode == "review"
                and status.execution == "exited"
                and not status.forced
                and not status.oom_killed
                and status.exit_code in (1, 75)
            ):
                try:
                    report = self.rounds.report(request)
                except FileNotFoundError, RecordFormatError, ValidationError:
                    pass
                else:
                    if report.failure:
                        failure = report.failure
                        submission_rejected = status.exit_code == 1 and failure.startswith("Invalid submission: ")
            result = JobResult(
                request=request,
                status=status,
                result_id=request.projection_id,
                processing_started=status.started_at or status.observed_at,
                processing_finished=status.finished_at or status.observed_at,
                completion=completion,
                accepted=accepted,
                failure=failure,
                submission_rejected=submission_rejected,
            )
            self.files.publish(self.result_path(request), result)
            if alert is not None:
                _logger.error(
                    "judge_alert",
                    job_id=str(request.job_id),
                    round_id=str(request.round_id),
                    miner_hotkey=request.miner_hotkey,
                    alert=alert,
                )
            if request.kind == "judge" and accepted is None and not submission_rejected:
                _logger.error(
                    "judge_evaluation_unavailable",
                    job_id=str(request.job_id),
                    round_id=str(request.round_id),
                    miner_hotkey=request.miner_hotkey,
                    reason=failure,
                )
            _logger.info(
                "job_result_finalized",
                job_id=str(request.job_id),
                round_id=str(request.round_id),
                kind=request.kind,
                outcome="failed" if failure else "successful",
                reason=failure,
            )
            return result

    def _submission_rejected(self, request: JobRequest, result: JobResult | None) -> bool:
        """A miner can be rejected by its judge or before judging if its factory failed or produced invalid output."""
        if result is not None:
            return result.submission_rejected
        try:
            skipped = self.files.read(f"control/skipped-evaluations/{request.job_id}.json", SkippedEvaluation)
        except FileNotFoundError:
            return False
        return request.same_job(skipped) and skipped.reason in (
            "factory_failed",
            "factory_late",
            "missing_output",
            "invalid_output",
        )

    def round_outcome(self, plan: RoundPlan) -> RoundOutcome:
        """Score each miner independently; any task without an accepted score excludes only that miner.

        Exclusion reasons are `submission_rejected` (the miner's factory or project failed),
        `evaluation_unavailable` (a validator-side judging failure) and `missing_result`.
        A reused score counts the earlier accepted result it names, or excludes the miner as
        `evaluation_unavailable` when that result is gone or differs.
        """
        scores: list[AcceptedResult] = []
        excluded: dict[str, str] = {}
        pending = False
        for member in plan.cohort:
            if member.reused is not None:
                accepted = self.reused_score(plan, member, member.reused)
                if accepted is not None:
                    scores.append(accepted)
                elif excluded.get(member.miner_hotkey, "submission_rejected") == "submission_rejected":
                    excluded[member.miner_hotkey] = "evaluation_unavailable"
                continue
            request = request_for(plan, member, "judge")
            result = self.read(request)
            pending |= result is None and self._published(request)
            if result is not None and result.accepted is not None:
                scores.append(result.accepted)
            elif member.miner_hotkey not in excluded or excluded[member.miner_hotkey] == "submission_rejected":
                if self._submission_rejected(request, result):
                    excluded.setdefault(member.miner_hotkey, "submission_rejected")
                else:
                    excluded[member.miner_hotkey] = "evaluation_unavailable" if result else "missing_result"
        return RoundOutcome(tuple(score for score in scores if score.miner_hotkey not in excluded), excluded, pending)

    def reused_score(self, plan: RoundPlan, member: CohortMember, source: ReusedScore) -> AcceptedResult | None:
        """Return the accepted result of the evaluation a reused score names, or None when it is gone or differs.

        Raises:
            OSError: Host I/O failed for a reason other than a missing file, and may succeed later.
        """
        try:
            return self._reused_score(plan, member, source)
        except (FileNotFoundError, ValueError) as error:
            if member.judge_job_id not in self._broken:
                self._broken.add(member.judge_job_id)
                _logger.error(
                    "reused_score_unavailable",
                    round_id=str(plan.round_id),
                    miner_hotkey=member.miner_hotkey,
                    source_round_id=str(source.round_id),
                    reason=str(error),
                )
            return None

    def _earlier_plan(self, round_id: UUID) -> RoundPlan:
        if round_id not in self._earlier:
            self._earlier[round_id] = self._plan(round_id)
        return self._earlier[round_id]

    def _reused_score(self, plan: RoundPlan, member: CohortMember, source: ReusedScore) -> AcceptedResult:
        earlier = self._earlier_plan(source.round_id)
        original = next((m for m in earlier.cohort if m.judge_job_id == source.judge_job_id), None)
        result = None if original is None else self.read(request_for(earlier, original, "judge"))
        if (
            original is None
            or original.reused is not None
            or (original.miner_hotkey, original.image) != (member.miner_hotkey, member.image)
            or earlier.task_for(original) != plan.task_for(member)
            or earlier.judge_image != plan.judge_image
            or earlier.deadlines.start != source.evaluated_at
            or result is None
            or result.accepted is None
        ):
            raise RecordConflictError("Reused score differs from its earlier evaluation")
        return result.accepted

    def _ran(self, plan: RoundPlan, member: CohortMember) -> tuple[RoundPlan, CohortMember]:
        """The round and member whose jobs actually ran: the member, or the earlier one its reused score names.

        Raises:
            FileNotFoundError: The earlier round or member of a reused score is gone.
        """
        if member.reused is None:
            return plan, member
        earlier = self._earlier_plan(member.reused.round_id)
        original = next((m for m in earlier.cohort if m.judge_job_id == member.reused.judge_job_id), None)
        if original is None:
            raise FileNotFoundError("The earlier run of a reused score is gone")
        return earlier, original

    def run_seconds(self, plan: RoundPlan, member: CohortMember) -> float | None:
        """How long the factory ran for a member's task (for a reused score, the earlier run); None when unknown."""
        try:
            result = self.read(request_for(*self._ran(plan, member), "factory"))
        except FileNotFoundError:
            # A reused score whose earlier round is gone: the score report asks for every member and must still be sent.
            return None
        if result is None or result.status.started_at is None or result.status.finished_at is None:
            return None
        return (result.status.finished_at - result.status.started_at).total_seconds()

    def solo_judge(self, plan: RoundPlan, member: CohortMember) -> tuple[UUID, str]:
        """The judge job that produced a member's accepted result and its evaluation directory (`step-N.image.png`)."""
        request = request_for(*self._ran(plan, member), "judge")
        return request.job_id, str(request.report_dir)

    def ranking(self, plan: RoundPlan) -> RoundRanking | None:
        """The round's head-to-head ranking, or None before it was calculated."""
        try:
            return self.files.read(f"{plan.directory}/ranking.json", RoundRanking)
        except FileNotFoundError:
            return None

    def publish_ranking(self, plan: RoundPlan, ranking: RoundRanking) -> None:
        """Record the round's ranking once; a different later one is a conflict."""
        self.files.publish(f"{plan.directory}/ranking.json", ranking)

    @staticmethod
    def _verdict_path(first: UUID, second: UUID) -> str:
        return "control/comparisons/" + "-".join(sorted((str(first), str(second)))) + ".json"

    def pair_verdict(self, first: UUID, second: UUID) -> PairVerdict | None:
        """The verdict on the pair of these two solo judge jobs, in either order, or None when not asked yet."""
        try:
            return self.files.read(self._verdict_path(first, second), PairVerdict)
        except FileNotFoundError:
            return None

    def publish_pair_verdict(self, verdict: PairVerdict) -> None:
        """Keep a verdict once per pair of solo judge jobs."""
        self.files.publish(self._verdict_path(*verdict.judge_job_ids), verdict)

    def pair_verdicts(self) -> tuple[PairVerdict, ...]:
        """Every retained verdict."""
        try:
            names = self.files.list_names("control/comparisons")
        except FileNotFoundError:
            return ()
        return tuple(
            self.files.read(f"control/comparisons/{name}", PairVerdict) for name in names if not name.startswith(".")
        )

    def _published(self, request: JobRequest) -> bool:
        try:
            self.files.read(f"control/requests/{request.job_id}.json", JobRequest)
        except FileNotFoundError:
            return False
        return True

    def latest_usable_round(self) -> tuple[RoundPlan, tuple[AcceptedResult, ...]] | None:
        """Only the newest completed round counts; older rounds never stand in for it, though it may count
        earlier accepted scores that its admission chose to reuse.

        A review round must use the configured judge image. Miners without accepted scores
        for every task are excluded, so the round is usable when any miner was fully evaluated.
        A round completed by its deadline is not usable while a published judge still lacks a
        retained result, because a timely judge observed late can still change the winner.
        """
        with self.files.lock, result_operation("query"):
            completed = [record for record in self.rounds.rounds() if record.stage == "complete"]
            if not completed:
                return None
            plan = completed[-1].plan
            mode = plan.evaluation.mode if plan.evaluation is not None else "fixture"
            if mode != self.judge_mode or (mode == "review" and self.judge_image != plan.judge_image):
                return None
            outcome = self.round_outcome(plan)
            return (plan, outcome.scores) if outcome.scores and not outcome.pending else None
