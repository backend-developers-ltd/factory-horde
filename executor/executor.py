#!/usr/bin/env python3
"""Host-only FactoryHorde executor: standard library, shared files and Docker CLI."""

from __future__ import annotations

import argparse
import base64
import fcntl
import hashlib
import http.client
import io
import json
import math
import os
import re
import secrets
import selectors
import shutil
import signal
import socket
import stat
import subprocess
import tarfile
import threading
import time
import zlib
from collections.abc import Generator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path
from types import FrameType
from typing import IO, cast
from uuid import UUID, uuid4

PROTOCOL_VERSION = 1
LIMIT = 1024 * 1024
IDENTITY_FIELDS = (
    "protocol_version",
    "round_id",
    "job_id",
    "miner_hotkey",
    "kind",
    "factory_job_id",
)
REQUEST_FIELDS = {
    *IDENTITY_FIELDS,
    "image",
    "platform",
    "contract",
    "input_dir",
    "output_dir",
    "report_dir",
    "created_at",
    "deadline",
    "stop_grace_seconds",
}
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
# Not a secret: it only makes Claude Code send OAuth requests; the inference proxy holds the credential.
INFERENCE_TOKEN_PLACEHOLDER = "inference-proxy"
# Docker's own network modes would bypass the inference proxy or share the host's network.
RESERVED_NETWORKS = ("none", "host", "bridge", "default")
PRUNE_INTERVAL_SECONDS = 3600
# Waits before retrying a failed image pull, so a transient registry or network error does not reject a submission.
PULL_RETRY_DELAYS = (10.0, 30.0)
# The input manifest's `app_type` values, as the facilitator's runner gives them too. A full-stack web application
# follows spec/full-stack-app.md: a Dockerfile serving HTML on port 80, beside the services below; a static website
# is judged like a task without the field.
WEB_APP = "full_stack_web_app"
APP_TYPES = ("static_website", WEB_APP)
# What a full-stack factory gets besides its services, word for word as the runner's factory does.
FACTORY_PROXY_ENVIRONMENT = (
    "PIP_PROXY=http://registry-proxy:3128",
    "npm_config_https_proxy=http://registry-proxy:3128",
)
# What a web application's evaluation adds to the judge image, pinned here because requests cannot choose it.
BUILDKIT_IMAGE = "docker.io/moby/buildkit@sha256:0d706fe3ed5604c894881c3c2b15a15f786f90520c3e40d3954b93c03db52585"
POSTGRES_IMAGE = "docker.io/library/postgres@sha256:5a7b763f3942d5a6fb42d1d966db8b86de69dfb6ebe7a95670231bc110622a9d"
REDIS_IMAGE = "docker.io/library/redis@sha256:7c001f908c1ff6b7cb87fabf75dce17abea4de0f4a4a1e26d94a43a7c2a4ddb2"
# The builder's user, and the 65536 users its build steps may become. The image's own is UID 1000, which on many hosts
# is the operator who owns the wallet; these, from a range that systemd documents as unused, own nothing on a host.
BUILDER_HOME, BUILDER_UID, BUILDER_SUBORDINATES = "/home/builder", 1_879_100_000, 1_880_000_000
# Docker's default system call filter, except that it refuses fallocate, which takes disk space without writing.
SECCOMP = Path(__file__).with_name("seccomp.json")
# What the rootless builder needs beyond that filter, for its own namespaces, mounts and session keyrings. Its build
# steps get BuildKit's filter on top, which has none of this.
BUILDER_SYSCALLS = (
    "add_key",
    "clone",
    "fsconfig",
    "fsmount",
    "fsopen",
    "fspick",
    "keyctl",
    "mount",
    "mount_setattr",
    "move_mount",
    "open_tree",
    "pivot_root",
    "request_key",
    "setdomainname",
    "sethostname",
    "setns",
    "umount2",
    "unshare",
)
# Where this kernel setting is 1, as on Ubuntu 24.04, rootless BuildKit works only under an AppArmor profile that
# allows user namespaces: installer/factory-horde-builder.apparmor, which the installer loads.
USERNS_RESTRICTION = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
BUILDER_PROFILE = "factory-horde-builder"
# The built image's unpacked size.
BUILT_IMAGE_LIMIT = 3 * 1024**3
# What one build, and one run of the application, may write to this host's disk. An image at its limit takes about
# half of it: BuildKit writes each layer three times.
DISK_WRITE_LIMIT = 20 * 1024**3
TRANSFER_SECONDS = 300
# Labels of an image pass to its containers. These name this host's own workloads and Compose services, so a project
# could otherwise take over job slots or pass for a service that Compose then replaces.
RESERVED_LABELS = (
    "factory_horde.job_id",
    "factory_horde.request_sha256",
    "factory_horde.runner",
    "com.docker.compose.project",
    "com.docker.compose.service",
)


class ProtocolError(ValueError):
    """A record or Docker observation violates the fixed protocol."""


class DockerError(RuntimeError):
    """Docker did not provide reliable evidence; this never proves termination."""


class DockerRejected(DockerError):
    """The CLI returned nonzero; Docker inspection must still establish execution."""


def object_value(value: object) -> dict[str, object]:
    """Require a JSON object with string keys.

    Raises:
        ProtocolError: The value is not an object.
    """
    if not isinstance(value, dict):
        raise ProtocolError("Expected a JSON object")
    if not all(isinstance(key, str) for key in cast(dict[object, object], value)):
        raise ProtocolError("Expected text object keys")
    return cast(dict[str, object], value)


def string(value: object) -> str:
    """Require text without implicit coercion.

    Raises:
        ProtocolError: The value is not text.
    """
    if not isinstance(value, str):
        raise ProtocolError("Expected text")
    return value


def integer(value: object) -> int:
    """Require an integer, excluding bool.

    Raises:
        ProtocolError: The value is not an integer.
    """
    if type(value) is not int:
        raise ProtocolError("Expected integer")
    return value


def timestamp(value: object) -> datetime:
    """Parse an aware timestamp and normalize it to UTC.

    Raises:
        ProtocolError: The timestamp is naive.
    """
    result = datetime.fromisoformat(string(value))
    if result.tzinfo is None:
        raise ProtocolError("Timestamp must be timezone-aware")
    return result.astimezone(UTC)


def now() -> str:
    """UTC wire timestamp."""
    return datetime.now(UTC).isoformat()


def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject ambiguous object keys.

    Raises:
        ProtocolError: A key occurs more than once.
    """
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ProtocolError("Duplicate JSON key")
        result[key] = value
    return result


def reject_constant(value: str) -> None:
    """Reject non-JSON numeric constants.

    Raises:
        ProtocolError: Always.
    """
    raise ProtocolError(f"Invalid JSON constant {value}")


def parse(content: bytes | str) -> dict[str, object]:
    """Decode one complete, unambiguous JSON object."""
    value: object = json.loads(content, object_pairs_hook=unique_object, parse_constant=reject_constant)
    return object_value(value)


def encode(value: dict[str, object]) -> bytes:
    """Canonical representation used by immutable records and Docker labels."""
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def relative_parts(value: str) -> tuple[str, ...]:
    """Validate a relative POSIX path before any filesystem operation.

    Raises:
        ProtocolError: The path contains traversal, controls or separators outside POSIX.
    """
    parts = tuple(value.split("/"))
    if any(part in ("", ".", "..") for part in parts) or "\\" in value or any(ord(c) < 32 for c in value):
        raise ProtocolError("Invalid relative path")
    return parts


class Files:
    """Descriptor-relative no-follow I/O with durable atomic record publication."""

    def __init__(self, root: Path):
        if not root.is_absolute() or ".." in root.parts or any(c in str(root) for c in (",", "\n", "\r")):
            raise ProtocolError("Data root must be absolute and canonical")
        self.root = root
        with self.directory((), create=False):
            pass

    @contextmanager
    def directory(self, parts: tuple[str, ...], *, create: bool = False) -> Generator[int]:
        """Open each component without following symlinks."""
        fd = os.open("/", DIRECTORY_FLAGS)
        try:
            for component in self.root.parts[1:]:
                child = os.open(component, DIRECTORY_FLAGS, dir_fd=fd)
                os.close(fd)
                fd = child
            for component in parts:
                if create:
                    try:
                        os.mkdir(component, mode=0o750, dir_fd=fd)
                    except FileExistsError:
                        pass
                    os.fsync(fd)
                child = os.open(component, DIRECTORY_FLAGS, dir_fd=fd)
                os.close(fd)
                fd = child
            yield fd
        finally:
            os.close(fd)

    def read_bytes(self, relative: str, limit: int = LIMIT) -> bytes:
        """Read a bounded regular file without symlink or FIFO traversal.

        Raises:
            ProtocolError: The file is not bounded and regular.
        """
        parts = relative_parts(relative)
        with self.directory(parts[:-1]) as directory:
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as source:
                if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                    raise ProtocolError("Expected regular file")
                content = source.read(limit + 1)
        if len(content) > limit:
            raise ProtocolError("File exceeds its size bound")
        return content

    def read(self, relative: str) -> dict[str, object]:
        """Read an unambiguous record."""
        return parse(self.read_bytes(relative))

    def write(self, relative: str, value: dict[str, object], *, immutable: bool = False) -> None:
        """Atomically publish and fsync a record; preserve conflicting evidence.

        Raises:
            ProtocolError: Immutable identity already contains different content.
        """
        self.write_bytes(relative, encode(value), immutable=immutable)

    def write_bytes(self, relative: str, payload: bytes, *, immutable: bool = False) -> None:
        """Atomically publish and fsync bytes; an immutable path keeps its first content.

        Raises:
            ProtocolError: Immutable identity already contains different content.
        """
        parts = relative_parts(relative)
        with self.directory(parts[:-1], create=True) as directory:
            temporary = f".{parts[-1]}.{uuid4()}.tmp"
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640, dir_fd=directory)
            try:
                with os.fdopen(fd, "wb") as output:
                    output.write(payload)
                    output.flush()
                    os.fsync(output.fileno())
                if immutable:
                    try:
                        os.link(
                            temporary,
                            parts[-1],
                            src_dir_fd=directory,
                            dst_dir_fd=directory,
                            follow_symlinks=False,
                        )
                    except FileExistsError as error:
                        if self.read_bytes(relative, max(len(payload), LIMIT)) != payload:
                            raise ProtocolError("Conflicting immutable job identity") from error
                else:
                    try:
                        existing = os.stat(parts[-1], dir_fd=directory, follow_symlinks=False)
                    except FileNotFoundError:
                        pass
                    else:
                        if not stat.S_ISREG(existing.st_mode):
                            raise ProtocolError("Cannot replace a nonregular record")
                    os.replace(temporary, parts[-1], src_dir_fd=directory, dst_dir_fd=directory)
            finally:
                try:
                    os.unlink(temporary, dir_fd=directory)
                except FileNotFoundError:
                    pass
                os.fsync(directory)

    def names(self, relative: str) -> tuple[str, ...]:
        """List committed names in a protocol directory."""
        with self.directory(relative_parts(relative), create=True) as fd:
            return tuple(sorted(os.listdir(fd)))

    def mount(self, relative: str) -> str:
        """Resolve an existing directory for a fixed Docker mount."""
        parts = relative_parts(relative)
        with self.directory(parts):
            return str(self.root.joinpath(*parts))


@dataclass(frozen=True)
class Request:
    """Validated immutable execution authorization."""

    record: dict[str, object]
    job_id: str
    kind: str
    input_dir: str
    output_dir: str
    report_dir: str | None
    image: str
    deadline: datetime
    grace: int

    @classmethod
    def load(cls, value: dict[str, object], filename: str) -> Request:
        """Validate the version-one request before any Docker side effect.

        Raises:
            ProtocolError: Identity, registry, paths or the fixed contract is invalid.
        """
        if set(value) != REQUEST_FIELDS or integer(value["protocol_version"]) != PROTOCOL_VERSION:
            raise ProtocolError("Unsupported request fields or version")
        for key in ("job_id", "round_id", "factory_job_id"):
            identity = string(value[key])
            if UUID(identity).version != 4 or str(UUID(identity)) != identity:
                raise ProtocolError("Expected canonical UUID4 identity")
        job_id, kind = string(value["job_id"]), string(value["kind"])
        if filename != f"{job_id}.json" or kind not in ("factory", "judge"):
            raise ProtocolError("Request filename or kind mismatch")
        if (job_id == value["factory_job_id"]) != (kind == "factory"):
            raise ProtocolError("Factory linkage mismatch")
        if value["platform"] != "linux/amd64" or value["contract"] != f"{kind}-v1":
            raise ProtocolError("Unsupported platform or execution contract")
        hotkey = string(value["miner_hotkey"])
        if re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{48}", hotkey) is None:
            raise ProtocolError("Invalid miner hotkey")
        image = string(value["image"])
        pattern = r"ghcr\.io/[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)+@sha256:[0-9a-f]{64}"
        if len(image) > 1024 or re.fullmatch(pattern, image) is None:
            raise ProtocolError("Expected immutable GHCR reference")
        input_dir, output_dir = string(value["input_dir"]), string(value["output_dir"])
        parts = relative_parts(input_dir)
        legacy = len(parts) == 5 and parts[-2:] == (hotkey, "input")
        task_scoped = (
            len(parts) == 7
            and parts[3:5] == (hotkey, "tasks")
            and re.fullmatch(r"[0-9a-f]{64}", parts[5]) is not None
            and parts[6] == "input"
        )
        if parts[0] != "rounds" or not (legacy or task_scoped):
            raise ProtocolError("Input must belong to this job's canonical round/miner directory")
        if not parts[2].endswith("-" + string(value["round_id"])):
            raise ProtocolError("Round directory identity mismatch")
        base = "/".join(parts[:-1])
        report_dir = None if value["report_dir"] is None else string(value["report_dir"])
        if output_dir != f"{base}/output" or report_dir != (f"{base}/evaluation" if kind == "judge" else None):
            raise ProtocolError("Output/report paths differ from the fixed job contract")
        created, deadline = timestamp(value["created_at"]), timestamp(value["deadline"])
        grace = integer(value["stop_grace_seconds"])
        if created >= deadline or not 0 <= grace <= 60:
            raise ProtocolError("Invalid execution deadline or stop grace")
        return cls(
            value,
            job_id,
            kind,
            input_dir,
            output_dir,
            report_dir,
            image,
            deadline,
            grace,
        )

    @property
    def name(self) -> str:
        """Stable Docker name; never replace it with a new execution."""
        return f"factory-horde-{self.job_id}"

    @property
    def digest(self) -> str:
        """Bind Docker identity to the complete immutable request."""
        return hashlib.sha256(encode(self.record)).hexdigest()

    def identity(self) -> dict[str, object]:
        """Copy only protocol correlation fields into an observation."""
        return {key: self.record[key] for key in IDENTITY_FIELDS}


@dataclass(frozen=True)
class Settings:
    """Host-selected resources; requests cannot override these."""

    root: Path
    uid: int
    gid: int
    memory: str = "512m"
    cpus: float = 1
    pids: int = 128
    poll_seconds: float = 2
    workers: int = 32
    tmp_size: str = "64m"
    factory_network: str = ""
    inference_url: str = "http://inference-proxy:8080"
    judge_reserve_seconds: int = 180
    registry_network: str = ""
    build_seconds: int = 300
    built_image_limit: int = BUILT_IMAGE_LIMIT
    disk_write_limit: int = DISK_WRITE_LIMIT
    docker_hub_user: str = ""
    docker_hub_token: str = field(default="", repr=False)
    start_seconds: float = 90
    max_running_jobs: int = 4
    container_retention_hours: int = 168
    pull_retry_delays: tuple[float, ...] = PULL_RETRY_DELAYS


class Metrics:
    """Standard-library event counters and cumulative latency histogram buckets."""

    bounds = (0.1, 0.5, 1, 5, 30, 120, 600)

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.counts: dict[tuple[str, str], int] = {}
        self.totals: dict[str, float] = {}
        self.buckets: dict[str, list[int]] = {}

    def observe(self, operation: str, outcome: str, seconds: float) -> None:
        """Record one event and its duration with bounded-cardinality labels."""
        with self.lock:
            key = (operation, outcome)
            self.counts[key] = self.counts.get(key, 0) + 1
            self.totals[operation] = self.totals.get(operation, 0) + seconds
            buckets = self.buckets.setdefault(operation, [0] * (len(self.bounds) + 1))
            for i, bound in enumerate((*self.bounds, float("inf"))):
                buckets[i] += int(seconds <= bound)

    def snapshot(self) -> dict[str, object]:
        """Expose counters, histogram data and heartbeat through the shared tree."""
        with self.lock:
            return {
                "protocol_version": PROTOCOL_VERSION,
                "observed_at": now(),
                "pid": os.getpid(),
                "factory_horde_executor_operations_total": [
                    {"operation": operation, "outcome": outcome, "value": count}
                    for (operation, outcome), count in sorted(self.counts.items())
                ],
                "factory_horde_executor_operation_seconds": [
                    {
                        "operation": operation,
                        "sum": self.totals[operation],
                        "count": buckets[-1],
                        "bounds": [*self.bounds, "+Inf"],
                        "buckets": list(buckets),
                    }
                    for operation, buckets in sorted(self.buckets.items())
                ],
            }


class Docker:
    """Docker is operated only here, using argument arrays and fixed commands."""

    def __init__(
        self,
        settings: Settings,
        files: Files,
        metrics: Metrics,
        shutdown: threading.Event,
    ):
        self.settings, self.files = settings, files
        self.metrics = metrics
        self.shutdown = shutdown
        with files.directory(("control", "executor", "docker-config"), create=True):
            pass
        self.config_dir = files.mount("control/executor/docker-config")
        if files.names("control/executor/docker-config"):
            raise ProtocolError("Executor Docker configuration must remain empty for anonymous pulls")

    def call(self, *args: str, timeout: float = 30, stdin: IO[bytes] | None = None) -> subprocess.CompletedProcess[str]:
        """Run a bounded, interruptible CLI call; interruption proves nothing about Docker state.

        Raises:
            DockerError: Executor shutdown interrupted the client operation.
            subprocess.TimeoutExpired: The operation exceeded its timeout.
        """
        started = time.monotonic()
        code: int | None = None
        try:
            if self.shutdown.is_set():
                raise DockerError("Executor shutting down")
            with subprocess.Popen(
                ["docker", "--config", self.config_dir, *args],
                # A web application's log is arbitrary bytes.
                encoding="utf-8",
                errors="replace",
                stdin=stdin,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            ) as process:
                try:
                    while True:
                        if self.shutdown.is_set():
                            raise DockerError("Executor shutting down during Docker operation")
                        remaining = timeout - (time.monotonic() - started)
                        if remaining <= 0:
                            raise subprocess.TimeoutExpired(process.args, timeout)
                        try:
                            stdout, stderr = process.communicate(timeout=min(0.2, remaining))
                            break
                        except subprocess.TimeoutExpired:
                            continue
                    code = process.wait()
                    if self.shutdown.is_set() or code < 0:
                        raise DockerError("Docker client interrupted; execution requires reconciliation")
                    return subprocess.CompletedProcess(process.args, code, stdout, stderr)
                finally:
                    # Only the local CLI group is killed. Detached workloads belong to dockerd;
                    # durable create/start/stop intent is reconciled by the next executor.
                    if code is None:
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    process.communicate()
        finally:
            seconds = time.monotonic() - started
            self.metrics.observe(args[0], "ok" if code == 0 else "error", seconds)
            print(
                json.dumps(
                    {
                        "event": "docker_operation",
                        "operation": args[0],
                        "exit_code": code,
                        "seconds": seconds,
                    }
                ),
                flush=True,
            )

    def require(self, *args: str, timeout: float = 30, stdin: IO[bytes] | None = None) -> str:
        """Require CLI success, preserving failures as uncertainty.

        Raises:
            DockerRejected: The CLI completed with a failure response.
        """
        result = self.call(*args, timeout=timeout, stdin=stdin)
        if result.returncode:
            raise DockerRejected(result.stderr.strip()[:512] or "Docker command failed")
        return result.stdout.strip()

    def inspect(self, request: Request) -> dict[str, object] | None:
        """Only an explicit not-found response means no named container exists.

        Raises:
            DockerError: Docker is unavailable or gives malformed evidence.
            ProtocolError: Docker name/labels refer to another authorization.
        """
        result = self.call("container", "inspect", request.name, "--format", "{{json .}}")
        if result.returncode:
            if "No such container:" in result.stderr or "No such object:" in result.stderr:
                return None
            raise DockerError(result.stderr.strip()[:512])
        value = parse(result.stdout)
        config = object_value(value["Config"])
        labels = object_value(config["Labels"])
        if (
            value["Name"] != "/" + request.name
            or labels.get("factory_horde.request_sha256") != request.digest
            or labels.get("factory_horde.job_id") != request.job_id
            or config["Image"] != request.image
        ):
            raise ProtocolError("Existing Docker container conflicts with immutable request")
        return value

    def inference_network(self, request: Request) -> str:
        """Connect only this workload and the configured inference proxy to an isolated bridge.

        Raises:
            DockerError: The proxy or network identity cannot be verified.
        """
        return self.proxy_network(request, self.settings.factory_network, "inference-proxy", "-inference")

    def registry_network(self, request: Request) -> str:
        """Connect only this judge's application and the registry proxy to an isolated bridge.

        Raises:
            DockerError: The proxy or network identity cannot be verified.
        """
        return self.proxy_network(request, self.settings.registry_network, "registry-proxy", "-registry")

    def stack_network(self, request: Request) -> str:
        """The network of a full-stack task's factory: its own, where the registry proxy joins any inference proxy.

        Raises:
            DockerError: The network or a proxy cannot be verified.
        """
        name = self.inference_network(request) if self.settings.factory_network else request.name + "-stack"
        self.join_proxy(request, name, self.settings.registry_network, "registry-proxy")
        return name

    def proxy_network(self, request: Request, configured: str, service: str, suffix: str) -> str:
        """Create or verify a job-owned internal network whose only peer is one Compose proxy service.

        Raises:
            DockerError: The proxy or network identity cannot be verified.
        """
        name = request.name + suffix
        self.join_proxy(request, name, configured, service)
        return name

    def join_proxy(self, request: Request, name: str, configured: str, service: str) -> None:
        """Create or verify a job-owned internal network and connect one Compose proxy service to it, by its name.

        Raises:
            DockerError: The proxy or network identity cannot be verified.
        """
        template = parse(self.require("network", "inspect", configured, "--format", "{{json .}}"))
        proxies: list[str] = []
        for identifier in object_value(template.get("Containers", {})):
            container = parse(self.require("container", "inspect", identifier, "--format", "{{json .}}"))
            labels = object_value(object_value(container["Config"])["Labels"])
            if labels.get("com.docker.compose.service") == service:
                proxies.append(identifier)
        if len(proxies) != 1:
            raise DockerError(f"Expected one {service} on the configured network")
        network = self.internal_network(request, name)
        if proxies[0] not in object_value(network.get("Containers", {})):
            self.require("network", "connect", "--alias", service, name, proxies[0])

    def internal_network(self, request: Request, name: str) -> dict[str, object]:
        """Create or verify a job-owned network without a way out, not even to this host.

        Raises:
            DockerError: The network identity or isolation cannot be verified.
        """
        result = self.call("network", "inspect", name, "--format", "{{json .}}")
        if result.returncode:
            if "not found" not in result.stderr and "No such network" not in result.stderr:
                raise DockerError("Job network inspection failed")
            self.require(
                "network",
                "create",
                "--internal",
                "--opt",
                "com.docker.network.bridge.gateway_mode_ipv4=isolated",
                "--label",
                f"factory_horde.request_sha256={request.digest}",
                name,
            )
            result = self.call("network", "inspect", name, "--format", "{{json .}}")
        network = parse(result.stdout)
        if (
            object_value(network.get("Labels", {})).get("factory_horde.request_sha256") != request.digest
            or network.get("Internal") is not True
            or object_value(network.get("Options", {})).get("com.docker.network.bridge.gateway_mode_ipv4") != "isolated"
        ):
            raise DockerError("Job network identity or isolation mismatch")
        return network

    def only_address(self, network: str) -> str:
        """The IPv4 address of a network's single member.

        Raises:
            DockerError: The network does not have exactly one member with an address.
        """
        facts = parse(self.require("network", "inspect", network, "--format", "{{json .}}"))
        members = object_value(facts["Containers"])
        addresses = [string(object_value(member)["IPv4Address"]).partition("/")[0] for member in members.values()]
        if len(addresses) != 1 or not addresses[0]:
            raise DockerError("Expected one addressed container on the job network")
        return addresses[0]

    def release_network(self, request: Request) -> None:
        """Remove only this job's retained network after workload termination.

        Raises:
            DockerError: Ownership or network cleanup is uncertain.
        """
        for configured, suffix in (
            (self.settings.factory_network, "-inference"),
            (self.settings.registry_network, "-registry"),
        ):
            if configured:
                self.remove_network(request, request.name + suffix)

    def remove_network(self, request: Request, name: str) -> None:
        """Remove one job-owned network, if it exists, after disconnecting whatever still runs on it.

        Raises:
            DockerError: Ownership or network cleanup is uncertain.
        """
        result = self.call("network", "inspect", name, "--format", "{{json .}}")
        if result.returncode:
            if "not found" in result.stderr or "No such network" in result.stderr:
                return
            raise DockerError("Job network cleanup inspection failed")
        network = parse(result.stdout)
        if object_value(network.get("Labels", {})).get("factory_horde.request_sha256") != request.digest:
            raise DockerError("Refusing to remove an unrelated network")
        for identifier in object_value(network.get("Containers", {})):
            self.require("network", "disconnect", name, identifier)
        self.require("network", "rm", name)

    def prepare(self, request: Request, password: str | None = None) -> tuple[str, ...]:
        """Resolve mounts and the proxy-only network before any create intent is persisted.

        With a password the request is a full-stack task's factory, which also finds its Postgres and Redis, and PyPI
        and npm through the registry proxy, on its network.

        Raises:
            DockerError: The inference network or proxy cannot be verified yet.
            OSError: A job directory cannot be resolved.
        """
        destination = "/output" if request.kind == "factory" else "/submission,readonly"
        mounts = [
            f"type=bind,src={self.files.mount(request.input_dir)},dst=/input,readonly",
            f"type=bind,src={self.files.mount(request.output_dir)},dst={destination}",
        ]
        if request.report_dir is not None:
            mounts.append(f"type=bind,src={self.files.mount(request.report_dir)},dst=/report")
        if password is not None:
            network = self.stack_network(request)
        else:
            network = self.inference_network(request) if self.settings.factory_network else ""
        args = [
            "create",
            "--name",
            request.name,
            "--platform",
            "linux/amd64",
            "--pull",
            "never",
            "--restart",
            "no",
            "--network",
            network or "none",
            "--read-only",
            "--tmpfs",
            f"/tmp:rw,nosuid,nodev,size={self.settings.tmp_size}",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            f"{self.settings.uid}:{self.settings.gid}",
            "--memory",
            self.settings.memory,
            "--cpus",
            str(self.settings.cpus),
            "--pids-limit",
            str(self.settings.pids),
            # json-file with the job ID in every line, so the host's Alloy can ship the logs from disk.
            "--log-driver",
            "json-file",
            "--log-opt",
            "max-size=10m",
            "--log-opt",
            "max-file=3",
            "--log-opt",
            "labels=factory_horde.job_id",
            "--label",
            f"factory_horde.job_id={request.job_id}",
            "--label",
            f"factory_horde.request_sha256={request.digest}",
            "--entrypoint",
            f"/usr/local/bin/factory-horde-{request.kind}",
        ]
        for mount in mounts:
            args.extend(("--mount", mount))
        if request.kind == "judge":
            channel = f"control/runners/{request.job_id}"
            with self.files.directory(relative_parts(channel), create=True):
                pass
            self.publish_budget(request, channel)
            args.extend(("--mount", f"type=bind,src={self.files.mount(channel)},dst=/runner"))
            args.extend(("--env", f"FACTORY_HORDE_JUDGE_IMAGE={request.image}"))
        if self.settings.factory_network:
            for variable in (
                f"ANTHROPIC_BASE_URL={self.settings.inference_url}",
                f"CLAUDE_CODE_OAUTH_TOKEN={INFERENCE_TOKEN_PLACEHOLDER}",
            ):
                args.extend(("--env", variable))
        if password is not None:
            for variable in (*service_environment(password), *FACTORY_PROXY_ENVIRONMENT):
                args.extend(("--env", variable))
        return (*args, request.image)

    def publish_budget(self, request: Request, channel: str) -> None:
        """Freeze the judge's shared sandbox deadline once, leaving time for its final assessment."""
        try:
            self.files.read(f"{channel}/budget.json")
        except FileNotFoundError:
            created = timestamp(request.record["created_at"])
            reserve = min(timedelta(seconds=self.settings.judge_reserve_seconds), (request.deadline - created) / 2)
            deadline = (request.deadline - reserve).isoformat()
            budget: dict[str, object] = {"protocol_version": PROTOCOL_VERSION, "sandbox_deadline": deadline}
            self.files.write(f"{channel}/budget.json", budget, immutable=True)

    def create(self, request: Request, arguments: tuple[str, ...] | None = None) -> str:
        """Create a detached, non-restarting workload from prepared arguments.

        Each workload gets a separate proxy-only network when inference is enabled.
        """
        return self.require(*(arguments or self.prepare(request)))


@contextmanager
def docker_socket() -> Generator[socket.socket]:
    """Connect only to the local daemon already trusted by the host executor."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stream:
        stream.settimeout(5)
        stream.connect("/var/run/docker.sock")
        yield stream


def docker_api(method: str, path: str, body: dict[str, object] | None = None) -> dict[str, object]:
    """Use daemon exec records to distinguish application exits from transport failures.

    Raises:
        DockerError: Docker did not return bounded successful JSON.
    """
    with docker_socket() as stream:
        connection = http.client.HTTPConnection("localhost", timeout=5)
        connection.sock = stream
        try:
            connection.request(
                method,
                "/v1.45" + path,
                None if body is None else encode(body),
                {"Content-Type": "application/json"},
            )
            response = connection.getresponse()
            data = response.read(LIMIT + 1)
            if response.status >= 300 or len(data) > LIMIT:
                raise DockerError(f"Docker exec API failed: HTTP {response.status}")
            return parse(data)
        finally:
            connection.close()


REGISTRY_PROXY = "http://registry-proxy:3128"
# A plain index requirement: name, extras, version specifiers and markers. Options, paths and URLs never match.
REQUIREMENT = re.compile(
    r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
    r"(?:\s*\[\s*[A-Za-z0-9._-]+(?:\s*,\s*[A-Za-z0-9._-]+)*\s*\])?"
    r"(?:\s*(?:===|~=|==|!=|<=|>=|<|>)\s*[A-Za-z0-9.*+!_-]+(?:\s*,\s*(?:===|~=|==|!=|<=|>=|<|>)\s*[A-Za-z0-9.*+!_-]+)*)?"
    r"(?:\s*;\s*[A-Za-z0-9_.'\"<>=!~ ()-]+)?"
)
# Fixed image-owned helpers; `-I` keeps project modules and environment out of the interpreter.
READ_MANIFEST = (
    "import sys\n"
    "data = open(sys.argv[1], 'rb').read(65537)\n"
    "sys.exit(3) if len(data) > 65536 else sys.stdout.write(data.decode())"
)
# Captured stdout and stderr of an ordinary sandbox command, per stream.
CAPTURE_LIMIT = 16384
# A screenshot the judge may show its model; the model API rejects larger dimensions.
IMAGE_LIMIT = 2 * 1024 * 1024
IMAGE_DIMENSION_LIMIT = 8000
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# Bound on one encoded sandbox request of any kind, including its free-text observation.
REQUEST_LIMIT = 262144
# Prints one regular file without following a final symlink; exit 3 means it exceeds IMAGE_LIMIT, 4 not regular.
READ_IMAGE = (
    "import os, stat, sys\n"
    "fd = os.open(sys.argv[1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)\n"
    "stat.S_ISREG(os.fstat(fd).st_mode) or sys.exit(4)\n"
    "data = bytearray()\n"
    f"while len(data) <= {IMAGE_LIMIT} and (chunk := os.read(fd, 65536)): data += chunk\n"
    f"sys.exit(3) if len(data) > {IMAGE_LIMIT} else sys.stdout.buffer.write(data)"
)
# SIGKILL to -1 reaches every sandbox process except PID 1 (the image-owned workspace holder) and the caller.
STOP_PROCESSES = (
    "import os, signal, sys, time\n"
    "def alive():\n"
    " for pid in os.listdir('/proc'):\n"
    "  if pid.isdigit() and int(pid) not in (1, os.getpid()):\n"
    "   try:\n"
    "    if open(f'/proc/{pid}/stat').read().rsplit(')', 1)[1].split()[0] not in 'ZX': return True\n"
    "   except OSError: pass\n"
    " return False\n"
    "for _ in range(50):\n"
    " try: os.kill(-1, signal.SIGKILL)\n"
    " except ProcessLookupError: pass\n"
    " if not alive(): sys.exit(0)\n"
    " time.sleep(0.1)\n"
    "sys.exit(1)"
)
# A command that cannot start because the evaluation's sandbox time is spent; nothing was executed.
EXHAUSTED: dict[str, object] = {
    "exit_code": -1,
    "timed_out": True,
    "budget_exhausted": True,
    "stdout": "",
    "stderr": "Not executed: the sandbox time budget is exhausted",
    "stdout_truncated": False,
    "stderr_truncated": False,
    "seconds": 0,
}


def sandbox_file(value: str) -> bool:
    """Accept an absolute file path under the sandbox's writable /app or /tmp, without traversal."""
    head, _, rest = value.partition("/")[2].partition("/")
    try:
        relative_parts(rest)
    except ProtocolError:
        return False
    return value.startswith("/") and head in ("app", "tmp")


def png_dimensions(data: bytes) -> tuple[int, int] | str:
    """Read a PNG's dimensions, or explain why the bytes are not a showable screenshot.

    The chunk structure is verified without decoding pixels: an IHDR first, every chunk's CRC, at least
    one IDAT and an IEND ending the file, so truncated or damaged files are refused before a model sees them.
    """
    if (
        len(data) < 33
        or not data.startswith(PNG_SIGNATURE)
        or data[12:16] != b"IHDR"
        or data[8:12] != bytes((0, 0, 0, 13))
    ):
        return "The file is not a PNG image"
    width, height = int.from_bytes(data[16:20]), int.from_bytes(data[20:24])
    if not (1 <= width <= IMAGE_DIMENSION_LIMIT and 1 <= height <= IMAGE_DIMENSION_LIMIT):
        return f"PNG width and height must each be 1 to {IMAGE_DIMENSION_LIMIT} pixels"
    position, kinds = len(PNG_SIGNATURE), set[bytes]()
    while position + 12 <= len(data):
        length = int.from_bytes(data[position : position + 4])
        end = position + 12 + length
        if end > len(data):
            break
        kind = data[position + 4 : position + 8]
        if zlib.crc32(data[position + 4 : end - 4]) != int.from_bytes(data[end - 4 : end]):
            return "The PNG image is damaged"
        kinds.add(kind)
        position = end
        if kind == b"IEND":
            return (width, height) if position == len(data) and b"IDAT" in kinds else "The PNG image is damaged"
    return "The PNG image is damaged"


def refused(identity: str, reason: str) -> dict[str, object]:
    """An install outcome for a request the executor declined without running anything."""
    return {
        **EXHAUSTED,
        "id": identity,
        "exit_code": 1,
        "timed_out": False,
        "budget_exhausted": False,
        "stderr": reason,
    }


@dataclass(frozen=True)
class Capture:
    """One completed or stopped sandbox exec, with bounded raw streams."""

    exit_code: int
    timed_out: bool
    budget_exhausted: bool
    stdout: bytes
    stderr: bytes
    stdout_truncated: bool
    stderr_truncated: bool
    seconds: float

    def record(self, identity: str) -> dict[str, object]:
        """Represent the capture as attributed text evidence."""
        return {
            "id": identity,
            "exit_code": self.exit_code,
            "timed_out": self.timed_out,
            "budget_exhausted": self.budget_exhausted,
            "stdout": self.stdout.decode(errors="replace"),
            "stderr": self.stderr.decode(errors="replace"),
            "stdout_truncated": self.stdout_truncated,
            "stderr_truncated": self.stderr_truncated,
            "seconds": self.seconds,
        }


class ApplicationRunner:
    """Executor-owned application container and bounded command channel.

    The container has no network, except for a web application task, where it joins the application's own.
    """

    def __init__(self, executor: Executor, request: Request, ledger: dict[str, object]):
        self.executor, self.request, self.ledger = executor, request, ledger
        self.docker, self.files = executor.docker, executor.files
        self.name = request.name + "-app"
        self.channel = f"control/runners/{request.job_id}"
        self.web = WebApplication(self) if ledger.get("app_type") == WEB_APP else None

    @property
    def container(self) -> tuple[str, str]:
        """The sandbox's name and the ID it was created with."""
        return self.name, string(self.ledger.get("app_id"))

    def save(self) -> None:
        """Persist runner intent in the parent job ledger."""
        self.executor.save_ledger(self.request, self.ledger)

    def inspect(self) -> dict[str, object] | None:
        """Verify the retained application identity before using Docker evidence.

        Raises:
            DockerError: Identity or observation is uncertain.
        """
        result = self.docker.call("container", "inspect", self.name, "--format", "{{json .}}")
        if result.returncode:
            if "No such container:" in result.stderr or "No such object:" in result.stderr:
                return None
            raise DockerError("Application inspection failed")
        value = parse(result.stdout)
        config = object_value(value["Config"])
        if object_value(config["Labels"]).get("factory_horde.runner") != self.request.digest:
            raise DockerError("Application identity conflict")
        if self.ledger.get("app_id") not in (None, value["Id"]):
            raise DockerError("Application container was replaced")
        return value

    def stop(self) -> None:
        """Close startup permanently, confirm termination of all application processes and remove a web application.

        Raises:
            DockerError: Docker cannot prove termination or removal.
        """
        self.stop_sandbox()
        if self.web is not None:
            self.web.remove()

    def stop_sandbox(self) -> None:
        """Close startup permanently and require confirmed termination of the sandbox.

        Raises:
            DockerError: Docker cannot prove termination.
        """
        if "app_phase" not in self.ledger:
            return
        self.ledger["app_closed"] = True
        self.save()
        container = self.inspect()
        if container is None:
            if self.ledger.get("app_phase") != "create_rejected":
                raise DockerError("Application container missing after persisted intent")
            self.ledger["app_stopped"] = True
            self.save()
            return
        state = object_value(container["State"])
        if state["Running"] is True:
            self.docker.require("kill", "--signal", "KILL", self.name)
            container = self.inspect()
            if container is None:
                raise DockerError("Application disappeared during stop")
            state = object_value(container["State"])
        if state["Running"] is not False or state["Status"] not in (
            "exited",
            "dead",
            "created",
        ):
            raise DockerError("Application stop remains unresolved")
        self.ledger["app_stopped"] = True
        self.save()

    def start(self) -> None:
        """Create the one disposable workspace without exposing controller mounts.

        Raises:
            DockerError: An ambiguous prior start may not be replayed.
            DockerRejected: Docker definitively rejected creation; startup stays closed.
        """
        if self.ledger.get("app_closed"):
            raise DockerError("Application startup permanently closed")
        container = self.inspect()
        if container is None:
            if "app_phase" in self.ledger:
                raise DockerError("Application missing after create intent")
            submission = self.files.mount(self.request.output_dir)
            network = "none" if self.web is None else self.web.join()
            self.ledger["app_phase"] = "creating"
            self.save()
            try:
                identifier = self.create(self.executor.settings, submission, network)
            except DockerRejected:
                self.ledger.update(app_phase="create_rejected", app_closed=True)
                self.save()
                raise
            self.ledger.update(app_id=identifier, app_phase="created")
            self.save()
            container = self.inspect()
        if container is None:
            raise DockerError("Application creation not observable")
        self.detach()
        self.run(container)

    def create(self, settings: Settings, submission: str, network: str = "none") -> str:
        """Request the application container; a CLI failure is a definitive rejection."""
        return self.docker.require(
            "create",
            "--name",
            self.name,
            "--network",
            network,
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            f"{settings.uid}:{settings.gid}",
            "--memory",
            settings.memory,
            "--cpus",
            str(settings.cpus),
            "--pids-limit",
            str(settings.pids),
            "--tmpfs",
            "/tmp:rw,exec,nosuid,nodev,size=256m",
            "--tmpfs",
            f"/app:rw,exec,nosuid,nodev,size=256m,uid={settings.uid},gid={settings.gid}",
            "--mount",
            f"type=bind,src={submission},dst=/submission,readonly",
            "--workdir",
            "/app",
            # Home is a missing folder on the read-only root: what Node, Python and Chromium load from home
            # (Node's ~/.node_modules, Python's user site, Chromium's ~/.pki) can never be a project file.
            "--env",
            "HOME=/nonexistent",
            "--env",
            "PYTHONPATH=/app/.deps",
            # Browser and font caches stay out of the evaluated project copy.
            "--env",
            "XDG_CACHE_HOME=/tmp/.cache",
            "--label",
            f"factory_horde.runner={self.request.digest}",
            "--log-driver",
            "none",
            "--entrypoint",
            "/usr/local/bin/python3",
            self.request.image,
            "-I",
            "-c",
            "import shutil,time,pathlib; shutil.copytree('/submission','/app',dirs_exist_ok=True,symlinks=True); "
            "pathlib.Path('/tmp/factory-horde-ready').touch(); time.sleep(86400)",
        )

    def run(self, container: dict[str, object]) -> None:
        """Start the created workspace once and confirm its image-owned readiness marker.

        Raises:
            DockerError: Startup is ambiguous or the workspace did not become ready.
        """
        state = object_value(container["State"])
        if state["Status"] == "created" and self.ledger.get("app_phase") == "created":
            self.ledger["app_phase"] = "starting"
            self.save()
            self.docker.require("start", self.name)
        elif state["Running"] is not True:
            raise DockerError("Application stopped or startup ambiguous")
        if self.ledger.get("app_phase") == "running":
            return
        # Initialization is a fixed image-owned command; this is readiness, never application execution.
        self.docker.require(
            "exec",
            self.name,
            "/usr/local/bin/python3",
            "-I",
            "-c",
            "import pathlib,time,sys\n"
            "for _ in range(100):\n"
            " if pathlib.Path('/tmp/factory-horde-ready').is_file(): sys.exit(0)\n"
            " time.sleep(0.05)\n"
            "sys.exit(1)",
        )
        self.ledger["app_phase"] = "running"
        self.save()

    def execute(self, command: dict[str, object]) -> dict[str, object]:
        """Execute argv inside the sandbox and capture bounded streams outside it.

        Raises:
            ProtocolError: The command violates the sandbox request contract.
            DockerError: Capture or executor lifetime is interrupted.
        """
        if self.web is not None and "app" in command:
            return self.web.perform(command)
        if self.web is None and "install" in command:
            return self.install(command)
        if "view" in command:
            return self.view(command)
        # Retain args for already-frozen jobs from the earlier CLI-only judge image.
        key = "argv" if "argv" in command else "args"
        args = command.get(key)
        stdin = command.get("stdin", "")
        if (
            set(command) != {"id", key, "stdin", "observation"}
            or not isinstance(args, list)
            or any(not isinstance(a, str) or "\0" in a for a in cast(list[object], args))
            or not isinstance(stdin, str)
            or not isinstance(command["id"], str)
            or not command["id"]
            or not isinstance(command["observation"], str)
            or len(json.dumps(command).encode()) > REQUEST_LIMIT
        ):
            raise ProtocolError("Invalid application command")
        arguments = cast(list[str], args)
        if key == "args":
            arguments = ["/usr/local/bin/python3", "-I", "/app/main.py", *arguments]
        elif not arguments or not arguments[0]:
            raise ProtocolError("Empty application argv")
        return self.run_command(string(command["id"]), arguments, stdin)

    def install(self, command: dict[str, object]) -> dict[str, object]:
        """Install declared dependencies through the registry proxy with a fixed, script-free command.

        Project code never runs while the network is attached: every other sandbox process is killed
        first, pip runs isolated from `/app` and receives only validated index requirements, and npm
        skips lifecycle scripts. The sandbox returns to `--network none`, verified, before anything else runs.

        Raises:
            ProtocolError: The install request violates the contract.
            DockerError: Network attachment or detachment cannot be confirmed.
        """
        spec = command.get("install")
        if (
            set(command) != {"id", "install", "observation"}
            or not isinstance(command["id"], str)
            or not command["id"]
            or not isinstance(command["observation"], str)
            or len(json.dumps(command).encode()) > REQUEST_LIMIT
            or set(fields := object_value(spec)) != {"ecosystem", "manifest"}
        ):
            raise ProtocolError("Invalid dependency installation request")
        identity, ecosystem, manifest = string(command["id"]), string(fields["ecosystem"]), string(fields["manifest"])
        parts = relative_parts(manifest)
        if ecosystem not in ("pypi", "npm") or (ecosystem == "npm" and parts[-1] != "package.json"):
            raise ProtocolError("Unsupported dependency ecosystem or manifest")
        declared = {"install": {"ecosystem": ecosystem, "manifest": manifest}}
        if not self.executor.settings.registry_network:
            return {
                **refused(identity, "Dependency installation is not configured on this validator"),
                "install_unavailable": True,
            }
        environment = [f"{name}={REGISTRY_PROXY}" for name in ("HTTPS_PROXY", "https_proxy", "npm_config_https_proxy")]
        if ecosystem == "pypi":
            requirements = self.requirements(manifest)
            if isinstance(requirements, str):
                return {**refused(identity, requirements), **declared}
            workdir = "/"
            arguments = [
                "/usr/local/bin/python3",
                "-I",
                "-m",
                "pip",
                "--isolated",
                "install",
                "--only-binary",
                ":all:",
                "--no-input",
                "--disable-pip-version-check",
                "--no-cache-dir",
                "--proxy",
                REGISTRY_PROXY,
                "--target",
                "/app/.deps",
                "--report",
                "/app/.deps-report.json",
                *requirements,
            ]
        else:
            workdir = "/".join(("/app", *parts[:-1]))
            # Project .npmrc files are still read; pin the one setting that names an executable npm runs.
            arguments = [
                "/usr/local/bin/npm",
                "install",
                "--ignore-scripts",
                "--no-audit",
                "--no-fund",
                "--git=/bin/false",
            ]
            environment += ["npm_config_cache=/tmp/npm-cache", "npm_config_update_notifier=false"]
        if self.docker.call("exec", self.name, "/usr/local/bin/python3", "-I", "-c", STOP_PROCESSES).returncode:
            return {**refused(identity, "Sandbox processes could not be stopped before installation"), **declared}
        network = self.docker.registry_network(self.request)
        self.ledger["app_network"] = "attaching"
        self.save()
        self.docker.require("network", "disconnect", "none", self.name)
        self.docker.require("network", "connect", network, self.name)
        self.ledger["app_network"] = "attached"
        self.save()
        try:
            outcome = self.run_command(identity, arguments, "", environment, workdir)
        finally:
            self.detach()
        return {**outcome, **declared}

    def view(self, command: dict[str, object]) -> dict[str, object]:
        """Copy one PNG screenshot out of the sandbox through a fixed exec for the judge's model to see.

        Docker's archive API cannot read the sandbox's tmpfs mounts, so an image-owned helper prints the
        file. The executor checks the PNG's size and chunk structure; it never decodes image data.

        Raises:
            ProtocolError: The view request violates the contract.
            DockerError: Capture or executor lifetime is interrupted.
        """
        if (
            set(command) != {"id", "view", "observation"}
            or not isinstance(command["id"], str)
            or not command["id"]
            or not isinstance(command["observation"], str)
            or len(json.dumps(command).encode()) > REQUEST_LIMIT
            or set(fields := object_value(command["view"])) != {"path"}
            or not sandbox_file(path := string(fields["path"]))
        ):
            raise ProtocolError("Invalid view request")
        identity, declared = string(command["id"]), {"view": {"path": path}}
        captured = self.capture(
            ["/usr/local/bin/python3", "-I", "-c", READ_IMAGE, path], "", stdout_limit=IMAGE_LIMIT + 1
        )
        if captured is None:
            return {**EXHAUSTED, "id": identity, **declared}
        # The image bytes travel by digest, never as text evidence.
        outcome = {**replace(captured, stdout=b"", stdout_truncated=False).record(identity), **declared}
        if captured.timed_out:
            return outcome
        if captured.exit_code:
            reason = {3: f"The file exceeds {IMAGE_LIMIT} bytes", 4: "The path is not a regular file"}
            return {**outcome, "stderr": reason.get(captured.exit_code, outcome["stderr"])}
        dimensions = png_dimensions(captured.stdout)
        if isinstance(dimensions, str):
            return {**outcome, "exit_code": 1, "stderr": dimensions}
        digest = hashlib.sha256(captured.stdout).hexdigest()
        self.files.write_bytes(f"{self.channel}/images/{digest}.png", captured.stdout, immutable=True)
        image = {
            "sha256": digest,
            "bytes": len(captured.stdout),
            "width": dimensions[0],
            "height": dimensions[1],
            "media_type": "image/png",
        }
        return {**outcome, "image": image}

    def requirements(self, manifest: str) -> list[str] | str:
        """Read a requirements file through a fixed exec and return its requirements, or why it is refused."""
        result = self.docker.call(
            "exec", self.name, "/usr/local/bin/python3", "-I", "-c", READ_MANIFEST, "/app/" + manifest
        )
        if result.returncode:
            return "Requirements file is missing, unreadable, not UTF-8 or larger than 64 KiB"
        accepted: list[str] = []
        for number, line in enumerate(result.stdout.splitlines(), 1):
            requirement = re.sub(r"(?:^|\s)#.*", "", line).strip()
            if not requirement:
                continue
            if REQUIREMENT.fullmatch(requirement) is None:
                return (
                    f"Line {number} of the requirements file is not a plain package requirement; "
                    "options, paths, URLs and includes are not installed"
                )
            accepted.append(requirement)
        return accepted or "Requirements file declares no packages"

    def detach(self) -> None:
        """Return the sandbox to `--network none` and confirm it before any further command.

        Raises:
            DockerError: Docker cannot confirm that the sandbox has no network.
        """
        if self.ledger.get("app_network") not in ("attaching", "attached"):
            return
        container = self.inspect()
        if container is None:
            raise DockerError("Application missing while detaching its network")
        networks = object_value(object_value(container["NetworkSettings"])["Networks"])
        for name in networks:
            if name != "none":
                self.docker.require("network", "disconnect", name, self.name)
        if "none" not in networks:
            self.docker.require("network", "connect", "none", self.name)
        container = self.inspect()
        if container is None or set(object_value(object_value(container["NetworkSettings"])["Networks"])) != {"none"}:
            raise DockerError("Application network isolation could not be restored")
        self.ledger["app_network"] = "detached"
        self.save()

    def run_command(
        self,
        identity: str,
        arguments: list[str],
        stdin: str,
        environment: list[str] | None = None,
        workdir: str | None = None,
    ) -> dict[str, object]:
        """Run one exec within the shared sandbox budget and record its bounded text streams.

        Raises:
            DockerError: Capture or executor lifetime is interrupted.
        """
        captured = self.capture(arguments, stdin, environment, workdir)
        return {**EXHAUSTED, "id": identity} if captured is None else captured.record(identity)

    def capture(
        self,
        arguments: list[str],
        stdin: str,
        environment: list[str] | None = None,
        workdir: str | None = None,
        stdout_limit: int = CAPTURE_LIMIT,
        container: tuple[str, str] | None = None,
    ) -> Capture | None:
        """Run one exec within the shared sandbox budget and capture bounded streams outside it.

        Runs in the sandbox unless another container of this job is given by name and ID. Returns None without
        executing anything when the budget is already spent.

        Raises:
            DockerError: Capture or executor lifetime is interrupted.
        """
        started = time.monotonic()
        limit = self.sandbox_seconds()
        if limit <= 0:
            return None
        name, identifier = container or self.container
        created = docker_api(
            "POST",
            f"/containers/{name}/exec",
            {
                "AttachStdin": True,
                "AttachStdout": True,
                "AttachStderr": True,
                "Tty": False,
                "Cmd": arguments,
                **({"Env": environment} if environment else {}),
                **({"WorkingDir": workdir} if workdir else {}),
            },
        )
        exec_id = string(created["Id"])
        if re.fullmatch(r"[a-f0-9]{64}", exec_id) is None:
            raise DockerError("Invalid Docker exec identity")
        self.ledger["app_exec_id"] = exec_id
        self.save()
        streams = {1: bytearray(), 2: bytearray()}
        truncated = {1: False, 2: False}
        timed_out = budget_exhausted = False
        parent_checked = time.monotonic()
        with docker_socket() as stream:
            body = b'{"Detach":false,"Tty":false}'
            headers = (
                f"POST /v1.45/exec/{exec_id}/start HTTP/1.1\r\nHost: localhost\r\n"
                f"Connection: Upgrade\r\nUpgrade: tcp\r\nContent-Type: application/json\r\n"
                f"Content-Length: {len(body)}\r\n\r\n"
            ).encode()
            stream.sendall(headers + body)
            response = bytearray()
            while not response.endswith(b"\r\n\r\n"):
                byte = stream.recv(1)
                if not byte or len(response) >= 16384:
                    raise DockerError("Docker exec upgrade response unavailable")
                response.extend(byte)
            if not response.startswith(b"HTTP/1.1 101 "):
                raise DockerError("Docker rejected application exec stream")
            stream.setblocking(False)
            pending = memoryview(stdin.encode())
            frame_header = bytearray()
            remaining, channel = 0, 0
            with selectors.DefaultSelector() as selector:
                selector.register(
                    stream,
                    selectors.EVENT_READ | (selectors.EVENT_WRITE if pending else 0),
                )
                if not pending:
                    stream.shutdown(socket.SHUT_WR)
                finished = False
                while not finished:
                    if self.executor.shutdown.is_set():
                        raise DockerError("Executor interrupted application capture")
                    if time.monotonic() - parent_checked >= 2:
                        self.check_judge()
                        parent_checked = time.monotonic()
                    budget_exhausted = time.monotonic() - started >= limit
                    if budget_exhausted or self.executor.cancelled(self.request):
                        timed_out = True
                        if container is None:
                            self.stop()
                        else:
                            # The caller stops the job once this exec is accounted for.
                            self.docker.require("kill", "--signal", "KILL", name)
                        break
                    for _, events in selector.select(0.1):
                        if events & selectors.EVENT_WRITE:
                            try:
                                pending = pending[stream.send(pending) :]
                            except BrokenPipeError:
                                pending = pending[len(pending) :]
                            if not pending:
                                selector.modify(stream, selectors.EVENT_READ)
                                try:
                                    stream.shutdown(socket.SHUT_WR)
                                except OSError:
                                    pass
                        if not events & selectors.EVENT_READ:
                            continue
                        chunk = stream.recv(8192)
                        if not chunk:
                            finished = True
                            break
                        while chunk:
                            if remaining == 0:
                                size = min(8 - len(frame_header), len(chunk))
                                frame_header.extend(chunk[:size])
                                chunk = chunk[size:]
                                if len(frame_header) != 8:
                                    continue
                                channel = frame_header[0]
                                remaining = int.from_bytes(frame_header[4:8], "big")
                                if channel not in streams or bytes(frame_header[1:4]) != b"\0\0\0":
                                    raise DockerError("Invalid Docker output frame")
                                frame_header.clear()
                            size = min(remaining, len(chunk))
                            capacity = (stdout_limit if channel == 1 else CAPTURE_LIMIT) - len(streams[channel])
                            streams[channel].extend(chunk[: min(size, capacity)])
                            truncated[channel] |= size > capacity
                            remaining -= size
                            chunk = chunk[size:]
                if not timed_out and (remaining or frame_header):
                    raise DockerError("Docker capture ended within an output frame")
        inspected = docker_api("GET", f"/exec/{exec_id}/json")
        if inspected.get("Running") is not False or inspected.get("ContainerID") != identifier:
            raise DockerError("Application execution completion is unconfirmed")
        exit_code = integer(inspected["ExitCode"])
        duration = time.monotonic() - started
        self.executor.metrics.observe("application", "timeout" if timed_out else "ok", duration)
        return Capture(
            exit_code,
            timed_out,
            budget_exhausted,
            bytes(streams[1]),
            bytes(streams[2]),
            truncated[1],
            truncated[2],
            duration,
        )

    def check_judge(self) -> None:
        """Require a running judge, and keep readiness informed while work for it takes long.

        Raises:
            DockerError: The judge stopped, so the application is stopped too.
        """
        parent = self.docker.inspect(self.request)
        if parent is None or object_value(parent["State"])["Running"] is not True:
            self.stop()
            raise DockerError("Judge stopped during application check")
        self.executor.observe(self.request, self.ledger, parent)
        if self.web is not None:
            self.web.watch()

    def sandbox_seconds(self) -> float:
        """What is left of the shared sandbox budget; negative once it is spent."""
        return (self.sandbox_deadline() - datetime.now(UTC)).total_seconds()

    def sandbox_deadline(self) -> datetime:
        """Use the frozen budget when present; older jobs keep the previous deadline margin.

        Raises:
            ProtocolError: The budget record is malformed.
        """
        latest = self.request.deadline - timedelta(seconds=5)
        try:
            budget = self.files.read(f"{self.channel}/budget.json")
        except FileNotFoundError:
            return latest
        if set(budget) != {"protocol_version", "sandbox_deadline"}:
            raise ProtocolError("Invalid sandbox budget")
        return min(timestamp(budget["sandbox_deadline"]), latest)

    def tick(self) -> None:
        """Consume immutable commands without an action-count limit, never replay an ambiguous invocation.

        Raises:
            ProtocolError: A command changed after execution.
            DockerError: A running web application cannot be observed.
        """
        if self.web is not None:
            self.web.watch()
        for index in count(1):
            path = f"{self.channel}/{index}"
            try:
                command = self.files.read(path + ".request.json")
            except FileNotFoundError:
                return
            retained = f"control/executor/{self.request.job_id}.check-{index}.json"
            outcome: dict[str, object]
            try:
                outcome = self.files.read(retained)
            except FileNotFoundError:
                if self.ledger.get("app_command") == index:
                    self.stop()
                    outcome = {"failure": "Interrupted command; execution cannot be replayed"}
                else:
                    try:
                        self.start()
                        self.ledger["app_command"] = index
                        self.save()
                        outcome = self.execute(command)
                    except (
                        OSError,
                        ValueError,
                        DockerError,
                        subprocess.SubprocessError,
                        http.client.HTTPException,
                    ) as error:
                        self.stop()
                        outcome = {"failure": str(error)[:512]}
                        event = {"event": "application_check_failed", "level": "error", "job_id": self.request.job_id}
                        print(json.dumps({**event, "reason": outcome["failure"]}), flush=True)
                outcome = {"command": command, "result": outcome}
                self.files.write(retained, outcome, immutable=True)
            if outcome["command"] != command:
                raise ProtocolError("Application command changed after execution")
            self.files.write(path + ".response.json", outcome, immutable=True)
            if "failure" in object_value(outcome["result"]):
                return


# Runs in the rootless builder: `$1` seconds, `$2` registry proxy, `$3` folder and file name, `$4` image tag.
# RUN steps do not get Docker's embedded DNS, so the proxy is named by address; they receive these proxy
# arguments without declaring them. Uncompressed layers make the archive as large as the image will be once loaded.
BUILD = """timeout -k 5 "$1" buildctl build --progress plain --frontend dockerfile.v0 \\
  --local "context=$HOME/$3" --local "dockerfile=$HOME/$3" --opt platform=linux/amd64 \\
  --opt "build-arg:HTTP_PROXY=$2" --opt "build-arg:HTTPS_PROXY=$2" --opt build-arg:NO_PROXY=localhost,127.0.0.1 \\
  --output "type=docker,compression=uncompressed,force-compression=true,name=$4,dest=$HOME/$3.tar" \\
  >"$HOME/$3.log" 2>&1
code=$?
tail -c 12000 "$HOME/$3.log"
exit $code"""
# A fixed build through the same path as the project's. Whether Docker Hub (with its pull quota), PyPI and npm
# answer it decides if a failed build is the project's fault; any answer but an overload or server error counts.
REGISTRY_PROBE = """FROM docker.io/library/python:3.14-alpine
RUN python <<PROBE
import urllib.error, urllib.request
for url in ("https://pypi.org/simple/pip/", "https://files.pythonhosted.org/", "https://registry.npmjs.org/is-number"):
    try:
        urllib.request.urlopen(url, timeout=15).read(1)
    except urllib.error.HTTPError as error:
        if error.code == 429 or error.code >= 500:
            raise
PROBE
"""
REGISTRY_PROBE_SECONDS = 90
BUILDER_READY = "for _ in $(seq 60); do buildctl debug workers >/dev/null 2>&1 && exit 0; sleep 0.5; done; exit 1"
POSTGRES_READY = "for _ in $(seq 120); do pg_isready -q -h 127.0.0.1 -U app -d app && exit 0; sleep 0.5; done; exit 1"
REDIS_READY = 'for _ in $(seq 60); do [ "$(redis-cli ping)" = PONG ] && exit 0; sleep 0.5; done; exit 1'
# How long a full-stack factory's services may take to answer, which is longer than either readiness script waits.
SERVICES_READY_SECONDS = 90


def service_environment(password: str) -> tuple[str, str]:
    """Where a full-stack project finds its Postgres and Redis (spec/full-stack-app.md), with this job's password."""
    return f"DATABASE_URL=postgresql://app:{password}@db:5432/app", "REDIS_URL=redis://cache:6379"


# Runs in the judge's sandbox, so that the application is reached at http://localhost/ as a developer reaches it:
# browsers allow some features only on localhost or HTTPS, and applications often refuse unknown host names.
# A second copy cannot bind the port and ends.
FORWARD_LOCALHOST = """import asyncio
async def pump(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except OSError:
        pass
    finally:
        writer.close()
async def serve(reader, writer):
    try:
        upstream_reader, upstream_writer = await asyncio.open_connection('app', 80)
    except OSError:
        writer.close()
        return
    await asyncio.gather(pump(reader, upstream_writer), pump(upstream_reader, writer))
async def main():
    server = await asyncio.start_server(serve, '127.0.0.1', 80)
    await server.serve_forever()
asyncio.run(main())"""
# Prints the first HTML answer below status 500 and exits 0, or the last other answer and exits 1.
# The alarm bounds a whole request: a socket's timeout starts again with every byte that a slow application sends.
AWAIT_HTML = """import http.client, signal, sys, time, urllib.error, urllib.request
def expire(number, frame):
    raise TimeoutError('no complete answer within 10 seconds')
signal.signal(signal.SIGALRM, expire)
end = time.monotonic() + float(sys.argv[1])
last = 'no HTTP answer'
while True:
    browser = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())
    try:
        signal.alarm(10)
        answer = browser.open('http://localhost/')
    except urllib.error.HTTPError as error:
        answer = error
    except (OSError, ValueError, http.client.HTTPException) as error:
        answer, last = None, f'GET / failed: {error}'
    signal.alarm(0)
    if answer is not None:
        kind = answer.headers.get_content_type()
        last = f'GET / answered with status {answer.status} and content type {kind}'
        if answer.status < 500 and kind == 'text/html':
            print(last)
            sys.exit(0)
    if time.monotonic() >= end:
        print(last)
        sys.exit(1)
    time.sleep(0.5)"""


class BudgetSpentError(Exception):
    """The evaluation's sandbox time ended while the executor prepared the web application."""


class Stack:
    """Containers that serve one job, all with one label, so removal after an executor restart needs no record."""

    def __init__(self, docker: Docker, settings: Settings, request: Request):
        self.docker, self.settings, self.request = docker, settings, request
        self.label = f"factory_horde.stack={request.digest}"

    def create(self, part: str, image: str, *options: str, command: Sequence[str] = ()) -> tuple[str, str]:
        """Create one labelled container of the stack; returns its name and ID.

        Raises:
            DockerRejected: Docker refused the container.
        """
        name = f"{self.request.name}-{part}"
        identifier = self.docker.require(
            "create",
            "--name",
            name,
            "--label",
            self.label,
            "--pull",
            "never",
            "--restart",
            "no",
            "--cpus",
            str(self.settings.cpus),
            "--pids-limit",
            str(self.settings.pids),
            "--log-driver",
            "json-file",
            "--log-opt",
            "max-size=10m",
            *options,
            image,
            *command,
        )
        return name, identifier

    def start_data(self, network: str, password: str) -> tuple[tuple[str, str], tuple[str, str]]:
        """Start an empty Postgres and Redis where spec/full-stack-app.md puts them; returns their names and IDs.

        Raises:
            DockerError: Docker refused a service.
        """
        locked = ("--network", network, "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges")
        postgres = self.create(
            "db",
            POSTGRES_IMAGE,
            *locked,
            "--network-alias",
            "db",
            "--user",
            "postgres",
            "--memory",
            "768m",
            # 70 is the Alpine image's postgres user; the data disappears with the container.
            "--tmpfs",
            "/var/lib/postgresql:rw,nosuid,nodev,size=512m,uid=70,gid=70,mode=0700",
            "--tmpfs",
            "/var/run/postgresql:rw,nosuid,nodev,size=1m,uid=70,gid=70",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,size=16m",
            "--env",
            "POSTGRES_USER=app",
            "--env",
            "POSTGRES_DB=app",
            "--env",
            f"POSTGRES_PASSWORD={password}",
        )
        redis = self.create(
            "cache",
            REDIS_IMAGE,
            *locked,
            "--network-alias",
            "cache",
            "--user",
            "redis",
            "--memory",
            "256m",
            # Instead of the image's volume: the application may tell Redis to write files, and nothing limits those.
            "--tmpfs",
            "/data:rw,nosuid,nodev,size=16m",
            command=("redis-server", "--save", "", "--appendonly", "no", "--maxmemory", "128mb"),
        )
        for name, _ in (postgres, redis):
            self.docker.require("start", name)
        return postgres, redis

    def discard(self, name: str) -> None:
        """Remove one container of the stack with its volumes, if it exists.

        Raises:
            DockerError: Docker could not remove it.
        """
        removed = self.docker.call("rm", "--force", "--volumes", name, timeout=120)
        if removed.returncode and "No such container" not in removed.stderr:
            raise DockerError("A container of the job could not be removed")

    def remove_containers(self) -> None:
        """Remove every container of the stack with its volumes, and confirm that none is left.

        Raises:
            DockerError: Docker cannot confirm that nothing is left.
        """
        listing = ("ps", "--all", "--quiet", "--filter", f"label={self.label}")
        if containers := self.docker.require(*listing).split():
            self.docker.require("rm", "--force", "--volumes", *containers, timeout=120)
        if self.docker.require(*listing):
            raise DockerError("Containers of the job remain after removal")


class FactoryServices(Stack):
    """The Postgres and Redis of a full-stack task's factory, on its network, as a customer's factory gets them."""

    def __init__(self, executor: Executor, request: Request, ledger: dict[str, object]):
        super().__init__(executor.docker, executor.settings, request)
        self.ledger = ledger

    def start(self) -> None:
        """Start both empty and wait until they answer, before the factory starts.

        Raises:
            DockerError: A service or the network did not start.
            subprocess.TimeoutExpired: A service did not answer in time.
        """
        # Nothing of the factory has run yet, so whatever an interrupted start left is replaced.
        self.remove_containers()
        network = self.docker.stack_network(self.request)
        postgres, redis = self.start_data(network, string(self.ledger["web_password"]))
        for (name, _), script, what in ((postgres, POSTGRES_READY, "Postgres"), (redis, REDIS_READY, "Redis")):
            if self.docker.call("exec", name, "sh", "-c", script, timeout=SERVICES_READY_SECONDS).returncode:
                raise DockerError(f"{what} did not become ready for the factory")

    def remove(self) -> None:
        """Remove both with their data and a network of their own, and confirm it.

        Raises:
            DockerError: Docker cannot confirm that nothing is left.
        """
        self.remove_containers()
        # With inference the factory's network is its inference network, which the job's release removes.
        self.docker.remove_network(self.request, self.request.name + "-stack")


class WebApplication(Stack):
    """One judge's built web application with its own Postgres and Redis, on a network without any exit.

    Every container carries one label, so removal after an executor restart needs no other record. What is the
    project's fault is returned as evidence for the judge; what is this host's fault raises DockerError.
    """

    def __init__(self, runner: ApplicationRunner):
        super().__init__(runner.docker, runner.executor.settings, runner.request)
        self.runner, self.ledger, self.files = runner, runner.ledger, runner.files
        self.metrics = runner.executor.metrics
        self.network = self.request.name + "-stack"
        self.build_network = self.request.name + "-registry"
        self.web = self.request.name + "-web"
        self.image = f"factory-horde-build:{self.request.job_id}"
        self.workspace = f"control/builds/{self.request.job_id}"

    def join(self) -> str:
        """Create or verify the network shared by the application, its services and the judge's sandbox.

        Raises:
            DockerError: The network identity cannot be verified.
        """
        self.docker.internal_network(self.request, self.network)
        return self.network

    def perform(self, command: dict[str, object]) -> dict[str, object]:
        """Start or restart the application, or read its log.

        A restart runs a fresh container from the same image; only what is in Postgres and Redis remains.

        Raises:
            ProtocolError: The request violates the contract or does not fit the application's state.
            DockerError: This host could not build, serve or observe the application.
        """
        action, state = command.get("app"), self.ledger.get("web_state")
        if (
            set(command) != {"id", "app", "observation"}
            or not isinstance(command["id"], str)
            or not command["id"]
            or not isinstance(command["observation"], str)
            or len(json.dumps(command).encode()) > REQUEST_LIMIT
            or action not in ("start", "restart", "logs")
            or (state is None) != (action == "start")
            or state == "build_failed"
        ):
            raise ProtocolError("Invalid web application request")
        started = time.monotonic()
        try:
            if action == "logs":
                stdout, stderr = self.logs(CAPTURE_LIMIT)
                return self.outcome(command, 0, stdout, started, stderr + (self.overwrote() or ""))
            if action == "start":
                failure = self.build()
                if failure is not None:
                    self.ledger["web_state"] = "build_failed"
                    self.runner.save()
                    return self.outcome(command, 1, failure, started)
                self.serve_data()
            answered, answer = self.serve()
            return self.outcome(command, 0 if answered else 1, answer, started)
        except BudgetSpentError:
            self.runner.stop()
            return {**EXHAUSTED, "id": command["id"], "app": {"action": action, "state": "unknown"}}

    def outcome(
        self, command: dict[str, object], code: int, stdout: str, started: float, stderr: str = ""
    ) -> dict[str, object]:
        """Report an action like a command's capture, with the state that the judge's controller decides on."""
        output, errors = stdout.encode()[-CAPTURE_LIMIT:], stderr.encode()[-CAPTURE_LIMIT:]
        truncated = len(output) < len(stdout.encode()), len(errors) < len(stderr.encode())
        capture = Capture(code, False, False, output, errors, *truncated, time.monotonic() - started)
        app = {"action": command["app"], "state": self.ledger["web_state"]}
        return {**capture.record(string(command["id"])), "app": app}

    def run(self, container: tuple[str, str], *arguments: str) -> Capture:
        """Run one fixed command in the named container (name and ID) within the shared sandbox budget.

        Raises:
            BudgetSpentError: The budget ended first.
            DockerError: Capture or executor lifetime is interrupted.
        """
        captured = self.runner.capture(list(arguments), "", container=container)
        if captured is None or captured.timed_out:
            raise BudgetSpentError
        return captured

    def transfer(self, *arguments: str, stdin: IO[bytes] | None = None) -> None:
        """Copy or load files through Docker within the shared sandbox budget.

        Raises:
            BudgetSpentError: The budget ended first.
            DockerError: Docker refused or was interrupted.
            subprocess.TimeoutExpired: This host is too slow.
        """
        timeout = min(TRANSFER_SECONDS, self.runner.sandbox_seconds())
        try:
            self.docker.require(*arguments, timeout=timeout, stdin=stdin)
        except subprocess.TimeoutExpired as error:
            if timeout < TRANSFER_SECONDS:
                raise BudgetSpentError from error
            raise

    def watch(self) -> None:
        """Stop the builder or the application once it has written more than it may to this host's disk.

        Docker limits this only with a storage quota on the host. What a container has written bounds what it
        occupies, and is read at once for its volumes too, however many files there are and whoever may open them.

        Raises:
            DockerError: The container cannot be observed.
        """
        name = self.ledger.get("web_writer")
        if not isinstance(name, str) or self.written(name) <= self.settings.disk_write_limit:
            return
        # A refusal means that it just ended by itself; otherwise the next look, seconds later, tries again.
        if not self.docker.call("kill", "--signal", "KILL", name).returncode:
            self.ledger.update(web_writer=None, web_overwrote=True)
            self.runner.save()

    def written(self, name: str) -> int:
        """The bytes a running container has written to disk, or 0 where this host does not account for them."""
        facts = docker_api("GET", f"/containers/{name}/stats?stream=false&one-shot=true")
        counters = cast(list[object], object_value(facts["blkio_stats"]).get("io_service_bytes_recursive") or [])
        entries = [object_value(counter) for counter in counters]
        # One write counts again on every device below the first, such as LVM's or an encrypted one's.
        return max((integer(entry["value"]) for entry in entries if entry["op"] in ("write", "Write")), default=0)

    def overwrote(self) -> str | None:
        """Why the container that `watch` stopped is gone, if it stopped one."""
        if self.ledger.get("web_overwrote") is not True:
            return None
        return f"Stopped for writing more than {self.settings.disk_write_limit / 1024**3:g} GiB to disk"

    def ready(self, container: tuple[str, str], script: str, what: str) -> None:
        """Wait for a container that is this host's responsibility.

        Raises:
            BudgetSpentError: The budget ended first.
            DockerError: The container did not become ready.
        """
        ended: DockerError | None = None
        try:
            if not self.run(container, "sh", "-c", script).exit_code:
                return
        except DockerError as error:
            ended = error
        # The container's own words name the cause, such as user namespaces that the host forbids to the builder.
        log = self.docker.call("logs", "--tail", "5", container[0])
        raise DockerError(f"{what} did not become ready: {(log.stdout + log.stderr).strip()[-400:]}") from ended

    def build(self) -> str | None:
        """Build the project's Dockerfile and load the image; returns why the project is at fault, if it is.

        Raises:
            BudgetSpentError: The budget ended first.
            DockerError: The builder, the registries or the image transfer failed on this host's side.
        """
        if not self.settings.registry_network:
            raise DockerError("Web application builds need EXECUTOR_REGISTRY_NETWORK")
        project = Path(self.files.mount(self.request.output_dir))
        if not (project / "Dockerfile").is_file():
            return "The project has no Dockerfile in its root"
        started = time.monotonic()
        with self.files.directory(relative_parts(self.workspace), create=True):
            pass
        self.docker.registry_network(self.request)
        proxy = f"http://{self.docker.only_address(self.build_network)}:3128"
        builder = self.create_builder(proxy)
        self.docker.require("start", builder[0])
        self.ledger["web_writer"] = builder[0]
        self.runner.save()
        self.ready(builder, BUILDER_READY, "The image builder")
        failure = self.build_in(builder, project, proxy)
        if self.overwrote() is None and not self.written(builder[0]):
            event = {"event": "disk_writes_not_accounted", "level": "error", "job_id": self.request.job_id}
            print(json.dumps(event), flush=True)
        self.ledger["web_writer"] = None
        self.runner.save()
        # Nothing of the project runs on the proxy's network any more once the builder is gone.
        self.docker.require("rm", "--force", "--volumes", builder[0], timeout=120)
        self.docker.remove_network(self.request, self.build_network)
        shutil.rmtree(self.files.mount(self.workspace))
        self.metrics.observe("build", "ok" if failure is None else "error", time.monotonic() - started)
        return failure

    def create_builder(self, proxy: str) -> tuple[str, str]:
        """Create the rootless image builder under a user that owns nothing on this host; returns its name and ID.

        Raises:
            DockerRejected: Docker refused the container.
        """
        workspace = Path(self.files.mount(self.workspace))
        seccomp = parse(SECCOMP.read_bytes())
        allowed = {"names": BUILDER_SYSCALLS, "action": "SCMP_ACT_ALLOW"}
        seccomp["syscalls"] = [*cast(list[object], seccomp["syscalls"]), allowed]
        (workspace / "seccomp.json").write_text(json.dumps(seccomp))
        environment = {
            "HOME": BUILDER_HOME,
            "USER": "builder",
            "TMPDIR": f"{BUILDER_HOME}/tmp",
            "XDG_RUNTIME_DIR": f"{BUILDER_HOME}/run",
            "BUILDKIT_HOST": f"unix://{BUILDER_HOME}/run/buildkit/buildkitd.sock",
            "HTTP_PROXY": proxy,
            "HTTPS_PROXY": proxy,
        }
        builder = self.create(
            "builder",
            BUILDKIT_IMAGE,
            "--network",
            self.build_network,
            "--memory",
            self.settings.memory,
            "--user",
            f"{BUILDER_UID}:{BUILDER_UID}",
            # Rootless BuildKit makes its own user namespaces and mounts; this replaces --privileged. It may only
            # switch to its subordinate users.
            "--cap-drop",
            "ALL",
            "--cap-add=SETUID",
            "--cap-add=SETGID",
            "--security-opt",
            f"seccomp={workspace / 'seccomp.json'}",
            # Docker ignores the profile on hosts without AppArmor and refuses to start the builder when it is not
            # loaded.
            "--security-opt",
            f"apparmor={builder_profile()}",
            "--security-opt",
            "systempaths=unconfined",
            # Not on the container's own overlay file system, where BuildKit could not use overlays itself.
            "--volume",
            f"{BUILDER_HOME}/.local/share/buildkit",
            *(option for name, value in environment.items() for option in ("--env", f"{name}={value}")),
        )
        archive_builder_home(workspace / "home.tar", self.settings.docker_hub_user, self.settings.docker_hub_token)
        with (workspace / "home.tar").open("rb") as archive:
            self.transfer("cp", "-", f"{builder[0]}:/", stdin=archive)
        (workspace / "home.tar").unlink()
        return builder

    def build_in(self, builder: tuple[str, str], project: Path, proxy: str) -> str | None:
        """Copy the project into the builder, build it and load the image; returns why the project is at fault.

        Raises:
            BudgetSpentError: The budget ended first.
            DockerError: The registries or the image transfer failed.
        """
        name = builder[0]
        workspace = Path(self.files.mount(self.workspace))
        archive_project(project, workspace / "project.tar")
        with (workspace / "project.tar").open("rb") as archive:
            self.transfer("cp", "-", f"{name}:{BUILDER_HOME}", stdin=archive)
        for last in (False, True):
            built = self.run(
                builder, "sh", "-c", BUILD, "sh", str(self.settings.build_seconds), proxy, "project", self.image
            )
            if (stopped := self.overwrote()) is not None:
                return f"The build failed\n{stopped}"
            log = self.docker.call("exec", name, "tail", "-c", str(LIMIT // 2), f"{BUILDER_HOME}/project.log")
            self.files.write_bytes(f"{self.runner.channel}/build.log", log.stdout.encode())
            if not built.exit_code:
                break
            late = built.seconds >= self.settings.build_seconds
            # A connection that a registry dropped must not cost the project its score. What succeeded is cached.
            if late or last:
                self.probe_registries(builder, proxy)
                reason = f"did not finish within {self.settings.build_seconds} seconds" if late else "failed"
                return f"The build {reason}\n{built.stdout.decode(errors='replace')}"
        size = self.run(builder, "stat", "-c", "%s", f"{BUILDER_HOME}/project.tar")
        if size.exit_code or int(size.stdout) > self.settings.built_image_limit:
            return f"The built image is larger than {self.settings.built_image_limit / 1024**3:g} GiB"
        self.transfer("cp", f"{name}:{BUILDER_HOME}/project.tar", str(workspace / "image.tar"))
        self.runner.check_judge()
        self.transfer("load", "--input", str(workspace / "image.tar"))
        self.runner.check_judge()
        return None

    def probe_registries(self, builder: tuple[str, str], proxy: str) -> None:
        """Clear this host of a failed build: a fixed build must reach every registry on the same path.

        Raises:
            BudgetSpentError: The budget ended first.
            DockerError: The registries do not answer the builder.
        """
        write = 'mkdir "$HOME/probe" && printf %s "$1" >"$HOME/probe/Dockerfile"'
        self.run(builder, "sh", "-c", write, "sh", REGISTRY_PROBE)
        arguments = (str(REGISTRY_PROBE_SECONDS), proxy, "probe", "factory-horde-probe")
        probed = self.run(builder, "sh", "-c", BUILD, "sh", *arguments)
        if probed.exit_code:
            detail = probed.stdout.decode(errors="replace")[-300:]
            raise DockerError(f"The package registries did not answer the image builder: {detail}")

    def serve_data(self) -> None:
        """Start an empty Postgres and Redis; only this job's application receives the password.

        Raises:
            BudgetSpentError: The budget ended first.
            DockerError: A service did not start.
        """
        self.ledger["web_password"] = secrets.token_hex(16)
        self.runner.save()
        postgres, redis = self.start_data(self.network, string(self.ledger["web_password"]))
        self.ready(postgres, POSTGRES_READY, "Postgres")
        self.ready(redis, REDIS_READY, "Redis")

    def serve(self) -> tuple[bool, str]:
        """Run a fresh application container until it answers on port 80; returns whether it did, and what happened.

        Raises:
            BudgetSpentError: The budget ended first.
            DockerError: This host could not run the container.
        """
        started = time.monotonic()
        failure = self.launch()
        answered, report = self.await_html() if failure is None else (False, failure)
        self.ledger["web_state"] = "running" if answered else "not_answering"
        self.runner.save()
        self.metrics.observe("app_start", "ok" if answered else "error", time.monotonic() - started)
        if not answered:
            stdout, stderr = self.logs(CAPTURE_LIMIT // 4)
            report += f"\n--- application stdout\n{stdout}\n--- application stderr\n{stderr}"
        return answered, report

    def launch(self) -> str | None:
        """Replace the application's container with a fresh one; returns why the image cannot run, if it cannot.

        Raises:
            DockerRejected: This host cannot run a container with these options, whatever its image.
        """
        self.ledger.update(web_writer=None, web_overwrote=False)
        self.runner.save()
        options = (
            "--network",
            self.network,
            "--memory",
            self.settings.memory,
            "--security-opt",
            "no-new-privileges",
            "--security-opt",
            f"seccomp={SECCOMP}",
            "--cap-drop",
            "ALL",
            # What common images need to prepare their files, leave root and listen on port 80.
            *(f"--cap-add={name}" for name in ("CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID")),
            "--cap-add=NET_BIND_SERVICE",
            "--no-healthcheck",
            *(option for name in RESERVED_LABELS for option in ("--label", f"{name}=")),
        )
        refusal = ""
        for _ in range(2):
            self.discard(self.web)
            try:
                self.create(
                    "web",
                    self.image,
                    "--platform",
                    "linux/amd64",
                    "--network-alias",
                    "app",
                    *(option for variable in self.environment() for option in ("--env", variable)),
                    *options,
                )
                self.docker.require("start", self.web)
            except DockerRejected as error:
                refusal = str(error)
                if "No such image" in refusal:
                    raise
                continue
            self.ledger["web_writer"] = self.web
            self.runner.save()
            return None
        # Docker has too many reasons to refuse an image to know them all, so one that runs shows whose fault it is.
        probe, _ = self.create("probe", REDIS_IMAGE, *options, command=("true",))
        self.docker.require("start", probe)
        self.discard(probe)
        return f"The container could not start: {refusal}"

    def environment(self) -> tuple[str, str]:
        """Where the application finds its services."""
        return service_environment(string(self.ledger["web_password"]))

    def await_html(self) -> tuple[bool, str]:
        """Ask for the entry page from the judge's sandbox until it is HTML, the container ends or time is up.

        Raises:
            BudgetSpentError: The budget ended first.
            DockerError: The sandbox cannot forward or the application cannot be inspected.
        """
        sandbox, python = self.runner.container, ("/usr/local/bin/python3", "-I", "-c")
        self.docker.require("exec", "--detach", sandbox[0], *python, FORWARD_LOCALHOST)
        end = time.monotonic() + self.settings.start_seconds
        while True:
            # Short rounds notice a container that has already ended instead of waiting for it.
            wait = max(0.0, min(5.0, end - time.monotonic()))
            asked = self.run(sandbox, *python, AWAIT_HTML, str(wait))
            answer = asked.stdout.decode(errors="replace").strip()
            if not asked.exit_code:
                return True, answer
            state = object_value(
                parse(self.docker.require("container", "inspect", self.web, "--format", "{{json .}}"))["State"]
            )
            if state["Running"] is not True:
                ended = self.overwrote() or f"The application exited with status {state['ExitCode']}"
                return False, f"{ended} before answering on port 80"
            if time.monotonic() >= end:
                limit = f"{self.settings.start_seconds:g} seconds"
                return False, f"No HTML answer on port 80 within {limit}: {answer}"

    def logs(self, limit: int) -> tuple[str, str]:
        """The end of the application's output streams, or nothing when it never ran."""
        result = self.docker.call("logs", "--tail", "400", self.web)
        return ("", "") if result.returncode else (result.stdout[-limit:], result.stderr[-limit:])

    def remove(self) -> None:
        """Remove the containers with their data, the image, the networks and temporary files, and confirm it.

        Raises:
            DockerError: Docker cannot confirm that nothing of the application is left.
        """
        if self.ledger.get("web_removed") is True:
            return
        self.ledger["web_writer"] = None
        self.runner.save()
        if "web_state" in self.ledger and "web_log_kept" not in self.ledger:
            stdout, stderr = self.logs(LIMIT // 4)
            self.files.write_bytes(f"{self.runner.channel}/app.log", f"{stdout}\n--- stderr\n{stderr}".encode())
            self.ledger["web_log_kept"] = True
            self.runner.save()
        self.remove_containers()
        removed = self.docker.call("image", "rm", "--force", self.image, timeout=120)
        if removed.returncode and "No such image" not in removed.stderr:
            raise DockerError("Web application image could not be removed")
        for network in (self.build_network, self.network):
            self.docker.remove_network(self.request, network)
        shutil.rmtree(self.files.root / self.workspace, ignore_errors=True)
        self.ledger["web_removed"] = True
        self.runner.save()


def builder_profile(restriction: Path = USERNS_RESTRICTION) -> str:
    """The image builder's AppArmor profile: the installed one where this host needs it, otherwise none."""
    try:
        restricted = restriction.read_text().strip() == "1"
    except FileNotFoundError:
        restricted = False
    return BUILDER_PROFILE if restricted else "unconfined"


def archive_builder_home(target: Path, user: str, token: str) -> None:
    """Write a tar with the builder's user, its folders and the Docker Hub login that its image pulls use.

    Build steps have their own file system and processes, so they cannot read the login.
    """
    subordinates = f"builder:{BUILDER_SUBORDINATES}:65536\n"
    files = {
        "etc/passwd": (0, f"builder:x:{BUILDER_UID}:{BUILDER_UID}::{BUILDER_HOME}:/bin/sh\n"),
        "etc/group": (0, f"builder:x:{BUILDER_UID}:\n"),
        "etc/subuid": (0, subordinates),
        "etc/subgid": (0, subordinates),
    }
    home = BUILDER_HOME.removeprefix("/")
    if user:
        login = base64.b64encode(f"{user}:{token}".encode()).decode()
        config = json.dumps({"auths": {"https://index.docker.io/v1/": {"auth": login}}})
        files[f"{home}/.docker/config.json"] = (BUILDER_UID, config)
    with tarfile.open(target, "w") as archive:
        for path in ("", "/.docker", "/run", "/tmp", "/.local", "/.local/share", "/.local/share/buildkit"):
            folder = tarfile.TarInfo(home + path)
            folder.type, folder.mode, folder.uid, folder.gid = tarfile.DIRTYPE, 0o700, BUILDER_UID, BUILDER_UID
            archive.addfile(folder)
        for path, (owner, text) in files.items():
            content = text.encode()
            entry = tarfile.TarInfo(path)
            entry.size, entry.mode, entry.uid, entry.gid = len(content), 0o600 if owner else 0o644, owner, owner
            archive.addfile(entry, io.BytesIO(content))


def archive_project(project: Path, target: Path) -> None:
    """Write the project as a tar for the builder, with plain owners and modes.

    Raises:
        OSError: A file cannot be read without following a link.
        ProtocolError: The project contains something other than folders and regular files.
    """
    with tarfile.open(target, "w") as archive:
        for directory, folders, names, descriptor in os.fwalk(project, follow_symlinks=False):
            folders.sort()
            inside = Path("project") / Path(directory).relative_to(project)
            folder = tarfile.TarInfo(inside.as_posix())
            folder.type, folder.mode, folder.uid, folder.gid = tarfile.DIRTYPE, 0o755, BUILDER_UID, BUILDER_UID
            archive.addfile(folder)
            if any(stat.S_ISLNK(os.stat(name, dir_fd=descriptor, follow_symlinks=False).st_mode) for name in folders):
                raise ProtocolError("Project contains a link")
            for name in sorted(names):
                opened = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=descriptor)
                with os.fdopen(opened, "rb") as content:
                    facts = os.fstat(content.fileno())
                    if not stat.S_ISREG(facts.st_mode):
                        raise ProtocolError("Project contains a special file")
                    entry = tarfile.TarInfo((inside / name).as_posix())
                    entry.size, entry.mode = facts.st_size, 0o755 if facts.st_mode & 0o111 else 0o644
                    entry.uid = entry.gid = BUILDER_UID
                    archive.addfile(entry, content)


class Executor:
    """Persist intent before Docker effects; reconstruct outcomes from Docker after restart."""

    def __init__(
        self,
        settings: Settings,
        *,
        files: Files | None = None,
    ):
        self.settings = settings
        self.files = Files(settings.root) if files is None else files
        self.metrics = Metrics()
        self.shutdown = threading.Event()
        self.docker = Docker(settings, self.files, self.metrics, self.shutdown)
        self.active: dict[str, Future[None]] = {}
        self.started_at = now()
        self.observed_jobs: set[str] = set()
        self.completed_jobs: set[str] = set()
        self.slot_lock = threading.Lock()
        self.waiting_jobs: set[str] = set()
        self.pruned_at: float | None = None

    def cancelled(self, request: Request) -> bool:
        """A valid permanent stop or elapsed deadline closes startup.

        Raises:
            ProtocolError: A stop record refers to different work.
        """
        try:
            stop = self.files.read(f"control/stops/{request.job_id}.json")
        except FileNotFoundError:
            return datetime.now(UTC) >= request.deadline
        if (
            set(stop) != {*IDENTITY_FIELDS, "requested_at", "reason"}
            or integer(stop["protocol_version"]) != PROTOCOL_VERSION
            or any(stop[key] != value for key, value in request.identity().items())
        ):
            raise ProtocolError("Stop identity mismatch")
        timestamp(stop["requested_at"])
        if stop["reason"] not in ("deadline", "operator", "recovery"):
            raise ProtocolError("Unsupported stop reason")
        return True

    def slot_available(self, request: Request) -> bool:
        """Count workload containers Docker still holds, so the limit survives executor restarts.

        Raises:
            DockerError: Docker cannot list workload containers.
        """
        result = self.docker.call(
            "ps",
            "--all",
            "--filter",
            "label=factory_horde.job_id",
            "--filter",
            "status=created",
            "--filter",
            "status=running",
            "--filter",
            "status=restarting",
            "--format",
            "{{.Names}}",
        )
        if result.returncode:
            raise DockerError("Workload containers cannot be listed")
        # Names are the executor's own choice, while an image can bring any label.
        jobs = re.findall(r"^factory-horde-([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})$", result.stdout, re.MULTILINE)
        # Rejected or cancelled starts stay `created` forever; a terminal ledger releases their slot.
        holders = {job_id for job_id in jobs if not self.terminal(job_id)}
        if request.job_id in holders or len(holders) < self.settings.max_running_jobs:
            return True
        if request.job_id not in self.waiting_jobs:
            self.waiting_jobs.add(request.job_id)
            event = {"event": "workload_slot_wait", "level": "error", "job_id": request.job_id, "running": len(holders)}
            print(json.dumps(event), flush=True)
        return False

    def terminal(self, job_id: str) -> bool:
        """Report whether this executor durably published a terminal status for a job."""
        if re.fullmatch(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", job_id) is None:
            return False
        try:
            return self.files.read(f"control/executor/{job_id}.json").get("terminal") is not None
        except FileNotFoundError:
            return False

    @staticmethod
    def services(request: Request, ledger: dict[str, object]) -> bool:
        """Whether the job is a full-stack task's factory, which runs beside its own Postgres and Redis."""
        return request.kind == "factory" and ledger.get("app_type") == WEB_APP

    def save_ledger(self, request: Request, ledger: dict[str, object]) -> None:
        """Persist side-effect intent and startup closure before acting."""
        self.files.write(f"control/executor/{request.job_id}.json", ledger)

    def status(self, request: Request, ledger: dict[str, object], **facts: object) -> dict[str, object]:
        """Publish a current observation; terminal evidence is retained in the executor ledger."""
        value = {
            **request.identity(),
            "state": "failed",
            "execution": "unresolved",
            "startup_forbidden": bool(ledger.get("closed", False)),
            "observed_at": now(),
            "container_id": ledger.get("container_id"),
            "container_name": request.name if ledger.get("container_id") else None,
            "started_at": None,
            "finished_at": None,
            "exit_code": None,
            "forced": False,
            "oom_killed": False,
            "reason": None,
            **facts,
        }
        if value["execution"] in ("exited", "never_started"):
            if request.kind == "judge":
                ApplicationRunner(self, request, ledger).stop()
            elif self.services(request, ledger):
                FactoryServices(self, request, ledger).remove()
            self.docker.release_network(request)
            ledger.update(closed=True, terminal=value)
            self.save_ledger(request, ledger)
        self.files.write(f"control/statuses/{request.job_id}.json", value)
        if value["execution"] in ("exited", "never_started"):
            self.completed_jobs.add(request.job_id)
            print(json.dumps({"event": "job_terminal", **value}), flush=True)
        return value

    def observe(self, request: Request, ledger: dict[str, object], container: dict[str, object]) -> None:
        """Record facts from Docker, never infer stop from a timeout or an absent process.

        Raises:
            ProtocolError: Docker identity or timestamps do not prove the claimed execution.
        """
        identifier = string(container["Id"])
        if re.fullmatch(r"[a-f0-9]{64}", identifier) is None:
            raise ProtocolError("Invalid Docker container ID")
        state = object_value(container["State"])
        ledger["container_id"] = identifier
        self.save_ledger(request, ledger)
        if (
            state["Status"] == "created"
            and state["Running"] is False
            and state.get("Error")
            and integer(state["ExitCode"]) != 0
            and timestamp(state["StartedAt"]).year == 1
            and timestamp(state["FinishedAt"]).year == 1
        ):
            ledger.update(phase="start_rejected", closed=True)
            self.status(
                request,
                ledger,
                state="failed",
                execution="never_started",
                startup_forbidden=True,
                reason=("Docker rejected startup: " + string(state["Error"]))[:512],
            )
        elif state["Status"] in ("exited", "dead"):
            started, finished = (
                timestamp(state["StartedAt"]),
                timestamp(state["FinishedAt"]),
            )
            code = integer(state["ExitCode"])
            if finished.year == 1 or started.year == 1 or finished < started:
                raise ProtocolError("Docker exit timestamps do not prove a completed execution")
            forced, oom = (
                ledger.get("forced", False) is True,
                state["OOMKilled"] is True,
            )
            clean = code == 0 and not forced and not oom
            self.status(
                request,
                ledger,
                state="finished" if clean else "failed",
                execution="exited",
                startup_forbidden=True,
                started_at=started.isoformat(),
                finished_at=finished.isoformat(),
                exit_code=code,
                forced=forced,
                oom_killed=oom,
                reason=None if clean else "Factory/judge did not exit cleanly",
            )
        elif state["Running"] is True:
            self.status(
                request,
                ledger,
                state="stopping" if ledger.get("closed") else "running",
                execution="running",
                started_at=timestamp(state["StartedAt"]).isoformat(),
            )
        else:
            self.status(request, ledger, state="preparing", execution="unresolved")

    def stop(self, request: Request, ledger: dict[str, object], container: dict[str, object]) -> None:
        """Advance durable TERM/KILL intent without blocking another job's polling.

        Raises:
            DockerError: The expected container disappeared instead of confirming stop.
        """
        ledger["closed"] = True
        self.save_ledger(request, ledger)
        state = object_value(container["State"])
        if state["Status"] == "created" and ledger.get("phase") not in (
            "start_attempted",
            "start_rejected",
        ):
            ledger["container_id"] = string(container["Id"])
            self.status(
                request,
                ledger,
                state="cancelled",
                execution="never_started",
                startup_forbidden=True,
                reason="Cancelled before startup",
            )
            return
        if state["Running"] is True:
            stop_by = ledger.get("stop_by")
            first_stop = stop_by is None
            if stop_by is None:
                stop_by = (datetime.now(UTC) + timedelta(seconds=request.grace)).isoformat()
                ledger["stop_by"] = stop_by
                self.save_ledger(request, ledger)
            if not first_stop and datetime.now(UTC) >= timestamp(stop_by):
                ledger["forced"] = True
                self.save_ledger(request, ledger)
                self.docker.call("kill", "--signal", "KILL", request.name)
            elif ledger.get("term_sent") is not True:
                result = self.docker.call("kill", "--signal", "TERM", request.name)
                if result.returncode == 0:
                    ledger["term_sent"] = True
                    self.save_ledger(request, ledger)
        observed = self.docker.inspect(request)
        if observed is None:
            raise DockerError("Expected container disappeared during stop")
        self.observe(request, ledger, observed)

    def pull(self, request: Request, *arguments: str) -> subprocess.CompletedProcess[str]:
        """Pull one image, retrying a registry failure while the job may still start."""
        result = self.docker.call("pull", *arguments, timeout=600)
        for delay in self.settings.pull_retry_delays:
            if not result.returncode or self.shutdown.wait(delay) or self.cancelled(request):
                break
            result = self.docker.call("pull", *arguments, timeout=600)
        return result

    def step(self, request: Request) -> None:
        """Advance one job without substituting an image or rerunning an observed execution.

        Raises:
            ProtocolError: Immutable authorization conflicts, or status cannot be persisted.
            DockerError: Missing execution evidence, normally converted to an unresolved status.
            DockerRejected: A completed CLI failure, recorded for reconciliation.
        """
        if self.shutdown.is_set():
            return
        self.files.write(
            f"control/executor/{request.job_id}.request.json",
            request.record,
            immutable=True,
        )
        ledger: dict[str, object] = {}
        try:
            try:
                ledger = self.files.read(f"control/executor/{request.job_id}.json")
            except FileNotFoundError:
                ledger = {"phase": "reserved", "closed": False}
                self.save_ledger(request, ledger)
            terminal = ledger.get("terminal")
            if terminal is not None:
                terminal = object_value(terminal)
                try:
                    current = self.files.read(f"control/statuses/{request.job_id}.json")
                except FileNotFoundError:
                    current = None
                if current != terminal:
                    self.files.write(f"control/statuses/{request.job_id}.json", terminal)
                self.completed_jobs.add(request.job_id)
                return
            container = self.docker.inspect(request)
            closed = self.cancelled(request) or ledger.get("closed") is True
            if not closed and datetime.now(UTC) < timestamp(request.record["created_at"]):
                self.status(request, ledger, state="pending", execution="unresolved")
                return
            if container is not None:
                expected = ledger.get("container_id")
                if (expected is not None and expected != container["Id"]) or ledger.get("phase") == "reserved":
                    raise DockerError("Unexpected Docker identity; replacement is forbidden")
                state = object_value(container["State"])
                if state["Status"] == "created" and state.get("Error"):
                    self.observe(request, ledger, container)
                elif closed:
                    self.stop(request, ledger, container)
                elif state["Status"] == "created" and ledger.get("phase") != "start_attempted":
                    if self.services(request, ledger):
                        # Before the start intent: a failure leaves nothing of the factory run and tries again.
                        FactoryServices(self, request, ledger).start()
                    ledger.update(phase="start_attempted", container_id=string(container["Id"]))
                    self.save_ledger(request, ledger)
                    if self.shutdown.is_set() or self.cancelled(request):
                        ledger["phase"] = "created"
                        self.save_ledger(request, ledger)
                        if not self.shutdown.is_set():
                            self.stop(request, ledger, container)
                        return
                    try:
                        self.docker.require("start", request.name)
                    except DockerRejected:
                        ledger["phase"] = "start_rejected"
                        ledger["closed"] = True
                        self.save_ledger(request, ledger)
                        raise
                else:
                    if state["Running"] is True and self.services(request, ledger):
                        self.docker.stack_network(request)
                    elif self.settings.factory_network and state["Running"] is True:
                        self.docker.inference_network(request)
                    if request.kind == "judge" and state["Running"] is True:
                        ApplicationRunner(self, request, ledger).tick()
                    self.observe(request, ledger, container)
                return
            if ledger.get("phase") == "create_rejected":
                self.status(
                    request,
                    ledger,
                    state="failed",
                    execution="never_started",
                    startup_forbidden=True,
                    reason="Docker rejected creation",
                )
                return
            if ledger.get("phase") in (
                "create_attempted",
                "created",
                "start_attempted",
            ) or ledger.get("container_id"):
                raise DockerError("Expected Docker execution is missing; replacement is forbidden")
            if closed:
                # The job's whole window passed without a container: capacity or preparation failed.
                event = {"event": "job_never_created", "level": "error", "job_id": request.job_id}
                print(json.dumps({**event, "waited_for_slot": request.job_id in self.waiting_jobs}), flush=True)
                self.status(
                    request,
                    ledger,
                    state="cancelled",
                    execution="never_started",
                    startup_forbidden=True,
                    reason="Cancelled before creation",
                )
                return
            if not self.slot_available(request):
                self.status(
                    request, ledger, state="pending", execution="unresolved", reason="Waiting for a workload slot"
                )
                return
            self.status(request, ledger, state="preparing", execution="unresolved")
            manifest = self.files.read(f"{request.input_dir}/task.json")
            app_type = manifest.get("app_type")
            if (
                set(manifest) - {"app_type"}
                != {
                    "protocol_version",
                    "round_id",
                    "miner_hotkey",
                    "factory_job_id",
                    "judge_job_id",
                    "specification_sha256",
                }
                or integer(manifest["protocol_version"]) != PROTOCOL_VERSION
                or ("app_type" in manifest and app_type not in APP_TYPES)
            ):
                raise ProtocolError("Invalid input manifest fields or version")
            for key in ("round_id", "miner_hotkey", "factory_job_id"):
                if manifest.get(key) != request.record[key]:
                    raise ProtocolError("Input manifest attribution mismatch")
            if request.kind == "judge" and manifest.get("judge_job_id") != request.job_id:
                raise ProtocolError("Input judge linkage mismatch")
            content = self.files.read_bytes(f"{request.input_dir}/specification.md")
            if hashlib.sha256(content).hexdigest() != manifest.get("specification_sha256"):
                raise ProtocolError("Input specification hash mismatch")
            pull = self.pull(request, "--platform", "linux/amd64", request.image)
            if app_type == WEB_APP:
                ledger["app_type"] = app_type
                services = (POSTGRES_IMAGE, REDIS_IMAGE)
                for image in services if request.kind == "factory" else (BUILDKIT_IMAGE, *services):
                    # Asking Docker Hub for an image that is already here would still spend its pull quota.
                    if not pull.returncode and self.docker.call("image", "inspect", image).returncode:
                        pull = self.pull(request, image)
            if self.shutdown.is_set():
                return
            if pull.returncode:
                self.status(
                    request,
                    ledger,
                    state="failed",
                    execution="never_started",
                    startup_forbidden=True,
                    reason=("Image pull failed: " + pull.stderr.strip())[:512],
                )
                return
            if self.shutdown.is_set():
                return
            if self.cancelled(request):
                self.status(
                    request,
                    ledger,
                    state="cancelled",
                    execution="never_started",
                    startup_forbidden=True,
                    reason="Startup closed after pull",
                )
                return
            # Preparation failures leave the job reserved, so a transient proxy or network problem retries.
            password: str | None = None
            if request.kind == "factory" and app_type == WEB_APP:
                if not self.settings.registry_network:
                    raise DockerError("Full-stack factories need EXECUTOR_REGISTRY_NETWORK")
                password = secrets.token_hex(16)
                ledger["web_password"] = password
                # So that a job closed before its creation still removes the network that preparing it creates.
                self.save_ledger(request, ledger)
            arguments = self.docker.prepare(request, password)
            with self.slot_lock:
                # Recheck under the lock: concurrent jobs must not both take the last slot.
                if not self.slot_available(request):
                    return
                ledger["phase"] = "create_attempted"
                self.save_ledger(request, ledger)
                try:
                    identifier = self.docker.create(request, arguments)
                except DockerRejected:
                    ledger.update(phase="create_rejected", closed=True)
                    self.save_ledger(request, ledger)
                    raise
                ledger.update(phase="created", container_id=identifier)
                self.save_ledger(request, ledger)
            self.waiting_jobs.discard(request.job_id)
        except (
            OSError,
            ValueError,
            KeyError,
            DockerError,
            subprocess.SubprocessError,
        ) as error:
            self.status(request, ledger, reason=str(error)[:512] or type(error).__name__)
            print(
                json.dumps(
                    {
                        "event": "job_unresolved",
                        "level": "error",
                        "job_id": request.job_id,
                        "round_id": request.record["round_id"],
                        "reason": str(error)[:512],
                    }
                ),
                flush=True,
            )

    def poll(self, pool: ThreadPoolExecutor) -> None:
        """Reconcile retained jobs once, then schedule only work without durable terminal status."""
        rejected = 0
        for job_id, future in tuple(self.active.items()):
            if future.done():
                del self.active[job_id]
                try:
                    future.result()
                    self.observed_jobs.add(job_id)
                except (OSError, ValueError) as error:
                    self.observed_jobs.discard(job_id)
                    rejected += 1
                    print(
                        json.dumps(
                            {
                                "event": "request_rejected",
                                "level": "error",
                                "job_id": job_id,
                                "reason": str(error)[:512],
                            }
                        ),
                        flush=True,
                    )
        requested: set[str] = set()
        for name in self.files.names("control/requests"):
            if self.shutdown.is_set():
                break
            if re.fullmatch(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\.json", name) is None:
                continue
            if name.removesuffix(".json") in self.completed_jobs:
                requested.add(name.removesuffix(".json"))
                continue
            try:
                request = Request.load(self.files.read(f"control/requests/{name}"), name)
                requested.add(request.job_id)
                if request.job_id not in self.active:
                    self.active[request.job_id] = pool.submit(self.step, request)
            except (OSError, ValueError) as error:
                rejected += 1
                print(
                    json.dumps(
                        {
                            "event": "request_rejected",
                            "level": "error",
                            "filename": name,
                            "reason": str(error)[:512],
                        }
                    ),
                    flush=True,
                )
        self.prune()
        snapshot = self.metrics.snapshot()
        snapshot["active_workers"] = sum(not future.done() for future in self.active.values())
        self.files.write("control/executor-metrics.json", snapshot)
        self.health(requested, rejected)

    def prune(self) -> None:
        """Hourly remove stopped workload and application containers older than the retention period.

        Terminal jobs never consult Docker again, so only their logs are lost.
        """
        if self.pruned_at is not None and time.monotonic() - self.pruned_at < PRUNE_INTERVAL_SECONDS:
            return
        self.pruned_at = time.monotonic()
        for label in ("factory_horde.job_id", "factory_horde.runner"):
            try:
                result = self.docker.call(
                    "container",
                    "prune",
                    "--force",
                    "--filter",
                    f"label={label}",
                    "--filter",
                    f"until={self.settings.container_retention_hours}h",
                    timeout=120,
                )
                error = result.stderr.strip()[:512] if result.returncode else None
            except (OSError, DockerError, subprocess.SubprocessError) as exception:
                error = str(exception)[:512] or type(exception).__name__
            event = {"event": "containers_pruned", "label": label}
            if error is not None:
                event.update(event="container_prune_failed", level="error", reason=error)
            print(json.dumps(event), flush=True)

    def health(self, requested: set[str], rejected: int) -> None:
        """Publish bounded daemon evidence even when there are no jobs to inspect.

        This probe never proves that any workload stopped. Job status and the
        permanent ledger remain the only execution evidence.
        """
        docker_ok = False
        reason: str | None = None
        try:
            result = self.docker.call("info", "--format", "{{.ServerVersion}}", timeout=3)
            docker_ok = result.returncode == 0 and bool(result.stdout.strip())
            if not docker_ok:
                reason = result.stderr.strip()[:512] or "No Docker server response"
        except (OSError, DockerError, subprocess.SubprocessError) as error:
            reason = str(error)[:512] or type(error).__name__
        self.files.write(
            "control/executor-health.json",
            {
                "protocol_version": PROTOCOL_VERSION,
                "started_at": self.started_at,
                "observed_at": now(),
                "pid": os.getpid(),
                "docker_observed_at": now(),
                "docker_ok": docker_ok,
                "docker_error": reason,
                "reconciled": requested <= self.observed_jobs and rejected == 0,
                "rejected_requests": rejected,
                "active_workers": sum(not future.done() for future in self.active.values()),
            },
        )

    def run(self) -> None:
        """Poll concurrently; detached Docker jobs survive service termination and replacement."""
        with ThreadPoolExecutor(max_workers=self.settings.workers, thread_name_prefix="job") as pool:
            try:
                while not self.shutdown.is_set():
                    self.poll(pool)
                    self.shutdown.wait(self.settings.poll_seconds)
            finally:
                self.shutdown.set()
                pool.shutdown(wait=True, cancel_futures=True)


def configure(argv: Sequence[str] | None = None) -> Settings:
    """Read and validate the command line (default: `sys.argv`) and the `EXECUTOR_*` environment.

    Raises:
        SystemExit: The arguments or settings are invalid (exit status 2).
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--protocol-version", action="version", version=str(PROTOCOL_VERSION))
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args(argv)
    settings = Settings(
        root=cast(Path, args.root),
        uid=int(os.environ.get("CONTAINER_UID", str(os.getuid()))),
        gid=int(os.environ.get("CONTAINER_GID", str(os.getgid()))),
        memory=os.environ.get("EXECUTOR_MEMORY", "512m"),
        cpus=float(os.environ.get("EXECUTOR_CPUS", "1")),
        pids=int(os.environ.get("EXECUTOR_PIDS_LIMIT", "128")),
        poll_seconds=float(os.environ.get("EXECUTOR_POLL_SECONDS", "2")),
        workers=int(os.environ.get("EXECUTOR_WORKERS", "32")),
        tmp_size=os.environ.get("EXECUTOR_TMP_SIZE", "64m"),
        judge_reserve_seconds=int(os.environ.get("EXECUTOR_JUDGE_RESERVE_SECONDS", "180")),
        max_running_jobs=int(os.environ.get("EXECUTOR_MAX_RUNNING_JOBS", "4")),
        container_retention_hours=int(os.environ.get("EXECUTOR_CONTAINER_RETENTION_HOURS", "168")),
        registry_network=os.environ.get("EXECUTOR_REGISTRY_NETWORK", ""),
        build_seconds=int(os.environ.get("EXECUTOR_BUILD_SECONDS", "300")),
        docker_hub_user=os.environ.get("EXECUTOR_DOCKER_HUB_USER", ""),
        docker_hub_token=os.environ.get("EXECUTOR_DOCKER_HUB_TOKEN", ""),
        factory_network=os.environ.get("EXECUTOR_FACTORY_NETWORK", ""),
        inference_url=os.environ.get("EXECUTOR_INFERENCE_URL", "http://inference-proxy:8080"),
    )
    if (
        settings.uid < 1
        or settings.gid < 1
        or settings.cpus <= 0
        or not math.isfinite(settings.cpus)
        or settings.pids < 1
        or settings.poll_seconds <= 0
        or not math.isfinite(settings.poll_seconds)
        or not 5 <= settings.workers <= 256
        or settings.judge_reserve_seconds < 0
        or settings.build_seconds < 1
        or settings.max_running_jobs < 1
        or settings.container_retention_hours < 1
    ):
        parser.error(
            "Require non-root UID/GID, positive CPU, PID, polling, build, job and retention values "
            "and a nonnegative reserve"
        )
    if (
        re.fullmatch(r"[1-9][0-9]{0,5}[kmg]", settings.tmp_size) is None
        or re.fullmatch(r"(?:[A-Za-z0-9][A-Za-z0-9_.-]{0,62})?", settings.factory_network) is None
        or settings.factory_network in RESERVED_NETWORKS
        or re.fullmatch(r"(?:[A-Za-z0-9][A-Za-z0-9_.-]{0,62})?", settings.registry_network) is None
        or settings.registry_network in RESERVED_NETWORKS
        or re.fullmatch(r"https?://[A-Za-z0-9._:/-]+", settings.inference_url) is None
    ):
        parser.error("Require a simple /tmp size, a user-defined Docker network name and an HTTP(S) inference URL")
    if bool(settings.docker_hub_user) != bool(settings.docker_hub_token):
        parser.error("Require both EXECUTOR_DOCKER_HUB_USER and EXECUTOR_DOCKER_HUB_TOKEN, or neither")
    return settings


def main() -> None:
    """Run one systemd-owned executor instance for an explicitly configured host root."""
    executor = Executor(configure())

    def stop_signal(_number: int, _frame: FrameType | None) -> None:
        executor.shutdown.set()

    with executor.files.directory(("control", "executor"), create=True) as directory:
        lock = os.open(
            "service.lock",
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW,
            0o640,
            dir_fd=directory,
        )
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        signal.signal(signal.SIGTERM, stop_signal)
        signal.signal(signal.SIGINT, stop_signal)
        executor.run()
    finally:
        os.close(lock)


if __name__ == "__main__":
    main()
