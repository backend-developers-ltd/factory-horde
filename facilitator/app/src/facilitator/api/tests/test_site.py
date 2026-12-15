"""The built website, opened by the build's owner at a temporary address and served from the stored archive."""

from datetime import timedelta
from typing import Any

import pytest
from django.test import Client

from facilitator.builds import archive_store
from facilitator.builds.tasks import sync_active_builds
from facilitator.core.testing import SessionApiClient
from facilitator.factory.testing.mock_contact import MockFactoryContact
from facilitator.factory.values import BuildId

from .scenario import COMPLETED, zip_archive

INDEX = "<!DOCTYPE html><h1>Maple Street Bakery</h1>"
STYLE = "h1 { color: brown; }"
SITE_HEADERS = {
    "Content-Security-Policy": (
        "sandbox allow-scripts allow-forms allow-popups; default-src 'self' data: blob: 'unsafe-inline'; "
        "form-action 'none'; base-uri 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Access-Control-Allow-Origin": "*",
}
SITE_URL = "/api/v0/project/builds/{build_id}/site/"


def body(response: Any) -> bytes:
    return b"".join(response.streaming_content) if response.streaming else response.content


@pytest.fixture
def completed(building: SessionApiClient, factory: MockFactoryContact, ids) -> SessionApiClient:
    factory.set_build_state(BuildId(ids.build), COMPLETED)
    factory.set_archive(BuildId(ids.build), zip_archive({"index.html": INDEX, "assets/style.css": STYLE}))
    sync_active_builds()
    return building


@pytest.fixture
def address(completed: SessionApiClient, ids) -> str:
    response = completed.get(SITE_URL.format(build_id=ids.build))
    assert response.status_code == 302
    return response["Location"]


def test_the_owner_opens_the_site_and_nobody_else_does(completed, address, other_api, ids):
    assert completed.get("/api/v0/project/").json()["build"]["site_url"] == SITE_URL.format(build_id=ids.build)
    assert address.startswith("/site/")
    assert body(Client().get(address)) == INDEX.encode()
    assert other_api.get(SITE_URL.format(build_id=ids.build)).status_code == 404
    assert other_api.get("/api/v0/builds/share-token-1/").json()["site_url"] is None


def test_a_version_whose_archive_is_gone_has_no_site(completed, ids):
    archive_store.archive_path(ids.build).unlink()

    response = completed.get("/api/v0/project/")

    assert response.status_code == 200
    assert response.json()["versions"][0]["site_url"] is None


def test_a_file_comes_with_the_sandbox_policy(address):
    response = Client().get(f"{address}assets/style.css")

    assert (response.status_code, body(response), response["Content-Type"], response.get("ETag")) == (
        200,
        STYLE.encode(),
        "text/css",
        None,
    )
    assert {name: response[name] for name in SITE_HEADERS} == SITE_HEADERS


def test_a_link_without_a_trailing_slash_leads_to_the_site(address):
    response = Client().get(address.rstrip("/"))

    assert (response.status_code, response["Location"]) == (301, address)


def test_a_wrong_or_expired_address_finds_nothing(address, clock):
    assert Client().get(address.replace("/site/", "/site/x")).status_code == 404
    clock.tick(timedelta(seconds=3601))
    response = Client().get(address)

    assert (response.status_code, response["Content-Security-Policy"]) == (404, SITE_HEADERS["Content-Security-Policy"])
    assert "This address has run out" in response.content.decode()
