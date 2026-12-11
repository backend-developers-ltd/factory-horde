import logging
from datetime import timedelta

import pytest

from facilitator.core.testing import SessionApiClient
from facilitator.factory.errors import FactoryReplyError, FactoryUnreachableError
from facilitator.factory.values import OfferedStock

LAYMAN = {
    "code": "layman",
    "label": "Layman",
    "tagline": "I know what I want, not how it gets built. Plain words, please.",
    "audience": "Little or no technical experience · shop owner, office manager",
    "example_questions": [
        "What should a visitor be able to do on your site?",
        "Do you have a logo or photos you'd like to use?",
        "Should people be able to contact you from the site?",
    ],
}
BYOK = {
    "code": "byok",
    "label": "Bring your own key",
    "description": (
        "Paste a Claude API key from Claude Console, or an OpenRouter API key. The factory uses it for this build only."
    ),
    "requires_api_key": True,
}
FREE = {
    "code": "free",
    "label": "Free of charge",
    "description": "For internal testing. The facilitator pays for this build with its own key.",
    "requires_api_key": False,
}


def test_catalog_lists_levels_types_default_payment_method_and_limits(api):
    response = api.get("/api/v0/catalog/")

    assert response.status_code == 200
    catalog = response.json()
    assert catalog["experience_levels"][0] == LAYMAN
    assert [level["code"] for level in catalog["experience_levels"]] == ["layman", "intermediate", "expert"]
    assert [level["label"] for level in catalog["experience_levels"]] == ["Layman", "Intermediate", "Expert"]
    assert [len(level["example_questions"]) for level in catalog["experience_levels"]] == [3, 3, 3]
    assert [(app_type["code"], app_type["label"]) for app_type in catalog["app_types"]] == [
        ("static_website", "Static website"),
        ("full_stack_web_app", "Full-stack web app"),
    ]
    assert catalog["payment_methods"] == [BYOK]
    assert catalog["stocks"] == []
    assert catalog["limits"] == {"name_max_length": 120, "description_max_length": 10_000, "message_max_length": 4_000}


def test_catalog_sets_the_csrf_cookie(db):
    client = SessionApiClient()

    response = client.get("/api/v0/catalog/")

    assert response.cookies["csrftoken"].value == client.cookies["csrftoken"].value != ""


@pytest.mark.usefixtures("free_builds_enabled")
def test_free_method_is_offered_to_staff_only(api, staff_api):
    assert api.get("/api/v0/catalog/").json()["payment_methods"] == [BYOK]
    assert staff_api.get("/api/v0/catalog/").json()["payment_methods"] == [BYOK, FREE]


def test_free_method_is_not_offered_to_staff_by_default(staff_api):
    assert staff_api.get("/api/v0/catalog/").json()["payment_methods"] == [BYOK]


def test_no_payment_methods_when_none_is_enabled(api, settings):
    settings.PAYMENT_METHODS = []

    assert api.get("/api/v0/catalog/").json()["payment_methods"] == []


EXAMPLE_STOCK = OfferedStock(provider="example", label="Example stock")


def test_catalog_lists_the_runners_stocks_and_keeps_them_for_five_minutes(api, factory, clock, stocks_cache):
    factory.stocks = (EXAMPLE_STOCK, OfferedStock(provider="other", label="Other stock"))
    stocks_cache.clear()
    listed_before = factory.stock_listings
    first = api.get("/api/v0/catalog/").json()["stocks"]
    factory.stocks = ()
    clock.tick(timedelta(minutes=4, seconds=59))
    kept = api.get("/api/v0/catalog/").json()["stocks"]
    clock.tick(timedelta(seconds=2))

    assert (
        first
        == kept
        == [
            {"provider": "example", "label": "Example stock"},
            {"provider": "other", "label": "Other stock"},
        ]
    )
    assert api.get("/api/v0/catalog/").json()["stocks"] == []
    assert factory.stock_listings == listed_before + 2


@pytest.mark.parametrize(
    "error", [FactoryUnreachableError("Could not connect"), FactoryReplyError("stock list is not a JSON object")]
)
def test_catalog_offers_no_stocks_for_a_short_while_when_the_runner_cannot_list_them(
    api, factory, clock, caplog, stocks_cache, error
):
    caplog.set_level(logging.WARNING)
    factory.stocks = error
    stocks_cache.clear()
    failed = api.get("/api/v0/catalog/")
    factory.stocks = (EXAMPLE_STOCK,)
    clock.tick(timedelta(seconds=29))
    still_none = api.get("/api/v0/catalog/").json()["stocks"]
    clock.tick(timedelta(seconds=2))

    assert (failed.status_code, failed.json()["stocks"], still_none) == (200, [], [])
    assert "Could not list the factory runner's stocks" in caplog.text
    assert api.get("/api/v0/catalog/").json()["stocks"] == [{"provider": "example", "label": "Example stock"}]
