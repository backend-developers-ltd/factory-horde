"""Following the chain: reading its factories and choosing the factory in use.

A sync reads the subnet and makes the best candidate the factory in use, whatever the runner says about it; it asks
the runner to get that factory's image ready before a customer's first turn, and keeps whether the runner found it
able to change projects. Without candidates the factory in use
stays, even when the chain lists it no more. Staff can name a miner in the admin whose committed factory is used
instead, whatever its incentive; without a valid commitment of that miner the sync chooses as without it.
"""

from dataclasses import asdict, dataclass

import structlog
from django.db import transaction
from django.utils import timezone

from facilitator.factory import providers as factory_providers
from facilitator.factory.errors import FactoryError
from facilitator.factory.values import Factory, FactoryReadiness, FactoryReadinessStatus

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
    stored = _stored_state()
    previous = stored.factory_in_use
    chosen = _override(subnet, stored.override_miner_hotkey) or (candidates[0].factory if candidates else None)
    changes = stored.factory_changes
    if chosen is not None:
        in_use: Factory | None = chosen
        readiness = _prepare(chosen)
        runner_failed = readiness is None
        if readiness is not None and readiness.status == FactoryReadinessStatus.READY:
            changes = readiness.changes
        elif chosen != previous:
            changes = None
    else:
        in_use, runner_failed = previous, False
    listed = [
        ListedFactory(
            miner_hotkey=candidate.factory.miner_hotkey,
            image=candidate.factory.image,
            incentive=candidate.incentive,
            state=FactoryState.IN_USE if candidate.factory == in_use else None,
        )
        for candidate in candidates
    ]
    if in_use is not None and all(candidate.factory != in_use for candidate in candidates):
        listed.append(ListedFactory(in_use.miner_hotkey, in_use.image, 0.0, FactoryState.IN_USE))
    with transaction.atomic():
        # read again under a lock, so an override staff saved since the read above is kept as it is
        state, _ = ChainState.objects.select_for_update().get_or_create(pk=STATE_ID)
        state.block = subnet.block
        state.read_at = timezone.now()
        state.factories = [asdict(entry) for entry in listed]
        if in_use is not None:
            state.miner_hotkey, state.image, state.factory_changes = in_use.miner_hotkey, in_use.image, changes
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


def _override(subnet: SubnetRead, hotkey: str) -> Factory | None:
    """The factory committed by the miner staff named in the admin, if it committed a valid one."""
    if not hotkey:
        return None
    try:
        if hotkey not in subnet.commitments:
            raise ValueError("No commitment")
        image = decode_reference(subnet.commitments[hotkey])
    except ValueError as error:
        logger.warning(
            "Overriding miner has no usable factory; the best candidate is used", miner_hotkey=hotkey, reason=str(error)
        )
        return None
    return Factory(image=image, miner_hotkey=hotkey)


def _prepare(factory: Factory) -> FactoryReadiness | None:
    """Ask the runner to get the factory's image ready; None when the runner could not be asked."""
    try:
        readiness = factory_providers.factory_contact().prepare_factory(factory.image)
    except FactoryError as error:
        logger.warning(
            "Factory runner could not prepare the factory in use",
            miner_hotkey=factory.miner_hotkey,
            image=factory.image,
            error=repr(error),
        )
        return None
    if readiness.status == FactoryReadinessStatus.FAILED:
        logger.info(
            "Factory runner failed to prepare a factory",
            miner_hotkey=factory.miner_hotkey,
            image=factory.image,
            error=readiness.error,
        )
    return readiness


def _stored_state() -> ChainState:
    return ChainState.objects.filter(pk=STATE_ID).first() or ChainState(pk=STATE_ID)
