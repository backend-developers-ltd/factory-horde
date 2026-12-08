"""Values read from the chain, independent of Pylon's models, and the subnet they are read from."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


def followed_netuid() -> int:
    """The subnet of the chain the facilitator follows.

    Raises `ImproperlyConfigured` without `CHAIN_NETUID`. The application refuses to start with `CHAIN` set and no
    subnet, so code that runs only while a chain is followed never sees that.
    """
    netuid = settings.CHAIN_NETUID
    if netuid is None:
        raise ImproperlyConfigured("CHAIN_NETUID is not set")
    return int(netuid)


@dataclass(frozen=True)
class SubnetRead:
    """One read of the subnet: the commitments' block, every registered hotkey's incentive on the mechanism the
    facilitator follows, and the hex commitment of each hotkey that has one."""

    block: int
    incentives: Mapping[str, float]
    commitments: Mapping[str, str]


class FactoryState(StrEnum):
    """A listed factory's state: the factory in use has one, the others none."""

    IN_USE = "in_use"
