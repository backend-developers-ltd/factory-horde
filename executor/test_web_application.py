"""Real builds and services of a web application task, through the deployed registry proxy's configuration.

Needs FH_RUNNER_IMAGE_TEST=1 and FH_TEST_REGISTRY_NETWORK, a network with the deployed `registry-proxy` service, as
`.github/workflows/judge-ci.yml` starts it. Every test uses its own job, so nothing is shared between them.
"""

import json
import os
import shutil
import subprocess
import time
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from .executor import (
    BUILDER_SUBORDINATES,
    BUILDER_UID,
    BUILDKIT_IMAGE,
    FACTORY_PROXY_ENVIRONMENT,
    POSTGRES_IMAGE,
    REDIS_IMAGE,
    RESERVED_LABELS,
    WEB_APP,
    ApplicationRunner,
    DockerError,
    Executor,
    FactoryServices,
    Request,
    Settings,
    WebApplication,
    object_value,
    parse,
    service_environment,
)
from .test_application_runner import FIXTURES, IMAGE, application_runner, generic
from .test_application_runner import pytestmark as real_docker

REGISTRY_NETWORK = os.environ.get("FH_TEST_REGISTRY_NETWORK", "")
pytestmark = [
    real_docker,
    pytest.mark.skipif(not REGISTRY_NETWORK, reason="Requires a registry proxy on its configured template network"),
]
GUEST_BOOK = Path(__file__).resolve().parents[1] / "localnet/fixtures/behavioral/webapp"
CUSTOMER_COMPOSE = Path(__file__).resolve().parents[1] / "runner/full_stack/compose.yaml"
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
            [f"{runner.request.name}-{part}" for part in ("cache", "db", "stack", "web")]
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
        # The application may tell Redis to write files, so its data folder is in memory and small.
        assert inside(runner, "cache", "df", "-P", "/data").splitlines()[-1].startswith("tmpfs")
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
        + "RUN cat /proc/self/uid_map && ! unshare -U true && ! mount -t tmpfs none /mnt\n"
        # The proxy refuses other hosts and plain HTTP, even to an approved one.
        + "RUN ! wget -q -T 5 -O /dev/null https://example.com && ! wget -q -T 5 -O /dev/null http://pypi.org\n"
        + 'CMD ["python", "/app/serve.py"]\n',
        "isolated.py": ISOLATED,
        "serve.py": SERVE,
    }
    with web_application(tmp_path.resolve(), files) as runner:
        started = app(runner, "start")
        assert started["exit_code"] == 0, started["stdout"]
        # Root in a build step is a user that owns nothing on the host, and so is everyone else there.
        log = [
            line.split()[2:] for line in runner.files.read_bytes(f"{runner.channel}/build.log").decode().splitlines()
        ]
        assert ["0", str(BUILDER_UID), "1"] in log and ["1", str(BUILDER_SUBORDINATES), "65536"] in log


SERVE = """import http.server, sys
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", sys.argv[2] if len(sys.argv) > 2 else "text/html")
        self.end_headers()
        self.wfile.write(b"<h1>ok</h1>")
http.server.HTTPServer(("", int(sys.argv[1]) if len(sys.argv) > 1 else 80), Handler).serve_forever()
"""


# Sends a header byte by byte and never ends it.
DRIP = """import socket, time
server = socket.create_server(("", 80))
while True:
    connection = server.accept()[0]
    try:
        connection.sendall(b"HTTP/1.1 200 OK\\r\\nX-Slow: ")
        while True:
            connection.sendall(b"a")
            time.sleep(1)
    except OSError:
        pass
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
        (FROM + 'VOLUME ["/"]\nCMD ["python"]\n', "not_answering", "The container could not start"),
        (FROM + 'COPY . .\nCMD ["python", "drip.py"]\n', "not_answering", "no complete answer within 10 seconds"),
    ],
    ids=[
        "no-dockerfile",
        "step",
        "base",
        "slow",
        "port",
        "type",
        "exit",
        "program",
        "command",
        "user",
        "volume",
        "drip",
    ],
)
def test_the_projects_own_failures_are_evidence(
    tmp_path: Path, dockerfile: str | None, state: str, evidence: str
) -> None:
    files = {"serve.py": SERVE, "drip.py": DRIP, **({} if dockerfile is None else {"Dockerfile": dockerfile})}
    with web_application(tmp_path.resolve(), files) as runner:
        assert runner.web is not None
        runner.web.settings = replace(runner.web.settings, build_seconds=25, start_seconds=8)
        started = app(runner, "start")
        assert started["exit_code"] == 1 and started["app"] == {"action": "start", "state": state}
        assert evidence in str(started["stdout"]), started["stdout"]


def test_a_build_that_fails_once_gets_a_second_chance(tmp_path: Path) -> None:
    # A cache mount outlives the failed attempt, as nothing else of it does.
    once = "RUN --mount=type=cache,target=/c test -e /c/seen || { touch /c/seen; echo connection-reset; exit 1; }\n"
    files = {"Dockerfile": FROM + once + 'COPY . .\nCMD ["python", "serve.py"]\n', "serve.py": SERVE}
    with web_application(tmp_path.resolve(), files) as runner:
        started = app(runner, "start")
        assert started["exit_code"] == 0, started["stdout"]


WRITE = """import os, time
with open("/big", "wb") as file:
    try:
        os.posix_fallocate(file.fileno(), 0, 10**8)
    except OSError as error:
        print("fallocate:", error, flush=True)
    for _ in range(100):
        file.write(b"x" * 10**8)
        file.flush()
        os.fsync(file.fileno())
        time.sleep(0.1)
"""


def test_a_build_that_fills_the_disk_is_stopped(tmp_path: Path) -> None:
    files = {"Dockerfile": FROM + "COPY . .\nRUN python write.py\n", "write.py": WRITE}
    with web_application(tmp_path.resolve(), files) as runner:
        assert runner.web is not None
        runner.web.settings = replace(runner.web.settings, disk_write_limit=1024**3)
        started = app(runner, "start")
        assert started["app"] == {"action": "start", "state": "build_failed"}
        assert started["stdout"] == "The build failed\nStopped for writing more than 1 GiB to disk"


def test_an_application_that_fills_the_disk_is_stopped_and_can_be_restarted(tmp_path: Path) -> None:
    serve = 'CMD ["sh", "-c", "python serve.py & while [ ! -e /go ]; do sleep 0.2; done; python write.py; wait"]\n'
    files = {"Dockerfile": FROM + "COPY . .\n" + serve, "serve.py": SERVE, "write.py": WRITE}
    with web_application(tmp_path.resolve(), files) as runner:
        assert app(runner, "start")["exit_code"] == 0 and runner.web is not None
        runner.web.settings = replace(runner.web.settings, disk_write_limit=1024**3)
        inside(runner, "web", "touch", "/go")
        deadline = time.monotonic() + 60
        while runner.web.overwrote() is None and time.monotonic() < deadline:
            # As the executor does on every poll, whether or not the judge has asked for something.
            runner.tick()
            time.sleep(0.5)
        logs = app(runner, "logs")
        assert "Stopped for writing more than 1 GiB to disk" in str(logs["stderr"])
        # Reserving space without writing it would escape the limit.
        assert "fallocate: [Errno 95]" in str(logs["stdout"])
        assert app(runner, "restart")["app"] == {"action": "restart", "state": "running"}
        assert "Stopped" not in str(app(runner, "logs")["stderr"])


def test_an_image_is_measured_unpacked(tmp_path: Path) -> None:
    # Compressed, the zeros would pass as a few kilobytes.
    files = {"Dockerfile": FROM + "RUN dd if=/dev/zero of=/zeros bs=1M count=200\n"}
    with web_application(tmp_path.resolve(), files) as runner:
        assert runner.web is not None
        runner.web.settings = replace(runner.web.settings, built_image_limit=200 * 1024**2)
        started = app(runner, "start")
        assert started["stdout"] == "The built image is larger than 0.195312 GiB"


def test_labels_of_an_image_do_not_reach_its_container(tmp_path: Path) -> None:
    labels = "".join(f'LABEL {name}="{uuid4()} a b c"\n' for name in RESERVED_LABELS)
    files = {"Dockerfile": FROM + labels + 'COPY . .\nCMD ["python", "serve.py"]\n', "serve.py": SERVE}
    with web_application(tmp_path.resolve(), files) as runner:
        assert app(runner, "start")["exit_code"] == 0
        web = runner.docker.require("container", "inspect", runner.request.name + "-web", "--format", "{{json .}}")
        found = object_value(object_value(parse(web)["Config"])["Labels"])
        assert {name: found[name] for name in RESERVED_LABELS} == dict.fromkeys(RESERVED_LABELS, "")


# Claims that every address belongs to pypi.org, as the owner of an address can.
LYING_DNS = """import socket, struct
server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
server.bind(("", 53))
name = b"\\x04pypi\\x03org\\x00"
while True:
    query, peer = server.recvfrom(1500)
    end = query.index(0, 12) + 5
    reverse = query[end - 4 : end - 2] == b"\\x00\\x0c"
    head = query[:2] + (b"\\x81\\x80" if reverse else b"\\x81\\x83") + struct.pack("!4H", 1, int(reverse), 0, 0)
    answer = b"\\xc0\\x0c" + struct.pack("!2HIH", 12, 1, 60, len(name)) + name if reverse else b""
    server.sendto(head + query[12:end] + answer, peer)
"""
TUNNEL = """import socket, sys, time
proxy, target = sys.argv[1:]
for _ in range(120):
    try:
        connection = socket.create_connection((proxy, 3128), 30)
        break
    except OSError:
        time.sleep(0.5)
connection.sendall(f"CONNECT {target}:443 HTTP/1.1\\r\\nHost: {target}:443\\r\\n\\r\\n".encode())
print(connection.recv(4096).split(b"\\r\\n")[0].decode())
"""


def test_the_registry_proxy_does_not_believe_the_name_an_address_claims(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    compose = ["docker", "compose", "-f", str(root / "envs/deployed/docker-compose.yml"), "--profile", "inference"]
    config = subprocess.run(
        [*compose, "config", "--no-interpolate", "--format", "json"], check=True, capture_output=True, text=True
    )
    service = json.loads(config.stdout)["services"]["registry-proxy"]
    shell, *script = service["entrypoint"]
    names = [f"fh-test-{part}-{uuid4()}" for part in ("dns", "target", "proxy")]

    def start(name: str, *arguments: str) -> str:
        # Docker's default network: elsewhere its own name server answers before the one given to the proxy.
        subprocess.run(["docker", "run", "--detach", "--name", name, *arguments], check=True, capture_output=True)
        address = ["docker", "container", "inspect", name, "--format", "{{.NetworkSettings.Networks.bridge.IPAddress}}"]
        return subprocess.run(address, check=True, capture_output=True, text=True).stdout.strip()

    try:
        liar = start(names[0], "--user", "0", "--entrypoint", "python3", IMAGE, "-c", LYING_DNS)
        listen = "import socket, time; server = socket.create_server(('', 443)); time.sleep(600)"
        target = start(names[1], "--user", "0", "--entrypoint", "python3", IMAGE, "-c", listen)
        folders = [option for folder in service["tmpfs"] for option in ("--tmpfs", folder)]
        options = ["--dns", liar, "--user", service["user"], "--platform", service["platform"], *folders]
        proxy = start(names[2], *options, "--entrypoint", shell, service["image"], *script)
        asked = ["docker", "run", "--rm", "--entrypoint", "python3", IMAGE, "-c", TUNNEL, proxy, target]
        answer = subprocess.run(asked, check=True, capture_output=True, text=True).stdout.strip()
        assert answer == "HTTP/1.1 403 Forbidden"
    finally:
        subprocess.run(["docker", "rm", "--force", "--volumes", *names], check=True, capture_output=True)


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
        kept = [option for option in options if not option.startswith("seccomp=")]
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


# What a full-stack factory does with its services and registries: Postgres and Redis answer, pip downloads a wheel
# through the proxy without flags, and nothing else is reachable.
FACTORY_PROBE = """import os, socket, subprocess, sys, urllib.parse
database = urllib.parse.urlsplit(os.environ["DATABASE_URL"])
socket.create_connection((database.hostname, database.port), timeout=5).close()
cache = urllib.parse.urlsplit(os.environ["REDIS_URL"])
with socket.create_connection((cache.hostname, cache.port), timeout=5) as connection:
    connection.sendall(b"PING\\r\\n")
    assert connection.recv(16) == b"+PONG\\r\\n"
subprocess.run(["pip", "download", "-q", "--no-deps", "-d", "/tmp/wheels", "requests==2.32.3"], check=True)
for host, port in [("1.1.1.1", 443), ("169.254.169.254", 80), ("172.17.0.1", 22), ("pypi.org", 443)]:
    try:
        socket.create_connection((host, port), timeout=2).close()
    except OSError:
        continue
    sys.exit(f"{host}:{port} is reachable")
print("ready")
"""


def test_full_stack_factory_reaches_its_services_and_only_the_registries(tmp_path: Path) -> None:
    record = parse((FIXTURES / "factory-request.json").read_bytes())
    record["job_id"] = record["factory_job_id"] = str(uuid4())
    request = Request.load(record, str(record["job_id"]) + ".json")
    executor = Executor(Settings(tmp_path, os.getuid(), os.getgid(), registry_network=REGISTRY_NETWORK))
    ledger: dict[str, object] = {"app_type": WEB_APP, "web_password": uuid4().hex}
    services = FactoryServices(executor, request, ledger)
    network = request.name + "-stack"
    try:
        services.start()
        environment = (*service_environment(str(ledger["web_password"])), *FACTORY_PROXY_ENVIRONMENT)
        probe = executor.docker.call(
            "run",
            "--rm",
            "--network",
            network,
            *(option for variable in environment for option in ("--env", variable)),
            "--entrypoint",
            "python3",
            IMAGE,
            "-I",
            "-c",
            FACTORY_PROBE,
            timeout=180,
        )
        assert probe.stdout.strip() == "ready", probe.stderr
        # The password in the factory's DATABASE_URL is the one that Postgres accepts.
        url = service_environment(str(ledger["web_password"]))[0].partition("=")[2].replace("@db:", "@127.0.0.1:")
        assert executor.docker.require("exec", request.name + "-db", "psql", url, "-tAc", "SELECT 1") == "1"
    finally:
        services.remove()
    listed = executor.docker.require("ps", "--all", "--format", "{{.Names}}").split()
    assert [name for name in listed if request.job_id in name] == []
    assert network not in executor.docker.require("network", "ls", "--format", "{{.Name}}").split()


def test_rounds_run_the_major_versions_that_customers_run() -> None:
    services = yaml.safe_load(CUSTOMER_COMPOSE.read_text(encoding="utf-8"))["services"]
    for image, variable, customer in (
        (POSTGRES_IMAGE, "PG_VERSION", services["db"]["image"]),
        (REDIS_IMAGE, "REDIS_VERSION", services["cache"]["image"]),
    ):
        found = subprocess.run(
            ["docker", "image", "inspect", image, "--format", "{{json .Config.Env}}"],
            check=True,
            capture_output=True,
            text=True,
        )
        environment = json.loads(found.stdout)
        version = next(value.partition("=")[2] for value in environment if value.startswith(variable + "="))
        assert version.split(".")[0] == customer.rpartition(":")[2].split(".")[0], (image, customer)
