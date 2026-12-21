"""The configured validator reports completed rounds; each is stored once, and only from that validator."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest

from facilitator.scores.models import MinerResult, Round

from .conftest import OTHER_VALIDATOR_HOTKEY, VALIDATOR_HOTKEY, fixture_report, report, report_as

ALICE = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
BOB = "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty"
ROUND_ID = UUID("33333333-3333-4333-8333-333333333333")


StoredMiner = tuple[str, int, str, float | None, dict[str, float] | None, str]


def stored_rounds() -> list[tuple[str, UUID, int, str | None, list[StoredMiner]]]:
    return [
        (
            stored.validator_hotkey,
            stored.round_id,
            stored.sequence,
            stored.winner,
            [
                (miner.hotkey, miner.uid, miner.image, miner.score, miner.categories, miner.outcome)
                for miner in MinerResult.objects.filter(round=stored).order_by("hotkey")
            ],
        )
        for stored in Round.objects.order_by("validator_hotkey", "sequence")
    ]


EXAMPLE_MINERS = [
    (
        "5DAAnrj7VHTznn2AWBemMuyBwZWs6FNFjdyVXUeYum3PTXFy",
        5,
        "ghcr.io/example/fourth-factory@sha256:" + "f" * 64,
        None,
        None,
        "evaluation_unavailable",
    ),
    (
        BOB,
        3,
        "ghcr.io/example/other-factory@sha256:" + "d" * 64,
        0.5,
        {"task-requirements": 0.5, "visual-v1": 0.5},
        "scored",
    ),
    (
        "5FLSigC9HGRKVhB9FiEo4Y3koPsNmBmLJbpXg2mp1hXcS59Y",
        4,
        "ghcr.io/example/third-factory@sha256:" + "e" * 64,
        None,
        None,
        "submission_rejected",
    ),
    (
        ALICE,
        2,
        "ghcr.io/example/factory@sha256:" + "a" * 64,
        0.75,
        {"task-requirements": 1.0, "visual-v1": 0.5},
        "scored",
    ),
]


def without_categories(body: dict[str, Any]) -> dict[str, Any]:
    """The report as a validator that does not report categories sends it."""
    for miner in body["miners"]:
        miner.pop("categories", None)
    return body


def test_the_contract_example_is_stored_once(validator, send):
    token = validator

    first = send(fixture_report(), token)
    again = send(fixture_report(), token)

    assert (first.status_code, again.status_code) == (201, 200)
    assert stored_rounds() == [(VALIDATOR_HOTKEY, ROUND_ID, 1, ALICE, EXAMPLE_MINERS)]
    stored = Round.objects.get()
    assert (stored.netuid, stored.mechanism_id, stored.judge_mode) == (12, 1, "review")
    assert (stored.start, stored.end, stored.completed_at) == (
        datetime(2026, 10, 1, 12, tzinfo=UTC),
        datetime(2026, 10, 1, 14, tzinfo=UTC),
        datetime(2026, 10, 1, 14, 0, 30, tzinfo=UTC),
    )


def test_a_different_report_of_a_stored_round_conflicts(validator, send):
    token = validator
    assert send(fixture_report(), token).status_code == 201

    response = send(report(sequence=2), token)

    assert (response.status_code, response.json()) == (
        409,
        {"detail": "This round was already reported with different content."},
    )
    assert stored_rounds() == [(VALIDATOR_HOTKEY, ROUND_ID, 1, ALICE, EXAMPLE_MINERS)]


def test_a_report_without_categories_is_stored_with_its_earlier_digest(validator, send):
    token = validator

    first = send(without_categories(fixture_report()), token)
    again = send(without_categories(fixture_report()), token)

    assert (first.status_code, again.status_code) == (201, 200)
    assert stored_rounds() == [
        (VALIDATOR_HOTKEY, ROUND_ID, 1, ALICE, [(*miner[:4], None, miner[5]) for miner in EXAMPLE_MINERS])
    ]
    # the digest the facilitator stored for this body before validators reported categories
    assert Round.objects.get().payload_sha256 == "38cea872324c3fff0cd4e9b971b34a45719696e15c350b8556b983023e7cc98f"


def test_a_report_without_head_to_head_fields_keeps_its_earlier_digest(validator, send):
    token = validator

    first = send(fixture_report(), token)
    again = send(fixture_report(), token)

    assert (first.status_code, again.status_code) == (201, 200)
    # the digest the facilitator stored for this body before validators reported head-to-head results
    assert Round.objects.get().payload_sha256 == "c2bdeef8a8f1887962ab5929a1f5b886c0e3a60df7ffb891a8d464eeb8e77778"


def test_a_stored_round_resent_with_different_categories_conflicts(validator, send):
    token = validator
    assert send(fixture_report(), token).status_code == 201
    changed = fixture_report()
    changed["miners"][1]["categories"] = {"task-requirements": 0.25, "visual-v1": 0.75}
    without = without_categories(fixture_report())

    responses = [send(changed, token), send(without, token)]

    assert [response.status_code for response in responses] == [409, 409]
    assert stored_rounds() == [(VALIDATOR_HOTKEY, ROUND_ID, 1, ALICE, EXAMPLE_MINERS)]


def test_the_rounds_of_an_earlier_validator_stay_apart(validator, send, settings):
    token = validator
    assert send(fixture_report(), token).status_code == 201

    other_token = report_as(settings, OTHER_VALIDATOR_HOTKEY)

    # the earlier validator's token no longer works
    assert send(fixture_report(), token).status_code == 401
    other = report(
        validator_hotkey=OTHER_VALIDATOR_HOTKEY,
        winner=BOB,
        miners=[
            {
                "hotkey": BOB,
                "uid": 3,
                "image": "ghcr.io/example/other-factory@sha256:" + "d" * 64,
                "score": 1.0,
                "outcome": "scored",
            },
        ],
    )
    assert send(other, other_token).status_code == 201

    assert stored_rounds() == [
        (
            OTHER_VALIDATOR_HOTKEY,
            ROUND_ID,
            1,
            BOB,
            [(BOB, 3, "ghcr.io/example/other-factory@sha256:" + "d" * 64, 1.0, None, "scored")],
        ),
        (VALIDATOR_HOTKEY, ROUND_ID, 1, ALICE, EXAMPLE_MINERS),
    ]


def test_reports_need_the_configured_validators_token(validator, send):
    token = validator

    responses = [
        send(fixture_report(), None),
        send(fixture_report(), "not-a-token"),
        send(fixture_report(), token[:-1]),
        send(report(validator_hotkey=OTHER_VALIDATOR_HOTKEY), token),
    ]

    assert [(r.status_code, r.json()["detail"], r["WWW-Authenticate"]) for r in responses] == [
        (401, "Authentication credentials were not provided.", "Validator-Token"),
        (401, "Unknown validator token.", "Validator-Token"),
        (401, "Unknown validator token.", "Validator-Token"),
        (401, "This token belongs to another validator.", "Validator-Token"),
    ]
    assert stored_rounds() == []


def test_without_a_configured_validator_no_report_is_taken(db, send, settings):
    settings.SCORE_REPORT_VALIDATOR_HOTKEY = ""
    settings.SCORE_REPORT_TOKEN = ""

    responses = [send(fixture_report(), ""), send(fixture_report(), "any-token")]

    assert [response.status_code for response in responses] == [401, 401]
    assert stored_rounds() == []


MINER = {
    "hotkey": ALICE,
    "uid": 2,
    "image": "ghcr.io/example/factory@sha256:" + "a" * 64,
    "score": 0.75,
    "outcome": "scored",
}


@pytest.mark.parametrize(
    ("changes", "errors"),
    [
        ({"version": 2}, {"version": ['"2" is not a valid choice.']}),
        (
            {"miners": [MINER | {"image": "docker.io/example/factory:latest"}]},
            {"miners": {"0": {"image": ["This value does not match the required pattern."]}}},
        ),
        ({"miners": [MINER, MINER]}, {"miners": ["Each miner may appear only once."]}),
        ({"miners": [MINER | {"score": None}]}, {"miners": ["Exactly the scored miners have a score."]}),
        (
            {"miners": [MINER | {"outcome": "submission_rejected"}]},
            {"miners": ["Exactly the scored miners have a score."]},
        ),
        (
            {"miners": [MINER | {"score": 1.5}]},
            {"miners": {"0": {"score": ["Ensure this value is less than or equal to 1."]}}},
        ),
        (
            {"miners": [MINER | {"categories": {"task-requirements": 1.5}}]},
            {"miners": {"0": {"categories": {"task-requirements": ["Ensure this value is less than or equal to 1."]}}}},
        ),
        (
            {"miners": [MINER | {"categories": {"Visual_v1": 0.5}}]},
            {"miners": {"0": {"categories": ["'Visual_v1' is not a valid category name."]}}},
        ),
        (
            {"miners": [MINER | {"categories": {"x" * 65: 0.5}}]},
            {"miners": {"0": {"categories": [f"'{'x' * 65}' is not a valid category name."]}}},
        ),
        (
            {"miners": [MINER | {"categories": {f"check-{n}": 0.5 for n in range(33)}}]},
            {"miners": {"0": {"categories": ["A miner can have at most 32 categories."]}}},
        ),
        (
            {"miners": [MINER | {"categories": None}]},
            {"miners": ["Exactly the scored miners have categories, if any."]},
        ),
        (
            {"miners": [MINER | {"categories": {}}]},
            {"miners": ["Exactly the scored miners have categories, if any."]},
        ),
        (
            {
                "winner": None,
                "miners": [MINER | {"score": None, "outcome": "missing_result", "categories": {"visual-v1": 0.5}}],
            },
            {"miners": ["Exactly the scored miners have categories, if any."]},
        ),
        ({"winner": BOB, "miners": [MINER]}, {"winner": ["The winner must be a scored miner, if any was scored."]}),
        ({"winner": None, "miners": [MINER]}, {"winner": ["The winner must be a scored miner, if any was scored."]}),
    ],
)
def test_reports_that_break_the_contract_are_refused(validator, send, changes, errors):
    token = validator

    response = send(report(**changes), token)

    assert (response.status_code, response.json()) == (400, errors)
    assert stored_rounds() == []
