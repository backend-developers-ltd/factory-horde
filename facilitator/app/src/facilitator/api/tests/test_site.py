"""The built website, opened by the build's owner at a temporary address and served from the stored archive."""

import re
import struct
from datetime import timedelta
from typing import Any

import pytest
from django.test import Client

from facilitator.builds.models import Build
from facilitator.builds.tasks import sync_active_builds
from facilitator.core.testing import SessionApiClient
from facilitator.factory.testing.mock_contact import MockFactoryContact
from facilitator.factory.values import BuildId

from .scenario import COMPLETED, zip_archive

INDEX = "<!DOCTYPE html><h1>Maple Street Bakery</h1>"
SITE = {
    "README.md": "Open index.html.\n",
    "index.html": INDEX,
    "assets/style.css": "h1 { color: brown; }",
    "assets/app.js": "console.log('hi');",
    "assets/logo.svg": "<svg xmlns='http://www.w3.org/2000/svg'/>",
    "assets/photo.jpg": "\xff\xd8 not really a photo",
    "assets/font.woff2": "wOF2 font",
    "about/index.html": "<h1>About us</h1>",
    "notes.unknown": "something",
}
SITE_POLICY = (
    "sandbox allow-scripts allow-forms allow-popups; default-src 'self' data: blob: 'unsafe-inline'; "
    "form-action 'none'; base-uri 'self'; frame-ancestors 'none'"
)
ALWAYS = {
    "Content-Security-Policy": SITE_POLICY,
    "X-Content-Type-Options": "nosniff",
    "Access-Control-Allow-Origin": "*",
    "X-Frame-Options": "DENY",
}
RAN_OUT = "This address has run out"
SITE_URL = "/api/v0/project/builds/{build_id}/site/"
TICKET_ADDRESS = re.compile(r"^/site/([^/]+)/$")


def complete_build(client: SessionApiClient, factory: MockFactoryContact, build_id: Any, archive: bytes) -> None:
    factory.set_build_state(BuildId(build_id), COMPLETED)
    factory.set_archive(BuildId(build_id), archive)
    sync_active_builds()


@pytest.fixture
def completed(building: SessionApiClient, factory: MockFactoryContact, ids) -> SessionApiClient:
    """The factory finished a website and its files are stored."""
    complete_build(building, factory, ids.build, zip_archive(SITE))
    return building


def site_address(client: SessionApiClient, build_id: Any) -> str:
    response = client.get(SITE_URL.format(build_id=build_id))
    assert response.status_code == 302
    return response["Location"]


@pytest.fixture
def address(completed: SessionApiClient, ids) -> str:
    return site_address(completed, ids.build)


def headers_of(response: Any, *names: str) -> dict[str, str | None]:
    return {name: response.get(name) for name in (*ALWAYS, *names)}


def body(response: Any) -> bytes:
    return b"".join(response.streaming_content) if response.streaming else response.content


# the address


def test_the_owner_learns_where_to_open_the_site_of_a_finished_website(completed, ids):
    assert completed.get("/api/v0/project/").json()["build"]["site_url"] == SITE_URL.format(build_id=ids.build)


def test_the_owner_is_sent_to_a_temporary_address_of_the_site(completed, ids):
    response = completed.get(SITE_URL.format(build_id=ids.build))

    assert response.status_code == 302
    assert TICKET_ADDRESS.match(response["Location"])
    assert body(Client().get(response["Location"])) == INDEX.encode()


def test_people_with_the_share_link_never_get_the_site(completed, other_api):
    assert other_api.get("/api/v0/builds/share-token-1/").json()["site_url"] is None


@pytest.mark.parametrize(
    "files",
    [
        {"bakery/index.html": "<h1>Hi</h1>"},
        {"README.md": "Run it with npm start."},
        {"index.html/": ""},
    ],
    ids=["index-in-a-folder", "no-index", "index-is-a-folder"],
)
def test_a_build_without_an_index_at_the_root_of_its_archive_has_no_site(building, factory, ids, files):
    complete_build(building, factory, ids.build, zip_archive(files))

    assert building.get("/api/v0/project/").json()["build"]["site_url"] is None
    assert building.get(SITE_URL.format(build_id=ids.build)).status_code == 404
    assert Build.objects.get().has_site is False


def test_whether_a_build_has_a_site_is_decided_when_its_files_are_stored(completed):
    assert Build.objects.get().has_site is True


def test_a_build_stored_earlier_gets_its_site_decided_on_first_need(completed, ids):
    Build.objects.update(has_site=None)

    assert completed.get("/api/v0/project/").json()["build"]["site_url"] == SITE_URL.format(build_id=ids.build)
    assert Build.objects.get().has_site is True


def test_an_earlier_archive_that_cannot_be_read_has_no_site(completed, archive_root, ids):
    Build.objects.update(has_site=None)
    (archive_root / f"{ids.build}.zip").write_bytes(b"not a zip archive")

    assert completed.get("/api/v0/project/").json()["build"]["site_url"] is None
    assert Build.objects.get().has_site is False


def test_an_unfinished_build_has_no_site(building, ids):
    assert building.get("/api/v0/project/").json()["build"]["site_url"] is None
    assert building.get(SITE_URL.format(build_id=ids.build)).status_code == 404


def test_only_the_owner_gets_an_address(completed, other_api, ids):
    response = other_api.get(SITE_URL.format(build_id=ids.build))

    assert (response.status_code, response.json()) == (404, {"detail": "You have no project yet."})


def test_a_visitor_without_a_session_gets_no_address(completed, ids):
    assert Client().get(SITE_URL.format(build_id=ids.build)).status_code == 404


def test_a_build_of_another_project_gets_no_address(completed, other_building, factory, ids):
    complete_build(other_building, factory, ids.second_build, zip_archive(SITE))

    response = other_building.get(SITE_URL.format(build_id=ids.build))

    assert (response.status_code, response.json()) == (404, {"detail": "Your project has no such site."})
    assert other_building.get(SITE_URL.format(build_id=ids.second_build)).status_code == 302


def test_an_unknown_build_gets_no_address(completed):
    response = completed.get(SITE_URL.format(build_id="00000000-0000-4000-8000-0000000000ff"))

    assert (response.status_code, response.json()) == (404, {"detail": "Your project has no such site."})


# the site's files


@pytest.mark.parametrize(
    ("path", "content", "media_type", "cache"),
    [
        ("", INDEX, "text/html; charset=utf-8", "no-store"),
        ("about/", "<h1>About us</h1>", "text/html; charset=utf-8", "no-store"),
        ("about/index.html", "<h1>About us</h1>", "text/html; charset=utf-8", "no-store"),
        ("assets/style.css", SITE["assets/style.css"], "text/css; charset=utf-8", "private, max-age=3600, immutable"),
        ("assets/app.js", SITE["assets/app.js"], "text/javascript; charset=utf-8", "private, max-age=3600, immutable"),
        (
            "assets/logo.svg",
            SITE["assets/logo.svg"],
            "image/svg+xml; charset=utf-8",
            "private, max-age=3600, immutable",
        ),
        ("assets/photo.jpg", SITE["assets/photo.jpg"], "image/jpeg", "private, max-age=3600, immutable"),
        ("assets/font.woff2", SITE["assets/font.woff2"], "font/woff2", "private, max-age=3600, immutable"),
        ("notes.unknown", "something", "application/octet-stream", "private, max-age=3600, immutable"),
    ],
)
def test_each_file_of_the_site_is_served_with_its_media_type(address, path, content, media_type, cache):
    response = Client().get(f"{address}{path}")

    assert (response.status_code, body(response), response["Content-Type"], response["Cache-Control"]) == (
        200,
        content.encode(),
        media_type,
        cache,
    )
    assert headers_of(response, "ETag") == {**ALWAYS, "ETag": None}


def test_a_revalidating_browser_gets_the_file_again_with_its_policy(address):
    response = Client().get(f"{address}assets/style.css", HTTP_IF_NONE_MATCH="*", HTTP_IF_MODIFIED_SINCE="x")

    assert (response.status_code, response["Content-Security-Policy"]) == (200, SITE_POLICY)


def test_head_answers_like_get(address):
    response = Client().head(f"{address}assets/style.css")

    assert (response.status_code, response["Content-Type"], response["Content-Length"]) == (
        200,
        "text/css; charset=utf-8",
        str(len(SITE["assets/style.css"])),
    )


@pytest.mark.parametrize(
    "path",
    [
        "missing.html",
        "assets/",
        "assets",
        "../index.html",
        "about/../index.html",
        "./index.html",
        "assets//style.css",
        "assets%5Cstyle.css",
        "index.html%00",
        "%2E%2E/index.html",
    ],
)
def test_a_path_that_is_not_a_file_of_the_site_is_not_found(address, path):
    response = Client().get(f"{address}{path}")

    assert (response.status_code, response["Cache-Control"]) == (404, "no-store")
    assert headers_of(response) == ALWAYS


def test_a_link_without_a_trailing_slash_leads_to_the_site(address):
    response = Client().get(address.rstrip("/"))

    assert (response.status_code, response["Location"], response["Cache-Control"]) == (302, address, "no-store")
    assert headers_of(response) == ALWAYS


def test_a_file_larger_than_the_limit_is_not_served(address, settings):
    settings.SITE_FILE_MAX_BYTES = len(SITE["assets/style.css"]) - 1

    assert Client().get(f"{address}assets/style.css").status_code == 404
    assert body(Client().get(f"{address}assets/app.js")) == SITE["assets/app.js"].encode()


def test_a_file_whose_archive_lies_about_its_size_is_not_served(building, factory, ids, settings):
    settings.SITE_FILE_MAX_BYTES = 100
    archive = bytearray(zip_archive({"index.html": INDEX, "big.txt": "a" * 1_000}))
    entry = archive.find(b"PK\x01\x02", archive.find(b"PK\x01\x02") + 4)  # big.txt's central directory entry
    struct.pack_into("<II", archive, entry + 20, 10, 10)  # its compressed and uncompressed sizes
    complete_build(building, factory, ids.build, bytes(archive))
    address = site_address(building, ids.build)

    assert Client().get(f"{address}big.txt").status_code == 404
    assert body(Client().get(address)) == INDEX.encode()


@pytest.mark.parametrize("method", ["post", "put", "delete", "options"])
def test_the_site_is_read_only(address, method):
    response = getattr(Client(), method)(address)

    assert (response.status_code, response["Allow"]) == (405, "GET, HEAD")
    assert headers_of(response) == ALWAYS


# addresses that ran out


def test_an_address_works_for_an_hour(address, clock):
    clock.tick(timedelta(seconds=3600))
    assert Client().get(address).status_code == 200

    clock.tick(timedelta(seconds=1))
    response = Client().get(f"{address}assets/style.css")

    assert (response.status_code, response["Content-Type"], response["Cache-Control"]) == (
        410,
        "text/html; charset=utf-8",
        "no-store",
    )
    assert RAN_OUT in response.content.decode()
    assert '<a href="/">Go to FactoryHorde</a>' in response.content.decode()
    assert headers_of(response) == ALWAYS


@pytest.mark.parametrize("tamper", [lambda ticket: ticket[:-1] + "x", lambda ticket: "not-a-ticket", lambda _: ""])
def test_a_wrong_address_shows_that_it_ran_out(address, tamper):
    ticket = TICKET_ADDRESS.match(address)[1]  # type: ignore[index]

    response = Client().get(f"/site/{tamper(ticket)}/")

    assert (response.status_code, response["Cache-Control"]) == (404, "no-store")
    assert RAN_OUT in response.content.decode()
    assert headers_of(response) == ALWAYS


def test_the_address_of_a_build_whose_files_are_gone_shows_that_it_ran_out(address, archive_root, ids):
    (archive_root / f"{ids.build}.zip").unlink()
    Build.objects.update(archive_size=None, status="failed")

    assert Client().get(address).status_code == 404


# the site stays away from the visitor's session


def test_the_site_never_touches_the_session(completed, address):
    responses = [completed.get(f"{address}{path}") for path in ("", "assets/style.css", "missing")]
    responses.append(completed.post(address))
    stale = Client()
    stale.cookies["sessionid"] = "a-session-that-no-longer-exists"
    responses.append(stale.get(address))

    assert [
        (response.status_code, dict(response.cookies), "cookie" in response.get("Vary", "").lower())
        for response in responses
    ] == [(200, {}, False), (200, {}, False), (404, {}, False), (405, {}, False), (200, {}, False)]
