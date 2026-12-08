"""The validator that reports rounds, set up as the facilitator's `.env` does."""

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from rest_framework.test import APIClient

# the shared contract: validator/tests/test_score_report.py builds this exact body
FIXTURE = Path(__file__).resolve().parents[6] / "spec/fixtures/score-report-v1/round.json"
VALIDATOR_HOTKEY = "5HGjWAeFDfFCWPsjFQdVV2Msvz2XtMktvgocEZcCj68kUMaw"
OTHER_VALIDATOR_HOTKEY = "5CiPPseXPECbkjWCa6MnjNokrgYjMqmKndv2rSnekmSK2DjL"
REPORTS = "/api/v0/scores/reports/"


def fixture_report() -> dict[str, Any]:
    body: dict[str, Any] = json.loads(FIXTURE.read_text())
    return body


def report(**changes: Any) -> dict[str, Any]:
    """The contract's example round with some fields replaced."""
    body = fixture_report()
    body.update(copy.deepcopy(changes))
    return body


def report_as(settings: Any, hotkey: str) -> str:
    """Set the facilitator up to take reports from this validator, as its `.env` does; returns the validator's token."""
    token = f"token-of-{hotkey}"
    settings.SCORE_REPORT_VALIDATOR_HOTKEY = hotkey
    settings.SCORE_REPORT_TOKEN = token
    return token


@pytest.fixture
def validator(db: None, settings: Any) -> str:
    """The token of the validator whose rounds the facilitator takes and shows."""
    return report_as(settings, VALIDATOR_HOTKEY)


@pytest.fixture
def send(db: None) -> Callable[[dict[str, Any], str | None], Any]:
    """Post a report as a validator does: a JSON body and its token in `Validator-Token`."""

    def post(body: dict[str, Any], token: str | None) -> Any:
        client = APIClient()
        if token is not None:
            client.credentials(HTTP_VALIDATOR_TOKEN=token)
        return client.post(REPORTS, json.dumps(body), content_type="application/json")

    return post
