"""HTTP requests to the runner, with transport failures mapped to `FactoryError` subclasses."""

import email.utils
from datetime import UTC, datetime, timedelta
from typing import Any

import requests
from urllib3.exceptions import MaxRetryError, NewConnectionError

from .errors import FactoryOutcomeUnknownError, FactoryRejectedError, FactoryReplyError, FactoryUnreachableError
from .wire import decode_runner_message


class RunnerTransport:
    """Sends requests to the runner at `base_url`.

    No connection → `FactoryUnreachableError`; a timeout after sending, a broken connection or HTTP 5xx →
    `FactoryOutcomeUnknownError`; a redirect → `FactoryReplyError`. Redirects are not followed, so requests,
    and the user's API key with them, reach only `base_url`.
    """

    def __init__(self, base_url: str, token: str) -> None:
        self._base_url = base_url.rstrip("/")
        self._session = requests.Session()
        if token:
            self._session.headers["Authorization"] = f"Bearer {token}"

    def send(
        self, method: str, path: str, timeout: timedelta, *, json: dict[str, Any] | None = None, stream: bool = False
    ) -> requests.Response:
        """Send a request; returns HTTP 2xx and 4xx responses for the caller to interpret."""
        try:
            response = self._session.request(
                method,
                self._base_url + path,
                json=json,
                timeout=timeout.total_seconds(),
                stream=stream,
                allow_redirects=False,
            )
        except requests.ConnectTimeout as error:
            raise FactoryUnreachableError("Connecting to the factory runner timed out") from error
        except requests.ConnectionError as error:
            if _never_connected(error):
                raise FactoryUnreachableError("Could not connect to the factory runner") from error
            raise FactoryOutcomeUnknownError("The connection to the factory runner broke") from error
        except requests.RequestException as error:
            raise FactoryOutcomeUnknownError(f"The factory runner did not answer in time: {error}") from error
        if response.status_code >= 500:
            response.close()
            raise FactoryOutcomeUnknownError(f"The factory runner answered HTTP {response.status_code}")
        if 300 <= response.status_code < 400:
            response.close()
            raise FactoryReplyError(f"The factory runner answered with a redirect (HTTP {response.status_code})")
        return response


def require_success(
    response: requests.Response, error_class: type[FactoryRejectedError] = FactoryRejectedError
) -> None:
    """Raise `error_class` with the runner's explanation for an HTTP 4xx response."""
    if response.status_code >= 400:
        raise error_class(runner_explanation(response))


def runner_explanation(response: requests.Response) -> str:
    return decode_runner_message(_json_or_none(response)) or f"The factory runner answered HTTP {response.status_code}"


def runner_time(response: requests.Response) -> datetime | None:
    """The runner's time in UTC when it answered, from the `Date` header; None when that is missing or unreadable."""
    value = response.headers.get("Date")
    if value is None:
        return None
    try:
        moment = email.utils.parsedate_to_datetime(value)
        # a date with the time zone -0000 is read as naive: its offset is unknown
        return moment.astimezone(UTC) if moment.tzinfo is not None else None
    except ValueError, OverflowError:
        return None


def runner_clock_offset(response: requests.Response, now: datetime) -> timedelta:
    """How far the facilitator's clock, reading `now` on receiving `response`, is ahead of the runner's clock.

    Adding the offset to a time on the runner's clock gives that moment on the facilitator's clock. The runner's
    clock is read from the `Date` header, in whole seconds, so the offset is accurate to about a second. It is zero
    when that header is missing or unreadable, which leaves the runner's times as they are.
    """
    sent_at = runner_time(response)
    return timedelta(0) if sent_at is None else now - sent_at


def json_body(response: requests.Response) -> object:
    try:
        return response.json()
    # besides malformed JSON, Python refuses integers over 4_300 digits and runs out of stack on deep nesting
    except (ValueError, RecursionError) as error:
        raise FactoryReplyError("The factory runner answered with invalid JSON") from error


def _json_or_none(response: requests.Response) -> object:
    try:
        return response.json()
    except ValueError, RecursionError:
        return None


def _never_connected(error: requests.ConnectionError) -> bool:
    cause = error.args[0] if error.args else None
    return isinstance(cause, MaxRetryError) and isinstance(cause.reason, NewConnectionError)
