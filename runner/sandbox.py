"""Docker: the factory image, the inference proxies and one sandboxed container per call."""

import os
import subprocess
import threading
import time
from collections.abc import Mapping
from pathlib import Path

from .log import log

CADDYFILE = Path(__file__).resolve().parent / "Caddyfile"
# caddy:2.11.9, the image the validator's inference proxy uses.
PROXY_IMAGE = "docker.io/library/caddy@sha256:e40b94d0a43b5ff69cb20568d73f10c70703df7b0ffc2298eb3d723cdc9d0bd1"
INTERVIEW = "/usr/local/bin/factory-horde-interview"
FACTORY = "/usr/local/bin/factory-horde-factory"
# Every container and network the runner creates carries the label fh-runner=<owner>, so a restart can
# remove what an earlier run of the same runner left, and nothing of another runner's.
LABEL = "fh-runner"
# As the validator's executor does: the network's gateway gives the workload no route out.
ISOLATED_GATEWAY = "com.docker.network.bridge.gateway_mode_ipv4=isolated"


class DockerError(RuntimeError):
    """A Docker command the runner depends on failed."""


def docker(
    *arguments: str, check: bool = True, timeout: float = 600, env: Mapping[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run one Docker CLI command and capture its text output; env replaces this process's environment for it.

    Raises:
        DockerError: The command failed and check is set.
    """
    result = subprocess.run(
        ["docker", *arguments], capture_output=True, text=True, timeout=timeout, check=False, env=env
    )
    if check and result.returncode != 0:
        raise DockerError(f"docker {arguments[0]} failed: {(result.stderr or result.stdout).strip()[:500]}")
    return result


class Sandbox:
    """One factory image behind the runner's own copy of the validator's inference proxy.

    Every workload gets an internal network of its own whose only other member is a proxy, so two
    customers' containers can never reach each other: the shared proxy with the runner's token, or one
    started for that workload alone with a token of its own. Everything is named fh-runner-<owner>-... and
    labelled fh-runner=<owner>; the owner identifies the runner's data folder.
    """

    def __init__(self, image: str, owner: str):
        self.image = image
        self.owner = owner
        self.label = f"{LABEL}={owner}"
        self.proxy = self.name("proxy")
        self.image_id = ""
        self.interviews = False

    def name(self, *parts: str) -> str:
        """A Docker name of this runner's own."""
        return "-".join(("fh-runner", self.owner, *parts))

    def start(self) -> None:
        """Remove what an earlier run left, get the image, look for its interview command, start the proxy.

        Only call this while holding the runner's lock: it removes this owner's containers.

        Raises:
            DockerError: Docker cannot do what the runner needs.
        """
        self.stop()
        self.image_id = self._prepare_image()
        self.interviews = self._has_interview()
        self._start_proxy(self.proxy)

    def stop(self) -> None:
        """Remove every container and network of this owner, from this run or an earlier one."""
        names = docker("ps", "--all", "--quiet", "--filter", f"label={self.label}", check=False).stdout.split()
        if names:
            docker("rm", "--force", *names, check=False)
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
        token: str | None = None,
    ) -> tuple[int, bool]:
        """Run one container of the image to its end, keeping its output in log_path.

        With a token, the workload gets a proxy of its own, `<name>-proxy`, holding that token instead of
        the shared one, and it is removed when the run ends. timeout counts from this call, so starting that
        proxy and setting up the network are part of it. Once it passes or stop is set, the container is
        removed, retrying while Docker may still be creating it. When the time is up before the container
        starts, none starts (exit code -1). Returns the exit code and whether the time ran out.

        Raises:
            DockerError: The workload's proxy could not be started or its network created.
        """
        ends = time.monotonic() + timeout
        stop = stop or threading.Event()
        proxy = self.proxy if token is None else f"{name}-proxy"
        try:
            if token is not None:
                self._start_proxy(proxy, token)
            return self._run_behind(proxy, name, entrypoint, mounts, log_path, ends, stop)
        finally:
            if token is not None:
                docker("rm", "--force", proxy, check=False)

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
                subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT) as process,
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
            )
        finally:
            docker("rm", "--force", probe, check=False)
        if found.returncode == 0:
            return True
        # Only a missing file means the factory does not interview; any other error stops here.
        if "Could not find the file" in found.stderr:
            return False
        raise DockerError(f"could not look inside {self.image}: {found.stderr.strip()[:500]}")

    def _start_proxy(self, name: str, token: str | None = None) -> None:
        """A copy of the validator's inference proxy, holding token or else the runner's own. It reaches
        Anthropic through Docker's default network; each workload's network connects it as `inference-proxy`.
        """
        # The token reaches the proxy through the Docker CLI's environment, never through the command line.
        environment = None if token is None else {**os.environ, "CLAUDE_CODE_OAUTH_TOKEN": token}
        volume = f"{CADDYFILE}:/etc/caddy/Caddyfile:ro"
        docker(
            "run",
            "--detach",
            "--name",
            name,
            "--label",
            self.label,
            "--env",
            "CLAUDE_CODE_OAUTH_TOKEN",
            "--volume",
            volume,
            PROXY_IMAGE,
            env=environment,
        )
