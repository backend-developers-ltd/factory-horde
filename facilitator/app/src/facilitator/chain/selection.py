"""The factory the facilitator's calls to the runner name, and what it knows of the chain it follows."""

from dataclasses import dataclass
from datetime import datetime

from django.conf import settings

from facilitator.core.errors import ServiceBusyError
from facilitator.factory.values import Factory

from .models import STATE_ID, ChainState
from .values import followed_netuid

NO_FACTORY_AVAILABLE = "No factory is available right now. Try again later."


def factory_to_use() -> Factory | None:
    """The factory a call to the runner names: None when the facilitator follows no chain, so the runner's
    default factory answers, otherwise the factory in use.

    Raises `ServiceBusyError` while the facilitator follows a chain but never chose a factory from it.
    """
    if not settings.CHAIN:
        return None
    state = ChainState.objects.filter(pk=STATE_ID).first()
    factory = None if state is None else state.factory_in_use
    if factory is None:
        raise ServiceBusyError(NO_FACTORY_AVAILABLE)
    return factory


def factory_in_use_changes() -> bool | None:
    """Whether the factory in use can change an existing project: None while unknown, which it always is when the
    facilitator follows no chain."""
    if not settings.CHAIN:
        return None
    state = ChainState.objects.filter(pk=STATE_ID).first()
    if state is None or state.factory_in_use is None:
        return None
    return state.factory_changes


@dataclass(frozen=True)
class ListedFactory:
    miner_hotkey: str
    image: str
    incentive: float
    state: str | None


@dataclass(frozen=True)
class ChainOverview:
    """The chain the facilitator follows and its factories as the last successful read found them, best first."""

    chain: str
    netuid: int
    mechanism_id: int
    block: int | None
    read_at: datetime | None
    factories: tuple[ListedFactory, ...]


def chain_overview() -> ChainOverview | None:
    """None when the facilitator follows no chain."""
    if not settings.CHAIN:
        return None
    state = ChainState.objects.filter(pk=STATE_ID).first() or ChainState(pk=STATE_ID)
    return ChainOverview(
        chain=settings.CHAIN,
        netuid=followed_netuid(),
        mechanism_id=settings.CHAIN_MECHANISM_ID,
        block=state.block,
        read_at=state.read_at,
        factories=tuple(ListedFactory(**entry) for entry in state.factories),
    )
