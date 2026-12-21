"""Head-to-head ranking of the round's top group: every pair on every task shares 100 points between its miners."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import fsum
from uuid import UUID

from nexus.v1 import Hotkey

from validator.records import RankedMiner
from validator.weighing import tie_break

SHARES = {"looks": 35.0, "function": 35.0, "speed": 15.0, "cost": 15.0}
TOP_MARGIN = 0.1
# Two numbers (seconds, USD) closer than this fraction of the larger one split their share.
NUMBER_MARGIN = 0.1


@dataclass(frozen=True)
class Comparison:
    """One pair of the top group on one task: the fraction of each present part's share that `first` wins.

    A comparison without parts counts nothing.
    """

    first: Hotkey
    second: Hotkey
    parts: Mapping[str, float]


def top_group(scores: Mapping[Hotkey, float]) -> list[Hotkey]:
    """Miners whose solo round score is within the margin of the best; fewer than two means no ranking."""
    best = max(scores.values())
    return sorted(key for key, score in scores.items() if score >= best - TOP_MARGIN - 1e-9)


def looks_part(first: Hotkey, answers: Sequence[str]) -> float:
    """Both orders naming the same miner give it the whole share; differing answers split it."""
    return sum(answer == first for answer in answers) / len(answers)


def number_part(first: float | None, second: float | None) -> float | None:
    """The smaller number wins unless both are within the margin of the larger; None when either is unknown."""
    if first is None or second is None:
        return None
    if abs(first - second) <= NUMBER_MARGIN * max(first, second):
        return 0.5
    return 1.0 if first < second else 0.0


def rank(scores: Mapping[Hotkey, float], round_id: UUID, comparisons: Sequence[Comparison]) -> tuple[RankedMiner, ...]:
    """Order the top group by mean points over its pairs and tasks, then by solo score, then by the round's hash.

    Present parts keep their proportions and are scaled to 100 per pair and task; an absent part counts nothing.
    """
    group = top_group(scores)
    if len(group) < 2:
        return ()
    sums: dict[Hotkey, dict[str, list[float]]] = {key: {"total": []} for key in group}
    for comparison in (comparison for comparison in comparisons if comparison.parts):
        present = fsum(SHARES[name] for name in comparison.parts)
        for key, first in ((comparison.first, True), (comparison.second, False)):
            won = {name: SHARES[name] * (share if first else 1 - share) for name, share in comparison.parts.items()}
            sums[key]["total"].append(100 * fsum(won.values()) / present)
            for name, value in won.items():
                sums[key].setdefault(name, []).append(100 * value / present)
    points = {
        key: {name: fsum(values) / max(len(parts["total"]), 1) for name, values in parts.items()}
        for key, parts in sums.items()
    }
    order = sorted(group, key=lambda key: (-points[key]["total"], -scores[key], tie_break(round_id, key)))
    return tuple(RankedMiner(miner_hotkey=key, points=points[key]) for key in order)
