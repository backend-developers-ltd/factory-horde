"""JSON documents of the runner protocol (see docs/factory-protocol.md).

Replies are validated strictly where a wrong value would mislead: anything outside the protocol raises
`FactoryReplyError`. Unknown keys are ignored so that the runner can add fields. Where the runner itself
is lenient, so is the facilitator: blank, surplus and overlong suggestions are dropped or shortened, a
long build error is cut short, and an unreadable deadline or an unknown `paid_with` counts as none.
Control characters other than line breaks and tabs, and UTF-16 surrogates left unpaired (for example by a
text cut in the middle of an emoji), are replaced with U+FFFD in reply texts and runner messages:
PostgreSQL cannot store NUL or unpaired surrogates, and none of them belongs in text shown to users.
"""

import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from .errors import FactoryReplyError
from .values import (
    BuildStatusReport,
    ConversationEntry,
    CustomerMessage,
    Factory,
    FactoryProposal,
    FactoryQuestion,
    FactoryReadiness,
    FactoryReadinessStatus,
    FactoryRefusal,
    FactoryReply,
    InterviewTurn,
    Money,
    PaidWith,
    ProgressEntry,
    RunnerBuildStatus,
    TurnCompleted,
    TurnFailed,
    TurnRunning,
    TurnStatus,
)

# `protocol_version` of the conversation the facilitator sends
CONVERSATION_PROTOCOL_VERSION = 1
# `version` of the reply the factory writes
REPLY_VERSION = 1

# far above any normal reply, while still keeping one message within what the database and the chat handle well
MAX_REPLY_TEXT_LENGTH = 20_000
MAX_SUGGESTIONS = 10
MAX_SUGGESTION_LENGTH = 200
MAX_SPECIFICATION_LENGTH = 200_000
MAX_PROGRESS_ENTRIES = 500
MAX_PROGRESS_TEXT_LENGTH = 500
MAX_ERROR_LENGTH = 2_000
MAX_RUN_INSTRUCTIONS_LENGTH = 65_536
MAX_RUNNER_MESSAGE_LENGTH = 2_000

_CURRENCY_PATTERN = re.compile(r"[A-Z]{3}")
_MAX_COST = Decimal("9999999999.99")
# JSON decoding joins a valid surrogate pair into one character, so only unpaired halves remain
_DISALLOWED_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]")
_REPLACEMENT_CHARACTER = "\ufffd"
_ELLIPSIS = "\u2026"


def encode_turn(turn: InterviewTurn) -> dict[str, Any]:
    """The conversation, with the `factory` the runner takes out of it when the turn names one."""
    document: dict[str, Any] = {
        "protocol_version": CONVERSATION_PROTOCOL_VERSION,
        "finish": turn.finish,
        "app_type": turn.app_type,
        "experience_level": turn.experience_level,
        "messages": [_encode_entry(entry) for entry in turn.conversation],
    }
    return _with_factory(document, turn.factory)


def encode_build_request(specification: str, api_key: str, factory: Factory | None) -> dict[str, Any]:
    return _with_factory({"specification": specification, "api_key": api_key}, factory)


def encode_factory_request(image: str) -> dict[str, Any]:
    return {"image": image}


def decode_interview_reply(document: object) -> FactoryReply:
    """The factory's question, proposal or refusal; raises `FactoryReplyError` for anything else."""
    fields = _Fields(document, "interview reply")
    version = fields.get("version")
    # `True == 1` in Python, so the type is checked too
    if type(version) is not int or version != REPLY_VERSION:
        raise FactoryReplyError(f"interview reply has unsupported version {version!r}")
    match fields.get("kind"):
        case "question":
            return FactoryQuestion(
                text=fields.text("text", MAX_REPLY_TEXT_LENGTH), suggestions=_decode_suggestions(fields)
            )
        case "proposal":
            return FactoryProposal(
                summary=fields.text("text", MAX_REPLY_TEXT_LENGTH),
                specification=fields.text("specification", MAX_SPECIFICATION_LENGTH),
                estimated_cost=_decode_money(fields.get("estimated_cost")),
            )
        case "refusal":
            return FactoryRefusal(text=fields.text("text", MAX_REPLY_TEXT_LENGTH))
        case kind:
            raise FactoryReplyError(f"interview reply has unknown kind {kind!r}")


def decode_turn_status(document: object) -> TurnStatus:
    """The state of a conversation's latest turn; raises `FactoryReplyError` for anything outside the protocol."""
    fields = _Fields(document, "turn status")
    match fields.get("status"):
        case "running":
            return TurnRunning(deadline=_optional_time(fields.get("deadline")))
        case "completed":
            return TurnCompleted(reply=decode_interview_reply(fields.get("reply")))
        case "failed":
            return TurnFailed(error=fields.shortened_text("error", MAX_ERROR_LENGTH))
        case status:
            raise FactoryReplyError(f"turn status has unknown status {status!r}")


def decode_build_status(document: object) -> BuildStatusReport:
    """A build's state with progress times in UTC; raises `FactoryReplyError` for anything else."""
    fields = _Fields(document, "build status")
    raw_status = fields.text("status", 32)
    try:
        status = RunnerBuildStatus(raw_status)
    except ValueError as error:
        raise FactoryReplyError(f"build status has unknown status {raw_status!r}") from error
    return BuildStatusReport(
        status=status,
        progress=tuple(_decode_progress(item) for item in fields.items("progress", MAX_PROGRESS_ENTRIES)),
        error=fields.shortened_text("error", MAX_ERROR_LENGTH),
        run_instructions=fields.optional_text("run_instructions", MAX_RUN_INSTRUCTIONS_LENGTH),
        deadline=_optional_time(fields.get("deadline")),
        paid_with=_optional_paid_with(fields.get("paid_with")),
    )


def decode_factory_readiness(document: object) -> FactoryReadiness:
    """Where getting a factory image ready stands; raises `FactoryReplyError` for anything outside the protocol."""
    fields = _Fields(document, "factory readiness")
    match fields.get("status"):
        case FactoryReadinessStatus.PREPARING:
            return FactoryReadiness(status=FactoryReadinessStatus.PREPARING, interviews=None, error=None)
        case FactoryReadinessStatus.READY:
            interviews = fields.get("interviews")
            if not isinstance(interviews, bool):
                raise FactoryReplyError("factory readiness field 'interviews' must be true or false")
            return FactoryReadiness(status=FactoryReadinessStatus.READY, interviews=interviews, error=None)
        case FactoryReadinessStatus.FAILED:
            return FactoryReadiness(
                status=FactoryReadinessStatus.FAILED,
                interviews=None,
                error=fields.shortened_text("error", MAX_ERROR_LENGTH),
            )
        case status:
            raise FactoryReplyError(f"factory readiness has unknown status {status!r}")


def replace_disallowed_characters(text: str) -> str:
    """Replace control characters other than line breaks and tabs, and unpaired surrogates, with U+FFFD."""
    return _DISALLOWED_CHARACTERS.sub(_REPLACEMENT_CHARACTER, text)


def decode_runner_message(document: object) -> str | None:
    """The explanation in a runner's error response (`{"error": "..."}`), if it has one."""
    if not isinstance(document, dict) or not isinstance(message := document.get("error"), str):
        return None
    return replace_disallowed_characters(message[:MAX_RUNNER_MESSAGE_LENGTH])


def _with_factory(document: dict[str, Any], factory: Factory | None) -> dict[str, Any]:
    """The request naming `factory`; with None it names none, so the runner's default runs it."""
    if factory is None:
        return document
    return {**document, "factory": {"image": factory.image, "miner_hotkey": factory.miner_hotkey}}


def _encode_entry(entry: ConversationEntry) -> dict[str, Any]:
    """A conversation message as the interview contract has it: a factory message is the factory's earlier
    reply with `role` added and `version` left out."""
    match entry:
        case CustomerMessage(text=text):
            return {"role": "customer", "text": text}
        case FactoryQuestion(text=text, suggestions=suggestions):
            return {"role": "factory", "kind": "question", "text": text, "suggestions": list(suggestions)}
        case FactoryProposal(summary=summary, specification=specification):
            return {"role": "factory", "kind": "proposal", "text": summary, "specification": specification}
        case FactoryRefusal(text=text):
            return {"role": "factory", "kind": "refusal", "text": text}


def _decode_suggestions(fields: _Fields) -> tuple[str, ...]:
    """The question's suggestions without blank ones, at most `MAX_SUGGESTIONS`, each at most
    `MAX_SUGGESTION_LENGTH` characters long."""
    suggestions: list[str] = []
    for item in fields.items("suggestions"):
        if not isinstance(item, str):
            raise FactoryReplyError("interview reply field 'suggestions' holds an item that is not a string")
        if item.strip():
            suggestions.append(_shorten(replace_disallowed_characters(item), MAX_SUGGESTION_LENGTH))
    return tuple(suggestions[:MAX_SUGGESTIONS])


def _decode_progress(document: object) -> ProgressEntry:
    fields = _Fields(document, "progress entry")
    raw_time = fields.text("time", 64)
    try:
        time = datetime.fromisoformat(raw_time)
    except ValueError as error:
        raise FactoryReplyError(f"progress entry has invalid time {raw_time!r}") from error
    if time.tzinfo is None:
        raise FactoryReplyError(f"progress entry time {raw_time!r} has no time zone")
    try:
        utc_time = time.astimezone(UTC)
    except OverflowError as error:
        raise FactoryReplyError(f"progress entry time {raw_time!r} is out of range") from error
    return ProgressEntry(time=utc_time, text=fields.text("text", MAX_PROGRESS_TEXT_LENGTH))


def _decode_money(document: object) -> Money | None:
    if document is None:
        return None
    fields = _Fields(document, "estimated cost")
    raw_amount = fields.text("amount", 32)
    try:
        amount = Decimal(raw_amount)
    except InvalidOperation as error:
        raise FactoryReplyError(f"estimated cost has invalid amount {raw_amount!r}") from error
    exponent = amount.as_tuple().exponent
    if not amount.is_finite() or not Decimal(0) <= amount <= _MAX_COST or not isinstance(exponent, int):
        raise FactoryReplyError(f"estimated cost amount {raw_amount!r} is out of range")
    if exponent < -2:
        raise FactoryReplyError(f"estimated cost amount {raw_amount!r} has more than two decimal places")
    currency = fields.text("currency", 3)
    if not _CURRENCY_PATTERN.fullmatch(currency):
        raise FactoryReplyError(f"estimated cost has invalid currency {currency!r}")
    return Money(amount=amount, currency=currency)


def _optional_time(value: object) -> datetime | None:
    """A time in UTC from an ISO 8601 string with a time zone, or None for anything else."""
    if not isinstance(value, str):
        return None
    try:
        time = datetime.fromisoformat(value)
    except ValueError:
        return None
    if time.tzinfo is None:
        return None
    try:
        return time.astimezone(UTC)
    except OverflowError:
        return None


def _optional_paid_with(value: object) -> PaidWith | None:
    """What paid for the build, or None for anything outside the protocol."""
    return PaidWith(value) if isinstance(value, str) and value in PaidWith else None


def _shorten(text: str, max_length: int) -> str:
    return text if len(text) <= max_length else text[: max_length - 1] + _ELLIPSIS


def _text(value: object, what: str, max_length: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise FactoryReplyError(f"{what} must be a non-empty string")
    if len(value) > max_length:
        raise FactoryReplyError(f"{what} is longer than {max_length} characters")
    return replace_disallowed_characters(value)


class _Fields:
    """Typed access to the members of one JSON object of a reply."""

    def __init__(self, document: object, what: str) -> None:
        if not isinstance(document, dict):
            raise FactoryReplyError(f"{what} is not a JSON object")
        self._document: dict[str, object] = document
        self._what = what

    def get(self, key: str) -> object:
        return self._document.get(key)

    def text(self, key: str, max_length: int) -> str:
        return _text(self._document.get(key), f"{self._what} field {key!r}", max_length)

    def optional_text(self, key: str, max_length: int) -> str | None:
        if self._document.get(key) is None:
            return None
        return self.text(key, max_length)

    def shortened_text(self, key: str, max_length: int) -> str | None:
        """The text cut to `max_length` characters; None when it is missing or blank."""
        value = self._document.get(key)
        if value is None:
            return None
        if not isinstance(value, str):
            raise FactoryReplyError(f"{self._what} field {key!r} is not a string")
        if not value.strip():
            return None
        return replace_disallowed_characters(_shorten(value, max_length))

    def items(self, key: str, max_items: int | None = None) -> list[object]:
        value = self._document.get(key, [])
        if value is None:
            return []
        if not isinstance(value, list):
            raise FactoryReplyError(f"{self._what} field {key!r} is not a list")
        if max_items is not None and len(value) > max_items:
            raise FactoryReplyError(f"{self._what} field {key!r} has more than {max_items} items")
        return value
