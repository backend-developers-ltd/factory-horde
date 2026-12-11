"""The stocks a build can bring the user's key for: the runner lists them, the facilitator names none itself.

The list is kept in the cache for `STOCKS_KEPT`. A runner that does not answer, or answers outside the protocol,
offers none for `NO_STOCKS_KEPT`, so that pages load without waiting for it and builds start as without a stock.
"""

from datetime import timedelta

import structlog
from django.core.cache import cache

from facilitator.core.errors import InvalidInputError
from facilitator.core.redaction import redacted_repr
from facilitator.factory import providers
from facilitator.factory.errors import FactoryError
from facilitator.factory.values import OfferedStock, StockCredentials

logger = structlog.get_logger(__name__)

STOCKS_CACHE_KEY = "factory:stocks"
STOCKS_KEPT = timedelta(minutes=5)
NO_STOCKS_KEPT = timedelta(seconds=30)
STOCK_UNAVAILABLE = "This stock is not available."
STOCK_KEY_MISSING = "Enter your key for this stock."


def offered_stocks() -> tuple[OfferedStock, ...]:
    """The runner's stocks, as it last listed them; none while it cannot list them."""
    stocks: tuple[OfferedStock, ...] | None = cache.get(STOCKS_CACHE_KEY)
    if stocks is not None:
        return stocks
    try:
        stocks, kept = providers.factory_contact().list_stocks(), STOCKS_KEPT
    except FactoryError as error:
        logger.warning("Could not list the factory runner's stocks", error=redacted_repr(error))
        stocks, kept = (), NO_STOCKS_KEPT
    cache.set(STOCKS_CACHE_KEY, stocks, timeout=kept.total_seconds())
    return stocks


def offered_stock(requested: StockCredentials) -> StockCredentials:
    """The stock the user picked, once it is one of the offered stocks and has a key; raises `InvalidInputError`
    otherwise. The key is not checked any further: the runner sends it on as it is."""
    if requested.provider not in {stock.provider for stock in offered_stocks()}:
        raise InvalidInputError({"stock": STOCK_UNAVAILABLE})
    if not requested.api_key.secret.strip():
        raise InvalidInputError({"stock": STOCK_KEY_MISSING})
    return requested
