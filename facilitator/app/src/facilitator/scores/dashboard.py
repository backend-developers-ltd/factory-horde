"""What the subnet dashboard shows: the configured validator's latest round and the scores of earlier ones."""

from dataclasses import dataclass
from datetime import datetime

from django.conf import settings
from django.utils import timezone

from .models import MinerResult, Round

# four weeks of the validator's default two-hour rounds
HISTORY_ROUNDS = 336
# the latest round is stale once this many of its own lengths have passed since it completed without a newer one
STALE_AFTER_ROUNDS = 3


@dataclass(frozen=True)
class Factory:
    """A miner's factory image; `name` is the image's `OWNER/PACKAGE` path."""

    image: str
    name: str


def factory_of(image: str) -> Factory:
    """Name a `ghcr.io/OWNER/PACKAGE@sha256:<hex>` image, which is the only form validators report."""
    path, _, _ = image.partition("@")
    return Factory(image=image, name=path.removeprefix("ghcr.io/"))


@dataclass(frozen=True)
class Miner:
    hotkey: str
    uid: int
    factory: Factory
    score: float | None
    # its score by category name; None when unscored or reported without categories
    categories: dict[str, float] | None
    outcome: str
    # its factory image differs from the one it had in its previous shown round
    new_version: bool
    # its head-to-head points by part, with `total`; None when it was not compared
    points: dict[str, float] | None
    build_seconds: float | None
    # its place in the round, 1 for the winner; None when the validator did not rank it
    rank: int | None


@dataclass(frozen=True)
class LatestRound:
    sequence: int
    completed_at: datetime
    netuid: int
    mechanism_id: int
    judge_mode: str
    winner: str | None
    # by rank when the validator ranked any, unranked last; otherwise the best score first, miners without one last
    miners: tuple[Miner, ...]
    # no newer round completed for several round lengths: the validator may have stopped reporting
    stale: bool


@dataclass(frozen=True)
class Score:
    hotkey: str
    factory: str
    score: float | None
    categories: dict[str, float] | None
    new_version: bool


@dataclass(frozen=True)
class PastRound:
    sequence: int
    completed_at: datetime
    winner: str | None
    scores: tuple[Score, ...]


@dataclass(frozen=True)
class Validator:
    hotkey: str


@dataclass(frozen=True)
class Scores:
    validator: Validator | None
    latest: LatestRound | None
    # oldest first, ending with the latest round
    history: tuple[PastRound, ...]


def latest_scores(history_rounds: int = HISTORY_ROUNDS) -> Scores:
    """The rounds of the validator the facilitator takes reports from; empty when none is configured or it reported
    nothing yet."""
    hotkey = settings.SCORE_REPORT_VALIDATOR_HOTKEY
    if not hotkey:
        return Scores(validator=None, latest=None, history=())
    rounds = list(
        Round.objects.filter(validator_hotkey=hotkey)
        .order_by("-completed_at")
        .prefetch_related("miners")[:history_rounds]
    )
    rounds.reverse()
    new_versions = _new_versions(rounds)
    return Scores(
        validator=Validator(hotkey=hotkey),
        latest=_latest(rounds[-1], new_versions) if rounds else None,
        history=tuple(_past(stored, new_versions) for stored in rounds),
    )


def _new_versions(rounds: list[Round]) -> set[tuple[int, str]]:
    """The (round, hotkey) pairs whose image differs from the miner's image in its previous shown round.

    A miner's first shown round has nothing to compare with, so it never counts as a new version.
    """
    images: dict[str, str] = {}
    changed: set[tuple[int, str]] = set()
    for stored in rounds:
        for miner in stored.miners.all():
            previous = images.get(miner.hotkey)
            if previous is not None and previous != miner.image:
                changed.add((stored.pk, miner.hotkey))
            images[miner.hotkey] = miner.image
    return changed


def _latest(stored: Round, new_versions: set[tuple[int, str]]) -> LatestRound:
    # the round's winner first among equal scores: the validator breaks ties by its own rule, not by hotkey
    miners = sorted(
        stored.miners.all(),
        key=lambda miner: (miner.score is None, -(miner.score or 0), miner.hotkey != stored.winner, miner.hotkey),
    )
    # a stable sort keeps the unranked miners in score order after the ranked ones
    miners.sort(key=lambda miner: (miner.rank is None, miner.rank or 0))
    length = stored.end - stored.start
    return LatestRound(
        sequence=stored.sequence,
        completed_at=stored.completed_at,
        netuid=stored.netuid,
        mechanism_id=stored.mechanism_id,
        judge_mode=stored.judge_mode,
        winner=stored.winner,
        miners=tuple(_miner(miner, (stored.pk, miner.hotkey) in new_versions) for miner in miners),
        stale=timezone.now() - stored.completed_at > STALE_AFTER_ROUNDS * length,
    )


def _miner(result: MinerResult, new_version: bool) -> Miner:
    return Miner(
        hotkey=result.hotkey,
        uid=result.uid,
        factory=factory_of(result.image),
        score=result.score,
        categories=result.categories,
        outcome=result.outcome,
        new_version=new_version,
        points=result.points,
        build_seconds=result.build_seconds,
        rank=result.rank,
    )


def _past(stored: Round, new_versions: set[tuple[int, str]]) -> PastRound:
    return PastRound(
        sequence=stored.sequence,
        completed_at=stored.completed_at,
        winner=stored.winner,
        scores=tuple(
            Score(
                hotkey=miner.hotkey,
                factory=factory_of(miner.image).name,
                score=miner.score,
                categories=miner.categories,
                new_version=(stored.pk, miner.hotkey) in new_versions,
            )
            for miner in sorted(stored.miners.all(), key=lambda miner: miner.hotkey)
        ),
    )
