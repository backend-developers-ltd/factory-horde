"""What the runner's tests share: a fake `docker` on PATH that plays the factory container, and a test
case that starts the runner on it and calls its HTTP API.

Run from the repository root: uv run --frozen --project validator pytest runner/tests -q
"""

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
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from ..app import Runner
from ..sandbox import PROXY_READY
from ..settings import Settings

IMAGE = "ghcr.io/example/factory@sha256:" + "0" * 64
BRIEF = {"role": "customer", "text": "I want a website for my bakery"}
QUESTION = {
    "version": 1,
    "kind": "question",
    "text": "What should a visitor be able to do?",
    "suggestions": ["Hours"],
}

# Records each call, and touches token-variable-seen when its environment holds CLAUDE_CODE_OAUTH_TOKEN. A
# workload `docker run` reads its plan (FAKE_TURN or FAKE_BUILD), prints its lines, writes each [piece, times] of
# `write` as raw output, waits for the file `hold` in FAKE_DOCKER_DIR if the plan names one, prints its `after`
# lines, writes its files into the mounted folders, then sleeps until its time is up or `docker rm` removes it.
# A proxy follows the FAKE_PROXY plan. `docker create --interactive` takes `create_seconds`, then makes the
# container: the file container-<name>, which `docker rm` deletes and `container inspect` looks for. `docker start`
# fails without that container; otherwise it keeps its pid in pid-<name>, reads its secret from stdin and keeps
# only its SHA-256 and whether the secret was also in its arguments or environment, in proxy-<name>.json. Then it
# waits for the file `ready_hold` if the plan names one, says it is ready unless the plan stalls it, and runs until
# the container is removed. Removing a proxy takes `rm_seconds` and fails the plan's `rm_failures` first times.
# `network connect` waits for the file `hold` of the FAKE_NETWORK plan, if it names one.
FAKE_DOCKER = f"""#!{sys.executable}
import hashlib, json, os, sys, time
from pathlib import Path

args = sys.argv[1:]
home = Path(os.environ["FAKE_DOCKER_DIR"])
with (home / "calls.jsonl").open("a") as out:
    out.write(json.dumps(args) + "\\n")
if "CLAUDE_CODE_OAUTH_TOKEN" in os.environ:
    (home / "token-variable-seen").touch()
proxy_plan = json.loads(os.environ.get("FAKE_PROXY", "{{}}"))
network_plan = json.loads(os.environ.get("FAKE_NETWORK", "{{}}"))
if args[0] == "image":
    print("sha256:" + os.environ.get("FAKE_IMAGE_ID", "first"))
elif args[0] == "create" and "--interactive" in args:
    name = args[args.index("--name") + 1]
    time.sleep(proxy_plan.get("create_seconds", 0))
    (home / ("container-" + name)).touch()
    print(name)
elif args[0] == "create":
    print("probe")
elif args[0] == "cp" and os.environ.get("FAKE_NO_INTERVIEW"):
    message = "Could not find the file /usr/local/bin/factory-horde-interview in container probe"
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
elif args[:2] == ["network", "connect"] and "hold" in network_plan:
    while not (home / network_plan["hold"]).exists():
        time.sleep(0.01)
elif args[0] == "start":
    name = args[-1]
    container = home / ("container-" + name)
    if not container.exists():
        sys.exit("Error response from daemon: No such container: " + name)
    (home / ("pid-" + name)).write_text(str(os.getpid()))
    secret = sys.stdin.readline().removesuffix("\\n")
    exposed = secret != "" and any(secret in text for text in [*args, *os.environ.values()])
    record = {{"sha256": hashlib.sha256(secret.encode()).hexdigest(), "exposed": exposed}}
    (home / ("proxy-" + name + ".json")).write_text(json.dumps(record))
    while "ready_hold" in proxy_plan and not (home / proxy_plan["ready_hold"]).exists():
        time.sleep(0.005)
    if not proxy_plan.get("stall"):
        print({PROXY_READY!r}, flush=True)
    while container.exists():
        time.sleep(0.05)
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


class RunnerCase(unittest.TestCase):
    """A test case with the fake docker on PATH and helpers to start the runner and call its API."""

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
        environment = {
            "PATH": f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "FAKE_DOCKER_DIR": str(self.fake),
            # Never the operator's real token, even in a fake.
            "CLAUDE_CODE_OAUTH_TOKEN": "runner-token",
            "FAKE_TURN": json.dumps({"files": {"/output/reply.json": QUESTION}}),
            "FAKE_BUILD": json.dumps({"files": {"/output/index.html": "<h1>Bakery</h1>"}}),
        }
        # The runner logs to stdout; the tests keep that out of their own output.
        for patcher in (patch.dict(os.environ, environment), patch("sys.stdout", io.StringIO())):
            patcher.start()
            self.addCleanup(patcher.stop)

    def start(self, **settings: Any) -> None:
        """Start a runner on the fake docker with these Settings fields, and serve its API on a free port."""
        self.runner = Runner(Settings(image=IMAGE, data=self.root / "data", **settings))
        self.runner.start()
        server = self.runner.serve("127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(self.runner.stop)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_address[1]}"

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
        os.environ[f"FAKE_{kind.upper()}"] = json.dumps(plan)

    def calls(self) -> list[list[str]]:
        """Every docker command so far, as its arguments."""
        path = self.fake / "calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def log_count(self, **entry: object) -> int:
        """How many times the runner logged exactly this entry, its event first."""
        return cast(io.StringIO, sys.stdout).getvalue().count(json.dumps(entry))

    def proxy_record(self, name: str) -> dict[str, object]:
        """What the fake proxy `name` kept of the secret it read from stdin: its SHA-256 and whether it was
        exposed."""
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
