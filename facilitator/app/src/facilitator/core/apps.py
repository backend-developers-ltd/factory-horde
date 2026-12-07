from django.apps import AppConfig

from .spa import validate_chain_setting


class CoreConfig(AppConfig):
    """Shared parts of the facilitator; refuses to start with an unknown `CHAIN` setting."""

    name = "facilitator.core"

    def ready(self) -> None:
        validate_chain_setting()
