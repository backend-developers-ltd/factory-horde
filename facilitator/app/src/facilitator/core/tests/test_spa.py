import pytest
from django.core.exceptions import ImproperlyConfigured

from facilitator.core.spa import validate_chain_setting

INDEX = (
    "<!doctype html><head><title>FactoryHorde</title></head>"
    "<body><script type=module src=/static/assets/index.js></script></body>"
)


@pytest.fixture
def built_frontend(settings, tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text(INDEX)
    settings.FRONTEND_DIST_DIR = dist
    settings.CHAIN = ""


@pytest.mark.usefixtures("built_frontend")
@pytest.mark.parametrize("path", ["/", "/try", "/try/", "/b/aB3-x_9", "/b/aB3-x_9/"])
def test_the_web_client_is_served_with_a_csrf_cookie(client, path):
    response = client.get(path)

    assert (response.status_code, response["Content-Type"], response.content.decode()) == (
        200,
        "text/html; charset=utf-8",
        INDEX,
    )
    assert len(response.cookies["csrftoken"].value) == 32


@pytest.mark.usefixtures("built_frontend")
def test_the_web_client_is_told_its_chain(client, settings):
    settings.CHAIN = "refinery"

    response = client.get("/")

    assert response.content.decode() == (
        "<!doctype html><head><title>FactoryHorde</title>"
        '<meta name="facilitator-chain" content="refinery" /></head>'
        "<body><script type=module src=/static/assets/index.js></script></body>"
    )


@pytest.mark.parametrize("chain", ["", "mainnet", "refinery"])
def test_known_chains_are_accepted(settings, chain):
    settings.CHAIN = chain

    validate_chain_setting()


def test_an_unknown_chain_stops_the_application(settings):
    settings.CHAIN = "testnet"

    with pytest.raises(ImproperlyConfigured) as raised:
        validate_chain_setting()

    assert str(raised.value) == "CHAIN must be empty or one of mainnet, refinery; got 'testnet'"


def test_a_missing_build_of_the_web_client_is_explained(client, settings, tmp_path):
    settings.FRONTEND_DIST_DIR = tmp_path / "not-built"

    response = client.get("/")

    assert (response.status_code, response.content.decode()) == (
        503,
        "The web client is not built. Run `npm run build` in facilitator/frontend, "
        "or open the Vite development server instead.",
    )


@pytest.mark.parametrize(
    ("missing", "message"),
    [
        ({"CHAIN_NETUID": None}, "CHAIN=refinery needs CHAIN_NETUID to be set"),
        ({"CHAIN_PYLON_URL": ""}, "CHAIN=refinery needs CHAIN_PYLON_URL to be set"),
        ({"CHAIN_PYLON_TOKEN": ""}, "CHAIN=refinery needs CHAIN_PYLON_TOKEN to be set"),
        (
            {"CHAIN_NETUID": None, "CHAIN_PYLON_URL": "", "CHAIN_PYLON_TOKEN": ""},
            "CHAIN=refinery needs CHAIN_NETUID, CHAIN_PYLON_URL, CHAIN_PYLON_TOKEN to be set",
        ),
    ],
)
def test_a_chain_without_the_settings_to_follow_it_stops_the_application(settings, missing, message):
    settings.CHAIN = "refinery"
    for name, value in missing.items():
        setattr(settings, name, value)

    with pytest.raises(ImproperlyConfigured) as raised:
        validate_chain_setting()

    assert str(raised.value) == message


def test_no_chain_needs_no_chain_settings(settings):
    settings.CHAIN = ""
    settings.CHAIN_NETUID = None
    settings.CHAIN_PYLON_URL = ""
    settings.CHAIN_PYLON_TOKEN = ""

    validate_chain_setting()
