import pytest

from facilitator.core.testing import SessionApiClient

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
        "Paste a Claude subscription token from claude setup-token, or an API key from Claude Console. "
        "The factory uses it for this build only."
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
