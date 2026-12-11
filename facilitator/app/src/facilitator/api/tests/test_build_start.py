import json
import logging

import pytest
from django.contrib.sessions.models import Session
from django.core import serializers
from prometheus_client import REGISTRY

from facilitator.builds.models import Build
from facilitator.factory.errors import FactoryOutcomeUnknownError, FactoryRejectedError, FactoryUnreachableError
from facilitator.factory.testing.mock_contact import StartBuildCall
from facilitator.factory.values import ApiKey, BuildCredentials, BuildId, OfferedStock, StockCredentials
from facilitator.factory.wire import decode_runner_message, replace_disallowed_characters
from facilitator.projects.models import Message, Project

from .scenario import (
    API_KEY,
    FREE_BUILD_API_KEY,
    PROPOSAL,
    REFUSAL,
    SPECIFICATION,
    chat_message,
    expected_build,
    expected_plan,
    expected_project,
)

BUILD_PATH = "/api/v0/project/build/"
BYOK = {"payment_method": "byok", "api_key": API_KEY}
METHOD_UNAVAILABLE = {"payment_method": ["This payment method is not available."]}
NOT_STARTED = "We couldn't start the build: {reason}. Nothing was started, so you can try again."


def started_builds(payment_method: str) -> float:
    return REGISTRY.get_sample_value("facilitator_builds_started_total", {"payment_method": payment_method}) or 0.0


def test_paying_with_an_own_key_starts_the_build(proposed, factory, ids):
    started_before = started_builds("byok")

    response = proposed.post(BUILD_PATH, BYOK)

    assert response.status_code == 201
    assert response.json() == expected_project(
        ids.project,
        step="build",
        locked=True,
        interview=response.json()["interview"],
        plan=expected_plan(ids.project, 4, PROPOSAL),
        build=expected_build(status="waiting"),
    )
    assert response.json()["interview"]["can_send"] is False
    assert factory.calls[-1] == StartBuildCall(
        BuildId(ids.build), SPECIFICATION, BuildCredentials(ApiKey(API_KEY)), None
    )
    assert started_builds("byok") == started_before + 1


def test_the_key_is_passed_on_without_surrounding_whitespace(proposed, factory):
    proposed.post(BUILD_PATH, {"payment_method": "byok", "api_key": f"  {API_KEY}\n"})

    assert factory.calls[-1].credentials == BuildCredentials(ApiKey(API_KEY))


@pytest.mark.parametrize("data", [{"payment_method": "byok"}, {"payment_method": "byok", "api_key": " \t "}])
def test_an_empty_key_starts_nothing(proposed, factory, data):
    response = proposed.post(BUILD_PATH, data)

    assert (response.status_code, response.json()) == (400, {"api_key": ["Enter your API key."]})
    assert (Build.objects.count(), len(factory.calls)) == (0, 2)


@pytest.mark.parametrize(
    ("data", "errors"),
    [
        ({"api_key": API_KEY}, {"payment_method": ["Choose a payment method."]}),
        ({"payment_method": "card", "api_key": API_KEY}, METHOD_UNAVAILABLE),
        ({"payment_method": "free"}, METHOD_UNAVAILABLE),
        ({"payment_method": "b" * 33, "api_key": API_KEY}, METHOD_UNAVAILABLE),
        (
            {"payment_method": "byok", "api_key": "k" * 1_001},
            {"api_key": ["An API key can be at most 1000 characters long."]},
        ),
    ],
)
def test_unavailable_payment_methods_are_refused(proposed, data, errors):
    response = proposed.post(BUILD_PATH, data)

    assert (response.status_code, response.json()) == (400, errors)
    assert Build.objects.count() == 0


def test_a_method_disabled_after_the_review_opened_is_refused(proposed, settings):
    settings.PAYMENT_METHODS = []

    response = proposed.post(BUILD_PATH, BYOK)

    assert (response.status_code, response.json()) == (400, METHOD_UNAVAILABLE)


def test_free_builds_are_off_by_default_even_for_staff(staff_proposed):
    response = staff_proposed.post(BUILD_PATH, {"payment_method": "free"})

    assert (response.status_code, response.json()) == (400, METHOD_UNAVAILABLE)


@pytest.mark.usefixtures("free_builds_enabled")
def test_free_builds_use_the_facilitators_key_for_staff(staff_proposed, factory):
    response = staff_proposed.post(BUILD_PATH, {"payment_method": "free"})

    assert response.status_code == 201
    assert response.json()["build"] == expected_build(status="waiting", payment_method="free")
    assert factory.calls[-1].credentials == BuildCredentials(ApiKey(FREE_BUILD_API_KEY))


@pytest.mark.usefixtures("free_builds_enabled")
def test_free_builds_are_refused_to_visitors(proposed):
    response = proposed.post(BUILD_PATH, {"payment_method": "free"})

    assert (response.status_code, response.json()) == (400, METHOD_UNAVAILABLE)


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (FactoryUnreachableError("Could not connect"), "the factory could not be reached"),
        (
            FactoryRejectedError("The specification is empty, key sk-ant-leaked-in-message."),
            "The specification is empty, key [redacted]",
        ),
    ],
)
def test_a_build_the_factory_did_not_start_can_be_paid_again(proposed, factory, ids, error, reason):
    factory.start_build_error = error

    refused = proposed.post(BUILD_PATH, BYOK)
    after_refusal = proposed.get("/api/v0/project/").json()
    factory.start_build_error = None
    retried = proposed.post(BUILD_PATH, BYOK)

    assert (refused.status_code, refused.json()) == (502, {"detail": NOT_STARTED.format(reason=reason)})
    assert (after_refusal["step"], after_refusal["locked"], after_refusal["build"]) == ("review", False, None)
    assert retried.status_code == 201
    assert list(Build.objects.values_list("id", flat=True)) == [ids.second_build]


def test_a_build_with_an_unknown_start_outcome_waits_for_the_sync(proposed, factory, ids):
    factory.start_build_error = FactoryOutcomeUnknownError("Read timed out")

    response = proposed.post(BUILD_PATH, BYOK)

    assert response.status_code == 201
    assert (response.json()["locked"], response.json()["build"]) == (True, expected_build(status="starting"))


def test_a_second_build_of_the_same_design_is_refused(building, factory):
    calls_before = len(factory.calls)

    response = building.post(BUILD_PATH, BYOK)

    assert (response.status_code, response.json()) == (409, {"detail": "The build has already started."})
    assert (Build.objects.count(), len(factory.calls)) == (1, calls_before)


@pytest.mark.parametrize(
    ("method", "path", "data"),
    [
        ("patch", "/api/v0/project/", {"name": "Changed"}),
        ("patch", "/api/v0/project/", {"step": "review"}),
        ("post", "/api/v0/project/interview/", None),
        ("post", "/api/v0/project/interview/messages/", {"text": "One more thing"}),
    ],
)
def test_a_paid_design_can_no_longer_change(building, method, path, data):
    response = getattr(building, method)(path, data)

    assert (response.status_code, response.json()) == (
        409,
        {"detail": "The build has started, so the design can no longer change."},
    )


def test_the_build_step_stays_reachable_after_payment(building):
    assert building.patch("/api/v0/project/", {"step": "build"}).json()["step"] == "build"


def test_a_build_needs_an_up_to_date_plan(proposed):
    proposed.patch("/api/v0/project/", {"description": "Something else entirely."})

    response = proposed.post(BUILD_PATH, BYOK)

    assert (response.status_code, response.json()) == (
        409,
        {"detail": "You changed your brief. Go back to the interview so the factory can update the plan."},
    )


def test_details_added_after_a_refusal_are_in_the_plan_without_returning_to_the_interview(
    closed_after_proposal, factory, ids
):
    change = "I changed my brief.\nDescription:\nAlso show our phone number."
    closed_after_proposal.patch("/api/v0/project/", {"step": "idea"})
    closed_after_proposal.patch("/api/v0/project/", {"description": "Also show our phone number."})

    review = closed_after_proposal.patch("/api/v0/project/", {"step": "review"}).json()
    paid = closed_after_proposal.post(BUILD_PATH, BYOK).json()

    specification = f"{SPECIFICATION.rstrip()}\n\n## Additional details from the customer\n\n{change}\n"
    assert review["plan"] == expected_plan(ids.project, 4, PROPOSAL, later_changes=[change])
    assert paid["build"] == expected_build(specification=specification)
    assert paid["interview"]["messages"][-1] == chat_message(ids.project, 7, "brief_change", change)
    assert factory.calls[-1].specification == specification


def test_after_a_refusal_a_plan_with_a_blank_name_or_description_cannot_be_paid_for(closed_after_proposal):
    closed_after_proposal.patch("/api/v0/project/", {"step": "idea"})
    closed_after_proposal.patch("/api/v0/project/", {"name": "   ", "description": ""})

    review = closed_after_proposal.patch("/api/v0/project/", {"step": "review"})
    paid = closed_after_proposal.post(BUILD_PATH, BYOK)
    project = closed_after_proposal.get("/api/v0/project/").json()

    blank = {"detail": "Give your application a name and a description before you review the plan."}
    assert [(review.status_code, review.json()), (paid.status_code, paid.json())] == [(409, blank), (409, blank)]
    assert (project["step"], project["can_review"], project["build"]) == ("idea", False, None)


def test_details_added_after_a_refusal_are_part_of_the_built_specification(proposed, factory):
    factory.queue_interview_replies(REFUSAL)
    proposed.post("/api/v0/project/interview/messages/", {"text": "And a contact form"})
    proposed.patch("/api/v0/project/", {"description": "Also show our phone number."})
    proposed.post("/api/v0/project/interview/")

    proposed.post(BUILD_PATH, BYOK)

    assert factory.calls[-1].specification == (
        f"{SPECIFICATION.rstrip()}\n\n## Additional details from the customer\n\n"
        "I changed my brief.\nDescription:\nAlso show our phone number.\n"
    )


KEYS_OF_OTHER_FORMATS = [
    "my-team-key-2024",
    "AIzaSyD-9tSrke72PouQMnMX-a7eZSW0jkFMBWY",
    "my\\team-key-2024",
    "tab\tkey-2024",
    "key\x01control-2024",
]


def logged_forms(api_key: str) -> list[str]:
    """The key as it could appear in a response or log line: verbatim, escaped by repr or as the runner's echo."""
    return [api_key, repr(api_key)[1:-1], replace_disallowed_characters(api_key)]


@pytest.mark.parametrize("api_key", [API_KEY, *KEYS_OF_OTHER_FORMATS])
def test_a_key_quoted_by_a_runner_that_refused_the_build_is_neither_shown_nor_logged(
    proposed, factory, caplog, api_key
):
    caplog.set_level(logging.DEBUG)
    # the runner's message reaches the facilitator through the protocol's decoding
    factory.start_build_error = FactoryRejectedError(
        decode_runner_message({"error": f"api_key {api_key} is malformed"})
    )

    response = proposed.post(BUILD_PATH, {"payment_method": "byok", "api_key": f" {api_key} "})

    assert (response.status_code, response.json()) == (
        502,
        {"detail": NOT_STARTED.format(reason="api_key [redacted] is malformed")},
    )
    assert "Factory did not start a build" in caplog.text
    assert [form for form in logged_forms(api_key) if form in caplog.text] == []


@pytest.mark.parametrize("api_key", KEYS_OF_OTHER_FORMATS)
def test_a_key_quoted_by_a_runner_whose_answer_was_unclear_is_not_logged(proposed, factory, caplog, api_key):
    caplog.set_level(logging.DEBUG)
    factory.start_build_error = FactoryOutcomeUnknownError(f"timed out sending {api_key}")

    response = proposed.post(BUILD_PATH, {"payment_method": "byok", "api_key": api_key})

    assert response.status_code == 201
    assert "Build start outcome unknown" in caplog.text
    assert [form for form in logged_forms(api_key) if form in caplog.text] == []


def test_the_key_is_never_stored_shown_or_logged(proposed, caplog):
    caplog.set_level(logging.DEBUG)

    responses = [
        proposed.post(BUILD_PATH, {"payment_method": "unknown", "api_key": API_KEY}),
        proposed.post(BUILD_PATH, BYOK),
        proposed.get("/api/v0/project/"),
        proposed.get(f"/api/v0/builds/{Build.objects.get().share_token}/"),
    ]

    stored = serializers.serialize("json", [*Project.objects.all(), *Message.objects.all(), *Build.objects.all()])
    sessions = [session.get_decoded() for session in Session.objects.all()]
    assert [response.status_code for response in responses] == [400, 201, 200, 200]
    assert all(API_KEY not in response.content.decode() for response in responses)
    assert API_KEY not in stored + json.dumps(sessions)
    assert "Build started" in caplog.text
    assert API_KEY not in caplog.text


STOCK_KEY = "stock-test-key-2024"
EXAMPLE_STOCK = OfferedStock(provider="example", label="Example stock")


def with_stock(data: dict[str, str], stock: object) -> dict[str, object]:
    return {**data, "stock": stock}


@pytest.fixture
def offering_a_stock(factory, stocks_cache):
    """The runner lists one stock, and the visitor's earlier pages have not kept the list."""
    factory.stocks = (EXAMPLE_STOCK,)
    stocks_cache.clear()


@pytest.mark.usefixtures("offering_a_stock")
def test_a_stock_picked_with_its_key_goes_to_the_runner_with_the_build(proposed, factory):
    response = proposed.post(BUILD_PATH, with_stock(BYOK, {"provider": "example", "api_key": STOCK_KEY}), format="json")

    assert response.status_code == 201
    assert factory.calls[-1].credentials == BuildCredentials(
        ApiKey(API_KEY), StockCredentials("example", ApiKey(STOCK_KEY))
    )
    assert STOCK_KEY not in response.content.decode()


@pytest.mark.usefixtures("free_builds_enabled", "offering_a_stock")
def test_a_stock_can_be_picked_whatever_the_payment_method(staff_proposed, factory):
    response = staff_proposed.post(
        BUILD_PATH, {"payment_method": "free", "stock": {"provider": "example", "api_key": STOCK_KEY}}, format="json"
    )

    assert response.status_code == 201
    assert factory.calls[-1].credentials.stock == StockCredentials("example", ApiKey(STOCK_KEY))


def test_no_stock_or_a_null_one_starts_the_build_without_a_stock(proposed, factory):
    response = proposed.post(BUILD_PATH, with_stock(BYOK, None), format="json")

    assert response.status_code == 201
    assert factory.calls[-1].credentials == BuildCredentials(ApiKey(API_KEY))


@pytest.mark.parametrize(
    ("stock", "message"),
    [
        ("example", "Choose a stock and enter your key for it."),
        ({"provider": "example"}, "Choose a stock and enter your key for it."),
        ({"provider": "other", "api_key": STOCK_KEY}, "This stock is not available."),
        ({"provider": "e" * 65, "api_key": STOCK_KEY}, "This stock is not available."),
        ({"provider": "example", "api_key": " \t"}, "Enter your key for this stock."),
        ({"provider": "example", "api_key": "k" * 1_001}, "A key can be at most 1000 characters long."),
    ],
    ids=["not-an-object", "no-key", "not-offered", "long-provider", "blank-key", "long-key"],
)
@pytest.mark.usefixtures("offering_a_stock")
def test_a_stock_that_is_not_offered_or_has_no_usable_key_starts_nothing(proposed, factory, stock, message):
    response = proposed.post(BUILD_PATH, with_stock(BYOK, stock), format="json")

    assert (response.status_code, response.json()) == (400, {"stock": [message]})
    assert Build.objects.count() == 0


def test_no_stock_can_be_picked_while_the_runner_lists_none(proposed, factory, stocks_cache):
    factory.stocks = FactoryUnreachableError("Could not connect")
    stocks_cache.clear()

    response = proposed.post(BUILD_PATH, with_stock(BYOK, {"provider": "example", "api_key": STOCK_KEY}), format="json")

    assert (response.status_code, response.json()) == (400, {"stock": ["This stock is not available."]})


@pytest.mark.parametrize("stock_key", [STOCK_KEY, *KEYS_OF_OTHER_FORMATS])
@pytest.mark.usefixtures("offering_a_stock")
def test_a_stock_key_quoted_by_a_runner_that_refused_the_build_is_neither_shown_nor_logged(
    proposed, factory, caplog, stock_key
):
    caplog.set_level(logging.DEBUG)
    factory.start_build_error = FactoryRejectedError(
        decode_runner_message({"error": f"stock key {stock_key} is malformed"})
    )

    response = proposed.post(BUILD_PATH, with_stock(BYOK, {"provider": "example", "api_key": stock_key}), format="json")

    assert (response.status_code, response.json()) == (
        502,
        {"detail": NOT_STARTED.format(reason="stock key [redacted] is malformed")},
    )
    assert "Factory did not start a build" in caplog.text
    assert [form for form in logged_forms(stock_key) if form in caplog.text] == []
