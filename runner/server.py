"""The HTTP API: each route hands a request to the factories, the conversations or the builds, or lists the
stocks."""

import json
import re
import uuid
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from .log import log
from .sandbox import stocks

if TYPE_CHECKING:
    from .builds import Builds
    from .conversations import Conversations
    from .factories import Factories

# A JSON body, a file to send (the zip) or no body at all.
Answer = tuple[int, dict[str, object] | Path | None]


class Route(NamedTuple):
    """One endpoint: the method, the path with its IDs, if any, and what answers it."""

    method: str
    pattern: re.Pattern[str]
    action: Callable[..., Answer]
    takes_body: bool


def list_stocks() -> Answer:
    """GET /stocks: the stocks a build can bring a key for, one per file in runner/stocks/."""
    return 200, {"stocks": [{"provider": provider, "label": label} for provider, label in stocks().items()]}


def routes(factories: Factories, conversations: Conversations, builds: Builds) -> list[Route]:
    """The whole API; each group of a pattern is an ID."""
    return [
        Route("POST", re.compile(r"/factories"), factories.post, True),
        Route("GET", re.compile(r"/stocks"), list_stocks, False),
        Route("POST", re.compile(r"/conversations/([^/]+)/turns"), conversations.turn, True),
        Route("GET", re.compile(r"/conversations/([^/]+)/turns/latest"), conversations.latest, False),
        Route("DELETE", re.compile(r"/conversations/([^/]+)"), conversations.forget, False),
        Route("PUT", re.compile(r"/builds/([^/]+)"), builds.put, True),
        Route("GET", re.compile(r"/builds/([^/]+)"), builds.get, False),
        Route("GET", re.compile(r"/builds/([^/]+)/artifact"), builds.artifact, False),
        Route("DELETE", re.compile(r"/builds/([^/]+)"), builds.cancel, False),
    ]


def canonical_id(value: str) -> bool:
    """Only canonical UUIDs name folders, so an ID can never point outside the data folder."""
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


class Handler(BaseHTTPRequestHandler):
    """Answers one request through the routes; serve() makes a subclass that carries them."""

    routes: list[Route]

    def do_GET(self) -> None:
        self.dispatch("GET")

    def do_POST(self) -> None:
        self.dispatch("POST")

    def do_PUT(self) -> None:
        self.dispatch("PUT")

    def do_DELETE(self) -> None:
        self.dispatch("DELETE")

    def dispatch(self, method: str) -> None:
        """Hand the request to the route matching method and path, after checking its IDs."""
        path = self.path.split("?", 1)[0]
        for route in self.routes:
            match = route.pattern.fullmatch(path)
            if match is None or route.method != method:
                continue
            ids = match.groups()
            if not all(canonical_id(identity) for identity in ids):
                return self.answer(400, {"error": "ids must be canonical UUIDs"})
            if not route.takes_body:
                return self.answer(*route.action(*ids))
            body = self.body()
            if body is not None:
                self.answer(*route.action(*ids, body))
            return None
        return self.answer(404, {"error": "no such endpoint"})

    def body(self) -> object | None:
        """The request's JSON body, or None after answering why it cannot be read."""
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self.answer(411, {"error": "Content-Length is required"})
            return None
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except UnicodeDecodeError, json.JSONDecodeError:
            self.answer(400, {"error": "the body is not JSON"})
            return None

    def answer(self, status: int, body: dict[str, object] | Path | None) -> None:
        """Send a JSON body, the zip at a path, or no body."""
        if isinstance(body, Path):
            data = body.read_bytes()
            self.send_response(status)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", f'attachment; filename="{body.parent.name}.zip"')
        else:
            data = b"" if body is None else json.dumps(body).encode("utf-8")
            self.send_response(status)
            if body is not None:
                self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        log("request", line=format % args)


def serve(
    factories: Factories, conversations: Conversations, builds: Builds, host: str, port: int
) -> ThreadingHTTPServer:
    """Bind the API to host and port."""
    handler = type("RunnerHandler", (Handler,), {"routes": routes(factories, conversations, builds)})
    return ThreadingHTTPServer((host, port), handler)
