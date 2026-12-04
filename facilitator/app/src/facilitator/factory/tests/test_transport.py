"""Reading the runner's answers at the HTTP level."""

from datetime import UTC, datetime, timedelta

import pytest
import requests

from facilitator.factory.transport import runner_clock_offset, runner_time


def answer_dated(date: str | None) -> requests.Response:
    response = requests.Response()
    if date is not None:
        response.headers["Date"] = date
    return response


@pytest.mark.parametrize(
    ("date", "time"),
    [
        ("Thu, 03 Dec 2026 10:00:00 GMT", datetime(2026, 12, 3, 10, 0, tzinfo=UTC)),
        ("Thu, 03 Dec 2026 12:00:00 +0200", datetime(2026, 12, 3, 10, 0, tzinfo=UTC)),
        (None, None),
        ("soon", None),
        ("Thu, 03 Dec 2026 10:00:00 -0000", None),
    ],
    ids=["gmt", "offset", "missing", "unreadable", "unknown-time-zone"],
)
def test_the_runners_time_is_read_from_the_date_header(date, time):
    assert runner_time(answer_dated(date)) == time


@pytest.mark.parametrize(
    ("date", "offset"),
    [("Thu, 03 Dec 2026 09:00:00 GMT", timedelta(hours=1)), (None, timedelta(0)), ("soon", timedelta(0))],
    ids=["dated", "missing", "unreadable"],
)
def test_the_clock_offset_is_how_far_the_facilitator_is_ahead_of_the_runner(date, offset):
    assert runner_clock_offset(answer_dated(date), now=datetime(2026, 12, 3, 10, 0, tzinfo=UTC)) == offset
