import pytest

INDEX = "<!doctype html><title>FactoryHorde</title><script type=module src=/static/assets/index.js></script>"


@pytest.fixture
def built_frontend(settings, tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text(INDEX)
    settings.FRONTEND_DIST_DIR = dist


@pytest.mark.usefixtures("built_frontend")
@pytest.mark.parametrize("path", ["/", "/b/aB3-x_9", "/b/aB3-x_9/"])
def test_the_web_client_is_served_with_a_csrf_cookie(client, path):
    response = client.get(path)

    assert (response.status_code, response["Content-Type"], response.content.decode()) == (
        200,
        "text/html; charset=utf-8",
        INDEX,
    )
    assert len(response.cookies["csrftoken"].value) == 32


def test_a_missing_build_of_the_web_client_is_explained(client, settings, tmp_path):
    settings.FRONTEND_DIST_DIR = tmp_path / "not-built"

    response = client.get("/")

    assert (response.status_code, response.content.decode()) == (
        503,
        "The web client is not built. Run `npm run build` in facilitator/frontend, "
        "or open the Vite development server instead.",
    )
