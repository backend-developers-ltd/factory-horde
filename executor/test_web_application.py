"""Real builds and services of a web application task, through the deployed registry proxy's configuration.

Needs FH_RUNNER_IMAGE_TEST=1 and FH_TEST_REGISTRY_NETWORK, a network with the deployed `registry-proxy` service, as
`.github/workflows/judge-ci.yml` starts it. Every test uses its own job, so nothing is shared between them.
"""

import json
import os
import shutil
import subprocess
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from .executor import (
    BUILDKIT_IMAGE,
    POSTGRES_IMAGE,
    REDIS_IMAGE,
    WEB_APP,
    ApplicationRunner,
    DockerError,
    WebApplication,
    object_value,
    parse,
)
from .test_application_runner import IMAGE, application_runner, generic
from .test_application_runner import pytestmark as real_docker

REGISTRY_NETWORK = os.environ.get("FH_TEST_REGISTRY_NETWORK", "")
pytestmark = [
    real_docker,
    pytest.mark.skipif(not REGISTRY_NETWORK, reason="Requires a registry proxy on its configured template network"),
]
GUEST_BOOK = Path(__file__).resolve().parents[1] / "localnet/fixtures/behavioral/webapp"
FROM = "FROM docker.io/library/python:3.14-alpine\n"
# Fails when anything outside the container's own network answers, or a name outside it resolves.
ISOLATED = """import socket, sys
for host, port in [("1.1.1.1", 443), ("169.254.169.254", 80), ("172.17.0.1", 22), ("host.docker.internal", 80),
                   ("pypi.org", 443), *[(host, int(port)) for host, port in (a.split(":") for a in sys.argv[1:])]]:
    try:
        socket.create_connection((host, port), timeout=2).close()
    except OSError:
        continue
    sys.exit(f"{host}:{port} is reachable")
print("isolated")
"""
# The same checks for the guest book, whose image has Node instead of Python.
ISOLATED_NODE = """const { connect } = require('node:net');
const peers = ['1.1.1.1:443', '169.254.169.254:80', '172.17.0.1:22', 'host.docker.internal:80', 'pypi.org:443'];
const reach = (peer) => new Promise((resolve) => {
  const [host, port] = peer.split(':');
  const socket = connect({ host, port: Number(port), timeout: 2000 });
  const end = (reachable) => { socket.destroy(); resolve(reachable ? peer : null); };
  socket.on('connect', () => end(true)).on('error', () => end(false)).on('timeout', () => end(false));
});
Promise.all([...peers, ...process.argv.slice(1)].map(reach)).then((results) => {
  const reachable = results.filter(Boolean);
  console.log(reachable.length ? reachable.join(' ') + ' reachable' : 'isolated');
});
"""


@pytest.fixture(scope="module", autouse=True)
def service_images() -> None:
    for image in (BUILDKIT_IMAGE, POSTGRES_IMAGE, REDIS_IMAGE):
        subprocess.run(["docker", "pull", "--quiet", image], check=True, capture_output=True)


@contextmanager
def web_application(
    root: Path, files: dict[str, str], *, network: str = REGISTRY_NETWORK, minutes: float = 10
) -> Generator[ApplicationRunner]:
    """A judge job for a web application project; afterwards nothing of it may be left in Docker."""
    ledger: dict[str, object] = {"app_type": WEB_APP}
    runners = application_runner(
        root, IMAGE, registry_network=network, ledger=ledger, duration=timedelta(minutes=minutes)
    )
    runner = next(runners)
    project = root / runner.request.output_dir
    for name, content in files.items():
        (project / name).write_text(content)
    try:
        yield runner
    finally:
        runner.stop()
        leftovers = leftover(runner)
        for _ in runners:
            pass
    assert leftovers == []


def leftover(runner: ApplicationRunner) -> list[str]:
    """Containers, networks and images of the job other than the judge and its stopped sandbox."""
    job = runner.request.job_id
    found: list[str] = []
    for kind, name in (("container", "{{.Names}}"), ("network", "{{.Name}}"), ("image", "{{.Repository}}:{{.Tag}}")):
        everything = ("--all",) if kind == "container" else ()
        listed = runner.docker.require(kind, "ls", *everything, "--format", name).split()
        found += [item for item in listed if job in item]
    return sorted(set(found) - {runner.request.name, runner.name})


def app(runner: ApplicationRunner, action: str) -> dict[str, object]:
    runner.start()
    return runner.execute({"id": "step-1", "app": action, "observation": "Run the application"})


def python(runner: ApplicationRunner, code: str, *arguments: str) -> str:
    """Run a script in the judge's sandbox and return its output."""
    outcome = runner.execute(generic("python", "-", *arguments, stdin=code))
    assert outcome["exit_code"] == 0, outcome["stderr"]
    return str(outcome["stdout"]).strip()


def inside(runner: ApplicationRunner, part: str, *arguments: str) -> str:
    """Run a command in one of the stack's containers."""
    return runner.docker.require("exec", f"{runner.request.name}-{part}", *arguments, timeout=60)


SIGN = """import sys, urllib.parse, urllib.request
data = urllib.parse.urlencode({"name": "Ada", "message": sys.argv[1]}).encode()
print(urllib.request.urlopen("http://localhost/", data, timeout=10).status)
"""
READ = "import urllib.request; print(urllib.request.urlopen('http://localhost/', timeout=10).read().decode())"


def test_guest_book_is_built_served_and_keeps_its_data_across_a_restart(tmp_path: Path) -> None:
    files = {path.name: path.read_text() for path in GUEST_BOOK.iterdir() if path.is_file()}
    with web_application(tmp_path.resolve(), files) as runner:
        started = app(runner, "start")
        assert started["exit_code"] == 0, started["stdout"]
        assert started["app"] == {"action": "start", "state": "running"}
        assert started["stdout"] == "GET / answered with status 200 and content type text/html"
        # The build's network, builder and files are gone before the application starts.
        assert leftover(runner) == sorted(
            [f"{runner.request.name}-{part}" for part in ("postgres", "redis", "stack", "web")]
            + [f"factory-horde-build:{runner.request.job_id}"]
        )
        assert not (runner.files.root / f"control/builds/{runner.request.job_id}").exists()
        assert "npm install" in runner.files.read_bytes(f"{runner.channel}/build.log").decode()
        assert python(runner, SIGN, "hello") == "200"
        assert "<li>Ada: hello</li>" in python(runner, READ)
        before = runner.docker.require("container", "inspect", runner.request.name + "-web", "--format", "{{.Id}}")
        restarted = app(runner, "restart")
        assert restarted["app"] == {"action": "restart", "state": "running"}
        after = runner.docker.require("container", "inspect", runner.request.name + "-web", "--format", "{{.Id}}")
        assert before != after and "<li>Ada: hello</li>" in python(runner, READ)
        logs = app(runner, "logs")
        assert "Guest book is ready" in str(logs["stdout"]) and logs["exit_code"] == 0
        # The running project reaches its services and nothing else: not this host, its sandbox or the proxy.
        sandbox = runner.docker.require(
            "inspect", runner.name, "--format", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}"
        )
        peers = ("registry-proxy:3128", f"{sandbox}:80")
        assert inside(runner, "web", "node", "-e", ISOLATED_NODE, *peers) == "isolated"
        environment = json.loads(
            runner.docker.require(
                "container", "inspect", runner.request.name + "-web", "--format", "{{json .Config.Env}}"
            )
        )
        assert not any(value.startswith(("ANTHROPIC", "CLAUDE", "HTTP")) for value in environment)
        assert python(runner, ISOLATED) == "isolated"
        with pytest.raises(ValueError, match="Invalid application command"):
            runner.execute(
                {"id": "x", "install": {"ecosystem": "pypi", "manifest": "requirements.txt"}, "observation": "x"}
            )
        runner.stop()
        assert "Guest book is ready" in runner.files.read_bytes(f"{runner.channel}/app.log").decode()


def test_build_steps_reach_only_the_package_registries(tmp_path: Path) -> None:
    files = {
        "Dockerfile": FROM
        + "COPY . /app\nRUN python /app/isolated.py\nRUN pip install --no-cache-dir requests==2.32.3\n"
        # The proxy refuses other hosts and plain HTTP, even to an approved one.
        + "RUN ! wget -q -T 5 -O /dev/null https://example.com && ! wget -q -T 5 -O /dev/null http://pypi.org\n"
        + 'CMD ["python", "/app/serve.py"]\n',
        "isolated.py": ISOLATED,
        "serve.py": SERVE,
    }
    with web_application(tmp_path.resolve(), files) as runner:
        started = app(runner, "start")
        assert started["exit_code"] == 0, started["stdout"]


SERVE = """import http.server, sys
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", sys.argv[2] if len(sys.argv) > 2 else "text/html")
        self.end_headers()
        self.wfile.write(b"<h1>ok</h1>")
http.server.HTTPServer(("", int(sys.argv[1]) if len(sys.argv) > 1 else 80), Handler).serve_forever()
"""


@pytest.mark.parametrize(
    ("dockerfile", "state", "evidence"),
    [
        (None, "build_failed", "The project has no Dockerfile in its root"),
        (FROM + "RUN echo tests-failed && false\n", "build_failed", "tests-failed"),
        ("FROM docker.io/library/factory-horde-no-such-image\n", "build_failed", "The build failed"),
        (FROM + "RUN sleep 100\n", "build_failed", "The build did not finish within 25 seconds"),
        (
            FROM + 'COPY . .\nCMD ["python", "serve.py", "8080"]\n',
            "not_answering",
            "on port 80 within 8 seconds",
        ),
        (FROM + 'COPY . .\nCMD ["python", "serve.py", "80", "text/plain"]\n', "not_answering", "type text/plain"),
        (FROM + 'CMD ["python", "-c", "raise SystemExit(3)"]\n', "not_answering", "exited with status 3"),
        (FROM + 'CMD ["no-such-program"]\n', "not_answering", "The container could not start"),
        ("FROM scratch\nCOPY serve.py /\n", "not_answering", "The container could not start"),
        (FROM + 'USER nobody-here\nCMD ["python"]\n', "not_answering", "The container could not start"),
    ],
    ids=["no-dockerfile", "step", "base", "slow", "port", "type", "exit", "program", "command", "user"],
)
def test_the_projects_own_failures_are_evidence(
    tmp_path: Path, dockerfile: str | None, state: str, evidence: str
) -> None:
    files = {"serve.py": SERVE, **({} if dockerfile is None else {"Dockerfile": dockerfile})}
    with web_application(tmp_path.resolve(), files) as runner:
        limited = replace(runner.executor.settings, build_seconds=25, start_seconds=8)
        assert runner.web is not None
        runner.web.settings = limited
        started = app(runner, "start")
        assert started["exit_code"] == 1 and started["app"] == {"action": "start", "state": state}
        assert evidence in str(started["stdout"]), started["stdout"]


def test_a_build_is_not_blamed_for_registries_that_do_not_answer(tmp_path: Path) -> None:
    network, proxy = f"fh-test-{uuid4()}", f"fh-test-proxy-{uuid4()}"
    subprocess.run(["docker", "network", "create", "--internal", network], check=True, capture_output=True)
    try:
        # Answers every CONNECT with an error, under the name and label of the deployed proxy.
        label = "com.docker.compose.service=registry-proxy"
        command = ["docker", "run", "--detach", "--name", proxy, "--network", network, "--label", label]
        command += [IMAGE, "python", "-m", "http.server", "3128"]
        subprocess.run(command, check=True, capture_output=True)
        with web_application(tmp_path.resolve(), {"Dockerfile": FROM}, network=network) as runner:
            with pytest.raises(DockerError, match="The package registries did not answer the image builder"):
                app(runner, "start")
    finally:
        subprocess.run(["docker", "rm", "--force", proxy], check=True, capture_output=True)
        subprocess.run(["docker", "network", "rm", network], check=True, capture_output=True)


class ConfinedBuilder(WebApplication):
    """Withholds what the builder needs for user namespaces, as a host that restricts them does."""

    def create(self, part: str, image: str, *options: str, command: Sequence[str] = ()) -> tuple[str, str]:
        kept = [option for option in options if option != "seccomp=unconfined"]
        if len(kept) < len(options):
            kept.remove("--security-opt")
        return super().create(part, image, *kept, command=command)


def test_a_builder_that_cannot_run_here_is_this_hosts_failure(tmp_path: Path) -> None:
    with web_application(tmp_path.resolve(), {"Dockerfile": FROM}) as runner:
        runner.web = ConfinedBuilder(runner)
        with pytest.raises(DockerError, match="The image builder did not become ready: .*rootlesskit.*not permitted"):
            app(runner, "start")


def test_budget_that_ends_during_the_build_stops_and_removes_everything(tmp_path: Path) -> None:
    with web_application(tmp_path.resolve(), {"Dockerfile": FROM + "RUN sleep 300\n"}, minutes=0.75) as runner:
        started = app(runner, "start")
        assert started["budget_exhausted"] is True and started["app"] == {"action": "start", "state": "unknown"}
        assert leftover(runner) == [] and runner.ledger["app_stopped"] is True


def test_a_restarted_executor_never_repeats_a_build_and_removes_what_it_left(tmp_path: Path) -> None:
    files = {"Dockerfile": FROM + 'COPY . .\nCMD ["python", "serve.py"]\n', "serve.py": SERVE}
    with web_application(tmp_path.resolve(), files) as runner:
        assert app(runner, "start")["exit_code"] == 0
        request: dict[str, object] = {"id": "step-1", "app": "start", "observation": "Run the application"}
        runner.files.write(runner.channel + "/1.request.json", request)
        runner.ledger["app_command"] = 1
        runner.save()
        ledger = parse(runner.files.read_bytes(f"control/executor/{runner.request.job_id}.json"))
        replacement = ApplicationRunner(runner.executor, runner.request, ledger)
        replacement.tick()
        answer = object_value(runner.files.read(runner.channel + "/1.response.json")["result"])
        assert "cannot be replayed" in str(answer["failure"])
        assert leftover(runner) == []


def test_links_in_a_project_are_refused_before_a_build(tmp_path: Path) -> None:
    with web_application(tmp_path.resolve(), {"Dockerfile": FROM}) as runner:
        project = runner.files.root / runner.request.output_dir
        (project / "host").symlink_to("/etc", target_is_directory=True)
        with pytest.raises((OSError, ValueError), match="link"):
            app(runner, "start")
        shutil.rmtree(project)
        project.mkdir()
