"""Payment methods for builds.

A method turns what the user gave on the review page into the credentials the factory builds with.
`PAYMENT_METHODS` lists every method; the `PAYMENT_METHODS` setting decides which ones are offered.
"""

from abc import ABC, abstractmethod

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from facilitator.core.errors import InvalidInputError
from facilitator.factory.values import ApiKey, BuildCredentials

METHOD_UNAVAILABLE = "This payment method is not available."
API_KEY_MISSING = "Enter your API key."


class PaymentMethod(ABC):
    code: str
    label: str
    description: str
    requires_api_key: bool
    staff_only: bool = False

    @abstractmethod
    def authorize(self, api_key: ApiKey | None) -> BuildCredentials:
        """Credentials for a build paid this way; raises `InvalidInputError` when the user's input is not enough."""


class BringYourOwnKey(PaymentMethod):
    """The factory spends the user's own LLM API key. The key is never checked, stored or shown again."""

    code = "byok"
    label = "Bring your own key"
    description = (
        "Paste a Claude subscription token from claude setup-token, or an API key from Claude Console. "
        "The factory uses it for this build only."
    )
    requires_api_key = True

    def authorize(self, api_key: ApiKey | None) -> BuildCredentials:
        if api_key is None or not api_key.secret.strip():
            raise InvalidInputError({"api_key": API_KEY_MISSING})
        return BuildCredentials(api_key=ApiKey(api_key.secret.strip()))


class FreeOfCharge(PaymentMethod):
    """The facilitator pays with its own key (`FREE_BUILD_API_KEY`); for internal testing by staff only."""

    code = "free"
    label = "Free of charge"
    description = "For internal testing. The facilitator pays for this build with its own key."
    requires_api_key = False
    staff_only = True

    def authorize(self, api_key: ApiKey | None) -> BuildCredentials:
        return BuildCredentials(api_key=ApiKey(settings.FREE_BUILD_API_KEY))


PAYMENT_METHODS: tuple[PaymentMethod, ...] = (BringYourOwnKey(), FreeOfCharge())


def offered_payment_methods(*, staff: bool) -> list[PaymentMethod]:
    """The methods a visitor may choose from, in display order."""
    return [
        method
        for method in PAYMENT_METHODS
        if method.code in settings.PAYMENT_METHODS and (staff or not method.staff_only)
    ]


def offered_payment_method(code: str, *, staff: bool) -> PaymentMethod:
    for method in offered_payment_methods(staff=staff):
        if method.code == code:
            return method
    raise InvalidInputError({"payment_method": METHOD_UNAVAILABLE})


def validate_payment_settings() -> None:
    """Raise `ImproperlyConfigured` when the `PAYMENT_METHODS` setting cannot work."""
    unknown = set(settings.PAYMENT_METHODS) - {method.code for method in PAYMENT_METHODS}
    if unknown:
        raise ImproperlyConfigured(f"PAYMENT_METHODS lists unknown payment methods: {', '.join(sorted(unknown))}")
    if FreeOfCharge.code in settings.PAYMENT_METHODS and not settings.FREE_BUILD_API_KEY:
        raise ImproperlyConfigured("PAYMENT_METHODS enables `free`, which needs FREE_BUILD_API_KEY to be set")
