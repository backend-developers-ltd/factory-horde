"""Values read from the chain, independent of Pylon's models."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum


@dataclass(frozen=True)
class SubnetRead:
    """One read of the subnet: the commitments' block, every registered hotkey's incentive on the mechanism the
    facilitator follows, and the hex commitment of each hotkey that has one."""

    block: int
    incentives: Mapping[str, float]
    commitments: Mapping[str, str]


class FactoryState(StrEnum):
    """What the last sync learned about a factory on the chain; a factory it did not ask about has none."""

    IN_USE = "in_use"
    NO_INTERVIEW = "no_interview"
    PREPARING = "preparing"
    FAILED = "failed"
