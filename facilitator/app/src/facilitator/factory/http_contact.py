"""`FactoryContact` speaking the runner's HTTP protocol (see docs/factory-protocol.md)."""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import IO

import requests

from .clock import Clock, SystemClock
from .contact import FactoryContact
from .errors import (
    FactoryArchiveTooLargeError,
    FactoryBuildNotFoundError,
    FactoryConversationBusyError,
    FactoryError,
    FactoryNoChangesError,
    FactoryNoInterviewError,
    FactoryOutcomeUnknownError,
    FactoryRejectedError,
    FactoryReplyError,
    FactoryTurnFailedError,
    FactoryUnreachableError,
)
from .interview_turns import InterviewTurnRun, TurnTiming
from .metrics import factory_request_duration, factory_requests
from .transport import RunnerTransport, json_body, require_success, runner_clock_offset
from .values import (
    BuildCredentials,
    BuildId,
    BuildStatusReport,
    ConversationId,
    Factory,
    FactoryReadiness,
    FactoryReply,
    InterviewTurn,
)
from .wire import (
    decode_build_status,
    decode_factory_readiness,
    encode_build_request,
    encode_change_request,
    encode_factory_request,
    encode_turn,
)

ARCHIVE_CHUNK_BYTES = 65_536


class Operation(StrEnum):
    INTERVIEW_TURN = "interview_turn"
    FORGET_CONVERSATION = "forget_conversation"
    START_BUILD = "start_build"
    BUILD_STATUS = "build_status"
    BUILD_ARCHIVE = "build_archive"
    PREPARE_FACTORY = "prepare_factory"


_OUTCOMES: dict[type[FactoryError], str] = {
    FactoryRejectedError: "rejected",
    FactoryNoInterviewError: "no_interview",
    FactoryConversationBusyError: "conversation_busy",
    FactoryUnreachableError: "unreachable",
    FactoryOutcomeUnknownError: "outcome_unknown",
    FactoryTurnFailedError: "turn_failed",
    FactoryReplyError: "invalid_reply",
    FactoryArchiveTooLargeError: "archive_too_large",
    FactoryBuildNotFoundError: "not_found",
}


@dataclass(frozen=True)
class RunnerTimeouts:
    """How long to wait for the runner.

    `turn` limits a whole interview turn, from sending it to receiving the factory's reply. `start_build`
    and `other` apply to connecting and to each read of a response; `archive` limits a whole archive
    download, from sending the request to receiving its last byte.
    """

    turn: timedelta
    start_build: timedelta
    other: timedelta
    archive: timedelta


class HttpFactoryContact(FactoryContact):
    """Maps the runner's answers to `FactoryError` subclasses by what they say about the runner's state.

    Besides the transport failures of `RunnerTransport`: HTTP 404 for a build → `FactoryBuildNotFoundError`, or
    `FactoryNoChangesError` when it answers a change;
    HTTP 409 for a conversation being deleted → `FactoryConversationBusyError`; other HTTP 4xx →
    `FactoryRejectedError` with the runner's explanation; a reply outside the protocol → `FactoryReplyError`.
    `InterviewTurnRun` describes the outcomes of an interview turn.
    """

    def __init__(
        self,
        base_url: str,
        token: str,
        timeouts: RunnerTimeouts,
        *,
        turn_poll_interval: timedelta,
        clock: Clock | None = None,
    ) -> None:
        self._transport = RunnerTransport(base_url, token)
        self._timeouts = timeouts
        self._turn_timing = TurnTiming(wait=timeouts.turn, poll_interval=turn_poll_interval, request=timeouts.other)
        self._clock = clock or SystemClock()

    def next_interview_reply(self, conversation_id: ConversationId, turn: InterviewTurn) -> FactoryReply:
        with _observe(Operation.INTERVIEW_TURN):
            run = InterviewTurnRun(self._transport, self._clock, self._turn_timing, conversation_id, encode_turn(turn))
            return run.reply()

    def forget_conversation(self, conversation_id: ConversationId) -> None:
        with _observe(Operation.FORGET_CONVERSATION):
            response = self._transport.send("DELETE", f"/conversations/{conversation_id}", self._timeouts.other)
            match response.status_code:
                case requests.codes.not_found:
                    return
                case requests.codes.conflict:
                    require_success(response, FactoryConversationBusyError)
                case _:
                    require_success(response)

    def start_build(
        self,
        build_id: BuildId,
        specification: str,
        credentials: BuildCredentials,
        factory: Factory | None,
        app_type: str | None = None,
    ) -> None:
        with _observe(Operation.START_BUILD):
            response = self._transport.send(
                "PUT",
                f"/builds/{build_id}",
                self._timeouts.start_build,
                json=encode_build_request(specification, credentials.api_key.secret, factory, app_type),
            )
            require_success(response)

    def start_change(
        self,
        build_id: BuildId,
        base_id: BuildId,
        request: str,
        credentials: BuildCredentials,
        factory: Factory | None,
    ) -> None:
        with _observe(Operation.START_BUILD):
            response = self._transport.send(
                "PUT",
                f"/builds/{build_id}",
                self._timeouts.start_build,
                json=encode_change_request(request, str(base_id), credentials.api_key.secret, factory),
            )
            if response.status_code == requests.codes.not_found:
                require_success(response, FactoryNoChangesError)
            require_success(response)

    def prepare_factory(self, image: str) -> FactoryReadiness:
        with _observe(Operation.PREPARE_FACTORY):
            response = self._transport.send(
                "POST", "/factories", self._timeouts.other, json=encode_factory_request(image)
            )
            require_success(response)
            return decode_factory_readiness(json_body(response))

    def get_build_status(self, build_id: BuildId) -> BuildStatusReport:
        """The build's state, with its progress times and deadline moved from the runner's clock to the
        facilitator's."""
        with _observe(Operation.BUILD_STATUS):
            response = self._transport.send("GET", f"/builds/{build_id}", self._timeouts.other)
            _require_known_build(response, build_id)
            report = decode_build_status(json_body(response))
            return report.shifted(runner_clock_offset(response, self._clock.now()))

    def download_build_archive(self, build_id: BuildId, destination: IO[bytes], max_bytes: int) -> None:
        deadline = time.monotonic() + self._timeouts.archive.total_seconds()
        with _observe(Operation.BUILD_ARCHIVE):
            with self._transport.send(
                "GET", f"/builds/{build_id}/artifact", self._timeouts.other, stream=True
            ) as response:
                _require_known_build(response, build_id)
                _copy_limited(response, destination, max_bytes, deadline)


@contextmanager
def _observe(operation: Operation) -> Iterator[None]:
    with factory_request_duration.labels(operation).time():
        try:
            yield
        except FactoryError as error:
            factory_requests.labels(operation, _outcome(error)).inc()
            raise
    factory_requests.labels(operation, "ok").inc()


def _outcome(error: FactoryError) -> str:
    """The metric outcome of the most specific class in `_OUTCOMES` that `error` is an instance of."""
    return next(_OUTCOMES[cls] for cls in type(error).__mro__ if cls in _OUTCOMES)


def _require_known_build(response: requests.Response, build_id: BuildId) -> None:
    if response.status_code == requests.codes.not_found:
        raise FactoryBuildNotFoundError(f"The factory runner has no build {build_id}")
    require_success(response)


def _copy_limited(response: requests.Response, destination: IO[bytes], max_bytes: int, deadline: float) -> None:
    """Copy the archive; `deadline` is a `time.monotonic()` value checked after every chunk."""
    written = 0
    try:
        for chunk in response.iter_content(chunk_size=ARCHIVE_CHUNK_BYTES):
            if time.monotonic() > deadline:
                raise FactoryOutcomeUnknownError("The build archive download took longer than its time limit")
            written += len(chunk)
            if written > max_bytes:
                raise FactoryArchiveTooLargeError(f"The build archive is larger than {max_bytes} bytes")
            destination.write(chunk)
    except requests.RequestException as error:
        raise FactoryOutcomeUnknownError("The build archive download broke off") from error
