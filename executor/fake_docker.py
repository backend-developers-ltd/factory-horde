"""A stateful stand-in for the Docker CLI and daemon, for executor tests.

`testpath.MockCommand` puts `daemon_script` at the front of PATH as `docker`. The daemon's containers, networks
and every call live in `state.json` in a test directory, changed under an exclusive lock so that concurrent
executor workers, executor processes and the test see one daemon. The script records calls itself, in that state:
testpath's own recording appends whole environments without a lock, so concurrent calls could interleave there.

A call that the test made fail (`Daemon.fail`) has no effect. A held call (`Daemon.hold`) takes effect, then waits
for its release before answering, like a daemon whose response is late.
"""

import fcntl
import hashlib
import json
import sys
import time
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .executor import Request

# PYTHON and HOME are replaced with the interpreter and the state directory.
DAEMON = """#!PYTHON -I
import fcntl, hashlib, json, os, signal, sys, time
from datetime import UTC, datetime
from pathlib import Path

home = Path(HOME)
args = sys.argv[1:]
if args[:1] == ["--config"]:
    args = args[2:]
key = " ".join(args[:2]) if args[0] in ("container", "network", "image") else args[0]
ZERO = "0001-01-01T00:00:00Z"
VALUELESS = ("--read-only", "--internal", "--force", "--all", "--quiet", "--volumes", "--no-healthcheck")


def stamp():
    return datetime.now(UTC).isoformat()


def options(values):
    pairs, index = [], 0
    while index < len(values) and values[index].startswith("--"):
        if "=" in values[index]:
            pairs.append(tuple(values[index].split("=", 1)))
            index += 1
        elif values[index] in VALUELESS:
            pairs.append((values[index], ""))
            index += 1
        else:
            pairs.append((values[index], values[index + 1]))
            index += 2
    return pairs, values[index:]


def keyed(pairs, flag):
    return dict(value.split("=", 1) for name, value in pairs if name == flag)


def find(state, reference):
    for name, container in state["containers"].items():
        if reference in (name, container["Id"]):
            return name, container
    return None, None


def missing(reference):
    return 1, "", "Error response from daemon: No such container: " + reference


def run(state):
    containers, networks = state["containers"], state["networks"]
    if key == "info":
        return 0, "27.0.0", ""
    if key == "pull":
        state["images"].append(args[-1])
        return 0, "", ""
    if key == "container inspect":
        _, container = find(state, args[2])
        if container is None:
            return 1, "", "Error: No such container: " + args[2]
        return 0, json.dumps(container), ""
    if key == "ps":
        pairs = options(args[1:])[0]
        filters = [value for name, value in pairs if name == "--filter"]
        label = next(value[6:] for value in filters if value.startswith("label="))
        if ("--quiet", "") in pairs:
            label, value = label.split("=", 1)
            return 0, "\\n".join(c["Id"] for c in containers.values() if c["Config"]["Labels"].get(label) == value), ""
        wanted = {value[7:] for value in filters if value.startswith("status=")}
        return 0, "\\n".join(
            container["Name"][1:]
            for container in containers.values()
            if label in container["Config"]["Labels"] and container["State"]["Status"] in wanted
        ), ""
    if key == "create":
        pairs, rest = options(args[1:])
        name, network = dict(pairs)["--name"], dict(pairs).get("--network", "bridge")
        if name in containers:
            return 1, "", f'Error response from daemon: Conflict. The container name "/{name}" is already in use'
        state["serial"] += 1
        identifier = hashlib.sha256(f"{name}:{state['serial']}".encode()).hexdigest()
        containers[name] = {
            "Id": identifier,
            "Name": "/" + name,
            "Config": {"Image": rest[0], "Labels": keyed(pairs, "--label"), "Cmd": rest[1:]},
            "State": {
                "Status": "created",
                "Running": False,
                "Error": "",
                "ExitCode": 0,
                "OOMKilled": False,
                "StartedAt": ZERO,
                "FinishedAt": ZERO,
            },
            "NetworkSettings": {"Networks": {network: {}}},
        }
        if network in networks:
            networks[network]["Containers"][identifier] = {}
        return 0, identifier, ""
    if key == "start":
        _, container = find(state, args[1])
        if container is None:
            return missing(args[1])
        container["State"].update(Status="running", Running=True, StartedAt=stamp())
        return 0, args[1], ""
    if key in ("kill", "exec"):
        pairs, rest = options(args[1:])
        _, container = find(state, rest[0])
        if container is None:
            return missing(rest[0])
        if not container["State"]["Running"]:
            return 1, "", f"Error response from daemon: container {rest[0]} is not running"
        signal_name = dict(pairs).get("--signal", "KILL")
        if key == "kill" and (signal_name == "KILL" or not state["ignore_term"]):
            code = 137 if signal_name == "KILL" else 143
            container["State"].update(Status="exited", Running=False, FinishedAt=stamp(), ExitCode=code)
        return 0, rest[0] if key == "kill" else "", ""
    if key == "rm":
        for reference in options(args[1:])[1]:
            name, container = find(state, reference)
            if container is None:
                return missing(reference)
            del containers[name]
            for network in networks.values():
                network["Containers"].pop(container["Id"], None)
        return 0, "", ""
    if key == "logs":
        _, container = find(state, args[-1])
        return missing(args[-1]) if container is None else (0, "log of " + args[-1], "")
    if key in ("image inspect", "image rm"):
        if args[-1] not in state["images"]:
            return 1, "", "Error response from daemon: No such image: " + args[-1]
        if key == "image rm":
            state["images"].remove(args[-1])
        return 0, args[-1], ""
    if key == "container prune":
        filters = [value for name, value in options(args[2:])[0] if name == "--filter"]
        label = next(value[6:] for value in filters if value.startswith("label="))
        for name in [n for n, c in containers.items() if label in c["Config"]["Labels"] and not c["State"]["Running"]]:
            del containers[name]
        return 0, "Total reclaimed space: 0B", ""
    if key == "network inspect":
        if args[2] not in networks:
            return 1, "", f"Error response from daemon: network {args[2]} not found"
        return 0, json.dumps(networks[args[2]]), ""
    if key == "network create":
        pairs, rest = options(args[2:])
        if rest[0] in networks:
            return 1, "", f"Error response from daemon: network with name {rest[0]} already exists"
        networks[rest[0]] = {
            "Name": rest[0],
            "Id": hashlib.sha256(rest[0].encode()).hexdigest(),
            "Internal": ("--internal", "") in pairs,
            "Options": keyed(pairs, "--opt"),
            "Labels": keyed(pairs, "--label"),
            "Containers": {},
        }
        return 0, networks[rest[0]]["Id"], ""
    if key in ("network connect", "network disconnect"):
        _, (network, reference) = options(args[2:])
        _, container = find(state, reference)
        if network not in networks or container is None:
            return 1, "", f"Error response from daemon: No such network or container: {network} {reference}"
        if key == "network connect":
            networks[network]["Containers"][container["Id"]] = {}
            container["NetworkSettings"]["Networks"][network] = {}
        else:
            networks[network]["Containers"].pop(container["Id"], None)
            container["NetworkSettings"]["Networks"].pop(network, None)
        return 0, "", ""
    if key == "network rm":
        if args[2] not in networks or networks[args[2]]["Containers"]:
            return 1, "", f"Error response from daemon: network {args[2]} not found or has active endpoints"
        del networks[args[2]]
        return 0, args[2], ""
    return 1, "", "Fake docker does not support: " + " ".join(args)


with open(home / "lock", "w") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    state = json.loads((home / "state.json").read_text())
    state["calls"].append(args)
    failure = state["failures"].get(key)
    if key in state["interrupted"]:
        code = None
    elif state["offline"]:
        code, out, err = 1, "", "Cannot connect to the Docker daemon at unix:///var/run/docker.sock."
    elif failure is not None:
        code, out, err = 1, "", failure["message"]
        if failure["times"] is not None:
            failure["times"] -= 1
            if not failure["times"]:
                del state["failures"][key]
    else:
        code, out, err = run(state)
    (home / "state.json").write_text(json.dumps(state))
if code is None:
    os.kill(os.getpid(), signal.SIGTERM)
hold = home / ("hold-" + key.replace(" ", "-"))
if hold.exists():
    (home / ("held-" + key.replace(" ", "-"))).touch()
    deadline = time.monotonic() + 10
    while hold.exists():
        if time.monotonic() > deadline:
            sys.exit("Fake docker hold was not released")
        time.sleep(0.02)
if out:
    print(out)
if err:
    print(err, file=sys.stderr)
sys.exit(code)
"""

EMPTY: dict[str, Any] = {
    "calls": [],
    "containers": {},
    "networks": {},
    "images": [],
    "failures": {},
    "interrupted": [],
    "offline": False,
    "ignore_term": False,
    "serial": 0,
}
NEVER = "0001-01-01T00:00:00Z"


def daemon_script(home: Path) -> str:
    """The fake `docker` command, for `MockCommand("docker", content=...)`."""
    return DAEMON.replace("PYTHON", sys.executable, 1).replace("HOME", repr(str(home)), 1)


class Daemon:
    """The test's view of the fake daemon: what it was asked and what it holds, and changes to both."""

    def __init__(self, home: Path):
        self.home = home
        (home / "state.json").write_text(json.dumps(EMPTY))

    @contextmanager
    def state(self) -> Generator[dict[str, Any]]:
        """Read and change the daemon state under the lock that every docker call takes."""
        with (self.home / "lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = json.loads((self.home / "state.json").read_text())
            yield state
            (self.home / "state.json").write_text(json.dumps(state))

    def calls(self, *prefix: str) -> list[list[str]]:
        """Every docker call so far whose arguments start with prefix, without the --config option."""
        with self.state() as state:
            calls: list[list[str]] = state["calls"]
        return [call for call in calls if call[: len(prefix)] == list(prefix)]

    def container(self, name: str) -> dict[str, Any] | None:
        with self.state() as state:
            return state["containers"].get(name)

    def container_id(self, name: str) -> str:
        container = self.container(name)
        assert container is not None
        return str(container["Id"])

    def offline(self) -> None:
        """Stop the daemon: every call fails as it does without a reachable socket."""
        with self.state() as state:
            state["offline"] = True

    def ignore_term(self) -> None:
        """Make running workloads ignore SIGTERM, so only SIGKILL stops them."""
        with self.state() as state:
            state["ignore_term"] = True

    def fail(self, command: str, message: str, times: int | None = None) -> None:
        """Make the next calls of command (like "pull" or "network create") fail without effect, forever by
        default."""
        with self.state() as state:
            state["failures"][command] = {"message": message, "times": times}

    def interrupt(self, command: str) -> None:
        """Make the docker client running command die from SIGTERM before it answers."""
        with self.state() as state:
            state["interrupted"].append(command)

    def hold(self, command: str) -> None:
        """Hold calls of command, after their effect, until `release`."""
        (self.home / ("hold-" + command.replace(" ", "-"))).touch()

    def held(self, command: str, seconds: float = 5) -> bool:
        """Wait until a call of command is held."""
        deadline = time.monotonic() + seconds
        marker = self.home / ("held-" + command.replace(" ", "-"))
        while not marker.exists():
            if time.monotonic() > deadline:
                return False
            time.sleep(0.01)
        return True

    def release(self, command: str) -> None:
        (self.home / ("hold-" + command.replace(" ", "-"))).unlink(missing_ok=True)

    def release_all(self) -> None:
        for hold in self.home.glob("hold-*"):
            hold.unlink()

    def update(self, name: str, **fields: object) -> None:
        """Change a container's state fields, as its process or the daemon would."""
        with self.state() as state:
            state["containers"][name]["State"].update(fields)

    def finish(self, name: str) -> None:
        """Let a running workload exit cleanly."""
        self.update(name, Status="exited", Running=False, FinishedAt=datetime.now(UTC).isoformat(), ExitCode=0)

    def remove(self, name: str) -> None:
        """Remove a container behind the executor's back, as `docker rm --force` would."""
        with self.state() as state:
            identifier = state["containers"].pop(name)["Id"]
            for network in state["networks"].values():
                network["Containers"].pop(identifier, None)

    def replace(self, name: str) -> None:
        """Replace a container with another of the same name, as `docker rm` and `docker create` would."""
        with self.state() as state:
            container = state["containers"][name]
            container["Id"] = hashlib.sha256(f"{name}:replacement".encode()).hexdigest()

    def workload(self, request: Request, status: str = "running") -> str:
        """A container that the executor created for request earlier; returns its ID."""
        identifier = hashlib.sha256(f"{request.name}:earlier".encode()).hexdigest()
        labels = {"factory_horde.job_id": request.job_id, "factory_horde.request_sha256": request.digest}
        self.put(request.name, identifier, request.image, labels, status)
        return identifier

    def other_job(self, job_id: str, status: str = "running") -> None:
        """Another job's workload container, holding a workload slot."""
        name = "factory-horde-" + job_id
        identifier = hashlib.sha256(name.encode()).hexdigest()
        self.put(name, identifier, "ghcr.io/other/factory@sha256:" + "c" * 64, {"factory_horde.job_id": job_id}, status)

    def put(self, name: str, identifier: str, image: str, labels: dict[str, str], status: str) -> None:
        running = status == "running"
        with self.state() as state:
            state["containers"][name] = {
                "Id": identifier,
                "Name": "/" + name,
                "Config": {"Image": image, "Labels": labels, "Cmd": []},
                "State": {
                    "Status": status,
                    "Running": running,
                    "Error": "",
                    "ExitCode": 0,
                    "OOMKilled": False,
                    "StartedAt": datetime.now(UTC).isoformat() if running else NEVER,
                    "FinishedAt": NEVER,
                },
                "NetworkSettings": {"Networks": {"none": {}}},
            }

    def image(self, reference: str) -> None:
        """An image that the daemon already has."""
        with self.state() as state:
            state["images"].append(reference)

    def images(self) -> list[str]:
        with self.state() as state:
            return list(state["images"])

    def names(self, kind: str) -> list[str]:
        """The names of all "containers" or "networks"."""
        with self.state() as state:
            return sorted(state[kind])

    def network(self, name: str, *, proxy: str | None = None) -> None:
        """A Compose network, optionally with its proxy service's container connected."""
        with self.state() as state:
            state["networks"][name] = {
                "Name": name,
                "Id": hashlib.sha256(name.encode()).hexdigest(),
                "Internal": False,
                "Options": {},
                "Labels": {},
                "Containers": {},
            }
        if proxy is not None:
            self.proxy(name, proxy)

    def proxy(self, network: str, service: str) -> None:
        """Start a Compose proxy service's container on a network."""
        name = "factory-horde-" + service + "-1"
        identifier = hashlib.sha256(name.encode()).hexdigest()
        self.put(name, identifier, "proxy", {"com.docker.compose.service": service}, "running")
        with self.state() as state:
            state["networks"][network]["Containers"][identifier] = {}
            state["containers"][name]["NetworkSettings"]["Networks"] = {network: {}}
