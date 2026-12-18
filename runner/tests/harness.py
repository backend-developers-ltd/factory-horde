"""What the runner's tests share: a fake `docker` that plays the factory container, and a test case that starts
the runner on it, captures the runner's log and calls its HTTP API.

Run from the repository root: uv run --frozen --project validator pytest runner/tests -q
"""

import errno
import io
import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Mapping
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any, cast

import pytest

from .. import files
from ..app import Runner
from ..builds import Builds
from ..sandbox import PROXY_READY, STOCK_VARIABLE
from ..settings import Settings

IMAGE = "ghcr.io/example/factory@sha256:" + "0" * 64
BRIEF = {"role": "customer", "text": "I want a website for my bakery"}
QUESTION = {
    "version": 1,
    "kind": "question",
    "text": "What should a visitor be able to do?",
    "suggestions": ["Hours"],
}

# Records each call, and touches key-variable-seen when its environment holds OPENROUTER_API_KEY or a variable named
# like a stock key (STOCK_..._API_KEY). A call is slow
# while FAKE_DOCKER_DIR holds the file hold-<command>, where <command> is its first two arguments joined by "-"
# (like hold-network-create), or for docker compose "compose" and its subcommand (hold-compose-up); it leaves
# held-<command> to show that it waits.
# Images follow FAKE_IMAGES, which maps an image reference to {"id", "absent", "interviews"}; an image it does not
# list, or a field it leaves out, has the ID FAKE_IMAGE_ID (default "first"), is on the host, and interviews
# unless FAKE_NO_INTERVIEW is set. An absent image is on the host once pulled; `docker pull` fails while
# FAKE_DOCKER_DIR holds the file pull-fails. A probe container is named after the image ID it was created from.
# A workload `docker run` reads its plan (FAKE_TURN or FAKE_BUILD), prints its lines, writes each [piece, times]
# of `write` as raw output, waits for the file `hold` in FAKE_DOCKER_DIR if the plan names one, prints its
# `after` lines, writes its files into the mounted folders, then sleeps until its time is up or `docker rm`
# removes it. A change runs like a build; the image lacks the change command while FAKE_NO_CHANGE is set.
# A proxy follows the FAKE_PROXY plan. `docker create --interactive` takes `create_seconds`, then makes the
# container: the file container-<name>, which `docker rm` deletes and `container inspect` looks for. `docker start`
# fails without that container; otherwise it keeps its pid in pid-<name>, reads its secrets from stdin, one per line,
# and keeps only the first one's SHA-256, those of the others in `more` when there are any, and whether a secret was
# also in its arguments or environment, in proxy-<name>.json. Then it
# waits for the file `ready_hold` if the plan names one, says it is ready unless the plan stalls it, and runs until
# the container is removed. Removing a proxy takes `rm_seconds` and fails the plan's `rm_failures` first times.
# `docker compose ... up` fails while FAKE_DOCKER_DIR holds the file compose-up-fails.
FAKE_DOCKER = f"""#!{sys.executable}
import hashlib, json, os, sys, time
from pathlib import Path

args = sys.argv[1:]
home = Path(os.environ["FAKE_DOCKER_DIR"])
with (home / "calls.jsonl").open("a") as out:
    out.write(json.dumps(args) + "\\n")
if any(name == "OPENROUTER_API_KEY" or name.startswith("STOCK_") and name.endswith("_API_KEY") for name in os.environ):
    (home / "key-variable-seen").touch()
proxy_plan = json.loads(os.environ.get("FAKE_PROXY", "{{}}"))
images = json.loads(os.environ.get("FAKE_IMAGES", "{{}}"))
default_id = os.environ.get("FAKE_IMAGE_ID", "first")
command = "compose-" + args[7] if args[0] == "compose" else "-".join(args[:2])
if (home / ("hold-" + command)).exists():
    (home / ("held-" + command)).touch()
    while (home / ("hold-" + command)).exists():
        time.sleep(0.05)
if args[:2] == ["image", "inspect"]:
    image = images.get(args[-1], {{}})
    image_id = image.get("id", default_id)
    if image.get("absent") and not (home / ("pulled-" + image_id)).exists():
        sys.exit("Error: No such image: " + args[-1])
    print("sha256:" + image_id)
elif args[0] == "pull":
    if (home / "pull-fails").exists():
        sys.exit("Error response from daemon: manifest unknown")
    (home / ("pulled-" + images.get(args[-1], {{}}).get("id", default_id))).touch()
elif args[0] == "create" and "--interactive" in args:
    name = args[args.index("--name") + 1]
    time.sleep(proxy_plan.get("create_seconds", 0))
    (home / ("container-" + name)).touch()
    print(name)
elif args[0] == "create":
    print("probe-" + args[-1].removeprefix("sha256:"))
elif args[0] == "cp":
    probe = args[1].split(":")[0]
    image_id = probe.removeprefix("probe-")
    command = args[1].split(":", 1)[1]
    listed = [image for image in images.values() if image.get("id", default_id) == image_id]
    if command.endswith("change"):
        if os.environ.get("FAKE_NO_CHANGE"):
            sys.exit("Error response from daemon: Could not find the file " + command)
    elif os.environ.get("FAKE_NO_INTERVIEW") or not all(image.get("interviews", True) for image in listed):
        message = "Could not find the file /usr/local/bin/factory-horde-interview in container " + probe
        sys.exit("Error response from daemon: " + message)
elif args[0] == "rm":
    for name in args[1:]:
        failures = home / ("rm-failures-" + name)
        failed = int(failures.read_text()) if failures.exists() else 0
        if name.endswith("-proxy"):
            time.sleep(proxy_plan.get("rm_seconds", 0))
            if failed < proxy_plan.get("rm_failures", 0):
                failures.write_text(str(failed + 1))
                sys.exit("Error response from daemon: could not kill container " + name)
        (home / ("container-" + name)).unlink(missing_ok=True)
        (home / ("removed-" + name)).touch()
elif args[:2] == ["container", "inspect"]:
    name = args[-1]
    if not (home / ("container-" + name)).exists():
        sys.exit("Error response from daemon: No such container: " + name)
    print(name)
elif args[0] == "start":
    name = args[-1]
    container = home / ("container-" + name)
    if not container.exists():
        sys.exit("Error response from daemon: No such container: " + name)
    (home / ("pid-" + name)).write_text(str(os.getpid()))
    secrets = sys.stdin.read().splitlines() or [""]
    texts = [*args, *os.environ.values()]
    exposed = any(secret != "" and any(secret in text for text in texts) for secret in secrets)
    hashes = [hashlib.sha256(secret.encode()).hexdigest() for secret in secrets]
    record = {{"sha256": hashes[0], "exposed": exposed}} | ({{"more": hashes[1:]}} if hashes[1:] else {{}})
    (home / ("proxy-" + name + ".json")).write_text(json.dumps(record))
    while "ready_hold" in proxy_plan and not (home / proxy_plan["ready_hold"]).exists():
        time.sleep(0.005)
    if not proxy_plan.get("stall"):
        print({PROXY_READY!r}, flush=True)
    while container.exists():
        time.sleep(0.05)
elif args[0] == "compose" and "up" in args and (home / "compose-up-fails").exists():
    sys.exit("dependency failed to start: container db is unhealthy")
elif args[0] == "run":
    name = args[args.index("--name") + 1]
    interview = args[args.index("--entrypoint") + 1].endswith("interview")
    mounts = {{}}
    for index, arg in enumerate(args):
        if arg == "--mount":
            fields = dict(part.split("=", 1) for part in args[index + 1].split(",") if "=" in part)
            mounts[fields["dst"]] = fields["src"]
    plan = json.loads(os.environ["FAKE_TURN" if interview else "FAKE_BUILD"])
    if "/state" in mounts:
        state = Path(mounts["/state"])
        seen = sorted(str(path.relative_to(state)) for path in state.rglob("*"))
        (home / "state-seen.json").write_text(json.dumps(seen))
    for line in plan.get("lines", []):
        print(line, flush=True)
    for piece, times in plan.get("write", []):
        sys.stdout.write(piece * times)
    sys.stdout.flush()
    if "hold" in plan:
        while not (home / plan["hold"]).exists() and not (home / ("removed-" + name)).exists():
            time.sleep(0.05)
    for line in plan.get("after", []):
        print(line, flush=True)
    for target, content in plan.get("files", {{}}).items():
        mount, _, relative = target[1:].partition("/")
        path = Path(mounts["/" + mount], relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content))
    for target, source in plan.get("links", {{}}).items():
        mount, _, relative = target[1:].partition("/")
        Path(mounts["/" + mount], relative).symlink_to(source)
    deadline = time.monotonic() + plan.get("sleep", 0)
    while time.monotonic() < deadline:
        if (home / ("removed-" + name)).exists():
            sys.exit(137)
        time.sleep(0.05)
    sys.exit(plan.get("exit", 0))
"""


def wait_for(condition: Callable[[], object], seconds: float = 10) -> None:
    """Poll condition until it holds.

    Raises:
        AssertionError: It still does not hold after seconds.
    """
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting")
        time.sleep(0.05)


def block_status(folder: Path) -> str:
    """Put a folder where the next status.json in folder is written first, so every later save of that status
    fails as a full or broken disk would; returns the error those saves report."""
    partial = folder / ".status.json.partial"
    partial.mkdir()
    return str(IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR), str(partial)))


class Gate:
    """Holds the thread that reaches it until the test opens it."""

    def __init__(self) -> None:
        self.reached = threading.Event()
        self.opened = threading.Event()

    def hold(self) -> None:
        """Called by the held thread.

        Raises:
            AssertionError: The test never opened the gate.
        """
        self.reached.set()
        if not self.opened.wait(10):
            raise AssertionError("the gate was never opened")

    def wait(self) -> None:
        """Called by the test: wait until a thread is held.

        Raises:
            AssertionError: Nothing reached the gate.
        """
        if not self.reached.wait(10):
            raise AssertionError("nothing reached the gate")


class DockerHold:
    """Holds every fake docker command starting with these arguments, from now until it is released."""

    def __init__(self, folder: Path, *arguments: str) -> None:
        name = "-".join(arguments)
        self.hold, self.held = folder / f"hold-{name}", folder / f"held-{name}"
        self.hold.touch()

    def wait(self) -> None:
        """Wait until a command is held."""
        wait_for(self.held.exists)

    def release(self) -> None:
        """Let the held command and every later one go on."""
        self.hold.unlink(missing_ok=True)


class LogCapture(io.StringIO):
    """stdout while a test runs, where the runner logs: it keeps the runner's events and can hold the first
    thread that logs a given event."""

    def __init__(self) -> None:
        super().__init__()
        self._records: list[dict[str, Any]] = []
        self._gates: dict[str, Gate] = {}
        self._lock = threading.Lock()

    def write(self, s: str, /) -> int:
        # print() writes the record and its newline separately, so each event arrives as one write.
        try:
            record: object = json.loads(s)
        except ValueError:
            record = None
        if isinstance(record, dict) and "event" in record:
            event = cast(dict[str, Any], record)
            with self._lock:
                gate = self._gates.get(event["event"])
            if gate is not None and not gate.reached.is_set():
                gate.hold()
            with self._lock:
                self._records.append(event)
        return super().write(s)

    def hold(self, event: str) -> Gate:
        """Hold the first thread that logs event until the returned gate opens."""
        gate = Gate()
        with self._lock:
            self._gates[event] = gate
        return gate

    def named(self, event: str) -> list[dict[str, Any]]:
        """The records of this event so far."""
        with self._lock:
            return [record for record in self._records if record["event"] == event]


class RunnerCase(unittest.TestCase):
    """A test case with the fake docker first on PATH and helpers to start the runner on it and call its API.

    environment sets the fake's variables for the test; the runner's log, on stdout, goes to log.
    """

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.fake = self.root / "docker"
        for folder in (self.root / "bin", self.fake):
            folder.mkdir()
        docker = self.root / "bin" / "docker"
        docker.write_text(FAKE_DOCKER)
        docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
        self.environment = pytest.MonkeyPatch()
        self.addCleanup(self.environment.undo)
        self.environment.setenv("PATH", f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}")
        self.environment.setenv("FAKE_DOCKER_DIR", str(self.fake))
        # Never the operator's real key, even in a fake.
        self.environment.setenv("OPENROUTER_API_KEY", "runner-key")
        # No stock unless a test sets its key.
        for name in [name for name in os.environ if STOCK_VARIABLE.fullmatch(name)]:
            self.environment.delenv(name)
        self.environment.setenv("FAKE_TURN", json.dumps({"files": {"/output/reply.json": QUESTION}}))
        self.environment.setenv("FAKE_BUILD", json.dumps({"files": {"/output/index.html": "<h1>Bakery</h1>"}}))
        self.log = self.enterContext(redirect_stdout(LogCapture()))

    def start(
        self,
        remove: Callable[[Path], None] = files.remove,
        builds_type: type[Builds] = Builds,
        reader_type: type[threading.Thread] = threading.Thread,
        **settings: Any,
    ) -> None:
        """Start a runner on the fake docker with these Settings fields, remove, builds_type and reader_type, and
        serve its API on a free port. Its default image is IMAGE unless image says otherwise."""
        settings.setdefault("image", IMAGE)
        self.runner = Runner(Settings(data=self.root / "data", **settings), remove, builds_type, reader_type)
        self.runner.start()
        server = self.runner.serve("127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(self.runner.stop)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_address[1]}"

    def hold_docker(self, *arguments: str) -> DockerHold:
        """Hold the fake docker commands starting with these arguments until the hold is released."""
        hold = DockerHold(self.fake, *arguments)
        self.addCleanup(hold.release)
        return hold

    def call(self, method: str, path: str, body: object = None) -> tuple[int, Any]:
        """One API call: the status and the decoded JSON body, or the raw bytes of anything else."""
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                status, raw, kind = response.status, response.read(), response.headers.get("Content-Type", "")
        except urllib.error.HTTPError as error:
            with error:
                status, raw, kind = error.code, error.read(), error.headers.get("Content-Type", "")
        return status, json.loads(raw) if kind == "application/json" else raw

    def plan(self, kind: str, **plan: object) -> None:
        """What the fake docker's next turn or build container does."""
        self.environment.setenv(f"FAKE_{kind.upper()}", json.dumps(plan))

    def calls(self) -> list[list[str]]:
        """Every docker command so far, as its arguments."""
        path = self.fake / "calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def log_count(self, event: str, **fields: object) -> int:
        """How many times the runner logged exactly this event with these fields."""
        return self.log.named(event).count({"event": event, **fields})

    def proxy_record(self, name: str) -> dict[str, object]:
        """What the fake proxy `name` kept of the secrets it read from stdin: the first one's SHA-256, the others' in
        `more` when there are any, and whether one was exposed."""
        return json.loads((self.fake / f"proxy-{name}.json").read_text())

    def workload_runs(self, entrypoint: str) -> list[list[str]]:
        """The `docker run` commands that ran this entrypoint."""
        return [call for call in self.calls() if call[0] == "run" and entrypoint in call]

    def state_seen(self) -> list[str]:
        """The files the latest turn found in its /state folder."""
        return json.loads((self.fake / "state-seen.json").read_text())

    def conversation(self, *messages: Mapping[str, object], **changes: object) -> dict[str, object]:
        """A conversation.json starting with the brief, followed by messages."""
        return {"protocol_version": 1, "finish": False, "messages": [BRIEF, *messages], **changes}

    def turn_path(self) -> str:
        """The turns path of a new conversation, whose ID is kept in conversation_id."""
        self.conversation_id = str(uuid.uuid4())
        return f"/conversations/{self.conversation_id}/turns"

    def take_turn(self, path: str, conversation: object) -> dict[str, Any]:
        """Post a turn to a turns path, expect 202, and poll turns/latest until it is no longer running."""
        status, view = self.call("POST", path, conversation)
        self.assertEqual((status, view["status"]), (202, "running"))
        return self.turn_ended(path)

    def turn_ended(self, path: str) -> dict[str, Any]:
        """Poll the latest turn of a turns path until it is no longer running, and return its last view."""
        views: list[dict[str, Any]] = []
        wait_for(lambda: views.append(self.call("GET", f"{path}/latest")[1]) or views[-1]["status"] != "running")
        return views[-1]

    def build(self, specification: str = "# Bakery\n", api_key: str | None = None) -> str:
        """Start a build, paid with api_key when one is given, and return its ID."""
        build_id = str(uuid.uuid4())
        body = {"specification": specification} | ({} if api_key is None else {"api_key": api_key})
        status, _ = self.call("PUT", f"/builds/{build_id}", body)
        self.assertEqual(status, 202)
        return build_id

    def change(self, base: str, request: str) -> str:
        """Start a change on the build base with this request, and return its ID."""
        build_id = str(uuid.uuid4())
        status, view = self.call("PUT", f"/builds/{build_id}", {"change": request, "base": base})
        self.assertEqual(status, 202, view)
        return build_id

    def wait_until_finished(self, build_id: str) -> dict[str, Any]:
        """Poll the build until it is neither waiting nor running, and return its last view."""
        views: list[dict[str, Any]] = []
        wait_for(
            lambda: (
                views.append(self.call("GET", f"/builds/{build_id}")[1])
                or views[-1]["status"] not in ("waiting", "running")
            )
        )
        return views[-1]
