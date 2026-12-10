"""Docker: getting factory images ready, the inference proxies and one sandboxed container per call."""

import math
import os
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import IO, cast

from .log import log

HERE = Path(__file__).resolve().parent
# caddy:2.11.9, the image the validator's inference proxy uses.
PROXY_IMAGE = "docker.io/library/caddy@sha256:e40b94d0a43b5ff69cb20568d73f10c70703df7b0ffc2298eb3d723cdc9d0bd1"
INTERVIEW = "/usr/local/bin/factory-horde-interview"
FACTORY = "/usr/local/bin/factory-horde-factory"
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


# The runner's OpenRouter API key for `POST /v1/images`, optional: the variable of the runner's process it comes
# from and of the Caddy process it goes into. A proxy whose variable is empty answers that route 404.
IMAGE_KEY_VARIABLE = "OPENROUTER_API_KEY"


@dataclass(frozen=True)
class ProxyKind:
    """What a proxy runs: its Caddyfile, the variable of the Caddy process its secret goes into, and whether it
    also holds the runner's image key, as a second secret in IMAGE_KEY_VARIABLE."""

    caddyfile: Path
    variable: str
    image_key: bool = False


# Holds a Claude subscription token, sent upstream as `Authorization: Bearer`: the runner's own in the shared
# proxy, or a customer's in a build's own proxy.
SUBSCRIPTION_PROXY = ProxyKind(HERE / "Caddyfile", "CLAUDE_CODE_OAUTH_TOKEN", image_key=True)
# Holds a customer's Claude Console API key, sent upstream as `x-api-key`.
API_KEY_PROXY = ProxyKind(HERE / "api-key.Caddyfile", "ANTHROPIC_API_KEY", image_key=True)
# Holds a customer's OpenRouter API key, sent as `Authorization: Bearer` to OpenRouter's Anthropic-compatible
# endpoint and to its Image API: that key also pays for the build's images, so the runner's is not needed.
OPENROUTER_PROXY = ProxyKind(HERE / "openrouter.Caddyfile", IMAGE_KEY_VARIABLE)
# Claude subscription tokens from `claude setup-token` start with this and OpenRouter API keys with
# OPENROUTER_KEY_PREFIX; any other key is a Claude Console API key.
SUBSCRIPTION_TOKEN_PREFIX = "sk-ant-oat"
OPENROUTER_KEY_PREFIX = "sk-or-"


class KeyKind(StrEnum):
    """What a customer's key is; the value is what a build's status says pays for it (`paid_with`)."""

    SUBSCRIPTION_TOKEN = "subscription_token"
    OPENROUTER_KEY = "openrouter_key"
    API_KEY = "api_key"


PROXY_KINDS = {
    KeyKind.SUBSCRIPTION_TOKEN: SUBSCRIPTION_PROXY,
    KeyKind.OPENROUTER_KEY: OPENROUTER_PROXY,
    KeyKind.API_KEY: API_KEY_PROXY,
}


def key_kind(api_key: str) -> KeyKind:
    """What a customer's key is, told apart by its prefix."""
    if api_key.startswith(SUBSCRIPTION_TOKEN_PREFIX):
        return KeyKind.SUBSCRIPTION_TOKEN
    if api_key.startswith(OPENROUTER_KEY_PREFIX):
        return KeyKind.OPENROUTER_KEY
    return KeyKind.API_KEY


@dataclass(frozen=True)
class Prepared:
    """A factory image on the host: its ID, which every container of it runs, and whether it interviews."""

    image_id: str
    interviews: bool


def proxy_kind(api_key: str) -> ProxyKind:
    """The proxy that sends a customer's key: a subscription token as a bearer token to Anthropic, an OpenRouter key
    as a bearer token to OpenRouter, any other key as an API key to Anthropic."""
    return PROXY_KINDS[key_kind(api_key)]


class DockerError(RuntimeError):
    """A Docker command the runner depends on failed."""


def docker_environment() -> dict[str, str]:
    """This process's environment without the runner's token and image key, for every Docker CLI call: none needs
    them."""
    secrets = (SUBSCRIPTION_PROXY.variable, IMAGE_KEY_VARIABLE)
    return {name: value for name, value in os.environ.items() if name not in secrets}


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
    hands its secret on stdin, followed by the runner's image key when its kind holds one. Making the object
    touches nothing; start() does.

    Docker keeps a container's environment in its configuration, on disk and in `docker inspect`, so the secret
    never goes there: the container's shell reads it from stdin into its own environment, prints PROXY_READY
    and becomes Caddy. The secret is in no command line, no file and not in the Docker CLI's environment, and
    it only goes to a container whose creation has finished, so once Docker confirms the container removed, no
    container holding the secret can still appear. The output is read to its end, so Caddy never waits on it,
    in a thread of reader_type; `docker logs` still has it.
    """

    def __init__(
        self,
        name: str,
        kind: ProxyKind,
        label: str,
        network: str,
        reader_type: type[threading.Thread] = threading.Thread,
    ):
        self.name = name
        self.kind = kind
        self.label = label
        self.network = network
        self.reader_type = reader_type
        self._process: subprocess.Popen[str] | None = None
        self._ready = threading.Event()
        self._ended = threading.Event()
        self._output: deque[str] = deque(maxlen=10)

    def start(self, secret: str, ends: float, stop: threading.Event, image_key: str = "") -> bool:
        """Create the container, start it with its secret, and image_key when its kind holds the image key, and
        wait until it holds them; False when ends (time.monotonic()) passes or stop is set first. An empty image_key
        leaves the image route answering 404. However this ends, raising included, the caller removes the proxy
        afterwards: reap(), then the container.

        Raises:
            DockerError: The container could not be created, or docker start ended before the proxy was ready.
        """
        variables, secrets = [self.kind.variable], [secret]
        if self.kind.image_key:
            variables.append(IMAGE_KEY_VARIABLE)
            secrets.append(image_key)
        reads = " && ".join(f"read -r {variable}" for variable in variables)
        script = (
            f"{reads} && export {' '.join(variables)} && echo {PROXY_READY}"
            " && exec caddy run --config /etc/caddy/Caddyfile --adapter caddyfile"
        )
        create = ["create", "--interactive", "--name", self.name, "--label", self.label, "--network", self.network]
        create += ["--volume", f"{self.kind.caddyfile}:/etc/caddy/Caddyfile:ro", "--entrypoint", "/bin/sh"]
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
                stdin.write("".join(f"{value}\n" for value in secrets))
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
    customers' containers can never reach each other: the shared proxy with the runner's token, or one
    started for that workload alone with a customer's key. The proxies reach Anthropic or OpenRouter
    through the runner's egress network, where they cannot reach each other. Everything is named
    fh-runner-<owner>-... and labelled fh-runner=<owner>; the owner identifies the runner's data folder. The
    proxies that hold a Claude credential also hold the runner's image key, read at start from OPENROUTER_API_KEY.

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
        self._image_key = ""

    def name(self, *parts: str) -> str:
        """A Docker name of this runner's own."""
        return "-".join(("fh-runner", self.owner, *parts))

    def start(self) -> None:
        """Remove what an earlier run left, create the egress network and start the shared proxy with the
        runner's CLAUDE_CODE_OAUTH_TOKEN and its OPENROUTER_API_KEY, if any.

        Only call this while holding the runner's lock: it removes this owner's containers.

        Raises:
            DockerError: Docker cannot do what the runner needs.
        """
        self.stop()
        docker("network", "create", "--label", self.label, "--opt", NO_ICC, self.egress)
        # Kept before it starts, so that stop() reaps it however its start ends.
        self._shared = Proxy(self.proxy, SUBSCRIPTION_PROXY, self.label, self.egress, self.reader_type)
        token = os.environ.get(SUBSCRIPTION_PROXY.variable, "")
        self._image_key = os.environ.get(IMAGE_KEY_VARIABLE, "")
        if not self._shared.start(token, time.monotonic() + PROXY_START_SECONDS, threading.Event(), self._image_key):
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
    ) -> tuple[int, bool]:
        """Run one container of the image image_id to its end, keeping its output in log_path.

        With an api_key, a customer's Claude subscription token, Claude Console API key or OpenRouter API key, the
        workload gets a proxy of its own, `<name>-proxy`, of the kind proxy_kind chooses, which sends that key
        instead of the runner's token, and the runner's image key for images unless the key is OpenRouter's, and is
        removed when the run ends (see _remove_proxy). timeout counts from
        this call, so starting that proxy and setting up the network are part of it. Once it passes or stop is
        set, the container is removed, retrying while Docker may still be creating it. When the time is up or stop
        is set before the container starts, none starts (exit code -1); stop wins when both are. Returns the exit
        code and whether the time ran out.

        Raises:
            DockerError: The workload's proxy could not be started or its network created.
        """
        ends = time.monotonic() + timeout
        stop = stop or threading.Event()
        if api_key is None:
            return self._run_behind(self.proxy, name, image_id, entrypoint, mounts, log_path, ends, stop)
        proxy = Proxy(f"{name}-proxy", proxy_kind(api_key), self.label, self.egress, self.reader_type)
        try:
            if not proxy.start(api_key, ends, stop, self._image_key):
                return -1, not stop.is_set()
            return self._run_behind(proxy.name, name, image_id, entrypoint, mounts, log_path, ends, stop)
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
    ) -> tuple[int, bool]:
        """The rest of run, once the workload's proxy runs. stop is only read, so the caller can still tell a
        cancelled run from one that ended.

        Raises:
            DockerError: The workload's network could not be created.
        """
        network = self._open_network(name, proxy)
        try:
            # Checked last thing before the container starts: once stop is set, nothing starts.
            if stop.is_set():
                return -1, False
            if time.monotonic() >= ends:
                return -1, True
            command = self._command(name, image_id, network, entrypoint, mounts)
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
            self._close_network(network, proxy)
        return code, timed_out

    def _command(self, name: str, image_id: str, network: str, entrypoint: str, mounts: dict[str, Path]) -> list[str]:
        """The flags of executor/executor.py, with Refinery's resource settings."""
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
        """Get the image ready: pull it when it is not on the host, then look for its interview command.

        Raises:
            DockerError: The image could not be pulled or looked into.
            subprocess.TimeoutExpired: The pull took too long.
        """
        found = docker("image", "inspect", "--format", "{{.Id}}", image, check=False)
        if found.returncode != 0:
            docker("pull", "--platform", "linux/amd64", image, timeout=1800)
            found = docker("image", "inspect", "--format", "{{.Id}}", image)
        image_id = found.stdout.strip()
        return Prepared(image_id, self._has_interview(image, image_id))

    def _has_interview(self, image: str, image_id: str) -> bool:
        """Look for the interview command among the image's files without running anything from it.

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
            found = subprocess.run(
                ["docker", "cp", f"{probe}:{INTERVIEW}", "-"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                timeout=120,
                check=False,
                env=docker_environment(),
            )
        finally:
            docker("rm", "--force", probe, check=False)
        if found.returncode == 0:
            return True
        # Only a missing file means the factory does not interview; any other error stops here.
        if "Could not find the file" in found.stderr:
            return False
        raise DockerError(f"could not look inside {image}: {found.stderr.strip()[:500]}")
