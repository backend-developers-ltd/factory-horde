"""The owner's private link: opening it in another browser makes that browser the project's owner."""

PROJECT = "/api/v0/project/"


def test_the_private_link_makes_a_fresh_browser_the_owner(building, other_api, ids):
    assert building.get(PROJECT).json()["private_token"] == ids.private_token

    response = other_api.get(f"/p/{ids.private_token}")

    assert (response.status_code, response["Location"], response["Cache-Control"]) == (302, "/try", "no-store")
    assert other_api.get(PROJECT).json()["id"] == str(ids.project)


def test_an_unknown_link_finds_nothing(building, other_api):
    response = other_api.get("/p/no-such-token")

    assert (response.status_code, response["Cache-Control"]) == (404, "no-store")
    assert "This link is not known" in response.content.decode()
    assert other_api.get(PROJECT).json() is None
