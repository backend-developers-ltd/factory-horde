"""Access to the chain contact; tests replace `chain_contact` with one returning a mock."""

from django.conf import settings

from .contact import ChainContact
from .pylon_contact import PylonChainContact
from .values import followed_netuid

_contact_instance: ChainContact | None = None


def chain_contact() -> ChainContact:
    global _contact_instance
    if _contact_instance is None:
        _contact_instance = PylonChainContact(
            address=settings.CHAIN_PYLON_URL,
            token=settings.CHAIN_PYLON_TOKEN,
            netuid=followed_netuid(),
            mechanism_id=settings.CHAIN_MECHANISM_ID,
        )
    return _contact_instance
