from django.apps import AppConfig


class ChainConfig(AppConfig):
    """The chain the facilitator follows: reading it through Pylon and choosing the factory in use."""

    name = "facilitator.chain"
