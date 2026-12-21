"""Rounds that the configured validator reports (`spec/score-report.md`): its token, and storing each round once."""

import hashlib
import hmac
import json
from dataclasses import asdict, dataclass
from datetime import datetime
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import IntegrityError, transaction

from facilitator.core.errors import ConflictError

from .models import JudgeMode, MinerOutcome, MinerResult, Round

DIFFERENT_REPORT = "This round was already reported with different content."
# fields validators added to a miner's report over time
OPTIONAL_MINER_FIELDS = ("categories", "points", "build_seconds", "rank")


@dataclass(frozen=True)
class MinerReport:
    hotkey: str
    uid: int
    image: str
    score: float | None
    outcome: MinerOutcome
    # its score by category name; None for a miner reported without categories
    categories: dict[str, float] | None = None
    # its head-to-head points by part, with `total`; None for a miner that was not compared
    points: dict[str, float] | None = None
    build_seconds: float | None = None
    # its place in the round, 1 for the winner
    rank: int | None = None


@dataclass(frozen=True)
class RoundReport:
    """One completed round, as a validator reports it."""

    validator_hotkey: str
    netuid: int
    mechanism_id: int
    round_id: UUID
    sequence: int
    start: datetime
    end: datetime
    completed_at: datetime
    judge_mode: JudgeMode
    winner: str | None
    miners: tuple[MinerReport, ...]

    def digest(self) -> str:
        """A SHA-256 of the content, independent of the JSON's formatting and key order.

        Miners leave out the optional fields they were reported without, so a report keeps the digest it had before
        validators reported them.
        """
        content = asdict(self)
        for miner in content["miners"]:
            for field in OPTIONAL_MINER_FIELDS:
                if miner[field] is None:
                    del miner[field]
        canonical = json.dumps(content, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True)
class ReportingValidator:
    """The validator a score report's token belongs to."""

    hotkey: str


def validate_score_report_settings() -> None:
    """Raise `ImproperlyConfigured` when only one of the reporting validator's hotkey and token is set."""
    if bool(settings.SCORE_REPORT_VALIDATOR_HOTKEY) != bool(settings.SCORE_REPORT_TOKEN):
        raise ImproperlyConfigured("SCORE_REPORT_VALIDATOR_HOTKEY and SCORE_REPORT_TOKEN must be set together")


def validator_for_token(token: str) -> ReportingValidator | None:
    """The configured validator, when this is its token; None for any other token, or when none is configured."""
    expected = settings.SCORE_REPORT_TOKEN
    if not expected or not hmac.compare_digest(token.encode(), expected.encode()):
        return None
    return ReportingValidator(settings.SCORE_REPORT_VALIDATOR_HOTKEY)


def record_report(report: RoundReport) -> bool:
    """Store the round; True when stored now, False when an identical report was already stored.

    The round is inserted first and compared only when the validator already stored it, so two copies arriving at
    once, such as a retry of a request that timed out, are told apart by the database's uniqueness of the round.
    The caller has checked that the report comes from its `validator_hotkey`.

    Raises:
        ConflictError: The validator already reported this round with different content.
    """
    digest = report.digest()
    try:
        with transaction.atomic():
            _store(report, digest)
    except IntegrityError:
        existing = Round.objects.filter(validator_hotkey=report.validator_hotkey, round_id=report.round_id).first()
        if existing is None:
            raise
        if existing.payload_sha256 != digest:
            raise ConflictError(DIFFERENT_REPORT) from None
        return False
    return True


def _store(report: RoundReport, digest: str) -> None:
    stored = Round.objects.create(
        validator_hotkey=report.validator_hotkey,
        round_id=report.round_id,
        sequence=report.sequence,
        netuid=report.netuid,
        mechanism_id=report.mechanism_id,
        start=report.start,
        end=report.end,
        completed_at=report.completed_at,
        judge_mode=report.judge_mode,
        winner=report.winner,
        payload_sha256=digest,
    )
    MinerResult.objects.bulk_create(
        MinerResult(
            round=stored,
            hotkey=miner.hotkey,
            uid=miner.uid,
            image=miner.image,
            score=miner.score,
            categories=miner.categories,
            outcome=miner.outcome,
            points=miner.points,
            build_seconds=miner.build_seconds,
            rank=miner.rank,
        )
        for miner in report.miners
    )
