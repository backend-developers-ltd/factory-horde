"""The public subnet dashboard shows the rounds of the validator the facilitator takes reports from."""

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory

from facilitator.core.testing import SessionApiClient

from .conftest import OTHER_VALIDATOR_HOTKEY, VALIDATOR_HOTKEY, fixture_report, report, report_as

ALICE = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
BOB = "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty"
CHARLIE = "5FLSigC9HGRKVhB9FiEo4Y3koPsNmBmLJbpXg2mp1hXcS59Y"
DAVE = "5DAAnrj7VHTznn2AWBemMuyBwZWs6FNFjdyVXUeYum3PTXFy"
ALICE_IMAGE = "ghcr.io/example/factory@sha256:" + "a" * 64
BOB_NEW_IMAGE = "ghcr.io/example/other-factory@sha256:" + "1" * 64

SECOND_ROUND = report(
    round_id="44444444-4444-4444-8444-444444444444",
    sequence=2,
    start="2026-10-01T14:00:00Z",
    end="2026-10-01T16:00:00Z",
    completed_at="2026-10-01T16:00:30Z",
    winner=BOB,
    miners=[
        {
            "hotkey": DAVE,
            "uid": 5,
            "image": "ghcr.io/example/fourth-factory@sha256:" + "f" * 64,
            "score": None,
            "outcome": "missing_result",
        },
        {
            "hotkey": BOB,
            "uid": 3,
            "image": BOB_NEW_IMAGE,
            "score": 0.9,
            "categories": {"task-requirements": 1.0, "visual-v1": 0.9, "wayfinding-v1": 0.8},
            "outcome": "scored",
        },
        # reported by a validator that leaves categories out
        {"hotkey": ALICE, "uid": 2, "image": ALICE_IMAGE, "score": 0.6, "outcome": "scored"},
    ],
)


def test_without_a_configured_validator_the_dashboard_is_empty(api: SessionApiClient, send, settings):
    token = report_as(settings, OTHER_VALIDATOR_HOTKEY)
    assert send(report(validator_hotkey=OTHER_VALIDATOR_HOTKEY), token).status_code == 201
    settings.SCORE_REPORT_VALIDATOR_HOTKEY = ""
    settings.SCORE_REPORT_TOKEN = ""

    response = api.get("/api/v0/scores/")

    assert (response.status_code, response.json()) == (200, {"validator": None, "latest": None, "history": []})


def test_a_validator_without_rounds_has_no_latest_round(api: SessionApiClient, validator):
    response = api.get("/api/v0/scores/")

    assert response.json() == {
        "validator": {"hotkey": "5HGjWAeFDfFCWPsjFQdVV2Msvz2XtMktvgocEZcCj68kUMaw"},
        "latest": None,
        "history": [],
    }


def test_the_latest_round_ranks_miners_and_names_their_factories(api: SessionApiClient, send, db, settings):
    # a round of a validator the facilitator took reports from earlier, which the dashboard leaves out
    other_token = report_as(settings, OTHER_VALIDATOR_HOTKEY)
    assert send(report(validator_hotkey=OTHER_VALIDATOR_HOTKEY, sequence=9), other_token).status_code == 201
    token = report_as(settings, VALIDATOR_HOTKEY)
    # reported out of order
    assert send(SECOND_ROUND, token).status_code == 201
    assert send(fixture_report(), token).status_code == 201

    response = api.get("/api/v0/scores/")

    assert response.status_code == 200
    assert response.json() == {
        "validator": {"hotkey": "5HGjWAeFDfFCWPsjFQdVV2Msvz2XtMktvgocEZcCj68kUMaw"},
        "latest": {
            "sequence": 2,
            "completed_at": "2026-10-01T16:00:30Z",
            "netuid": 12,
            "mechanism_id": 1,
            "judge_mode": "review",
            "winner": BOB,
            "miners": [
                {
                    "hotkey": BOB,
                    "uid": 3,
                    "factory": {"image": BOB_NEW_IMAGE, "name": "example/other-factory"},
                    "score": 0.9,
                    "categories": {"task-requirements": 1.0, "visual-v1": 0.9, "wayfinding-v1": 0.8},
                    "outcome": "scored",
                    # its image in the first round ended in d…
                    "new_version": True,
                    "points": None,
                    "build_seconds": None,
                    "rank": None,
                },
                {
                    "hotkey": ALICE,
                    "uid": 2,
                    "factory": {"image": ALICE_IMAGE, "name": "example/factory"},
                    "score": 0.6,
                    "categories": None,
                    "outcome": "scored",
                    "new_version": False,
                    "points": None,
                    "build_seconds": None,
                    "rank": None,
                },
                {
                    "hotkey": DAVE,
                    "uid": 5,
                    "factory": {
                        "image": "ghcr.io/example/fourth-factory@sha256:" + "f" * 64,
                        "name": "example/fourth-factory",
                    },
                    "score": None,
                    "categories": None,
                    "outcome": "missing_result",
                    "new_version": False,
                    "points": None,
                    "build_seconds": None,
                    "rank": None,
                },
            ],
            # completed two months before the frozen clock
            "stale": True,
        },
        "history": [
            {
                "sequence": 1,
                "completed_at": "2026-10-01T14:00:30Z",
                "winner": ALICE,
                # a miner's first shown round is never a new version
                "scores": [
                    {
                        "hotkey": DAVE,
                        "factory": "example/fourth-factory",
                        "score": None,
                        "categories": None,
                        "new_version": False,
                    },
                    {
                        "hotkey": BOB,
                        "factory": "example/other-factory",
                        "score": 0.5,
                        "categories": {"task-requirements": 0.5, "visual-v1": 0.5},
                        "new_version": False,
                    },
                    {
                        "hotkey": CHARLIE,
                        "factory": "example/third-factory",
                        "score": None,
                        "categories": None,
                        "new_version": False,
                    },
                    {
                        "hotkey": ALICE,
                        "factory": "example/factory",
                        "score": 0.75,
                        "categories": {"task-requirements": 1.0, "visual-v1": 0.5},
                        "new_version": False,
                    },
                ],
            },
            {
                "sequence": 2,
                "completed_at": "2026-10-01T16:00:30Z",
                "winner": BOB,
                "scores": [
                    {
                        "hotkey": DAVE,
                        "factory": "example/fourth-factory",
                        "score": None,
                        "categories": None,
                        "new_version": False,
                    },
                    {
                        "hotkey": BOB,
                        "factory": "example/other-factory",
                        "score": 0.9,
                        "categories": {"task-requirements": 1.0, "visual-v1": 0.9, "wayfinding-v1": 0.8},
                        "new_version": True,
                    },
                    {
                        "hotkey": ALICE,
                        "factory": "example/factory",
                        "score": 0.6,
                        "categories": None,
                        "new_version": False,
                    },
                ],
            },
        ],
    }


def test_the_winner_leads_the_miners_it_tied_with(api: SessionApiClient, validator, send):
    token = validator
    tied = report(
        winner=ALICE,
        miners=[
            {"hotkey": BOB, "uid": 3, "image": BOB_NEW_IMAGE, "score": 0.9, "outcome": "scored"},
            {"hotkey": ALICE, "uid": 2, "image": ALICE_IMAGE, "score": 0.9, "outcome": "scored"},
        ],
    )
    assert send(tied, token).status_code == 201

    latest = api.get("/api/v0/scores/").json()["latest"]

    assert [miner["hotkey"] for miner in latest["miners"]] == [ALICE, BOB]


def test_ranked_miners_lead_the_latest_round_with_their_head_to_head_results(api: SessionApiClient, validator, send):
    token = validator
    points = {"total": 67.5, "looks": 35.0, "function": 17.5, "speed": 7.5, "cost": 7.5}
    ranked = report(
        winner=BOB,
        miners=[
            {"hotkey": ALICE, "uid": 2, "image": ALICE_IMAGE, "score": 0.9, "outcome": "scored", "rank": 2},
            {"hotkey": CHARLIE, "uid": 4, "image": ALICE_IMAGE, "score": 0.7, "outcome": "scored", "rank": None},
            {"hotkey": DAVE, "uid": 5, "image": ALICE_IMAGE, "score": None, "outcome": "missing_result"},
            {
                "hotkey": BOB,
                "uid": 3,
                "image": BOB_NEW_IMAGE,
                "score": 0.6,
                "outcome": "scored",
                "points": points,
                "build_seconds": 362,
                "rank": 1,
            },
        ],
    )
    assert send(ranked, token).status_code == 201

    miners = api.get("/api/v0/scores/").json()["latest"]["miners"]

    assert [(miner["hotkey"], miner["rank"], miner["points"], miner["build_seconds"]) for miner in miners] == [
        (BOB, 1, points, 362.0),
        (ALICE, 2, None, None),
        (CHARLIE, None, None, None),
        (DAVE, None, None, None),
    ]
    # the same round without a head-to-head field is a different report
    del ranked["miners"][3]["build_seconds"]
    assert send(ranked, token).status_code == 409


def test_the_latest_round_is_stale_once_three_round_lengths_pass_without_a_newer_one(
    api: SessionApiClient, validator, send, clock: FrozenDateTimeFactory
):
    token = validator
    # a two-hour round that completed six hours before the frozen clock (2026-12-03T10:00:00Z)
    recent = report(start="2026-12-03T01:30:00Z", end="2026-12-03T03:30:00Z", completed_at="2026-12-03T04:00:00Z")
    assert send(recent, token).status_code == 201

    assert api.get("/api/v0/scores/").json()["latest"]["stale"] is False
    clock.tick(timedelta(seconds=1))
    assert api.get("/api/v0/scores/").json()["latest"]["stale"] is True
