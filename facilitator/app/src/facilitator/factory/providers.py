"""Access to the factory contact; tests replace `factory_contact` with one returning a mock."""

from django.conf import settings

from .contact import FactoryContact
from .http_contact import HttpFactoryContact, RunnerTimeouts

_contact_instance: FactoryContact | None = None


def factory_contact() -> FactoryContact:
    global _contact_instance
    if _contact_instance is None:
        _contact_instance = HttpFactoryContact(
            base_url=settings.FACTORY_RUNNER_URL,
            token=settings.FACTORY_RUNNER_TOKEN,
            timeouts=RunnerTimeouts(
                turn=settings.FACTORY_TURN_TIMEOUT,
                start_build=settings.FACTORY_START_TIMEOUT,
                other=settings.FACTORY_REQUEST_TIMEOUT,
                archive=settings.FACTORY_ARCHIVE_TIMEOUT,
            ),
            turn_poll_interval=settings.FACTORY_TURN_POLL_INTERVAL,
        )
    return _contact_instance
