"""Following the chain: reading its factories and choosing the factory in use.

A sync reads the subnet, then asks the runner to get the candidates' images ready, best first, until one is ready
and interviews; that one becomes the factory in use. A candidate still being prepared, or a runner that cannot be
asked, ends the walk with the factory in use unchanged. The factory in use stays until another one is chosen, even
when the chain lists it no more.
"""

from dataclasses import asdict, dataclass

import structlog
from django.db import transaction
from django.utils import timezone

from facilitator.factory import providers as factory_providers
from facilitator.factory.errors import FactoryError
from facilitator.factory.values import Factory, FactoryReadinessStatus

from . import providers
from .contact import ChainReadError
from .envelopes import decode_reference
from .metrics import chain_read_duration, chain_syncs
from .models import STATE_ID, ChainState
from .selection import ListedFactory
from .values import FactoryState, SubnetRead

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class Candidate:
    factory: Factory
    incentive: float


def sync_chain() -> None:
    try:
        with chain_read_duration.time():
            subnet = providers.chain_contact().read_subnet()
    except ChainReadError as error:
        chain_syncs.labels("read_failed").inc()
        logger.warning("Chain could not be read; the last read and the factory in use stay", error=repr(error))
        return
    candidates = _candidates(subnet)
    previous = _stored_state().factory_in_use
    chosen, states, runner_failed = _walk(candidates)
    in_use = chosen or previous
    listed = [
        ListedFactory(
            miner_hotkey=candidate.factory.miner_hotkey,
            image=candidate.factory.image,
            incentive=candidate.incentive,
            state=FactoryState.IN_USE if candidate.factory == in_use else states.get(candidate.factory),
        )
        for candidate in candidates
    ]
    if in_use is not None and all(candidate.factory != in_use for candidate in candidates):
        listed.append(ListedFactory(in_use.miner_hotkey, in_use.image, 0.0, FactoryState.IN_USE))
    with transaction.atomic():
        state, _ = ChainState.objects.select_for_update().get_or_create(pk=STATE_ID)
        state.block = subnet.block
        state.read_at = timezone.now()
        state.factories = [asdict(entry) for entry in listed]
        if in_use is not None:
            state.miner_hotkey, state.image = in_use.miner_hotkey, in_use.image
        state.save()
    if in_use is not None and in_use != previous:
        logger.info(
            "Factory in use changed",
            old_miner_hotkey=previous.miner_hotkey if previous else None,
            old_image=previous.image if previous else None,
            new_miner_hotkey=in_use.miner_hotkey,
            new_image=in_use.image,
            block=subnet.block,
        )
    chain_syncs.labels("runner_failed" if runner_failed else "changed" if in_use != previous else "unchanged").inc()


def _candidates(subnet: SubnetRead) -> list[Candidate]:
    """Registered hotkeys with incentive and exactly one valid FactoryHorde envelope, best first."""
    candidates = []
    for hotkey, commitment in subnet.commitments.items():
        incentive = subnet.incentives.get(hotkey)
        if incentive is None or incentive <= 0:
            continue
        try:
            image = decode_reference(commitment)
        except ValueError as error:
            logger.debug("Commitment is no FactoryHorde submission", miner_hotkey=hotkey, reason=str(error))
            continue
        candidates.append(Candidate(Factory(image=image, miner_hotkey=hotkey), incentive))
    return sorted(candidates, key=lambda candidate: (-candidate.incentive, candidate.factory.miner_hotkey))


def _walk(candidates: list[Candidate]) -> tuple[Factory | None, dict[Factory, FactoryState], bool]:
    """Ask the runner about the candidates, best first: the chosen factory, the states of those skipped or still
    being prepared, and whether the runner failed."""
    states: dict[Factory, FactoryState] = {}
    contact = factory_providers.factory_contact()
    for candidate in candidates:
        factory = candidate.factory
        try:
            readiness = contact.prepare_factory(factory.image)
        except FactoryError as error:
            logger.warning(
                "Factory runner could not prepare a factory; the factory in use stays",
                miner_hotkey=factory.miner_hotkey,
                image=factory.image,
                error=repr(error),
            )
            return None, states, True
        match readiness.status:
            case FactoryReadinessStatus.READY if readiness.interviews:
                return factory, states, False
            case FactoryReadinessStatus.READY:
                states[factory] = FactoryState.NO_INTERVIEW
            case FactoryReadinessStatus.FAILED:
                states[factory] = FactoryState.FAILED
                logger.info(
                    "Factory runner failed to prepare a factory",
                    miner_hotkey=factory.miner_hotkey,
                    image=factory.image,
                    error=readiness.error,
                )
            case FactoryReadinessStatus.PREPARING:
                states[factory] = FactoryState.PREPARING
                return None, states, False
    return None, states, False


def _stored_state() -> ChainState:
    return ChainState.objects.filter(pk=STATE_ID).first() or ChainState(pk=STATE_ID)
