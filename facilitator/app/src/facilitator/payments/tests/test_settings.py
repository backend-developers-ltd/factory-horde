import pytest
from django.core.exceptions import ImproperlyConfigured

from facilitator.payments.methods import validate_payment_settings


@pytest.mark.parametrize(
    ("methods", "free_key", "message"),
    [
        (["byok", "card"], "", "PAYMENT_METHODS lists unknown payment methods: card"),
        (["byok", "free"], "", "PAYMENT_METHODS enables `free`, which needs FREE_BUILD_API_KEY to be set"),
    ],
)
def test_unusable_payment_settings_stop_the_application(settings, methods, free_key, message):
    settings.PAYMENT_METHODS = methods
    settings.FREE_BUILD_API_KEY = free_key

    with pytest.raises(ImproperlyConfigured) as raised:
        validate_payment_settings()

    assert str(raised.value) == message


@pytest.mark.parametrize(("methods", "free_key"), [(["byok"], ""), (["byok", "free"], "sk-own-key"), ([], "")])
def test_usable_payment_settings_are_accepted(settings, methods, free_key):
    settings.PAYMENT_METHODS = methods
    settings.FREE_BUILD_API_KEY = free_key

    validate_payment_settings()
