"""Docker: getting factory images ready, the inference proxies and one sandboxed container per call."""

import math
import os
import re
import signal
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import IO, cast

from . import apps
from .log import log

HERE = Path(__file__).resolve().parent
# caddy:2.11.9, the image the validator's inference proxy uses.
PROXY_IMAGE = "docker.io/library/caddy@sha256:e40b94d0a43b5ff69cb20568d73f10c70703df7b0ffc2298eb3d723cdc9d0bd1"
INTERVIEW = "/usr/local/bin/factory-horde-interview"
FACTORY = "/usr/local/bin/factory-horde-factory"
CHANGE = "/usr/local/bin/factory-horde-change"
# Every container and network the runner creates carries the label fh-runner=<owner>, so a restart can
# remove what an earlier run of the same runner left, and nothing of another runner's.
LABEL = "fh-runner"
# As the validator's executor does: the network's gateway gives the workload no route out.
ISOLATED_GATEWAY = "com.docker.network.bridge.gateway_mode_ipv4=isolated"
# The proxies share the egress network, whose bridge keeps them from reaching each other.
NO_ICC = "com.docker.network.bridge.enable_icc=false"
# A proxy prints this once it has read its secret, right before it becomes Caddy.
PROXY_READY = "fh-runner-proxy-ready"
# The shared proxy's start; a build's own proxy starts within the build's time limit instead.
PROXY_START_SECONDS = 120
# When its run ends, a workload's proxy is removed this many times at most while the run's time lasts, then in the
# background until Docker confirms it gone, every PROXY_REMOVAL_SECONDS (the default of the runner's
# proxy_removal_seconds setting); each Docker call of a removal takes at most PROXY_CALL_SECONDS.
PROXY_REMOVAL_ATTEMPTS = 3
PROXY_REMOVAL_SECONDS = 2.0
PROXY_CALL_SECONDS = 60
# How often a running workload is checked for its end while waiting for stop.
WATCH_SECONDS = 0.1
# What the factory of a full-stack build gets from the services of apps.FOLDER's services.yaml: Postgres, Redis, and
# PyPI and npm through registry-proxy, which pip and npm use without flags. A validator's round gives a full-stack
# factory the same (spec/full-stack-app.md), with a password of its own; tests/test_contract.py keeps them equal.
SERVICE_ADDRESSES = (
    "DATABASE_URL=postgresql://app:app@db:5432/app",
    "REDIS_URL=redis://cache:6379",
    "PIP_PROXY=http://registry-proxy:3128",
    "npm_config_https_proxy=http://registry-proxy:3128",
)
SERVICES = ("db", "cache", "registry-proxy")


@dataclass(frozen=True)
class ProxyKind:
    """What a proxy runs: its Caddyfile, and the variable of the Caddy process its secret goes into."""

    caddyfile: Path
    variable: str


# Holds the runner's own OpenRouter API key, from its environment, sent as `Authorization: Bearer` to OpenRouter's
# Anthropic-compatible endpoint: the shared proxy of turns and builds without a key.
RUNNER_PROXY = ProxyKind(HERE / "Caddyfile", "OPENROUTER_API_KEY")
# Holds a customer's Claude Console API key, sent upstream as `x-api-key`.
API_KEY_PROXY = ProxyKind(HERE / "api-key.Caddyfile", "ANTHROPIC_API_KEY")
# Holds a customer's OpenRouter API key, sent as `Authorization: Bearer` to OpenRouter's Anthropic-compatible
# endpoint and to its Image API, the only proxy with an image route.
OPENROUTER_PROXY = ProxyKind(HERE / "openrouter.Caddyfile", "OPENROUTER_API_KEY")
# OpenRouter API keys start with this; any other key is a Claude Console API key, except a Claude subscription token
# from `claude setup-token`, which starts with SUBSCRIPTION_TOKEN_PREFIX and which the runner refuses.
OPENROUTER_KEY_PREFIX = "sk-or-"
SUBSCRIPTION_TOKEN_PREFIX = "sk-ant-oat"
# One file per stock, <provider>.Caddyfile: the routes /stock/<provider>/... that a build's own proxy imports. Nothing
# else in the runner names a stock. The runner has a stock when its environment holds a non-blank key for it in
# stock_variable(provider); every build's own proxy then gets the stock's file in STOCK_FOLDER and the key in that
# variable.
STOCKS = HERE / "stocks"
STOCK_FOLDER = "/etc/caddy/stocks"
STOCK_PROVIDER = re.compile(r"[a-z0-9-]+")
# The variables of the stock keys, which no Docker command gets.
STOCK_VARIABLE = re.compile(r"STOCK_[A-Z0-9_]+_API_KEY")


class KeyKind(StrEnum):
    """What a customer's key is; the value is what a build's status says pays for it (`paid_with`)."""

    OPENROUTER_KEY = "openrouter_key"
    API_KEY = "api_key"


PROXY_KINDS = {
    KeyKind.OPENROUTER_KEY: OPENROUTER_PROXY,
    KeyKind.API_KEY: API_KEY_PROXY,
}


def key_kind(api_key: str) -> KeyKind:
    """What a customer's key is, told apart by its prefix."""
    return KeyKind.OPENROUTER_KEY if api_key.startswith(OPENROUTER_KEY_PREFIX) else KeyKind.API_KEY


@dataclass(frozen=True)
class Prepared:
    """A factory image on the host: its ID, which every container of it runs, and whether it has the optional
    interview and change commands."""

    image_id: str
    interviews: bool
    changes: bool


def stock_variable(provider: str) -> str:
    """The variable of a stock's key, in the runner's environment and in its proxies: STOCK_<PROVIDER>_API_KEY."""
    return f"STOCK_{provider.upper().replace('-', '_')}_API_KEY"


def stock_keys() -> dict[str, str]:
    """The stocks this runner has, by provider, sorted: each file in STOCKS named like STOCK_PROVIDER whose variable
    holds a non-blank key in this process's environment, with that key."""
    found: dict[str, str] = {}
    for path in sorted(STOCKS.glob("*.Caddyfile"), key=lambda path: path.stem):
        key = os.environ.get(stock_variable(path.stem), "").strip()
        if STOCK_PROVIDER.fullmatch(path.stem) and key:
            found[path.stem] = key
    return found


def proxy_kind(api_key: str) -> ProxyKind:
    """The proxy that sends a customer's key: an OpenRouter key as a bearer token to OpenRouter, any other key as an
    API key to Anthropic."""
    return PROXY_KINDS[key_kind(api_key)]


class DockerError(RuntimeError):
    """A Docker command the runner depends on failed."""


def docker_environment() -> dict[str, str]:
    """This process's environment without the runner's inference and stock keys, for every Docker CLI call: none
    needs them."""
    return {
        name: value
        for name, value in os.environ.items()
        if name != RUNNER_PROXY.variable and not STOCK_VARIABLE.fullmatch(name)
    }


def docker(*arguments: str, check: bool = True, timeout: float = 600) -> subprocess.CompletedProcess[str]:
    """Run one Docker CLI command and capture its text output.

    Raises:
        DockerError: The command failed and check is set.
    """
    result = subprocess.run(
        ["docker", *arguments], capture_output=True, text=True, timeout=timeout, check=False, env=docker_environment()
    )
    if check and result.returncode != 0:
        raise DockerError(f"docker {arguments[0]} failed: {(result.stderr or result.stdout).strip()[:500]}")
    return result


class Proxy:
    """One inference proxy: a container that `docker create` makes, then an attached `docker start` runs and
    hands its secret on stdin. With stocks, a provider-to-key map, the proxy also gets each stock's file mounted into
    STOCK_FOLDER, which its Caddyfile imports, and each stock's key as one more secret, in stock_variable(provider).
    Making the object touches nothing; start() does.

    Docker keeps a container's environment in its configuration, on disk and in `docker inspect`, so the secrets
    never go there: the container's shell reads them from stdin, one per line, into its own environment, prints
    PROXY_READY and becomes Caddy. The secrets are in no command line, no file and not in the Docker CLI's
    environment, and they only go to a container whose creation has finished, so once Docker confirms the container
    removed, no container holding them can still appear. The output is read to its end, so Caddy never waits on it,
    in a thread of reader_type; `docker logs` still has it.
    """

    def __init__(
        self,
        name: str,
        kind: ProxyKind,
        label: str,
        network: str,
        reader_type: type[threading.Thread] = threading.Thread,
        stocks: dict[str, str] | None = None,
    ):
        self.name = name
        self.kind = kind
        self.label = label
        self.network = network
        self.reader_type = reader_type
        self.stocks = stocks or {}
        self._process: subprocess.Popen[str] | None = None
        self._ready = threading.Event()
        self._ended = threading.Event()
        self._output: deque[str] = deque(maxlen=10)

    def start(self, secret: str, ends: float, stop: threading.Event) -> bool:
        """Create the container, start it with its secret and its stocks' keys, and wait until it holds them;
        False when ends (time.monotonic()) passes or stop is set first. However this ends, raising included, the
        caller removes the proxy afterwards: reap(), then the container.

        Raises:
            DockerError: The container could not be created, or docker start ended before the proxy was ready.
        """
        variables, secrets = [self.kind.variable], [secret]
        create = ["create", "--interactive", "--name", self.name, "--label", self.label, "--network", self.network]
        create += ["--volume", f"{self.kind.caddyfile}:/etc/caddy/Caddyfile:ro", "--entrypoint", "/bin/sh"]
        for provider, key in self.stocks.items():
            variables.append(stock_variable(provider))
            secrets.append(key)
            stock_file = f"{provider}.Caddyfile"
            create += ["--volume", f"{STOCKS / stock_file}:{STOCK_FOLDER}/{stock_file}:ro"]
        reads = " && ".join(f"read -r {variable}" for variable in variables)
        script = (
            f"{reads} && export {' '.join(variables)} && echo {PROXY_READY}"
            " && exec caddy run --config /etc/caddy/Caddyfile --adapter caddyfile"
        )
        left = ends - time.monotonic()
        if stop.is_set() or left <= 0:
            return False
        try:
            docker(*create, PROXY_IMAGE, "-c", script, timeout=left)
        except subprocess.TimeoutExpired:
            return False
        if stop.is_set() or time.monotonic() >= ends:
            return False
        process = self._process = subprocess.Popen(
            ["docker", "start", "--attach", "--interactive", self.name],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            env=docker_environment(),
        )
        # Popen made both pipes.
        output, stdin = cast(IO[str], process.stdout), cast(IO[str], process.stdin)
        self.reader_type(target=self._follow, args=(output,), name=self.name, daemon=True).start()
        try:
            with stdin:
                # One line each: a line break inside a secret must never shift the next one into another variable.
                stdin.write("".join(value.split("\n", 1)[0] + "\n" for value in secrets))
        except BrokenPipeError:
            pass  # docker start has already ended; waiting says so
        return self._wait_until_ready(ends, stop)

    def reap(self) -> None:
        """End and reap docker start, if it runs. The container goes on without it until Docker removes it."""
        if self._process is not None:
            self._process.kill()
            self._process.wait()

    def _wait_until_ready(self, ends: float, stop: threading.Event) -> bool:
        """Wait until the proxy holds its secret; False when ends passes or stop is set first.

        Raises:
            DockerError: docker start ended before the proxy was ready.
        """
        while True:
            # Read first: the output is read to its end before _ended is set.
            ended = self._ended.is_set()
            # A cancellation wins over a proxy that became ready at the same moment.
            if stop.is_set():
                return False
            if self._ready.is_set():
                return True
            if ended:
                raise DockerError(f"the inference proxy {self.name} did not start: {' '.join(self._output)[:500]}")
            if time.monotonic() >= ends:
                return False
            self._ready.wait(0.1)

    def _follow(self, output: IO[str]) -> None:
        with output:
            for line in output:
                if line.strip() == PROXY_READY:
                    self._ready.set()
                elif not self._ready.is_set():
                    self._output.append(line.strip())
        self._ended.set()


class Sandbox:
    """Factory images run behind the runner's own copies of the validator's inference proxy.

    Every workload gets an internal network of its own whose only other member is a proxy, so two
    customers' containers can never reach each other: the shared proxy with the runner's key, or one
    started for that workload alone, with a customer's key or the runner's stock keys. The proxies reach Anthropic,
    OpenRouter or a stock through the runner's egress network, where they cannot reach each other. Everything is named
    fh-runner-<owner>-... and labelled fh-runner=<owner>; the owner identifies the runner's data folder.

    A workload's proxy that is not removed at once is tried again every removal_seconds. Each proxy's output is
    read in a thread of reader_type.
    """

    def __init__(
        self,
        owner: str,
        removal_seconds: float = PROXY_REMOVAL_SECONDS,
        reader_type: type[threading.Thread] = threading.Thread,
    ):
        self.owner = owner
        self.removal_seconds = removal_seconds
        self.reader_type = reader_type
        self.label = f"{LABEL}={owner}"
        self.proxy = self.name("proxy")
        self.egress = self.name("egress")
        self._shared: Proxy | None = None
        # The runner's stock keys by provider, read by start() and given only to builds' own proxies.
        self._stocks: dict[str, str] = {}

    @property
    def stocks(self) -> list[str]:
        """The providers of the stocks this runner has a key for, sorted; never their keys."""
        return list(self._stocks)

    def name(self, *parts: str) -> str:
        """A Docker name of this runner's own."""
        return "-".join(("fh-runner", self.owner, *parts))

    def start(self) -> None:
        """Remove what an earlier run left, read the runner's stock keys, create the egress network and start the
        shared proxy with the runner's OPENROUTER_API_KEY and no stock.

        Only call this while holding the runner's lock: it removes this owner's containers.

        Raises:
            DockerError: Docker cannot do what the runner needs.
        """
        self.stop()
        self._stocks = stock_keys()
        docker("network", "create", "--label", self.label, "--opt", NO_ICC, self.egress)
        # Kept before it starts, so that stop() reaps it however its start ends.
        self._shared = Proxy(self.proxy, RUNNER_PROXY, self.label, self.egress, self.reader_type)
        key = os.environ.get(RUNNER_PROXY.variable, "")
        if not self._shared.start(key, time.monotonic() + PROXY_START_SECONDS, threading.Event()):
            raise DockerError(f"the inference proxy did not start within {PROXY_START_SECONDS} s")

    def stop(self) -> None:
        """Reap the shared proxy's docker start, then remove every container and network of this owner, from this
        run or an earlier one, containers first."""
        if self._shared is not None:
            self._shared.reap()
            self._shared = None
        names = docker("ps", "--all", "--quiet", "--filter", f"label={self.label}", check=False).stdout.split()
        if names:
            docker("rm", "--force", *names, check=False)
        networks = docker("network", "ls", "--quiet", "--filter", f"label={self.label}", check=False).stdout.split()
        if networks:
            docker("network", "rm", *networks, check=False)

    def run(
        self,
        name: str,
        image_id: str,
        entrypoint: str,
        mounts: dict[str, Path],
        log_path: Path,
        timeout: float,
        stop: threading.Event | None = None,
        api_key: str | None = None,
        stocks: bool = False,
        services: bool = False,
    ) -> tuple[int, bool]:
        """Run one container of the image image_id to its end, keeping its output in log_path. With services set (a
        full-stack build) Postgres and Redis run next to it, see _run_behind.

        With an api_key, a customer's Claude Console API key or OpenRouter API key, or with stocks set (a build)
        while the runner has a stock key, the workload gets a proxy of its own, `<name>-proxy`, which is removed when
        the run ends (see _remove_proxy): of the kind proxy_kind chooses, sending that key instead of the runner's,
        or without an api_key the shared proxy's kind with the runner's key. With stocks set it also serves the
        routes of every stock the runner has, with their keys; the shared proxy never does, so a call without stocks
        (a turn) never reaches one. timeout counts from this call, so starting that proxy and setting up the network
        are part of it. Once it passes or stop is set, the container is removed,
        retrying while Docker may still be creating it. When the time is up or stop is set before the container
        starts, none starts (exit code -1); stop wins when both are. Returns the exit code and whether the time ran
        out.

        Raises:
            DockerError: The workload's proxy could not be started or its network created.
        """
        ends = time.monotonic() + timeout
        stop = stop or threading.Event()
        keys = self._stocks if stocks else {}
        if api_key is None and not keys:
            return self._run_behind(self.proxy, name, image_id, entrypoint, mounts, log_path, ends, stop, services)
        kind = RUNNER_PROXY if api_key is None else proxy_kind(api_key)
        secret = os.environ.get(RUNNER_PROXY.variable, "") if api_key is None else api_key
        proxy = Proxy(f"{name}-proxy", kind, self.label, self.egress, self.reader_type, keys)
        try:
            if not proxy.start(secret, ends, stop):
                return -1, not stop.is_set()
            return self._run_behind(proxy.name, name, image_id, entrypoint, mounts, log_path, ends, stop, services)
        finally:
            self._remove_proxy(proxy, ends, stop.is_set())

    def _run_behind(
        self,
        proxy: str,
        name: str,
        image_id: str,
        entrypoint: str,
        mounts: dict[str, Path],
        log_path: Path,
        ends: float,
        stop: threading.Event,
        services: bool,
    ) -> tuple[int, bool]:
        """The rest of run, once the workload's proxy runs. stop is only read, so the caller can still tell a
        cancelled run from one that ended. With services, db, cache and registry-proxy start on the workload's
        network within the run's time and are removed with their data however the run ends.

        Raises:
            DockerError: The workload's network could not be created, or the services could not start.
        """
        network = self._open_network(name, proxy)
        try:
            if services:
                self._start_services(name, network, ends, stop)
            # Checked last thing before the container starts: once stop is set, nothing starts.
            if stop.is_set():
                return -1, False
            if time.monotonic() >= ends:
                return -1, True
            command = self._command(name, image_id, network, entrypoint, mounts, services)
            timed_out = False
            with (
                log_path.open("wb") as output,
                subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT, env=docker_environment()) as process,
            ):
                while process.poll() is None and not stop.is_set():
                    left = ends - time.monotonic()
                    if left <= 0:
                        timed_out = True
                        break
                    stop.wait(min(left, WATCH_SECONDS))
                while process.poll() is None:
                    docker("rm", "--force", name, check=False)
                    try:
                        process.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        pass
            code = process.returncode
        finally:
            if services:
                self._remove_services(name, network, proxy, ends)
            else:
                self._close_network(network, proxy)
        return code, timed_out

    def _compose(self, workload: str, network: str, *arguments: str) -> tuple[list[str], dict[str, str]]:
        """A `docker compose` command on the workload's services, a Compose project named like the workload, and its
        environment."""
        files = ("--file", str(apps.FOLDER / "compose.yaml"), "--file", str(apps.FOLDER / "services.yaml"))
        variables = {"BUILD_NETWORK": network, "EGRESS_NETWORK": self.egress, "RUNNER_OWNER": self.owner}
        command = ["docker", "compose", "--project-name", workload, *files, *arguments]
        return command, docker_environment() | variables

    def _start_services(self, workload: str, network: str, ends: float, stop: threading.Event) -> None:
        """Start db, cache and registry-proxy and wait until they are healthy. Once ends passes or stop is set, the
        wait ends at once, as a running workload's does; what was created is left to _remove_services.

        Raises:
            DockerError: They could not start.
        """
        command, environment = self._compose(workload, network, "up", "--detach", "--wait", *SERVICES)
        # A session of its own: killing it also kills the Compose plugin that the Docker CLI runs.
        with subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=environment,
            start_new_session=True,
        ) as process:
            while True:
                try:
                    output = process.communicate(timeout=WATCH_SECONDS)[0]
                    break
                except subprocess.TimeoutExpired:
                    if stop.is_set() or time.monotonic() >= ends:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.communicate()
                        return
        if process.returncode != 0:
            raise DockerError(f"docker compose failed: {output.strip()[:500]}")

    def _remove_services(self, workload: str, network: str, proxy: str, ends: float) -> None:
        """Remove the workload's services with their data, then its network. An attempt that does not confirm them
        removed within the run's time and PROXY_CALL_SECONDS leaves them to a background thread, which tries again
        every removal_seconds, as a workload's proxy is removed, so the run holds nothing past its time."""
        if self._services_removed(workload, network, min(PROXY_CALL_SECONDS, ends - time.monotonic())):
            self._close_network(network, proxy)
            return
        threading.Thread(target=self._keep_removing_services, args=(workload, network, proxy), daemon=True).start()

    def _keep_removing_services(self, workload: str, network: str, proxy: str) -> None:
        while not self._services_removed(workload, network, PROXY_CALL_SECONDS):
            time.sleep(self.removal_seconds)
        self._close_network(network, proxy)

    def _services_removed(self, workload: str, network: str, timeout: float) -> bool:
        """One `docker compose down --volumes` of the workload's services within timeout; True once it succeeds."""
        command, environment = self._compose(workload, network, "down", "--volumes")
        try:
            if timeout > 0:
                removed = subprocess.run(command, capture_output=True, timeout=timeout, check=False, env=environment)
                if removed.returncode == 0:
                    return True
        except subprocess.TimeoutExpired, OSError:
            pass
        log("services_not_removed", project=workload)
        return False

    def _command(
        self, name: str, image_id: str, network: str, entrypoint: str, mounts: dict[str, Path], services: bool
    ) -> list[str]:
        """The flags of executor/executor.py, with Refinery's resource settings, and the addresses of the services
        with services."""
        command = ["docker", "run", "--rm", "--name", name, "--label", self.label, "--platform", "linux/amd64"]
        command += ["--network", network, "--read-only", "--tmpfs", "/tmp:rw,nosuid,nodev,size=1g"]
        command += [
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
        ]
        command += ["--memory", "2g", "--cpus", "1", "--pids-limit", "512"]
        command += ["--env", "ANTHROPIC_BASE_URL=http://inference-proxy:8080"]
        command += ["--env", "CLAUDE_CODE_OAUTH_TOKEN=inference-proxy", "--entrypoint", entrypoint]
        for address in SERVICE_ADDRESSES if services else ():
            command += ["--env", address]
        for target, source in mounts.items():
            readonly = ",readonly" if target == "/input" else ""
            command += ["--mount", f"type=bind,src={source},dst={target}{readonly}"]
        return [*command, image_id]

    def _open_network(self, workload: str, proxy: str) -> str:
        """Create the workload's own internal network and connect its proxy to it.

        Raises:
            DockerError: The network could not be created or the proxy connected.
        """
        network = f"{workload}-net"
        create = ("network", "create", "--internal", "--opt", ISOLATED_GATEWAY, "--label", self.label, network)
        created = docker(*create, check=False)
        if created.returncode != 0 and "already exists" in created.stderr:
            # Left by a call the runner could not clean up; this workload's name is held by its caller.
            self._close_network(network, proxy)
            created = docker(*create, check=False)
        if created.returncode != 0:
            raise DockerError(f"docker network create failed: {created.stderr.strip()[:500]}")
        try:
            docker("network", "connect", "--alias", "inference-proxy", network, proxy)
        except DockerError:
            self._close_network(network, proxy)
            raise
        return network

    def _close_network(self, network: str, proxy: str) -> None:
        """Disconnect the proxy and remove the network, waiting while Docker still removes the workload."""
        docker("network", "disconnect", "--force", network, proxy, check=False)
        for _ in range(10):
            removed = docker("network", "rm", network, check=False)
            if removed.returncode == 0 or "not found" in removed.stderr:
                return
            time.sleep(0.5)
        log("network_not_removed", network=network)

    def _remove_proxy(self, proxy: Proxy, ends: float, cancelled: bool) -> None:
        """Remove a workload's proxy once its run is over: reap its docker start at once, then remove the
        container and ask Docker whether it is gone, at most PROXY_REMOVAL_ATTEMPTS times and never past the run's
        time (ends), so that the run holds nothing longer than its time limit. While Docker does not confirm the
        proxy gone, it may still hold its key, so a background thread goes on trying: after those attempts, or at
        once when the run was cancelled or its time is up."""
        proxy.reap()
        tried = 0
        while not cancelled and tried < PROXY_REMOVAL_ATTEMPTS:
            pause = self.removal_seconds if tried else 0
            if time.monotonic() + pause >= ends:
                break
            time.sleep(pause)
            if self._removed(proxy, ends):
                return
            tried += 1
        pause = self.removal_seconds if tried else 0
        threading.Thread(target=self._keep_removing, args=(proxy, pause), daemon=True).start()

    def _keep_removing(self, proxy: Proxy, pause: float) -> None:
        time.sleep(pause)
        while not self._removed(proxy, math.inf):
            time.sleep(self.removal_seconds)

    def _removed(self, proxy: Proxy, ends: float) -> bool:
        """Remove the proxy's container, each Docker call ending by ends (time.monotonic()) and within
        PROXY_CALL_SECONDS; True once Docker confirms it is gone."""
        try:
            docker("rm", "--force", proxy.name, check=False, timeout=min(PROXY_CALL_SECONDS, ends - time.monotonic()))
            inspect = ("container", "inspect", "--format", "{{.Id}}", proxy.name)
            found = docker(*inspect, check=False, timeout=min(PROXY_CALL_SECONDS, ends - time.monotonic()))
        except subprocess.TimeoutExpired, OSError:
            found = None
        if found is not None and found.returncode != 0 and "No such container" in found.stderr:
            return True
        log("proxy_not_removed", proxy=proxy.name)
        return False

    def prepare(self, image: str) -> Prepared:
        """Get the image ready: pull it when it is not on the host, then look for its interview and change commands.

        Raises:
            DockerError: The image could not be pulled or looked into.
            subprocess.TimeoutExpired: The pull took too long.
        """
        found = docker("image", "inspect", "--format", "{{.Id}}", image, check=False)
        if found.returncode != 0:
            docker("pull", "--platform", "linux/amd64", image, timeout=1800)
            found = docker("image", "inspect", "--format", "{{.Id}}", image)
        image_id = found.stdout.strip()
        interviews, changes = self._has_commands(image, image_id, INTERVIEW, CHANGE)
        return Prepared(image_id, interviews, changes)

    def _has_commands(self, image: str, image_id: str, *commands: str) -> list[bool]:
        """Look for each optional command among the image's files without running anything from it.

        Raises:
            DockerError: The probe container could not be created or its files read.
        """
        probe = docker(
            "create",
            "--pull",
            "never",
            "--platform",
            "linux/amd64",
            "--label",
            self.label,
            "--entrypoint",
            FACTORY,
            image_id,
        ).stdout.strip()
        try:
            return [self._has_file(image, probe, command) for command in commands]
        finally:
            docker("rm", "--force", probe, check=False)

    def _has_file(self, image: str, probe: str, path: str) -> bool:
        """Whether the probe container of image holds path.

        Raises:
            DockerError: Its files could not be read.
        """
        found = subprocess.run(
            ["docker", "cp", f"{probe}:{path}", "-"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            timeout=120,
            check=False,
            env=docker_environment(),
        )
        if found.returncode == 0:
            return True
        # Only a missing file means the factory lacks the command; any other error stops here.
        if "Could not find the file" in found.stderr:
            return False
        raise DockerError(f"could not look inside {image}: {found.stderr.strip()[:500]}")
