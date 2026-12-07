"""Docker: the factory image, the inference proxies and one sandboxed container per call."""

import os
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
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
# A workload's proxy is removed this many times at most when its run ends, then in the background until Docker
# confirms it gone, every PROXY_REMOVAL_SECONDS.
PROXY_REMOVAL_ATTEMPTS = 3
PROXY_REMOVAL_SECONDS = 2.0


@dataclass(frozen=True)
class ProxyKind:
    """What a proxy runs: its Caddyfile, and the variable of the Caddy process its secret goes into."""

    caddyfile: Path
    variable: str


# Holds a Claude subscription token, sent upstream as `Authorization: Bearer`: the runner's own in the shared
# proxy, or a customer's in a build's own proxy.
SUBSCRIPTION_PROXY = ProxyKind(HERE / "Caddyfile", "CLAUDE_CODE_OAUTH_TOKEN")
# Holds a customer's Claude Console API key, sent upstream as `x-api-key`.
API_KEY_PROXY = ProxyKind(HERE / "api-key.Caddyfile", "ANTHROPIC_API_KEY")
# Claude subscription tokens from `claude setup-token` start with this; any other key is a Claude Console API key.
SUBSCRIPTION_TOKEN_PREFIX = "sk-ant-oat"


def proxy_kind(api_key: str) -> ProxyKind:
    """The proxy that sends a customer's key: a subscription token as a bearer token, any other key as an API key."""
    return SUBSCRIPTION_PROXY if api_key.startswith(SUBSCRIPTION_TOKEN_PREFIX) else API_KEY_PROXY


class DockerError(RuntimeError):
    """A Docker command the runner depends on failed."""


def docker_environment() -> dict[str, str]:
    """This process's environment without the runner's token, for every Docker CLI call: none needs it."""
    return {name: value for name, value in os.environ.items() if name != SUBSCRIPTION_PROXY.variable}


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
    """One inference proxy, run by an attached `docker run` that hands it its secret on stdin.

    Docker keeps a container's environment in its configuration, on disk and in `docker inspect`, so the secret
    never goes there: the container's shell reads it from stdin into its own environment, prints PROXY_READY
    and becomes Caddy. The secret is in no command line, no file and not in the Docker CLI's environment. The
    output is read to its end, so Caddy never waits on it; `docker logs` still has it.
    """

    def __init__(self, name: str, kind: ProxyKind, secret: str, label: str, network: str):
        self.name = name
        script = (
            f"read -r {kind.variable} && export {kind.variable} && echo {PROXY_READY}"
            " && exec caddy run --config /etc/caddy/Caddyfile --adapter caddyfile"
        )
        command = ["docker", "run", "--interactive", "--rm", "--name", name, "--label", label, "--network", network]
        command += ["--volume", f"{kind.caddyfile}:/etc/caddy/Caddyfile:ro", "--entrypoint", "/bin/sh"]
        self._process = subprocess.Popen(
            [*command, PROXY_IMAGE, "-c", script],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            env=docker_environment(),
        )
        self._ready = threading.Event()
        self._ended = threading.Event()
        self._output: deque[str] = deque(maxlen=10)
        threading.Thread(target=self._follow, daemon=True).start()
        try:
            # Popen made both pipes.
            with cast(IO[str], self._process.stdin) as stdin:
                stdin.write(secret + "\n")
        except BrokenPipeError:
            pass  # docker run has already ended; wait_until_ready says so

    def wait_until_ready(self, ends: float, stop: threading.Event) -> bool:
        """Wait until the proxy holds its secret; False when ends (time.monotonic()) passes or stop is set first.

        Raises:
            DockerError: docker run ended before the proxy was ready.
        """
        while True:
            # Read first: the output is read to its end before _ended is set.
            ended = self._ended.is_set()
            if self._ready.is_set():
                return True
            if ended:
                raise DockerError(f"the inference proxy {self.name} did not start: {' '.join(self._output)[:500]}")
            if stop.is_set() or time.monotonic() >= ends:
                return False
            self._ready.wait(0.1)

    def reap(self) -> None:
        """End and reap docker run; once Docker has removed the container, it has nothing left to do."""
        self._process.kill()
        self._process.wait()

    def _follow(self) -> None:
        with cast(IO[str], self._process.stdout) as output:
            for line in output:
                if line.strip() == PROXY_READY:
                    self._ready.set()
                elif not self._ready.is_set():
                    self._output.append(line.strip())
        self._ended.set()


class Sandbox:
    """One factory image behind the runner's own copies of the validator's inference proxy.

    Every workload gets an internal network of its own whose only other member is a proxy, so two
    customers' containers can never reach each other: the shared proxy with the runner's token, or one
    started for that workload alone with a customer's subscription token or API key. The proxies reach
    Anthropic through the runner's egress network, where they cannot reach each other. Everything is named
    fh-runner-<owner>-... and labelled fh-runner=<owner>; the owner identifies the runner's data folder.
    """

    def __init__(self, image: str, owner: str):
        self.image = image
        self.owner = owner
        self.label = f"{LABEL}={owner}"
        self.proxy = self.name("proxy")
        self.egress = self.name("egress")
        self.image_id = ""
        self.interviews = False
        self._shared: Proxy | None = None

    def name(self, *parts: str) -> str:
        """A Docker name of this runner's own."""
        return "-".join(("fh-runner", self.owner, *parts))

    def start(self) -> None:
        """Remove what an earlier run left, get the image, look for its interview command, create the egress
        network and start the shared proxy with the runner's CLAUDE_CODE_OAUTH_TOKEN.

        Only call this while holding the runner's lock: it removes this owner's containers.

        Raises:
            DockerError: Docker cannot do what the runner needs.
        """
        self.stop()
        self.image_id = self._prepare_image()
        self.interviews = self._has_interview()
        docker("network", "create", "--label", self.label, "--opt", NO_ICC, self.egress)
        token = os.environ.get(SUBSCRIPTION_PROXY.variable, "")
        self._shared = Proxy(self.proxy, SUBSCRIPTION_PROXY, token, self.label, self.egress)
        if not self._shared.wait_until_ready(time.monotonic() + PROXY_START_SECONDS, threading.Event()):
            raise DockerError(f"the inference proxy did not start within {PROXY_START_SECONDS} s")

    def stop(self) -> None:
        """Remove every container and network of this owner, from this run or an earlier one, containers first,
        and reap the shared proxy's docker run."""
        names = docker("ps", "--all", "--quiet", "--filter", f"label={self.label}", check=False).stdout.split()
        if names:
            docker("rm", "--force", *names, check=False)
        if self._shared is not None:
            self._shared.reap()
            self._shared = None
        networks = docker("network", "ls", "--quiet", "--filter", f"label={self.label}", check=False).stdout.split()
        if networks:
            docker("network", "rm", *networks, check=False)

    def run(
        self,
        name: str,
        entrypoint: str,
        mounts: dict[str, Path],
        log_path: Path,
        timeout: float,
        stop: threading.Event | None = None,
        api_key: str | None = None,
    ) -> tuple[int, bool]:
        """Run one container of the image to its end, keeping its output in log_path.

        With an api_key, a customer's Claude subscription token or Claude Console API key, the workload gets a
        proxy of its own, `<name>-proxy`, of the kind proxy_kind chooses, which sends that key instead of the
        runner's token and is removed when the run ends. timeout counts from this call, so starting that proxy and
        setting up the network are part of it. Once it passes or stop is set, the container is removed, retrying
        while Docker may still be creating it. When the time is up before the container starts, or stop is set
        while that proxy starts, none starts (exit code -1). Returns the exit code and whether the time ran out.

        Raises:
            DockerError: The workload's proxy could not be started or its network created.
        """
        ends = time.monotonic() + timeout
        stop = stop or threading.Event()
        if api_key is None:
            return self._run_behind(self.proxy, name, entrypoint, mounts, log_path, ends, stop)
        proxy = Proxy(f"{name}-proxy", proxy_kind(api_key), api_key, self.label, self.egress)
        try:
            if not proxy.wait_until_ready(ends, stop):
                return -1, not stop.is_set()
            return self._run_behind(proxy.name, name, entrypoint, mounts, log_path, ends, stop)
        finally:
            self._remove_proxy(proxy)

    def _run_behind(
        self,
        proxy: str,
        name: str,
        entrypoint: str,
        mounts: dict[str, Path],
        log_path: Path,
        ends: float,
        stop: threading.Event,
    ) -> tuple[int, bool]:
        """The rest of run, once the workload's proxy runs.

        Raises:
            DockerError: The workload's network could not be created.
        """
        network = self._open_network(name, proxy)
        try:
            remaining = ends - time.monotonic()
            if remaining <= 0:
                return -1, True
            command = self._command(name, network, entrypoint, mounts)
            with (
                log_path.open("wb") as output,
                subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT, env=docker_environment()) as process,
            ):
                timed_out = threading.Event()

                def watch() -> None:
                    if not stop.wait(remaining):
                        timed_out.set()
                    while process.poll() is None:
                        docker("rm", "--force", name, check=False)
                        try:
                            process.wait(timeout=1)
                        except subprocess.TimeoutExpired:
                            pass

                watcher = threading.Thread(target=watch, daemon=True)
                watcher.start()
                code = process.wait()
                stop.set()
                watcher.join()
        finally:
            self._close_network(network, proxy)
        return code, timed_out.is_set()

    def _command(self, name: str, network: str, entrypoint: str, mounts: dict[str, Path]) -> list[str]:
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
        return [*command, self.image_id]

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

    def _remove_proxy(self, proxy: Proxy) -> None:
        """Remove a workload's proxy and reap its docker run. While Docker does not confirm the proxy gone, it may
        still hold its key, so after PROXY_REMOVAL_ATTEMPTS a background thread keeps trying."""
        for attempt in range(PROXY_REMOVAL_ATTEMPTS):
            if attempt:
                time.sleep(PROXY_REMOVAL_SECONDS)
            if self._removed(proxy):
                return
        threading.Thread(target=self._keep_removing, args=(proxy,), daemon=True).start()

    def _keep_removing(self, proxy: Proxy) -> None:
        while True:
            time.sleep(PROXY_REMOVAL_SECONDS)
            if self._removed(proxy):
                return

    def _removed(self, proxy: Proxy) -> bool:
        """Remove the proxy's container; True once Docker confirms it is gone and its docker run is reaped."""
        try:
            docker("rm", "--force", proxy.name, check=False, timeout=60)
            found = docker("container", "inspect", "--format", "{{.Id}}", proxy.name, check=False, timeout=60)
        except subprocess.TimeoutExpired, OSError:
            found = None
        if found is not None and found.returncode != 0 and "No such container" in found.stderr:
            proxy.reap()
            return True
        log("proxy_not_removed", proxy=proxy.name)
        return False

    def _prepare_image(self) -> str:
        found = docker("image", "inspect", "--format", "{{.Id}}", self.image, check=False)
        if found.returncode != 0:
            docker("pull", "--platform", "linux/amd64", self.image, timeout=1800)
            found = docker("image", "inspect", "--format", "{{.Id}}", self.image)
        return found.stdout.strip()

    def _has_interview(self) -> bool:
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
            self.image_id,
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
        raise DockerError(f"could not look inside {self.image}: {found.stderr.strip()[:500]}")
