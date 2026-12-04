from django.apps import AppConfig


class FactoryConfig(AppConfig):
    """The factory contact layer; an app only to provide the fake runner's management command."""

    name = "facilitator.factory"
