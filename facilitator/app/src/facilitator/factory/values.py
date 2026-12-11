"""Values exchanged with the factory, independent of the runner's wire format."""

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import NewType
from uuid import UUID

ConversationId = NewType("ConversationId", UUID)
BuildId = NewType("BuildId", UUID)


@dataclass(frozen=True)
class Money:
    amount: Decimal
    currency: str


@dataclass(frozen=True)
class OptionImage:
    """An option's picture: untrusted bytes from the factory, checked to start like a picture of `media_type`."""

    media_type: str
    data: bytes = field(repr=False)


@dataclass(frozen=True)
class FactoryOption:
    """An answer with a picture that the customer can pick; picking it sends `label` as their message.

    `image` is None when the option has none, and also in an earlier question sent back to the factory, which
    never gets its pictures again.
    """

    label: str
    description: str | None
    image: OptionImage | None


@dataclass(frozen=True)
class FactoryQuestion:
    text: str
    suggestions: tuple[str, ...]
    options: tuple[FactoryOption, ...] = ()


@dataclass(frozen=True)
class FactoryProposal:
    summary: str
    specification: str
    estimated_cost: Money | None


@dataclass(frozen=True)
class FactoryRefusal:
    """The factory will not take part in this conversation any more, e.g. because its budget is spent."""

    text: str


type FactoryReply = FactoryQuestion | FactoryProposal | FactoryRefusal


@dataclass(frozen=True)
class CustomerMessage:
    text: str


# A factory message of the conversation is the factory's earlier reply, as stored.
type ConversationEntry = CustomerMessage | FactoryReply


@dataclass(frozen=True)
class Factory:
    """The factory a call goes to: the image to run and the miner that committed it."""

    image: str
    miner_hotkey: str


class FactoryReadinessStatus(StrEnum):
    PREPARING = "preparing"
    READY = "ready"
    FAILED = "failed"


@dataclass(frozen=True)
class FactoryReadiness:
    """Whether the runner has a factory's image ready; `interviews` is set once it is ready, `error` when it failed."""

    status: FactoryReadinessStatus
    interviews: bool | None
    error: str | None


@dataclass(frozen=True)
class InterviewTurn:
    """Everything the factory needs to produce its next interview reply.

    `finish` asks the factory to stop asking questions and return a proposal. `factory` is the factory that
    answers; with None the runner's default factory does.
    """

    experience_level: str
    app_type: str
    finish: bool
    conversation: tuple[ConversationEntry, ...]
    factory: Factory | None


@dataclass(frozen=True)
class TurnRunning:
    """The runner is still running the turn; `deadline` is its time limit, when the runner reported a readable one."""

    deadline: datetime | None


@dataclass(frozen=True)
class TurnCompleted:
    reply: FactoryReply


@dataclass(frozen=True)
class TurnFailed:
    """The turn produced no reply; `error` is the runner's reason, when it gave one."""

    error: str | None


type TurnStatus = TurnRunning | TurnCompleted | TurnFailed


@dataclass(frozen=True, repr=False)
class ApiKey:
    """A key to the user's LLM provider account; `repr` and `str` never reveal it."""

    secret: str

    def __repr__(self) -> str:
        return "ApiKey([redacted])"

    __str__ = __repr__


@dataclass(frozen=True)
class OfferedStock:
    """A stock the runner can route a build to: `provider` names it in requests, `label` is shown to users."""

    provider: str
    label: str


@dataclass(frozen=True)
class StockCredentials:
    """The user's key to a stock of the runner, for one build."""

    provider: str
    api_key: ApiKey


@dataclass(frozen=True)
class BuildCredentials:
    """What pays for a build: the key the factory spends on LLM inference; `stock` is the user's key to a stock,
    when they brought one."""

    api_key: ApiKey
    stock: StockCredentials | None = None


class RunnerBuildStatus(StrEnum):
    WAITING = "waiting"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class PaidWith(StrEnum):
    """What the runner used to pay for a build's inference, decided from the key it received."""

    # no key: the runner's own OpenRouter key
    RUNNER = "runner"
    # only on builds an earlier runner started with a Claude subscription token, which the runner now refuses
    SUBSCRIPTION_TOKEN = "subscription_token"  # noqa: S105 - a kind of key, not a key
    OPENROUTER_KEY = "openrouter_key"
    API_KEY = "api_key"


@dataclass(frozen=True)
class ProgressEntry:
    time: datetime
    text: str


@dataclass(frozen=True)
class BuildStatusReport:
    status: RunnerBuildStatus
    progress: tuple[ProgressEntry, ...]
    error: str | None
    run_instructions: str | None
    # the runner's time limit for the running build; None when it reported none or an unreadable one
    deadline: datetime | None
    # None when the runner did not say, or said something outside the protocol
    paid_with: PaidWith | None = None

    def shifted(self, offset: timedelta) -> BuildStatusReport:
        """The report with its progress times and deadline moved by `offset`, such as onto another clock."""
        return replace(
            self,
            progress=tuple(replace(entry, time=_shifted(entry.time, offset)) for entry in self.progress),
            deadline=None if self.deadline is None else _shifted(self.deadline, offset),
        )


def _shifted(moment: datetime, offset: timedelta) -> datetime:
    """`moment` moved by `offset`, or unchanged when that would leave the years 1 to 9999."""
    try:
        return moment + offset
    except OverflowError:
        return moment
