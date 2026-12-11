"""Everything the web client offers the visitor to choose from, and the limits of what they may enter."""

from dataclasses import dataclass

from facilitator.builds.stocks import offered_stocks
from facilitator.factory.values import OfferedStock
from facilitator.payments.methods import PaymentMethod, offered_payment_methods
from facilitator.projects.catalog import APP_TYPES, EXPERIENCE_LEVELS, AppType, ExperienceLevel
from facilitator.projects.models import DESCRIPTION_MAX_LENGTH, MESSAGE_MAX_LENGTH, NAME_MAX_LENGTH


@dataclass(frozen=True)
class Limits:
    name_max_length: int
    description_max_length: int
    message_max_length: int


@dataclass(frozen=True)
class Catalog:
    experience_levels: tuple[ExperienceLevel, ...]
    app_types: tuple[AppType, ...]
    payment_methods: list[PaymentMethod]
    # the stocks a build may bring the user's key for, whatever the payment method
    stocks: tuple[OfferedStock, ...]
    limits: Limits


def visitor_catalog(*, staff: bool) -> Catalog:
    return Catalog(
        experience_levels=EXPERIENCE_LEVELS,
        app_types=APP_TYPES,
        payment_methods=offered_payment_methods(staff=staff),
        stocks=offered_stocks(),
        limits=Limits(
            name_max_length=NAME_MAX_LENGTH,
            description_max_length=DESCRIPTION_MAX_LENGTH,
            message_max_length=MESSAGE_MAX_LENGTH,
        ),
    )
