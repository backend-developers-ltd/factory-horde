"""Voluntary score reports: each completed round is sent once to a facilitator; never part of scoring or weights."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from hashlib import sha256
from typing import Literal, override
from uuid import UUID

import httpx
import structlog
from nexus.v1 import ActorBuilder, Context, ContextStore, Hotkey, PipeToBus, Transform, TransformActor
from prometheus_client import Counter, Histogram
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from validator.records import (
    CohortMember,
    ImageReference,
    JudgeMode,
    MinerHotkey,
    Name,
    NonnegativeInt,
    Points,
    Record,
    RoundRanking,
    RoundRecord,
    Score,
    Sha256,
    UtcTime,
    is_job_filename,
)
from validator.result_repository import ResultRepository, RoundOutcome
from validator.weighing import RoundScore, round_scores, select_winner

_logger = structlog.get_logger(__name__)
_events = Counter("factory_horde_score_reports_total", "Round score report outcomes", ("outcome",))
_latency = Histogram("factory_horde_score_report_seconds", "Duration of one round score report request")
REPORT_INTERVAL = timedelta(seconds=60)
# Bounds one tick's network time; a backfill of retained history continues on later ticks.
_BATCH = 10
_TIMEOUT = httpx.Timeout(10, connect=5)

type MinerOutcome = Literal["scored", "submission_rejected", "evaluation_unavailable", "missing_result"]


class MinerReport(BaseModel):
    """One miner's result in a round; `score` is absent unless every task was scored.

    `categories` is left out for an unscored miner and for one scored by its task scores alone;
    `points` outside the round's head-to-head ranking; `build_seconds` when no task's run time is known.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    hotkey: MinerHotkey
    uid: NonnegativeInt
    image: ImageReference
    score: Score | None
    categories: dict[Name, Score] | None = Field(default=None, exclude_if=lambda v: v is None)
    points: dict[Name, Points] | None = Field(default=None, exclude_if=lambda v: v is None)
    build_seconds: float | None = Field(default=None, ge=0, exclude_if=lambda v: v is None)
    outcome: MinerOutcome


class RoundReport(BaseModel):
    """The wire body of one report, as `spec/score-report.md` defines it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Literal[1] = 1
    validator_hotkey: MinerHotkey
    netuid: NonnegativeInt
    mechanism_id: NonnegativeInt
    round_id: UUID
    sequence: NonnegativeInt
    start: UtcTime
    end: UtcTime
    completed_at: UtcTime
    judge_mode: JudgeMode
    winner: MinerHotkey | None
    miners: tuple[MinerReport, ...]


class ReportAcknowledgement(Record):
    """The facilitator stored this round's report; it is never sent again."""

    round_id: UUID
    payload_sha256: Sha256
    acknowledged_at: UtcTime


@dataclass(frozen=True)
class ReportIdentity:
    """Who reports and where: the validator's own hotkey on its subnet and mechanism."""

    validator_hotkey: str
    netuid: int
    mechanism_id: int


def build_report(
    record: RoundRecord,
    outcome: RoundOutcome,
    identity: ReportIdentity,
    ranking: RoundRanking | None = None,
    run_seconds: Callable[[CohortMember], float | None] = lambda _: None,
) -> RoundReport:
    """Describe a completed round with the same scores and winner rule that weighing uses.

    The winner is chosen among all scored miners; weighing later also drops miners that are no longer registered.

    Raises:
        ValueError: The round is not complete.
    """
    if record.completed_at is None:
        raise ValueError("Only a completed round can be reported")
    plan = record.plan
    scores = round_scores(outcome.scores)
    members = {member.miner_hotkey: member for member in plan.cohort}
    points = {miner.miner_hotkey: miner.points for miner in ranking.ranked} if ranking is not None else {}
    times: dict[str, list[float]] = {}
    for member in plan.cohort:
        if (seconds := run_seconds(member)) is not None:
            times.setdefault(member.miner_hotkey, []).append(seconds)
    return RoundReport(
        validator_hotkey=identity.validator_hotkey,
        netuid=identity.netuid,
        mechanism_id=identity.mechanism_id,
        round_id=plan.round_id,
        sequence=plan.sequence,
        start=plan.deadlines.start,
        end=plan.deadlines.round_end,
        completed_at=record.completed_at,
        judge_mode=plan.evaluation.mode if plan.evaluation is not None else "fixture",
        winner=select_winner({key: s.score for key, s in scores.items()}, plan.round_id) if scores else None,
        miners=tuple(
            _miner(hotkey, member, scores.get(Hotkey(hotkey)), outcome, points.get(hotkey), times.get(hotkey))
            for hotkey, member in sorted(members.items())
        ),
    )


def _miner(
    hotkey: str,
    member: CohortMember,
    score: RoundScore | None,
    outcome: RoundOutcome,
    points: dict[str, float] | None,
    times: list[float] | None,
) -> MinerReport:
    return MinerReport(
        hotkey=hotkey,
        uid=member.uid,
        image=member.image,
        score=score.score if score is not None else None,
        categories=dict(score.categories) if score is not None and score.categories is not None else None,
        points=points,
        build_seconds=sum(times) / len(times) if times else None,
        outcome="scored" if score is not None else _excluded(outcome, hotkey),
    )


def _excluded(outcome: RoundOutcome, hotkey: str) -> MinerOutcome:
    match outcome.excluded.get(hotkey):
        case "submission_rejected":
            return "submission_rejected"
        case "evaluation_unavailable":
            return "evaluation_unavailable"
        case _:
            return "missing_result"


@dataclass(frozen=True)
class ReportTick:
    """What one reporting attempt did; disposable."""

    observed_at: datetime
    acknowledged: tuple[UUID, ...] = ()


@dataclass
class ScoreReporter:
    """Send completed rounds oldest first and record each acknowledgement under `control/reports/`.

    A rejected report (400 or 409) is not resent until restart, so it cannot hold back later rounds.
    """

    repository: ResultRepository
    identity: ReportIdentity
    url: str
    token: SecretStr
    _acknowledged: set[UUID] | None = field(default=None, init=False)
    _rejected: set[UUID] = field(default_factory=set[UUID], init=False)

    def acknowledged(self) -> set[UUID]:
        """Load the retained acknowledgements once per process.

        Raises:
            ValueError: An acknowledgement does not match its filename.
        """
        if self._acknowledged is None:
            files = self.repository.files
            try:
                names = files.list_names("control/reports")
            except FileNotFoundError:
                names = ()
            loaded: set[UUID] = set()
            for name in filter(is_job_filename, names):
                acknowledgement = files.read(f"control/reports/{name}", ReportAcknowledgement)
                if name != f"{acknowledgement.round_id}.json":
                    raise ValueError("Report acknowledgement differs from its filename")
                loaded.add(acknowledgement.round_id)
            self._acknowledged = loaded
        return self._acknowledged

    def pending(self) -> list[RoundReport]:
        """Build up to one batch of reports for completed rounds whose judges have all finished."""
        done = self.acknowledged() | self._rejected
        reports: list[RoundReport] = []
        with self.repository.files.lock:
            for record in self.repository.rounds.rounds():
                if len(reports) == _BATCH:
                    break
                if record.stage != "complete" or record.plan.round_id in done:
                    continue
                outcome = self.repository.round_outcome(record.plan)
                if not outcome.pending:
                    reports.append(
                        build_report(
                            record,
                            outcome,
                            self.identity,
                            self.repository.ranking(record.plan),
                            partial(self.repository.run_seconds, record.plan),
                        )
                    )
        return reports

    def report(self) -> ReportTick:
        """Send one batch; a transport failure or unexpected status ends the batch for this tick."""
        acknowledged: list[UUID] = []
        headers = {"Content-Type": "application/json", "Validator-Token": self.token.get_secret_value()}
        with httpx.Client(timeout=_TIMEOUT, follow_redirects=False, headers=headers) as client:
            for report in self.pending():
                body = report.model_dump_json().encode()
                try:
                    with _latency.time():
                        response = client.post(self.url, content=body)
                except httpx.HTTPError as error:
                    _events.labels("unreachable").inc()
                    _logger.warning("score_report_unreachable", round_id=str(report.round_id), error=str(error))
                    break
                if response.status_code in (200, 201):
                    self._acknowledge(report.round_id, body)
                    acknowledged.append(report.round_id)
                    _events.labels("acknowledged").inc()
                elif response.status_code in (400, 409):
                    self._rejected.add(report.round_id)
                    _events.labels("rejected").inc()
                    _logger.error(
                        "score_report_rejected",
                        round_id=str(report.round_id),
                        status=response.status_code,
                        response=response.text[:512],
                    )
                else:
                    _events.labels("failed").inc()
                    _logger.warning("score_report_failed", round_id=str(report.round_id), status=response.status_code)
                    break
        if acknowledged:
            _logger.info("score_reports_acknowledged", rounds=[str(round_id) for round_id in acknowledged])
        return ReportTick(datetime.now(UTC), tuple(acknowledged))

    def _acknowledge(self, round_id: UUID, body: bytes) -> None:
        self.repository.files.publish(
            f"control/reports/{round_id}.json",
            ReportAcknowledgement(
                round_id=round_id, payload_sha256=sha256(body).hexdigest(), acknowledged_at=datetime.now(UTC)
            ),
        )
        self.acknowledged().add(round_id)


class ScoreReportNode(Transform[datetime, ReportTick], ActorBuilder):
    """Report completed rounds to the configured facilitator at most once per `REPORT_INTERVAL`.

    sink sink: polling tick
    source ok: the latest reporting attempt, repeated between attempts
    source error: unexpected actor failure
    """

    def __init__(self, reporter: ScoreReporter, interval: timedelta = REPORT_INTERVAL):
        super().__init__("factory-horde-score-reports")
        self.reporter, self.interval = reporter, interval

    @override
    def build_actor(self, *, pipe_to_bus: PipeToBus, context_store: ContextStore) -> ScoreReportActor:
        return ScoreReportActor(self, pipe_to_bus, context_store)


class ScoreReportActor(TransformActor[datetime, ReportTick]):
    """Nexus owns the bounded network calls; acknowledgements are the only retained state."""

    def __init__(self, spec: ScoreReportNode, pipe_to_bus: PipeToBus, context_store: ContextStore):
        super().__init__(spec, pipe_to_bus, context_store)
        self.node = spec
        self.tick: ReportTick | None = None

    @override
    def _transform(self, ctx: Context, payload: datetime) -> ReportTick:
        now = datetime.now(UTC)
        if self.tick is not None and now - self.tick.observed_at < self.node.interval:
            return self.tick
        # Set first, so an unexpected failure also waits for the next interval.
        self.tick = ReportTick(now)
        self.tick = self.node.reporter.report()
        return self.tick
