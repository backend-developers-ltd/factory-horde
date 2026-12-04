"""One interview turn on the runner, from sending the conversation to the factory's reply.

The runner answers `POST /conversations/{id}/turns` at once with 202 and runs the turn in the background;
`GET /conversations/{id}/turns/latest` reports when the turn has completed or failed.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import requests

from .clock import Clock
from .errors import (
    FactoryNoInterviewError,
    FactoryOutcomeUnknownError,
    FactoryTurnFailedError,
    FactoryUnreachableError,
)
from .transport import RunnerTransport, json_body, require_success, runner_clock_offset
from .values import ConversationId, FactoryReply, TurnCompleted, TurnFailed, TurnRunning
from .wire import decode_turn_status

# how long after the turn's deadline the runner may still take to report how the turn ended
DEADLINE_GRACE = timedelta(seconds=15)
# the timeout of a request sent when less than this is left of the wait
MIN_REQUEST_TIMEOUT = timedelta(seconds=1)
EARLIER_TURN_RUNNING = "an earlier turn of the conversation was still running"


@dataclass(frozen=True)
class TurnTiming:
    """`wait` bounds a whole turn, from sending it to its reply; `request` bounds each request within it."""

    wait: timedelta
    poll_interval: timedelta
    request: timedelta


class InterviewTurnRun:
    """Sends one turn and waits for its outcome; use each instance for one turn.

    The wait ends at the turn's deadline plus `DEADLINE_GRACE` or `timing.wait` after sending, whichever
    is earlier, so it lasts at most `timing.wait` plus the timeout of one last request. The deadline is a
    time on the runner's clock, moved onto the facilitator's clock with `runner_clock_offset`. While polling, a runner that cannot be reached or answers with an error is asked again
    until the wait ends.

    A 409 means an earlier turn of the conversation still runs, for example after a lost connection: the
    turn is sent again once that one has ended, and that one's reply is never used.
    """

    def __init__(
        self,
        transport: RunnerTransport,
        clock: Clock,
        timing: TurnTiming,
        conversation_id: ConversationId,
        conversation: dict[str, Any],
    ) -> None:
        self._transport = transport
        self._clock = clock
        self._timing = timing
        self._path = f"/conversations/{conversation_id}/turns"
        self._conversation = conversation
        self._ends_at = clock.monotonic() + timing.wait.total_seconds()
        self._last_seen = "the runner has not answered yet"

    def reply(self) -> FactoryReply:
        """The factory's reply.

        Raises:
            FactoryNoInterviewError: The runner's factory image cannot interview.
            FactoryTurnFailedError: The runner ran the turn and it failed.
            FactoryOutcomeUnknownError: The turn did not end within the wait, or the runner lost it.
            FactoryError: Any other failure of the request that starts the turn, or an answer outside the
                protocol.
        """
        self._start()
        match self._await_end(running="the turn was still running"):
            case TurnCompleted(reply=reply):
                return reply
            case TurnFailed(error=error):
                raise FactoryTurnFailedError(error or "The factory runner did not say why the turn failed")
            case None:
                raise FactoryOutcomeUnknownError("The factory runner has no turn of the conversation any more")

    def _start(self) -> None:
        response = self._post()
        while response.status_code == requests.codes.conflict:
            self._last_seen = EARLIER_TURN_RUNNING
            self._await_end(running=EARLIER_TURN_RUNNING)
            self._last_seen = "the earlier turn of the conversation was no longer running"
            self._require_time_left()
            response = self._post()
        if response.status_code == requests.codes.not_found:
            require_success(response, FactoryNoInterviewError)
        require_success(response)
        self._last_seen = "the runner accepted the turn"
        status = decode_turn_status(json_body(response))
        if isinstance(status, TurnRunning) and status.deadline is not None:
            now = self._clock.now()
            deadline = status.deadline + runner_clock_offset(response, now)
            self._end_by(deadline + DEADLINE_GRACE, now)

    def _post(self) -> requests.Response:
        return self._transport.send("POST", self._path, self._request_timeout(), json=self._conversation)

    def _await_end(self, running: str) -> TurnCompleted | TurnFailed | None:
        """Poll the conversation's latest turn until it is no longer running; None when there is no turn.

        `running` is what was last seen while the runner reports the turn running.
        """
        while True:
            self._require_time_left()
            self._clock.sleep(min(self._timing.poll_interval.total_seconds(), self._seconds_left()))
            try:
                response = self._transport.send("GET", f"{self._path}/latest", self._request_timeout())
            except (FactoryUnreachableError, FactoryOutcomeUnknownError) as error:
                self._last_seen = str(error)
                continue
            if response.status_code == requests.codes.not_found:
                return None
            require_success(response)
            match decode_turn_status(json_body(response)):
                case TurnRunning():
                    self._last_seen = running
                case TurnCompleted() | TurnFailed() as ended:
                    return ended

    def _end_by(self, moment: datetime, now: datetime) -> None:
        """End the wait no later than `moment`, a time on the same clock as `now`."""
        seconds_until = (moment - now).total_seconds()
        self._ends_at = min(self._ends_at, self._clock.monotonic() + seconds_until)

    def _seconds_left(self) -> float:
        return max(self._ends_at - self._clock.monotonic(), 0.0)

    def _require_time_left(self) -> None:
        if not self._seconds_left():
            raise FactoryOutcomeUnknownError(f"The factory's turn did not end in time; last seen: {self._last_seen}")

    def _request_timeout(self) -> timedelta:
        return max(min(self._timing.request, timedelta(seconds=self._seconds_left())), MIN_REQUEST_TIMEOUT)
