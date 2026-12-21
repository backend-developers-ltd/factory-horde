"""Winner 90/10 allocation over compatible accepted scores and current registration."""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from fractions import Fraction
from hashlib import sha256
from math import fsum, isfinite
from typing import Literal
from uuid import UUID

import structlog
from nexus.v1 import Hotkey, NexusException, Weight, WeightsCalculationBundle
from prometheus_client import Counter, Histogram
from pylon_client.artanis import Config, PylonClient
from pylon_client.artanis.v1 import GetNeuronsResponse

from validator.records import AcceptedResult, MinerHotkey, NonnegativeInt, Record, Score, UtcTime
from validator.result_store import FileTaskResultStore

_logger = structlog.get_logger(__name__)
_events = Counter("factory_horde_weighing_total", "Weight selection and calculation events", ("outcome",))
_latency = Histogram("factory_horde_weighing_seconds", "Weight calculation and registration verification duration")


class NoUsableScores(NexusException):
    """An expected gate closure, never an instruction to send an empty weight mapping."""


class RegistrationChanged(NexusException):
    """Registration changed during calculation; a later opportunity must recalculate."""


@dataclass(frozen=True)
class Membership:
    """A public Pylon v1 membership observation; hotkeys remain the scoring identities."""

    block: int
    uids: Mapping[Hotkey, int]

    @classmethod
    def from_response(cls, response: GetNeuronsResponse) -> Membership:
        """Require consistent hotkey attribution and unique UIDs.

        Raises:
            ValueError: Pylon membership is internally inconsistent.
        """
        if any(key != neuron.hotkey for key, neuron in response.neurons.items()):
            raise ValueError("Membership hotkey attribution mismatch")
        uids = {Hotkey(key): int(neuron.uid) for key, neuron in response.neurons.items()}
        if len(set(uids.values())) != len(uids):
            raise ValueError("Membership contains duplicate UIDs")
        return cls(response.block.number, uids)


def read_membership(config: Config, netuid: int) -> Membership:
    """Use the actor callback's public identity API; reject a changed subnet mapping.

    Raises:
        ValueError: The configured identity no longer selects this subnet.
    """
    with PylonClient(config) as client:
        response = client.v1.identity.get_latest_neurons()
        if client.v1.identity.netuid != netuid:
            raise ValueError("Pylon identity belongs to a different subnet")
        return Membership.from_response(response)


def tie_break(round_id: UUID, key: Hotkey) -> tuple[bytes, Hotkey]:
    """Order miners with equal scores: the smallest SHA-256 of the compact JSON `[round_id, hotkey]` comes first."""
    return sha256(json.dumps([str(round_id), str(key)], separators=(",", ":")).encode()).digest(), key


def select_winner(scores: Mapping[Hotkey, float], round_id: UUID) -> Hotkey:
    """Pick the highest score; ties go to the smallest SHA-256 of the compact JSON `[round_id, hotkey]`.

    Raises:
        ValueError: Scores are empty, non-finite or outside [0, 1].
    """
    if not scores or any(not isfinite(score) or not 0 <= score <= 1 for score in scores.values()):
        raise ValueError("Allocation requires nonempty finite scores in [0, 1]")
    highest = max(scores.values())
    return min((key for key, score in scores.items() if score == highest), key=lambda key: tie_break(round_id, key))


def winner_weights(scores: Mapping[Hotkey, float], round_id: UUID) -> dict[Hotkey, Weight]:
    """Allocate 90% to one deterministic winner and share 10% among the remaining miners.

    Raises:
        ValueError: Scores are empty, non-finite or outside [0, 1].
    """
    winner = select_winner(scores, round_id)
    if len(scores) == 1:
        return {winner: Weight(1.0)}
    return {key: Weight(0.9 if key == winner else 0.1 / (len(scores) - 1)) for key in sorted(scores)}


class WeightCalculation(Record):
    """Latest calculated request, not an acknowledgement or evidence of on-chain inclusion."""

    round_id: UUID
    calculated_at: UtcTime
    membership_block: NonnegativeInt
    epoch_start: int
    epoch_end: int
    policy: Literal["winner-90-10"] = "winner-90-10"
    winner: MinerHotkey
    tie_rule: Literal["sha256-json-round-hotkey"] = "sha256-json-round-hotkey"
    uids: dict[MinerHotkey, NonnegativeInt]
    weights: dict[MinerHotkey, Score]


@dataclass(frozen=True)
class RoundScore:
    """A miner's round score with its category scores, or without them when it is the mean of its task scores."""

    score: float
    categories: Mapping[str, float] | None


def round_scores(accepted: Sequence[AcceptedResult]) -> dict[Hotkey, RoundScore]:
    """Score each miner: every category is averaged over its tasks by their weights, then categories equally.

    A miner with a result that has no category weights (fixture mode, judges before them) scores the mean of its
    task scores, as rounds did then, and has no category scores.
    """
    grouped: dict[Hotkey, list[AcceptedResult]] = {}
    for result in accepted:
        grouped.setdefault(Hotkey(result.miner_hotkey), []).append(result)
    rounds: dict[Hotkey, RoundScore] = {}
    for key, results in grouped.items():
        if any(result.category_weights is None for result in results):
            rounds[key] = RoundScore(fsum(result.score for result in results) / len(results), None)
            continue
        categories: dict[str, list[tuple[float, int]]] = {}
        for result in results:
            for name, score in (result.categories or {}).items():
                categories.setdefault(name, []).append((score, (result.category_weights or {})[name]))
        # Exact fractions: a weight that cancels out, as in a single task, must not change the score by rounding.
        means = {
            name: float(
                sum((Fraction(score) * weight for score, weight in pairs), Fraction()) / sum(w for _, w in pairs)
            )
            for name, pairs in sorted(categories.items())
        }
        rounds[key] = RoundScore(fsum(means.values()) / len(means), means)
    return rounds


class Weigher:
    """Read the shared task provider's repository; only the newest completed round supplies scores."""

    def __init__(self, store: FileTaskResultStore, membership: Callable[[], Membership]):
        self.store, self.membership = store, membership

    def select(self) -> tuple[UUID, Membership, dict[Hotkey, float]]:
        """Use the newest completed round if any miner was fully evaluated, then filter by registration.

        Raises:
            NoUsableScores: No retained history or no remaining registered recipients.
        """
        usable = self.store.repository.latest_usable_round()
        if usable is None:
            raise NoUsableScores("No completed round with accepted scores")
        plan, accepted = usable
        current = self.membership()
        scores = {key: result.score for key, result in round_scores(accepted).items() if key in current.uids}
        if not scores:
            raise NoUsableScores("No accepted hotkeys remain registered")
        return plan.round_id, current, scores

    def calculate(self, bundle: WeightsCalculationBundle) -> Mapping[Hotkey, Weight]:
        """Recompute at the setter and revalidate membership immediately before returning.

        Raises:
            ValueError: The setter was wired to a different store.
            RegistrationChanged: Registration moved during calculation; no mapping is submitted.
        """
        with _latency.time():
            try:
                if bundle.tasks_result_store is not self.store:
                    raise ValueError("Weight setter must share the factory/evaluation result store")
                round_id, initial, scores = self.select()
                weights = winner_weights(scores, round_id)
                final = self.membership()
                if dict(initial.uids) != dict(final.uids):
                    raise RegistrationChanged("Membership changed during weight calculation")
                self.store.files.replace(
                    "control/weight-calculation.json",
                    WeightCalculation(
                        round_id=round_id,
                        calculated_at=datetime.now(UTC),
                        membership_block=final.block,
                        epoch_start=bundle.epoch.first_block,
                        epoch_end=bundle.epoch.last_block,
                        winner=max(weights, key=lambda key: weights[key]),
                        uids={key: final.uids[key] for key in weights},
                        weights={str(key): float(value) for key, value in weights.items()},
                    ),
                )
            except Exception:
                _events.labels("error").inc()
                raise
            _events.labels("calculated").inc()
            _logger.info(
                "weights_calculated",
                round_id=str(round_id),
                recipients=len(weights),
                membership_block=final.block,
                winner=max(weights, key=lambda key: weights[key]),
            )
            return weights
