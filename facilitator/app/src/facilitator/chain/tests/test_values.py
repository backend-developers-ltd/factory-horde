from typing import Any

import pytest
from django.core.exceptions import ImproperlyConfigured

from facilitator.chain.values import followed_netuid


def test_followed_netuid_is_the_configured_subnet(settings: Any) -> None:
    settings.CHAIN_NETUID = 11

    assert followed_netuid() == 11


def test_followed_netuid_is_refused_without_a_subnet(settings: Any) -> None:
    settings.CHAIN_NETUID = None

    with pytest.raises(ImproperlyConfigured, match="CHAIN_NETUID is not set"):
        followed_netuid()
