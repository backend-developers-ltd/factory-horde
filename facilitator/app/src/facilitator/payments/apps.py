from django.apps import AppConfig

from .methods import validate_payment_settings


class PaymentsConfig(AppConfig):
    """Payment methods for builds; refuses to start with an unusable `PAYMENT_METHODS` setting."""

    name = "facilitator.payments"

    def ready(self) -> None:
        validate_payment_settings()
