"""A `FactoryContact` for tests, configured in domain terms and recording every call."""

from dataclasses import dataclass, field
from typing import IO

from ..contact import FactoryContact
from ..errors import (
    FactoryArchiveTooLargeError,
    FactoryBuildNotFoundError,
    FactoryError,
    FactoryNoChangesError,
    FactoryRejectedError,
)
from ..values import (
    BuildCredentials,
    BuildId,
    BuildStatusReport,
    ConversationId,
    Factory,
    FactoryReadiness,
    FactoryReadinessStatus,
    FactoryReply,
    InterviewTurn,
    RunnerBuildStatus,
)


@dataclass(frozen=True)
class InterviewTurnCall:
    conversation_id: ConversationId
    turn: InterviewTurn


@dataclass(frozen=True)
class ForgetConversationCall:
    conversation_id: ConversationId


@dataclass(frozen=True)
class StartBuildCall:
    build_id: BuildId
    specification: str
    credentials: BuildCredentials
    factory: Factory | None


@dataclass(frozen=True)
class StartChangeCall:
    build_id: BuildId
    base_id: BuildId
    request: str
    credentials: BuildCredentials
    factory: Factory | None


@dataclass(frozen=True)
class PrepareFactoryCall:
    image: str


@dataclass(frozen=True)
class BuildStatusCall:
    build_id: BuildId


@dataclass(frozen=True)
class ArchiveDownloadCall:
    build_id: BuildId
    max_bytes: int


type ContactCall = (
    InterviewTurnCall
    | ForgetConversationCall
    | StartBuildCall
    | StartChangeCall
    | PrepareFactoryCall
    | BuildStatusCall
    | ArchiveDownloadCall
)

WAITING = BuildStatusReport(
    status=RunnerBuildStatus.WAITING, progress=(), error=None, run_instructions=None, deadline=None
)
READY = FactoryReadiness(status=FactoryReadinessStatus.READY, interviews=True, error=None, changes=True)
# the real runner's answers that refuse a change
NO_CHANGES = "this factory does not change projects"
BASE_UNAVAILABLE = "the base build is not available"


@dataclass
class MockFactoryContact(FactoryContact):
    """The factory as tests describe it.

    - `interview_replies`: outcomes of the next interview turns, consumed in order.
    - `forget_conversation_errors`: raised by the next calls of `forget_conversation`, consumed in order.
    - `start_build_error`: raised by `start_build`; when unset, the build becomes known and waiting.
    - `start_change_error`: raised by `start_change`; when unset, the change is refused as the runner refuses it
      (`FactoryNoChangesError` when the factory it names is ready without the change command, or names none while
      `default_factory_changes` is false; `FactoryRejectedError` when its base is not a completed build), and
      otherwise becomes known and waiting.
    - `build_states`: what the runner reports for each build; builds it does not know raise
      `FactoryBuildNotFoundError`.
    - `archives`: archive contents (or errors) per build.
    - `factory_readiness`: what `prepare_factory` answers (or raises) for each image; an image it does not name is
      ready and interviews.
    """

    interview_replies: list[FactoryReply | FactoryError] = field(default_factory=list)
    forget_conversation_errors: list[FactoryError] = field(default_factory=list)
    start_build_error: FactoryError | None = None
    start_change_error: FactoryError | None = None
    default_factory_changes: bool = True
    build_states: dict[BuildId, BuildStatusReport | FactoryError] = field(default_factory=dict)
    archives: dict[BuildId, bytes | FactoryError] = field(default_factory=dict)
    factory_readiness: dict[str, FactoryReadiness | FactoryError] = field(default_factory=dict)
    calls: list[ContactCall] = field(default_factory=list)

    def queue_interview_replies(self, *outcomes: FactoryReply | FactoryError) -> None:
        self.interview_replies.extend(outcomes)

    def set_build_state(self, build_id: BuildId, state: BuildStatusReport | FactoryError) -> None:
        self.build_states[build_id] = state

    def set_archive(self, build_id: BuildId, content: bytes | FactoryError) -> None:
        self.archives[build_id] = content

    def set_factory_readiness(self, image: str, readiness: FactoryReadiness | FactoryError) -> None:
        self.factory_readiness[image] = readiness

    def next_interview_reply(self, conversation_id: ConversationId, turn: InterviewTurn) -> FactoryReply:
        self.calls.append(InterviewTurnCall(conversation_id, turn))
        if not self.interview_replies:
            raise LookupError("MockFactoryContact has no interview reply queued")
        outcome = self.interview_replies.pop(0)
        if isinstance(outcome, FactoryError):
            raise outcome
        return outcome

    def forget_conversation(self, conversation_id: ConversationId) -> None:
        self.calls.append(ForgetConversationCall(conversation_id))
        if self.forget_conversation_errors:
            raise self.forget_conversation_errors.pop(0)

    def start_build(
        self, build_id: BuildId, specification: str, credentials: BuildCredentials, factory: Factory | None
    ) -> None:
        self.calls.append(StartBuildCall(build_id, specification, credentials, factory))
        if self.start_build_error is not None:
            raise self.start_build_error
        self.build_states.setdefault(build_id, WAITING)

    def start_change(
        self,
        build_id: BuildId,
        base_id: BuildId,
        request: str,
        credentials: BuildCredentials,
        factory: Factory | None,
    ) -> None:
        self.calls.append(StartChangeCall(build_id, base_id, request, credentials, factory))
        if self.start_change_error is not None:
            raise self.start_change_error
        if not self._changes(factory):
            raise FactoryNoChangesError(NO_CHANGES)
        base = self.build_states.get(base_id)
        if not isinstance(base, BuildStatusReport) or base.status != RunnerBuildStatus.COMPLETED:
            raise FactoryRejectedError(BASE_UNAVAILABLE)
        self.build_states.setdefault(build_id, WAITING)

    def _changes(self, factory: Factory | None) -> bool:
        if factory is None:
            return self.default_factory_changes
        readiness = self.factory_readiness.get(factory.image, READY)
        return not isinstance(readiness, FactoryReadiness) or readiness.changes is not False

    def prepare_factory(self, image: str) -> FactoryReadiness:
        self.calls.append(PrepareFactoryCall(image))
        readiness = self.factory_readiness.get(image, READY)
        if isinstance(readiness, FactoryError):
            raise readiness
        return readiness

    def get_build_status(self, build_id: BuildId) -> BuildStatusReport:
        self.calls.append(BuildStatusCall(build_id))
        if build_id not in self.build_states:
            raise FactoryBuildNotFoundError(f"The factory runner has no build {build_id}")
        state = self.build_states[build_id]
        if isinstance(state, FactoryError):
            raise state
        return state

    def download_build_archive(self, build_id: BuildId, destination: IO[bytes], max_bytes: int) -> None:
        self.calls.append(ArchiveDownloadCall(build_id, max_bytes))
        if build_id not in self.archives:
            raise FactoryBuildNotFoundError(f"The factory runner has no build {build_id}")
        content = self.archives[build_id]
        if isinstance(content, FactoryError):
            raise content
        if len(content) > max_bytes:
            raise FactoryArchiveTooLargeError(f"The build archive is larger than {max_bytes} bytes")
        destination.write(content)
