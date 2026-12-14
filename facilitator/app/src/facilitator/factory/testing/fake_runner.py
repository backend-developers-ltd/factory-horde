"""A fake factory runner answering like the real one, for local development and contact tests.

It uses only the standard library, so it also runs as a standalone script:
`python fake_runner.py --port 8700`.

Like the real runner, it runs each interview turn in the background and reports it through
`turns/latest`, checks every conversation and reply against the interview contract, runs one turn per
conversation at a time, answers 404 to turns when its factory cannot interview and to changes when it cannot change
projects, answers 409 to a change whose base is not a completed build, answers 400 to a build
request whose `api_key` is neither missing, null nor a string or is a Claude subscription token, reports in
each build's `paid_with` what pays for it by the runner's rule for that key, and ignores the `Authorization` header. It never stores or uses the
key. Turns and builds may name a `factory`, checked like the real runner checks it; a turn's factory is no
part of its conversation, and a build's status shows the factory it named, else the fake's default `FACTORY`.
`POST /factories` answers that any well-formed image is ready at once. Whatever factory a call names, the
scripted factory answers it:

- Interview: each turn takes `reply_duration`; the factory asks three generic questions with suggested
  answers, the second one also with options that carry a picture, then proposes a plan, at once after `finish`.
  Tests can queue other outcomes of the factory's run in `factory_outcomes`.
- Build: running from the start, completed after `build_duration` with an archive holding `README.md`
  and `index.html`, or failed with `build_error` when that is set. A change on an earlier build runs the same way
  and delivers the same archive. Over the build's run the factory prints
  the progress lines of `progress_steps`, which the fake reports with the real runner's limits.

Every answer's `Date` header is the runner's own time, as `BaseHTTPRequestHandler` sends it.
"""

import argparse
import base64
import binascii
import email.utils
import io
import json
import re
import struct
import threading
import time
import uuid
import zipfile
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast

QUESTIONS = (
    (
        "What should visitors be able to do in your application?",
        ["Read about us", "Get in touch", "Buy something"],
    ),
    (
        "How should it look and feel?",
        ["Simple and clean", "Warm and friendly", "Bold and colourful", "Show me others"],
    ),
    ("Is there anything it must not do?", ["No, that's all", "Nothing comes to mind"]),
)
# the options of the second question: label, description, and the colours of the page's header and body in its picture
LOOKS = (
    ("Simple and clean", "Lots of white space and plain, dark letters.", (40, 40, 40), (250, 250, 250)),
    ("Warm and friendly", "Soft cream and brown, like a corner bakery.", (120, 72, 40), (246, 232, 210)),
    ("Bold and colourful", "Strong colours and big headings.", (200, 30, 90), (255, 214, 0)),
)
APP_TYPE_NAMES = {"static_website": "a static website", "full_stack_web_app": "a full-stack web app"}
# the real runner's defaults for RUNNER_TURN_SECONDS and RUNNER_BUILD_SECONDS
TURN_SECONDS = 420
BUILD_SECONDS = 3_600
FACTORY = {"miner_hotkey": None, "image": "fake-factory:dev"}
# the image references a request may name, and the real runner's answers to a malformed one
IMAGE_REFERENCE = re.compile(
    r"^ghcr\.io/[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)+@sha256:[0-9a-f]{64}\Z"
)
IMAGE_REFERENCE_LENGTH = 1024
FACTORY_ERROR = "factory must be an object with a ghcr.io image pinned by sha256 digest"
IMAGE_ERROR = "image must be a ghcr.io reference pinned by sha256 digest"
# the real runner's answers to a build request that is neither a specification nor a change on a base
SPECIFICATION_ERROR = "expected an object with a non-empty specification"
BOTH_ERROR = "send either a specification or a change with its base, not both"
CHANGE_ERROR = "change must be a non-empty string"
BASE_ERROR = "base must be the id of a build, a canonical UUID"
BASE_UNAVAILABLE = "the base build is not available"
NO_CHANGE = "this factory does not change projects"
# what the scripted factory prints while it builds: each line with the share of the build's duration after which
# it prints it
PROGRESS_STEPS = (
    (0.0, "Writing the specification"),
    (0.2, "Planning the project"),
    (0.4, "Writing the code"),
    (0.8, "Checking the code"),
    (0.95, "Finishing the project"),
)
# the real runner's limits on a build's progress
MAX_PROGRESS_ENTRIES = 500
MAX_PROGRESS_TEXT_LENGTH = 500
# the real runner's limits on a reply and a question's options, and the first bytes of each picture format
MAX_REPLY_BYTES = 8 * 1024 * 1024
MAX_OPTIONS = 6
MAX_LABEL = 80
MAX_DESCRIPTION = 300
MAX_IMAGE_BYTES = 512 * 1024
SIGNATURES: dict[str, Callable[[bytes], bool]] = {
    "image/jpeg": lambda data: data.startswith(b"\xff\xd8\xff"),
    "image/png": lambda data: data.startswith(b"\x89PNG\r\n\x1a\n"),
    "image/webp": lambda data: data.startswith(b"RIFF") and data[8:12] == b"WEBP",
}
BROKEN = "reply.json breaks the contract"
# the real runner reads a key with OPENROUTER_KEY_PREFIX as an OpenRouter API key and any other as an API key,
# except that it refuses a Claude subscription token, which starts with SUBSCRIPTION_TOKEN_PREFIX
OPENROUTER_KEY_PREFIX = "sk-or-"
SUBSCRIPTION_TOKEN_PREFIX = "sk-ant-oat"
SUBSCRIPTION_TOKEN_REFUSED = (
    "a Claude subscription token cannot pay for a build: send an OpenRouter or Claude Console API key"
)
README = (
    "1. Unzip the file.\n"
    "2. Open `index.html` in your browser to see the site.\n"
    "3. To put it online, upload the folder to any static hosting.\n"
)

type Document = dict[str, Any]


class Endpoint(StrEnum):
    PREPARE_FACTORY = "prepare_factory"
    START_TURN = "start_turn"
    LATEST_TURN = "latest_turn"
    FORGET_CONVERSATION = "forget_conversation"
    START_BUILD = "start_build"
    BUILD_STATUS = "build_status"
    BUILD_ARTIFACT = "build_artifact"
    CANCEL_BUILD = "cancel_build"


@dataclass(frozen=True)
class CannedResponse:
    status: int
    body: bytes
    content_type: str = "application/json"
    headers: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Disconnect:
    """Closes the connection without answering."""


type Interruption = CannedResponse | Disconnect


@dataclass(frozen=True)
class RecordedRequest:
    method: str
    path: str
    authorization: str | None
    body: object


@dataclass(frozen=True)
class FactoryRunFailure:
    """A run of the interview command that leaves no usable reply; `error` is the reason the runner reports."""

    error: str


# what one run of the interview command leaves: the reply.json it wrote, or a failure
type FactoryOutcome = Document | FactoryRunFailure


@dataclass(frozen=True)
class FakeTurn:
    conversation: Document
    started_at: datetime
    deadline: datetime
    outcome: FactoryOutcome


@dataclass(frozen=True)
class BuildRequest:
    """What a build request asks for: a specification, or a change on the build `base`."""

    specification: str | None = None
    change: str | None = None
    base: str | None = None


@dataclass
class FakeBuild:
    request: BuildRequest
    started_at: datetime
    # the factory as the build's status shows it
    factory: Document
    paid_with: str
    cancelled_at: datetime | None = None


class _BrokenReply(Exception):
    pass


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass
class FakeRunner:
    """State and scripted behaviour of the fake runner.

    While the server runs, tests may change `canned_response` (answered to every request while set),
    `response_delay`, `build_error`, `progress_steps` and `sends_date`, queue `factory_outcomes` (used by
    the next turns, in order, before the script) and `interruptions` (answered to the next requests to an
    endpoint, in order), and inspect `requests`, `turns`, `builds` and `forgotten_conversations`. `clock` is
    the runner's time, so a test can share a `ManualClock` with the contact.

    `progress_steps` are the lines the factory prints during each build, each with the share of
    `build_duration` after which it prints it; the runner sees a line at that moment, so its entry carries
    that time.
    """

    interviews: bool = True
    changes: bool = True
    reply_duration: timedelta = timedelta(0)
    turn_seconds: float = TURN_SECONDS
    build_duration: timedelta = timedelta(seconds=30)
    build_seconds: float = BUILD_SECONDS
    build_error: str | None = None
    progress_steps: tuple[tuple[float, str], ...] = PROGRESS_STEPS
    sends_date: bool = True
    clock: Callable[[], datetime] = _utc_now
    canned_response: CannedResponse | None = None
    response_delay: timedelta = timedelta(0)
    factory_outcomes: list[FactoryOutcome] = field(default_factory=list)
    interruptions: dict[Endpoint, list[Interruption]] = field(default_factory=dict)
    requests: list[RecordedRequest] = field(default_factory=list)
    turns: dict[str, FakeTurn] = field(default_factory=dict)
    builds: dict[str, FakeBuild] = field(default_factory=dict)
    forgotten_conversations: list[str] = field(default_factory=list)
    lock: threading.RLock = field(default_factory=threading.RLock)

    def interrupt(self, endpoint: Endpoint, *responses: Interruption) -> None:
        with self.lock:
            self.interruptions.setdefault(endpoint, []).extend(responses)

    def next_interruption(self, endpoint: Endpoint) -> Interruption | None:
        with self.lock:
            queued = self.interruptions.get(endpoint)
            return queued.pop(0) if queued else None

    def prepare_factory(self, request: object) -> tuple[HTTPStatus, Document]:
        """Any well-formed image is ready at once, interviewing and changing projects when the fake's factory does."""
        image = _image_reference(request.get("image")) if isinstance(request, dict) else None
        if image is None:
            return HTTPStatus.BAD_REQUEST, {"error": IMAGE_ERROR}
        return HTTPStatus.OK, {
            "image": image,
            "status": "ready",
            "interviews": self.interviews,
            "changes": self.changes,
        }

    def start_turn(self, conversation_id: str, request: object) -> tuple[HTTPStatus, Document]:
        try:
            _named_factory(request)
        except _BadFactory:
            return HTTPStatus.BAD_REQUEST, {"error": FACTORY_ERROR}
        if not self.interviews:
            return HTTPStatus.NOT_FOUND, {"error": "this factory does not interview, so build straight from the brief"}
        conversation = (
            {key: value for key, value in request.items() if key != "factory"} if isinstance(request, dict) else request
        )
        error = _conversation_error(conversation)
        if error is not None:
            return HTTPStatus.BAD_REQUEST, {"error": error}
        checked = cast(Document, conversation)
        with self.lock:
            if self._is_running(conversation_id):
                return HTTPStatus.CONFLICT, {"error": "another turn of this conversation is still running"}
            now = self.clock()
            outcome = self.factory_outcomes.pop(0) if self.factory_outcomes else _scripted_reply(checked)
            turn = FakeTurn(checked, now, now + timedelta(seconds=self.turn_seconds), outcome)
            self.turns[conversation_id] = turn
            return HTTPStatus.ACCEPTED, self._turn_view(turn)

    def latest_turn(self, conversation_id: str) -> tuple[HTTPStatus, Document]:
        with self.lock:
            turn = self.turns.get(conversation_id)
            if turn is None:
                return HTTPStatus.NOT_FOUND, {"error": "this conversation has no turn"}
            return HTTPStatus.OK, self._turn_view(turn)

    def forget_conversation(self, conversation_id: str) -> tuple[HTTPStatus, Document]:
        with self.lock:
            if self._is_running(conversation_id):
                return HTTPStatus.CONFLICT, {"error": "a turn of this conversation is still running"}
            self.turns.pop(conversation_id, None)
            self.forgotten_conversations.append(conversation_id)
        return HTTPStatus.NO_CONTENT, {}

    def start_build(self, build_id: str, request: object) -> tuple[HTTPStatus, Document]:
        """A build of a specification, or a change on an earlier build, checked in the real runner's order."""
        fields: Document = request if isinstance(request, dict) else {}
        asked = _build_request(fields)
        if isinstance(asked, str):
            return HTTPStatus.BAD_REQUEST, {"error": asked}
        api_key = fields.get("api_key")
        if api_key is not None and not isinstance(api_key, str):
            return HTTPStatus.BAD_REQUEST, {"error": "api_key must be a string"}
        try:
            factory = _named_factory(request) or FACTORY
        except _BadFactory:
            return HTTPStatus.BAD_REQUEST, {"error": FACTORY_ERROR}
        if (api_key or "").strip().startswith(SUBSCRIPTION_TOKEN_PREFIX):
            return HTTPStatus.BAD_REQUEST, {"error": SUBSCRIPTION_TOKEN_REFUSED}
        with self.lock:
            build = self.builds.get(build_id)
            if build is not None:
                if build.request != asked:
                    kind = "specification" if asked.base is None else "change"
                    return HTTPStatus.CONFLICT, {"error": f"another {kind} was already built under this id"}
                return HTTPStatus.OK, self._build_view(build)
            if asked.base is not None:
                if not self.changes:
                    return HTTPStatus.NOT_FOUND, {"error": NO_CHANGE}
                base = self.builds.get(asked.base)
                if base is None or self._build_view(base)["status"] != "completed":
                    return HTTPStatus.CONFLICT, {"error": BASE_UNAVAILABLE}
            build = self.builds[build_id] = FakeBuild(asked, self.clock(), factory, _paid_with(api_key))
            return HTTPStatus.ACCEPTED, self._build_view(build)

    def build_status(self, build_id: str) -> tuple[HTTPStatus, Document]:
        with self.lock:
            build = self.builds.get(build_id)
            if build is None:
                return HTTPStatus.NOT_FOUND, {"error": "no such build"}
            return HTTPStatus.OK, self._build_view(build)

    def build_artifact(self, build_id: str) -> CannedResponse:
        status, document = self.build_status(build_id)
        if status == HTTPStatus.OK and document["status"] != "completed":
            status, document = HTTPStatus.CONFLICT, {"error": f"the build is {document['status']}"}
        if status != HTTPStatus.OK:
            return CannedResponse(status, json.dumps(document).encode())
        return CannedResponse(HTTPStatus.OK, ARCHIVE, "application/zip")

    def cancel_build(self, build_id: str) -> tuple[HTTPStatus, Document]:
        with self.lock:
            build = self.builds.get(build_id)
            if build is None:
                return HTTPStatus.NOT_FOUND, {"error": "no such build"}
            if self._build_view(build)["status"] == "running":
                build.cancelled_at = self.clock()
            return HTTPStatus.OK, self._build_view(build)

    def _is_running(self, conversation_id: str) -> bool:
        turn = self.turns.get(conversation_id)
        return turn is not None and self._turn_view(turn)["status"] == "running"

    def _turn_view(self, turn: FakeTurn) -> Document:
        """The turn's status at the runner's current time, as `GET turns/latest` answers it."""
        ends_at = min(turn.started_at + self.reply_duration, turn.deadline)
        if self.clock() < ends_at:
            return {"status": "running", "deadline": _iso(turn.deadline)}
        if turn.started_at + self.reply_duration > turn.deadline:
            return {"status": "failed", "error": f"no reply within {self.turn_seconds:g} s"}
        if isinstance(turn.outcome, FactoryRunFailure):
            return {"status": "failed", "error": turn.outcome.error}
        try:
            reply = _checked_reply(turn.outcome, turn.conversation.get("finish") is True)
        except _BrokenReply as error:
            return {"status": "failed", "error": str(error)}
        return {"status": "completed", "reply": reply}

    def _build_view(self, build: FakeBuild) -> Document:
        """The build's status at the runner's current time, as `GET /builds/{id}` answers it."""
        now = self.clock()
        ends_at = build.started_at + self.build_duration
        deadline = build.started_at + timedelta(seconds=self.build_seconds)
        view: Document = {"status": "running", "factory": build.factory}
        if build.request.base is not None:
            view["base"] = build.request.base
        view |= {"paid_with": build.paid_with, "deadline": _iso(deadline)}
        if build.cancelled_at is not None:
            view["status"] = "cancelled"
        elif now >= ends_at:
            view["status"] = "failed" if self.build_error else "completed"
        view["progress"] = self._progress(build, until=min(now, ends_at, build.cancelled_at or now))
        if view["status"] == "failed":
            view["error"] = self.build_error
        return view

    def _progress(self, build: FakeBuild, until: datetime) -> list[Document]:
        """The progress lines the runner has seen by `until`, kept within its limits as the runner keeps them."""
        entries: list[Document] = []
        for share, line in sorted(self.progress_steps, key=lambda step: step[0]):
            seen_at = build.started_at + self.build_duration * share
            text = line.strip()[:MAX_PROGRESS_TEXT_LENGTH]
            if seen_at <= until and text and len(entries) < MAX_PROGRESS_ENTRIES:
                entries.append({"time": _iso(seen_at), "text": text})
        return entries


class _Handler(BaseHTTPRequestHandler):
    server: FakeRunnerServer

    def do_POST(self) -> None:
        self._dispatch()

    def do_PUT(self) -> None:
        self._dispatch()

    def do_GET(self) -> None:
        self._dispatch()

    def do_DELETE(self) -> None:
        self._dispatch()

    def send_response(self, code: int, message: str | None = None) -> None:
        """`BaseHTTPRequestHandler.send_response` with the `Date` header taken from the runner's clock, or left
        out when the runner sends none."""
        self.log_request(code)
        self.send_response_only(code, message)
        self.send_header("Server", self.version_string())
        if self.server.runner.sends_date:
            self.send_header(
                "Date", email.utils.format_datetime(self.server.runner.clock().astimezone(UTC), usegmt=True)
            )

    def log_message(self, format: str, *args: Any) -> None:
        if self.server.verbose:
            super().log_message(format, *args)

    def _dispatch(self) -> None:
        runner = self.server.runner
        # like the real runner, only the requests whose endpoint takes a body read one
        body = self._read_json() if self.command in ("POST", "PUT") else None
        with runner.lock:
            runner.requests.append(RecordedRequest(self.command, self.path, self.headers.get("Authorization"), body))
        time.sleep(runner.response_delay.total_seconds())
        if runner.canned_response is not None:
            return self._respond(runner.canned_response)
        route = self._route()
        if route is None:
            return self._respond_json(HTTPStatus.NOT_FOUND, {"error": "no such endpoint"})
        endpoint, identifier = route
        if identifier is not None and not _is_canonical_id(identifier):
            return self._respond_json(HTTPStatus.BAD_REQUEST, {"error": "ids must be canonical UUIDs"})
        match runner.next_interruption(endpoint):
            case CannedResponse() as canned:
                return self._respond(canned)
            case Disconnect():
                self.close_connection = True
                return None
        if body is _NO_LENGTH:
            return self._respond_json(HTTPStatus.LENGTH_REQUIRED, {"error": "Content-Length is required"})
        if body is _UNREADABLE:
            return self._respond_json(HTTPStatus.BAD_REQUEST, {"error": "the body is not JSON"})
        return self._answer(runner, endpoint, identifier, body)

    def _route(self) -> tuple[Endpoint, str | None] | None:
        """The endpoint of the request and the ID in its path, if it has one."""
        match self.command, self.path.split("?", 1)[0].strip("/").split("/"):
            case "POST", ["factories"]:
                return Endpoint.PREPARE_FACTORY, None
            case "POST", ["conversations", identifier, "turns"]:
                return Endpoint.START_TURN, identifier
            case "GET", ["conversations", identifier, "turns", "latest"]:
                return Endpoint.LATEST_TURN, identifier
            case "DELETE", ["conversations", identifier]:
                return Endpoint.FORGET_CONVERSATION, identifier
            case "PUT", ["builds", identifier]:
                return Endpoint.START_BUILD, identifier
            case "GET", ["builds", identifier]:
                return Endpoint.BUILD_STATUS, identifier
            case "GET", ["builds", identifier, "artifact"]:
                return Endpoint.BUILD_ARTIFACT, identifier
            case "DELETE", ["builds", identifier]:
                return Endpoint.CANCEL_BUILD, identifier
        return None

    def _answer(self, runner: FakeRunner, endpoint: Endpoint, identifier: str | None, body: object) -> None:
        if endpoint == Endpoint.PREPARE_FACTORY:
            return self._respond_json(*runner.prepare_factory(body))
        assert identifier is not None
        match endpoint:
            case Endpoint.START_TURN:
                self._respond_json(*runner.start_turn(identifier, body))
            case Endpoint.LATEST_TURN:
                self._respond_json(*runner.latest_turn(identifier))
            case Endpoint.FORGET_CONVERSATION:
                self._respond_json(*runner.forget_conversation(identifier))
            case Endpoint.START_BUILD:
                self._respond_json(*runner.start_build(identifier, body))
            case Endpoint.BUILD_STATUS:
                self._respond_json(*runner.build_status(identifier))
            case Endpoint.BUILD_ARTIFACT:
                self._respond(runner.build_artifact(identifier))
            case Endpoint.CANCEL_BUILD:
                self._respond_json(*runner.cancel_build(identifier))

    def _read_json(self) -> object:
        """The body as JSON; `_NO_LENGTH` without a numeric `Content-Length`, `_UNREADABLE` when the body is not
        JSON in UTF-8, as the real runner reads it."""
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return _NO_LENGTH
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        # besides malformed JSON and UTF-8, Python refuses integers over 4_300 digits and runs out of stack on deep
        # nesting
        except ValueError, RecursionError:
            return _UNREADABLE

    def _respond_json(self, status: HTTPStatus, document: Document) -> None:
        body = b"" if status == HTTPStatus.NO_CONTENT else json.dumps(document).encode()
        self._respond(CannedResponse(status, body))

    def _respond(self, response: CannedResponse) -> None:
        self.send_response(response.status)
        self.send_header("Content-Type", response.content_type)
        self.send_header("Content-Length", str(len(response.body)))
        for name, value in response.headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(response.body)


# the body of a request without a numeric Content-Length
_NO_LENGTH = object()
# the body of a request that is not JSON in UTF-8
_UNREADABLE = object()


class FakeRunnerServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, runner: FakeRunner, address: tuple[str, int], *, verbose: bool = False) -> None:
        super().__init__(address, _Handler)
        self.runner = runner
        self.verbose = verbose


@contextmanager
def serving(runner: FakeRunner) -> Iterator[str]:
    """Serve the runner on a free local port in a background thread; yields its base URL."""
    server = FakeRunnerServer(runner, ("127.0.0.1", 0))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def _is_canonical_id(value: str) -> bool:
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


class _BadFactory(ValueError):
    pass


def _image_reference(value: object) -> str | None:
    """`value` when it is an image reference a request may name, otherwise None."""
    if not isinstance(value, str) or len(value) > IMAGE_REFERENCE_LENGTH or not IMAGE_REFERENCE.match(value):
        return None
    return value


def _named_factory(request: object) -> Document | None:
    """The factory a turn or a build names, as a build's status shows it; None when it names none.

    Raises:
        _BadFactory: The factory is malformed.
    """
    if not isinstance(request, dict) or "factory" not in request:
        return None
    factory = request["factory"]
    if not isinstance(factory, dict):
        raise _BadFactory
    image, hotkey = _image_reference(factory.get("image")), factory.get("miner_hotkey")
    if image is None or (hotkey is not None and not isinstance(hotkey, str)):
        raise _BadFactory
    return {"miner_hotkey": hotkey, "image": image}


def _build_request(fields: Document) -> BuildRequest | str:
    """What a build request asks for, or the real runner's error that refuses it."""
    if "change" not in fields and "base" not in fields:
        specification = fields.get("specification")
        if not isinstance(specification, str) or not specification.strip():
            return SPECIFICATION_ERROR
        return BuildRequest(specification=specification)
    if "specification" in fields:
        return BOTH_ERROR
    change, base = fields.get("change"), fields.get("base")
    if not isinstance(change, str) or not change.strip():
        return CHANGE_ERROR
    if not isinstance(base, str) or not _is_canonical_id(base):
        return BASE_ERROR
    return BuildRequest(change=change, base=base)


def _paid_with(api_key: str | None) -> str:
    """What pays for a build started with this key, as the real runner decides it: the runner's own token for a
    missing or blank key, otherwise the kind of key."""
    key = (api_key or "").strip()
    if not key:
        return "runner"
    return "openrouter_key" if key.startswith(OPENROUTER_KEY_PREFIX) else "api_key"


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _conversation_error(conversation: object) -> str | None:
    """Why the conversation breaks the interview contract, or None; the real runner's checks."""
    if not isinstance(conversation, dict):
        return "expected an object with protocol_version 1"
    version = conversation.get("protocol_version")
    if version != 1 or type(version) is not int:
        return "expected an object with protocol_version 1"
    if not isinstance(conversation.get("finish", False), bool):
        return "finish must be true or false"
    messages = conversation.get("messages")
    if not isinstance(messages, list) or not messages:
        return "messages must be a non-empty list"
    for message in messages:
        if not isinstance(message, dict) or message.get("role") not in ("customer", "factory"):
            return "every message needs the role customer or factory"
        text = message.get("text")
        if not isinstance(text, str) or not text.strip():
            return "every message needs a non-empty text"
    if messages[0]["role"] != "customer":
        return "the first message must be the customer's brief"
    return None


def _checked_reply(reply: Document, finish: bool) -> Document:
    """The reply with only the contract's fields, as the real runner keeps it.

    Raises:
        _BrokenReply: The reply breaks the interview contract.
    """
    # the real runner measures reply.json on disk, which the factory writes as JSON too
    if len(json.dumps(reply).encode()) > MAX_REPLY_BYTES:
        raise _BrokenReply("reply.json is larger than 8 MiB")
    version, kind, text = reply.get("version"), reply.get("kind"), reply.get("text")
    if version != 1 or type(version) is not int or not isinstance(text, str) or not text.strip():
        raise _BrokenReply("reply.json breaks the contract")
    kept: Document = {"version": 1, "kind": kind, "text": text}
    if kind == "question":
        if finish:
            raise _BrokenReply("a question after the customer asked to build")
        suggestions = reply.get("suggestions")
        if suggestions is not None:
            if not isinstance(suggestions, list) or not all(isinstance(item, str) for item in suggestions):
                raise _BrokenReply("reply.json breaks the contract")
            kept["suggestions"] = suggestions
        options = reply.get("options")
        if options is not None and options != []:
            kept["options"] = _checked_options(options)
    elif kind == "proposal":
        specification = reply.get("specification")
        if not isinstance(specification, str) or not specification.strip():
            raise _BrokenReply("reply.json breaks the contract")
        kept["specification"] = specification
    else:
        raise _BrokenReply("reply.json breaks the contract")
    return kept


def _checked_options(options: object) -> list[Document]:
    """A question's options with only the contract's fields, checked as the real runner checks them.

    Raises:
        _BrokenReply: An option breaks the contract.
    """
    if not isinstance(options, list) or len(options) > MAX_OPTIONS:
        raise _BrokenReply(f"{BROKEN}: options must be a list of at most {MAX_OPTIONS}")
    kept: list[Document] = []
    for option in options:
        if not isinstance(option, dict):
            raise _BrokenReply(f"{BROKEN}: every option must be an object")
        label = option.get("label")
        if not isinstance(label, str) or not label.strip() or len(label) > MAX_LABEL:
            raise _BrokenReply(f"{BROKEN}: every option needs a label of at most {MAX_LABEL} characters")
        if any(other["label"] == label for other in kept):
            raise _BrokenReply(f"{BROKEN}: option labels must be unique")
        checked: Document = {"label": label}
        description = option.get("description")
        if description is not None:
            if not isinstance(description, str) or len(description) > MAX_DESCRIPTION:
                raise _BrokenReply(
                    f"{BROKEN}: an option's description must be text of at most {MAX_DESCRIPTION} characters"
                )
            checked["description"] = description
        image = option.get("image")
        if image is not None:
            checked["image"] = _checked_image(image)
        kept.append(checked)
    return kept


def _checked_image(image: object) -> Document:
    """An option's image with only media_type and data, as the real runner checks it.

    Raises:
        _BrokenReply: The image breaks the contract.
    """
    fields = image if isinstance(image, dict) else {}
    media_type, data = fields.get("media_type"), fields.get("data")
    if not isinstance(media_type, str) or media_type not in SIGNATURES:
        raise _BrokenReply(f"{BROKEN}: an option's image must be a JPEG, PNG or WebP")
    bad_data = f"{BROKEN}: an option's image data must be valid base64"
    if not isinstance(data, str):
        raise _BrokenReply(bad_data)
    try:
        picture = binascii.a2b_base64(data, strict_mode=True)
    except ValueError:
        raise _BrokenReply(bad_data) from None
    if not 0 < len(picture) <= MAX_IMAGE_BYTES:
        raise _BrokenReply(f"{BROKEN}: an option's image must be 1 byte to 512 KiB")
    if not SIGNATURES[media_type](picture):
        raise _BrokenReply(f"{BROKEN}: an option's image is not of its media_type")
    return {"media_type": media_type, "data": data}


def _scripted_reply(conversation: Document) -> Document:
    customer_texts = [message["text"] for message in conversation["messages"] if message["role"] == "customer"]
    answers = len(customer_texts) - 1
    if conversation.get("finish") is True or answers >= len(QUESTIONS):
        return _proposal(conversation.get("app_type"), customer_texts)
    text, suggestions = QUESTIONS[answers]
    question: Document = {"version": 1, "kind": "question", "text": text, "suggestions": suggestions}
    if answers == 1:
        question["options"] = LOOK_OPTIONS
    return question


def _proposal(app_type: object, customer_texts: list[str]) -> Document:
    brief = customer_texts[0]
    name = brief.splitlines()[0].removeprefix("Application name:").strip() or "Your application"
    product = APP_TYPE_NAMES.get(app_type, "an application") if isinstance(app_type, str) else "an application"
    product = product[0].upper() + product[1:]
    requests = "\n".join(f"- {text.splitlines()[0]}" for text in customer_texts[1:]) or "- Nothing more"
    specification = (
        f"# {name}\n\n"
        f"{product} built from the customer's brief.\n\n"
        f"## Brief\n\n{brief}\n\n"
        f"## Answers\n\n{requests}\n\n"
        "## Not included\n\n- Anything the brief and the answers do not mention\n"
    )
    return {"version": 1, "kind": "proposal", "text": f"{product} for {name}.", "specification": specification}


def _page_picture(header: tuple[int, int, int], body: tuple[int, int, int]) -> bytes:
    """A 1280 × 800 PNG of a page: a coloured header band over a body of another colour, with two text-like bars."""
    width, height = 1280, 800

    def row(*bands: tuple[int, tuple[int, int, int]]) -> bytes:
        pixels = b"".join(bytes(colour) * length for length, colour in bands)
        return b"\x00" + pixels + bytes(body) * (width - len(pixels) // 3)

    plain, header_row = row(), row((width, header))
    heading, text = row((96, body), (560, header)), row((96, body), (880, header))
    rows = [header_row] * 120 + [plain] * 120 + [heading] * 56 + [plain] * 48
    rows += ([text] * 14 + [plain] * 22) * 12
    rows += [plain] * (height - len(rows))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"".join(rows), 9))
        + chunk(b"IEND", b"")
    )


LOOK_OPTIONS = [
    {
        "label": label,
        "description": description,
        "image": {"media_type": "image/png", "data": base64.b64encode(_page_picture(header, body)).decode()},
    }
    for label, description, header, body in LOOKS
]


def _archive() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("README.md", README)
        archive.writestr("index.html", "<!doctype html><title>Built by the fake factory</title><h1>Hello</h1>\n")
    return buffer.getvalue()


# the archive of every completed build
ARCHIVE = _archive()


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8700)
    parser.add_argument("--reply-seconds", type=float, default=2, help="how long the factory takes to answer a turn")
    parser.add_argument("--build-seconds", type=float, default=30, help="how long each build takes")
    parser.add_argument(
        "--no-interview", action="store_true", help="answer turns as a runner whose factory cannot interview"
    )
    parser.add_argument(
        "--no-change", action="store_true", help="answer changes as a runner whose factory cannot change projects"
    )


def serve(
    host: str, port: int, *, reply_seconds: float, build_seconds: float, no_interview: bool, no_change: bool
) -> None:
    runner = FakeRunner(
        interviews=not no_interview,
        changes=not no_change,
        reply_duration=timedelta(seconds=reply_seconds),
        build_duration=timedelta(seconds=build_seconds),
    )
    server = FakeRunnerServer(runner, (host, port), verbose=True)
    print(f"Fake factory runner listening on http://{host}:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run a fake FactoryHorde factory runner.")
    add_arguments(parser)
    arguments = parser.parse_args()
    serve(
        arguments.host,
        arguments.port,
        reply_seconds=arguments.reply_seconds,
        build_seconds=arguments.build_seconds,
        no_interview=arguments.no_interview,
        no_change=arguments.no_change,
    )
