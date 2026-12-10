#!/usr/bin/env python3
"""Coherent, checksummed releases for the validator's Compose/systemd installation and a miner's Compose files.

Each deployable follows its own configuration branch (`deploy-validator-<chain>`, `deploy-miner-<chain>`): a cron
updater resolves the branch to one commit, verifies that commit's files against its manifest and runs the images
published for that commit by digest.
"""

from __future__ import annotations

import argparse
import ast
import fcntl
import grp
import hashlib
import json
import os
import pwd
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

PROTOCOL = 1
GIT_URL = "https://github.com/backend-developers-ltd/factory-horde.git"
RAW_URL = "https://raw.githubusercontent.com/backend-developers-ltd/factory-horde"
MANIFEST = "installer/release-manifest.json"
MINER_MANIFEST = "miner/release-manifest.json"
ASSETS = (
    "executor/executor.py",
    "executor/executor.sha256",
    "installer/release.py",
    "installer/install.sh",
    "installer/update_compose.sh",
    "installer/install-executor.sh",
    "installer/prepare-data-root.sh",
    "installer/factory-horde-executor.service",
    "envs/deployed/docker-compose.yml",
    "envs/deployed/alloy/config.alloy",
    "localnet/compose.yml",
)
EXECUTOR_KEYS = (
    "CONTAINER_UID",
    "CONTAINER_GID",
    "EXECUTOR_MEMORY",
    "EXECUTOR_CPUS",
    "EXECUTOR_PIDS_LIMIT",
    "EXECUTOR_POLL_SECONDS",
    "EXECUTOR_WORKERS",
    "EXECUTOR_TMP_SIZE",
    "EXECUTOR_FACTORY_NETWORK",
    "EXECUTOR_INFERENCE_URL",
    "EXECUTOR_JUDGE_RESERVE_SECONDS",
    "EXECUTOR_MAX_RUNNING_JOBS",
    "EXECUTOR_REGISTRY_NETWORK",
    "EXECUTOR_CONTAINER_RETENTION_HOURS",
)
IDENTITY_KEYS = ("FACTORY_HORDE_DATA_ROOT", "EXECUTOR_USER", "EXECUTOR_GROUP", "EXECUTOR_PYTHON")
LIMIT = 4 * 1024 * 1024
# The deploy workflows (.github/workflows/deploy-*.yml) tag every image they publish sha-<commit>.
REGISTRY = "ghcr.io/backend-developers-ltd"
# The judge's digest reference for the applied release; Compose passes it to the validator.
JUDGE_FILE = "judge.env"
MANIFEST_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
)
# Set for an updater started by an older one; holds the revision that one resolved.
HANDOFF = "FACTORY_HORDE_UPDATER_REVISION"


@dataclass(frozen=True)
class Role:
    """One deployable: the branches it follows, its checksummed files and the image its Compose file runs.

    The repository's Compose file names the image by a fixed `:release` placeholder; the updater replaces it with
    the digest reference published for the applied commit, so installed files pin the image as a release used to.
    """

    manifest: str
    # Repository path of each file -> its path in an installation.
    assets: dict[str, str]
    branches: str
    image: str
    compose: str

    @property
    def placeholder(self) -> str:
        """The image reference the repository's Compose file holds until an updater renders it."""
        return f"{REGISTRY}/{self.image}:release"


VALIDATOR = Role(
    MANIFEST,
    {name: name for name in ASSETS},
    # deploy-config-* is the previous release branch; installations still following it hand off to this updater.
    r"deploy-(?:validator|config)-[a-z0-9-]+",
    "factory-horde-validator",
    "envs/deployed/docker-compose.yml",
)
MINER = Role(
    MINER_MANIFEST,
    {
        "installer/release.py": "installer/release.py",
        "installer/update_miner.sh": "installer/update_miner.sh",
        # Miners run Compose in their installation directory, where .env and the Pylon volume already are.
        "miner/docker-compose.yml": "docker-compose.yml",
    },
    r"deploy-miner-[a-z0-9-]+",
    "factory-horde-miner",
    "docker-compose.yml",
)
# Every repository file a release of either role ships.
SOURCE_FILES = tuple(dict.fromkeys((*VALIDATOR.assets, *MINER.assets)))


class ReleaseError(RuntimeError):
    """No usable release or operator configuration; existing evidence must remain intact."""


class UpdateBusy(ReleaseError):
    """Another installation/update owns this destination's lock."""


def run(args: Sequence[str], *, quiet: bool = False) -> str:
    """Use argument arrays and redact command output on failed secret-bearing Compose checks.

    Raises:
        ReleaseError: A required host command failed.
    """
    result = subprocess.run(args, text=True, capture_output=True, check=False)
    if result.returncode:
        detail = "See the command's own diagnostics" if quiet else result.stderr.strip()[:2000]
        raise ReleaseError(f"{args[0]} failed (exit {result.returncode}): {detail}")
    return result.stdout.strip()


def canonical(path: Path) -> Path:
    """Require unambiguous operator paths usable by systemd, shell and cron.

    Raises:
        ReleaseError: A path contains symlinks, traversal or unsafe characters.
    """
    if not path.is_absolute() or path.resolve() != path or re.fullmatch(r"/[-/._a-zA-Z0-9]+", str(path)) is None:
        raise ReleaseError(f"Use a canonical absolute path without symlinks or spaces: {path}")
    return path


def owned_directory(path: Path) -> None:
    """Create operator-owned directories without adopting another account's files.

    Raises:
        ReleaseError: Ownership differs from the executing account.
    """
    canonical(path)
    path.mkdir(parents=True, exist_ok=True, mode=0o750)
    metadata = path.stat()
    if metadata.st_uid != os.getuid() or metadata.st_gid != os.getgid():
        raise ReleaseError(f"Directory must belong to the operator and primary group: {path}")
    path.chmod(0o750)


def atomic_write(path: Path, content: bytes, mode: int = 0o640) -> bool:
    """Replace on the destination filesystem and fsync both contents and directory.

    Raises:
        ReleaseError: The destination is a symlink or not a regular file.
    """
    canonical(path)
    owned_directory(path.parent)
    if path.is_symlink() or path.exists() and not path.is_file():
        raise ReleaseError(f"Unsafe destination: {path}")
    if path.exists() and path.read_bytes() == content and path.stat().st_mode & 0o777 == mode:
        return False
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as output:
            os.fchmod(output.fileno(), mode)
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)
    return True


@contextmanager
def update_lock(directory: Path) -> Generator[None]:
    """Serialize install/update/restart; nonblocking contention exits with a distinct status.

    Raises:
        UpdateBusy: Another updater is already running.
    """
    owned_directory(directory)
    fd = os.open(directory / ".update.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise UpdateBusy("Another updater holds the installation lock") from error
        yield
    finally:
        os.close(fd)


def object_value(value: object) -> dict[str, object]:
    """Accept a JSON object without weakening stdlib boundary typing.

    Raises:
        ReleaseError: The document is not an object.
    """
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in cast(dict[object, object], value)):
        raise ReleaseError("Expected a JSON object")
    return cast(dict[str, object], value)


def string_value(value: object) -> str:
    """Require a text field.

    Raises:
        ReleaseError: The field is not text.
    """
    if not isinstance(value, str):
        raise ReleaseError("Expected text")
    return value


def json_bytes(value: object) -> bytes:
    """Stable human-readable installation metadata; never contains tokens."""
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


def protocol_from_source(source: bytes) -> int:
    """Inspect the declared wire version without executing an unverified file.

    Raises:
        ReleaseError: The script has no constant integer protocol declaration.
    """
    values = [
        node.value.value
        for node in ast.parse(source).body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "PROTOCOL_VERSION" for target in node.targets)
        and isinstance(node.value, ast.Constant)
    ]
    if len(values) != 1 or type(values[0]) is not int:
        raise ReleaseError("Executor must declare one integer PROTOCOL_VERSION")
    return values[0]


def manifest(source: Path, *, check: bool) -> None:
    """Publish deterministic checksums of both roles before committing a release, or verify no source drift.

    Raises:
        ReleaseError: Published metadata differs from the current sources.
    """
    executor = (source / "executor/executor.py").read_bytes()
    checksum = (hashlib.sha256(executor).hexdigest() + "  executor.py\n").encode()
    if not check:
        atomic_write(source / "executor/executor.sha256", checksum, 0o644)
    elif (source / "executor/executor.sha256").read_bytes() != checksum:
        raise ReleaseError("Executor checksum needs regeneration")
    metadata: dict[str, dict[str, object]] = {
        MANIFEST: {"protocol": protocol_from_source(executor), "python_min": [3, 14]},
        MINER_MANIFEST: {},
    }
    for role in (VALIDATOR, MINER):
        files = {name: hashlib.sha256((source / name).read_bytes()).hexdigest() for name in role.assets}
        content = json_bytes({"schema": 1, "platform": "linux/amd64", **metadata[role.manifest], "files": files})
        if not check:
            atomic_write(source / role.manifest, content, 0o644)
        elif (source / role.manifest).read_bytes() != content:
            raise ReleaseError(f"Release manifest needs regeneration: {role.manifest}")


@dataclass(frozen=True)
class Selection:
    """An explicit local snapshot or one branch resolved once to a Git revision."""

    ref: str
    source: str = RAW_URL
    git_url: str = GIT_URL
    # Where the release's images are published, as <host>/<owner>.
    registry: str = REGISTRY

    @classmethod
    def read(cls, value: object) -> Selection:
        """Load a selection persisted in installation.json."""
        fields = object_value(value)
        return cls(
            ref=string_value(fields["ref"]),
            source=string_value(fields["source"]),
            git_url=string_value(fields["git_url"]),
            registry=string_value(fields.get("registry", REGISTRY)),
        )

    def resolve(self, role: Role = VALIDATOR) -> tuple[str, str]:
        """Freeze the URL before any asset is fetched.

        Raises:
            ReleaseError: The selected source or ref cannot identify one revision.
        """
        if self.source.startswith("file://"):
            if self.ref != "snapshot":
                raise ReleaseError("Local source exports use --ref snapshot")
            canonical(Path(self.source.removeprefix("file://")))
            return self.source.rstrip("/"), "snapshot"
        if not self.source.startswith("https://") and not self.source.startswith("http://127.0.0.1:"):
            raise ReleaseError("Use HTTPS or a loopback test server for release downloads")
        revision = self.ref
        if not re.fullmatch(r"[a-f0-9]{40}", revision):
            if not re.fullmatch(role.branches, revision):
                raise ReleaseError(f"Select a full commit SHA or a branch matching {role.branches}")
            response = run(["git", "ls-remote", "--exit-code", self.git_url, f"refs/heads/{revision}"])
            revision = response.split()[0]
        if not re.fullmatch(r"[a-f0-9]{40}", revision):
            raise ReleaseError("Release did not resolve to a full commit SHA")
        return f"{self.source.rstrip('/')}/{revision}", revision


def fetch(url: str) -> bytes:
    """Bound download size and duration before validating the release manifest.

    Raises:
        ReleaseError: The asset is too large.
    """
    with urllib.request.urlopen(url, timeout=30) as response:
        content = response.read(LIMIT + 1)
    if len(content) > LIMIT:
        raise ReleaseError("Release asset exceeds four MiB")
    return content


def stage_files(selection: Selection, role: Role, stage: Path) -> tuple[str, dict[str, object], bytes]:
    """Download one role's entire fixed file set to its installed paths and verify it against its manifest.

    Returns the resolved revision, the parsed manifest and its bytes.

    Raises:
        ReleaseError: Release metadata or a checksum is incompatible.
    """
    base, revision = selection.resolve(role)
    content = fetch(f"{base}/{role.manifest}")
    metadata = object_value(json.loads(content))
    if type(metadata.get("schema")) is not int or metadata["schema"] != 1 or metadata.get("platform") != "linux/amd64":
        raise ReleaseError("Incompatible release schema/platform")
    checksums = object_value(metadata["files"])
    if set(checksums) != set(role.assets):
        raise ReleaseError("Release asset set differs from the supported installer contract")
    for name, installed in role.assets.items():
        expected = string_value(checksums[name])
        payload = fetch(f"{base}/{name}")
        if not re.fullmatch(r"[a-f0-9]{64}", expected) or hashlib.sha256(payload).hexdigest() != expected:
            raise ReleaseError(f"Bad release checksum: {name}")
        atomic_write(stage / installed, payload, 0o555 if name.endswith((".sh", ".py")) else 0o644)
    return revision, metadata, content


def stage_release(selection: Selection, stage: Path) -> tuple[str, bytes]:
    """Download and verify the validator's entire fixed asset set before changing installed files.

    Raises:
        ReleaseError: Release metadata, protocol or a checksum is incompatible.
    """
    revision, metadata, content = stage_files(selection, VALIDATOR, stage)
    if (
        set(metadata) != {"schema", "protocol", "python_min", "platform", "files"}
        or type(metadata["protocol"]) is not int
        or metadata["protocol"] != PROTOCOL
        or metadata["python_min"] != [3, 14]
    ):
        raise ReleaseError("Incompatible release schema/protocol/Python/platform")
    executor = (stage / "executor/executor.py").read_bytes()
    if (
        protocol_from_source(executor) != PROTOCOL
        or (stage / "executor/executor.sha256").read_text() != hashlib.sha256(executor).hexdigest() + "  executor.py\n"
    ):
        raise ReleaseError("Executor protocol/checksum disagrees with release manifest")
    return revision, content


def published_image(revision: str, repository: str) -> str:
    """Return the digest reference of the image a deploy workflow published for one release commit.

    The tag is read once, here; installations, rounds and records then use only the digest. A registry that
    requires a token says where to get one, as GHCR does even for anonymous pulls.

    Raises:
        ReleaseError: The image is not published yet or the registry's answer is unusable.
    """
    host, _, name = repository.partition("/")
    if not re.fullmatch(r"[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)+", name) or not (
        re.fullmatch(r"[a-z0-9.-]+\.[a-z]+", host) or re.fullmatch(r"127\.0\.0\.1:[0-9]+", host)
    ):
        raise ReleaseError(f"Unsupported image repository: {repository}")
    scheme = "http" if host.startswith("127.0.0.1:") else "https"
    try:
        digest = manifest_digest(f"{scheme}://{host}/v2/{name}/manifests/sha-{revision}")
    except urllib.error.HTTPError as error:
        if error.code == 404:
            raise ReleaseError(
                f"No {repository} is published for release {revision} yet; a later update retries"
            ) from error
        raise ReleaseError(f"Lookup of {repository} for release {revision} failed: HTTP {error.code}") from error
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
        raise ReleaseError(f"Lookup of {repository} for release {revision} returned no manifest digest")
    return f"{repository}@{digest}"


def pull(*references: str) -> None:
    """Fetch a release's images before anything changes, so that workloads never wait for them.

    Raises:
        ReleaseError: An image cannot be pulled.
    """
    for reference in references:
        run(["docker", "pull", "--platform", "linux/amd64", reference], quiet=True)


def render_image(path: Path, role: Role, reference: str) -> None:
    """Replace the staged Compose file's `:release` placeholder with the image published for the release.

    Raises:
        ReleaseError: The Compose file does not name the placeholder exactly once.
    """
    content = path.read_text()
    if content.count(f'"{role.placeholder}"') != 1:
        raise ReleaseError(f"{path.name} must name {role.placeholder} exactly once")
    atomic_write(path, content.replace(f'"{role.placeholder}"', f'"{reference}"').encode(), 0o644)


def manifest_digest(url: str) -> str:
    """Ask the registry which manifest a tag names, without downloading it.

    Raises:
        urllib.error.HTTPError: The registry refused, for example because the tag does not exist.
    """
    headers = {"Accept": ", ".join(MANIFEST_TYPES)}
    try:
        return registry_head(url, headers)
    except urllib.error.HTTPError as error:
        if error.code != 401:
            raise
        headers["Authorization"] = f"Bearer {registry_token(error.headers.get('WWW-Authenticate', ''))}"
    return registry_head(url, headers)


def registry_head(url: str, headers: dict[str, str]) -> str:
    """Return the manifest digest of one HEAD request."""
    request = urllib.request.Request(url, method="HEAD", headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        return str(response.headers.get("Docker-Content-Digest", ""))


def registry_token(challenge: str) -> str:
    """Fetch the anonymous pull token that a registry's Bearer challenge names.

    Raises:
        ReleaseError: The challenge is not a Bearer challenge with a safe token address.
    """
    scheme, _, parameters = challenge.partition(" ")
    values = dict(re.findall(r'([a-z]+)="([^"]*)"', parameters))
    realm = values.pop("realm", "")
    if scheme.lower() != "bearer" or not (realm.startswith("https://") or realm.startswith("http://127.0.0.1:")):
        raise ReleaseError("The image registry asks for unsupported authentication")
    reply = object_value(json.loads(fetch(f"{realm}?{urllib.parse.urlencode(values)}")))
    return string_value(reply.get("token", reply.get("access_token")))


def hand_off(selection: Selection, directory: Path, role: Role = VALIDATOR) -> tuple[str, int | None]:
    """Let the selected release's own updater apply it when it differs from this one.

    An older updater would apply a newer release with outdated logic, such as its list of executor settings.
    Returns the resolved revision and, after a handoff, the exit status of the newer updater.

    Raises:
        ReleaseError: The selected updater does not match its release manifest.
    """
    base, revision = selection.resolve(role)
    files = object_value(object_value(json.loads(fetch(f"{base}/{role.manifest}")))["files"])
    updater = fetch(f"{base}/installer/release.py")
    if hashlib.sha256(updater).hexdigest() != string_value(files.get("installer/release.py")):
        raise ReleaseError("Bad release checksum: installer/release.py")
    if updater == Path(__file__).read_bytes():
        return revision, None
    with tempfile.TemporaryDirectory(prefix=".updater-", dir=directory) as temporary:
        path = Path(temporary) / "release.py"
        _ = path.write_bytes(updater)
        command = [sys.executable, "-I", str(path), *sys.argv[1:]]
        return revision, subprocess.run(command, env={**os.environ, HANDOFF: revision}, check=False).returncode


def read_env(path: Path) -> dict[str, str]:
    """Read literal KEY=value settings; never execute downloaded or operator shell code.

    Raises:
        ReleaseError: Configuration contains duplicate keys, expansions or unsupported syntax.
    """
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        fields = shlex.split(line, comments=True)
        if not fields:
            continue
        key, separator, value = fields[0].partition("=")
        if (
            len(fields) != 1
            or not separator
            or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key)
            or key in values
            or any(character in value for character in ("$", "`", "\n", "\r"))
        ):
            raise ReleaseError("Configuration must use unique literal KEY=value lines without expansions")
        values[key] = value
    return values


def environment(config: dict[str, str]) -> bytes:
    """Encode values for both Compose dotenv and systemd EnvironmentFile."""
    return "".join(f"{key}={shlex.quote(value)}\n" for key, value in sorted(config.items())).encode()


def configuration(path: Path, directory: Path, *, application: bool, localnet: bool = False) -> dict[str, str]:
    """Apply explicit safe defaults and validate the actual service/cron account.

    Raises:
        ReleaseError: Required identity, path or topology settings are missing or inconsistent.
    """
    if os.getuid() == 0:
        raise ReleaseError("Run the installer/updater as the selected non-root Docker operator")
    config = read_env(path)
    user, group = pwd.getpwuid(os.getuid()).pw_name, grp.getgrgid(os.getgid()).gr_name
    defaults = {
        "FACTORY_HORDE_DATA_ROOT": str(directory / "data"),
        "CONTAINER_UID": str(os.getuid()),
        "CONTAINER_GID": str(os.getgid()),
        "EXECUTOR_USER": user,
        "EXECUTOR_GROUP": group,
        "EXECUTOR_PYTHON": "/usr/bin/python3.14",
        "EXECUTOR_MEMORY": "512m",
        "EXECUTOR_CPUS": "1",
        "EXECUTOR_PIDS_LIMIT": "128",
        "EXECUTOR_POLL_SECONDS": "2",
        "EXECUTOR_WORKERS": "32",
        "EXECUTOR_TMP_SIZE": "64m",
        "EXECUTOR_FACTORY_NETWORK": "",
        "EXECUTOR_INFERENCE_URL": "http://inference-proxy:8080",
        "EXECUTOR_JUDGE_RESERVE_SECONDS": "180",
        "EXECUTOR_MAX_RUNNING_JOBS": "4",
        "EXECUTOR_REGISTRY_NETWORK": "",
        "EXECUTOR_CONTAINER_RETENTION_HOURS": "168",
        "VALIDATOR_DATA_ROOT": "/var/lib/factory-horde",
        "MECHANISM_ID": "0",
        "VALIDATOR_DISPATCH_ENABLED": "false",
        "VALIDATOR_WEIGHTS_ENABLED": "false",
    }
    config = defaults | config
    if os.uname().machine != "x86_64":
        raise ReleaseError("The prototype release requires a Linux amd64 host")
    if (
        config["EXECUTOR_USER"] != user
        or config["EXECUTOR_GROUP"] != group
        or config["CONTAINER_UID"] != str(os.getuid())
        or config["CONTAINER_GID"] != str(os.getgid())
    ):
        raise ReleaseError("Executor and container identity must match the installing operator/primary group")
    for name in IDENTITY_KEYS[:1] + ("EXECUTOR_PYTHON", "VALIDATOR_DATA_ROOT"):
        canonical(Path(config[name]))
    if application:
        if localnet:
            config.setdefault("HOST_WALLET_DIR", str(directory / "wallets"))
            if (
                config.get("ENVIRONMENT") != "localnet"
                or config.get("NETUID") != "2"
                or config.get("BITTENSOR_NETWORK") != "ws://subtensor:9944"
                or config["HOST_WALLET_DIR"] != str(directory / "wallets")
                or config["FACTORY_HORDE_DATA_ROOT"] != str(directory / "data")
            ):
                raise ReleaseError(
                    "Localnet requires subnet 2, the local chain and wallets/data below its installation"
                )
        for key in ("ENVIRONMENT", "NETUID", "BITTENSOR_NETWORK", "HOST_WALLET_DIR"):
            if not config.get(key):
                raise ReleaseError(f"Explicit operator setting required: {key}")
        canonical(Path(config["HOST_WALLET_DIR"]))
        token_keys = ["VALIDATOR_PYLON_OPEN_ACCESS_TOKEN", "VALIDATOR_PYLON_IDENTITY_TOKEN", "PYLON_METRICS_TOKEN"]
        if localnet:
            token_keys.extend(f"MINER{i}_PYLON_TOKEN" for i in range(1, 6))
        for key in token_keys:
            if not config.get(key):
                config[key] = secrets.token_hex(24)
    run([config["EXECUTOR_PYTHON"], "-I", "-c", "import sys; sys.exit(0 if sys.version_info >= (3,14) else 1)"])
    run(["docker", "info"], quiet=True)
    return config


@dataclass(frozen=True)
class Installation:
    """Operator selection, separate from release checksums and runtime evidence."""

    service: str
    project: str
    localnet: bool
    selection: Selection
    identity: dict[str, str]

    def validate(self) -> None:
        """Bound names before embedding them in systemd/sudoers/cron commands.

        Raises:
            ReleaseError: A service or project name is unsafe.
        """
        if not re.fullmatch(r"factory-horde-[a-z0-9-]+", self.service) or not re.fullmatch(
            r"[a-z][a-z0-9-]+", self.project
        ):
            raise ReleaseError("Use a factory-horde-* service and a lowercase Compose project name")

    @classmethod
    def read(cls, directory: Path) -> Installation:
        """Load the operator's persistent updater selection."""
        value = object_value(json.loads((directory / "installation.json").read_bytes()))
        result = cls(
            string_value(value["service"]),
            string_value(value["project"]),
            value["localnet"] is True,
            Selection.read(value["selection"]),
            {key: string_value(item) for key, item in object_value(value["identity"]).items()},
        )
        result.validate()
        return result


def updated_selection(previous: Selection, arguments: argparse.Namespace) -> Selection:
    """Keep the persisted selection unless the operator overrides its ref or source."""
    return replace(
        previous,
        ref=cast(str | None, arguments.ref) or previous.ref,
        source=cast(str | None, arguments.source) or previous.source,
    )


def compose(directory: Path, installation: Installation, *args: str, source: Path | None = None) -> list[str]:
    """The same maintained application file is used with an optional local-chain overlay."""
    source = source or directory
    command = [
        "docker",
        "compose",
        "--project-name",
        installation.project,
        "--env-file",
        str(directory / ".env"),
        "-f",
        str(source / "envs/deployed/docker-compose.yml"),
    ]
    if installation.localnet:
        command += ["-f", str(source / "localnet/compose.yml")]
    return [*command, *args]


def unit_content(source: Path, directory: Path, config: dict[str, str]) -> bytes:
    """Render only fixed validated service paths/identity, never wallet or Pylon credentials."""
    unit = (source / "installer/factory-horde-executor.service").read_text()
    values = {
        "EXECUTOR_USER": config["EXECUTOR_USER"],
        "EXECUTOR_GROUP": config["EXECUTOR_GROUP"],
        "EXECUTOR_PYTHON": config["EXECUTOR_PYTHON"],
        "INSTALL_ROOT": str(directory / "executor"),
        "DATA_ROOT": config["FACTORY_HORDE_DATA_ROOT"],
    }
    for key, value in values.items():
        unit = unit.replace(f"@{key}@", value)
    return unit.encode()


class Host:
    """What an update does to the host beyond its installation directory: systemd, sudo and Compose.

    Servers use this one; tests pass a simulated host without systemd or a running application.
    """

    # How long a restarted executor service may take to publish fresh health.
    health_seconds: float = 40

    def unit(self, service: str) -> Path:
        """The installed system unit of an executor service."""
        return Path(f"/etc/systemd/system/{service}.service")

    def verify(self, command: Sequence[str]) -> None:
        """Validate a prepared system file with its own checker (systemd-analyze or visudo)."""
        run(command)

    def active(self, service: str) -> bool:
        """Whether the executor service is running."""
        unit = service + ".service"
        return subprocess.run(["/usr/bin/systemctl", "is-active", "--quiet", unit], check=False).returncode == 0

    def restart(self, service: str) -> None:
        """Restart the executor service through the operator's single sudo grant."""
        run(["sudo", "-n", "/usr/bin/systemctl", "restart", service + ".service"])

    def main_pid(self, service: str) -> str:
        """The executor service's current main process ID, "0" when it has none."""
        return run(["/usr/bin/systemctl", "show", service + ".service", "--property=MainPID", "--value"])

    def compose(self, command: Sequence[str]) -> None:
        """Run a Compose command for the application stack."""
        run(command, quiet=True)

    def install_cron(self, source: Path, name: str) -> None:
        """Install a prepared cron file as /etc/cron.d/<name>."""
        run(["sudo", "install", "-m", "0644", str(source), f"/etc/cron.d/{name}"])


SYSTEM = Host()


def prepare_system_files(
    stage: Path, directory: Path, config: dict[str, str], installation: Installation, host: Host = SYSTEM
) -> None:
    """Prepare reviewable unit, exact restart grant and an operator-owned cron command."""
    unit = stage / f"{installation.service}.service"
    atomic_write(unit, unit_content(stage, directory, config), 0o644)
    # ExecStart names the installed Python interpreter; the script need not exist yet.
    host.verify(["systemd-analyze", "verify", str(unit)])
    sudoers = (
        f"{config['EXECUTOR_USER']} ALL=(root) NOPASSWD: /usr/bin/systemctl restart {installation.service}.service\n"
    )
    atomic_write(stage / "sudoers", sudoers.encode(), 0o440)
    host.verify(["/usr/sbin/visudo", "-cf", str(stage / "sudoers")])
    cron = (
        "SHELL=/bin/bash\nPATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n"
        f"*/15 * * * * {config['EXECUTOR_USER']} {directory}/installer/update_compose.sh {directory}"
        f" >> {directory}/update.log 2>&1\n"
    )
    atomic_write(stage / "cron", cron.encode(), 0o644)


def install_system(stage: Path, directory: Path, installation: Installation, *, cron: bool) -> None:
    """Initial administrator setup; the recurring updater receives only one restart grant."""
    service = installation.service
    run(["sudo", "install", "-m", "0644", str(stage / f"{service}.service"), f"/etc/systemd/system/{service}.service"])
    run(["sudo", "/usr/bin/systemctl", "daemon-reload"])
    run(["sudo", "/usr/bin/systemctl", "enable", service + ".service"])
    if cron:
        run(["sudo", "install", "-m", "0440", str(stage / "sudoers"), f"/etc/sudoers.d/{service}"])
        run(["sudo", "install", "-m", "0644", str(stage / "cron"), f"/etc/cron.d/{service}"])


def check_protocol_records(root: Path) -> None:
    """Reject incompatible headers before replacing an executor; job semantics stay executor-owned.

    Raises:
        ReleaseError: Existing authoritative request/stop/status records need migration.
    """
    for category in ("requests", "stops", "statuses"):
        directory = root / "control" / category
        if not directory.exists():
            continue
        canonical(directory)
        for path in directory.glob("*.json"):
            if path.name.startswith("."):
                continue
            canonical(path)
            with path.open("rb") as source:
                content = source.read(LIMIT + 1)
            value = object_value(json.loads(content))
            if (
                len(content) > LIMIT
                or type(value.get("protocol_version")) is not int
                or value["protocol_version"] != PROTOCOL
            ):
                raise ReleaseError(f"Incompatible existing record: {path}")


def check_health(
    root: Path, service: str, since: datetime, *, restarted: bool = False, host: Host = SYSTEM
) -> dict[str, object]:
    """Verify the current service process published fresh health; never roll back a failed update.

    Raises:
        ReleaseError: Replacement is running without current compatible Docker health evidence.
    """
    deadline = time.monotonic() + host.health_seconds
    while time.monotonic() < deadline:
        try:
            health = object_value(json.loads((root / "control/executor-health.json").read_bytes()))
            observed = datetime.fromisoformat(string_value(health["observed_at"]))
            pid = host.main_pid(service)
            if (
                health.get("protocol_version") == PROTOCOL
                and str(health.get("pid")) == pid
                and pid != "0"
                and observed >= since
                and (not restarted or datetime.fromisoformat(string_value(health["started_at"])) >= since)
                and (datetime.now(UTC) - observed).total_seconds() < 15
                and health.get("docker_ok") is True
            ):
                return health
        except FileNotFoundError, ValueError, KeyError:
            pass
        time.sleep(1)
    raise ReleaseError("Installed release failed executor health; repair it normally (no automatic rollback)")


def apply_release(
    directory: Path,
    installation: Installation,
    config: dict[str, str],
    *,
    install: bool,
    application: bool,
    prepare_only: bool,
    pinned: str | None = None,
    host: Host = SYSTEM,
) -> None:
    """Validate everything first, replace atomically, restart once and check actual service health.

    Raises:
        ReleaseError: Unit/identity changes require installation, or preflight validation fails.
    """
    installation.validate()
    if any(config[key] != installation.identity[key] for key in IDENTITY_KEYS):
        raise ReleaseError("Service identity/path changes require a fresh explicit installation")
    with tempfile.TemporaryDirectory(prefix=".release-", dir=directory) as temporary:
        stage = Path(temporary)
        selection = installation.selection if pinned is None else replace(installation.selection, ref=pinned)
        revision, metadata = stage_release(selection, stage)
        root = Path(config["FACTORY_HORDE_DATA_ROOT"])
        check_protocol_records(root)
        if run([config["EXECUTOR_PYTHON"], "-I", str(stage / "executor/executor.py"), "--protocol-version"]) != str(
            PROTOCOL
        ):
            raise ReleaseError("Candidate executor does not execute with the advertised protocol")
        judge: str | None = None
        validator: str | None = None
        if application:
            owned_directory(Path(config.get("TASK_DIRECTORY") or directory / "tasks"))
            # Localnet selects its validator and judge in .env; every other installation runs its release's.
            if not installation.localnet:
                if revision == "snapshot":
                    raise ReleaseError("Only localnet installs a local snapshot; select a published release")
                registry = installation.selection.registry
                validator = published_image(revision, f"{registry}/{VALIDATOR.image}")
                judge = published_image(revision, f"{registry}/factory-horde-judge")
                pull(validator, judge)
                render_image(stage / VALIDATOR.compose, VALIDATOR, validator)
            host.compose(compose(directory, installation, "config", "--quiet", source=stage))
        expected_unit = unit_content(stage, directory, config)
        installed_unit = host.unit(installation.service)
        if installed_unit.exists() and f"{directory}/executor/executor.py" not in installed_unit.read_text():
            raise ReleaseError("System service belongs to another installation; select a distinct service name")
        if not install and (not installed_unit.exists() or installed_unit.read_bytes() != expected_unit):
            raise ReleaseError("System unit changed; rerun install.sh with administrator privileges before updating")
        prepare_system_files(stage, directory, config, installation, host)
        run(["bash", str(stage / "installer/prepare-data-root.sh"), str(root)])
        activation_path = directory / "executor-activation.json"
        pending = (
            activation_path.exists() and object_value(json.loads(activation_path.read_bytes())).get("pending") is True
        )
        executor_bytes = (stage / "executor/executor.py").read_bytes()
        env_bytes = environment({key: config[key] for key in EXECUTOR_KEYS})
        activate = (
            install
            or pending
            or any(
                not path.exists() or path.read_bytes() != content
                for path, content in (
                    (directory / "executor/executor.py", executor_bytes),
                    (directory / "executor/executor.env", env_bytes),
                )
            )
        )
        if activate:
            # Commit intent before replacing either input. Every retry must finish activation.
            atomic_write(activation_path, json_bytes({"pending": True, "revision": revision}))
        executor_changed = atomic_write(directory / "executor/executor.py", executor_bytes, 0o555)
        env_changed = atomic_write(directory / "executor/executor.env", env_bytes, 0o600)
        application_activation_path = directory / "application-activation.json"
        previous: dict[str, object] = {}
        if (directory / "applied-release.json").exists():
            previous = object_value(json.loads((directory / "applied-release.json").read_bytes()))
        config_sha256 = hashlib.sha256((directory / ".env").read_bytes()).hexdigest()
        application_pending = (
            application_activation_path.exists()
            and object_value(json.loads(application_activation_path.read_bytes())).get("pending") is True
        )
        activate_application = (
            install
            or application_pending
            or previous.get("application_started") is not True
            or previous.get("config_sha256") != config_sha256
            or previous.get("judge_image") != judge
            or any(
                not (directory / name).exists() or (directory / name).read_bytes() != (stage / name).read_bytes()
                for name in ASSETS
                if not name.startswith(("installer/", "executor/"))
            )
        )
        if activate_application:
            # Preserve intent even when this invocation only prepares application assets.
            atomic_write(
                application_activation_path,
                json_bytes({"pending": True, "revision": revision}),
            )
        for name in ASSETS:
            if name == "executor/executor.py":
                continue
            atomic_write(
                directory / name, (stage / name).read_bytes(), 0o555 if name.endswith((".sh", ".py")) else 0o644
            )
        if judge is not None:
            atomic_write(directory / JUDGE_FILE, environment({"VALIDATOR_JUDGE_IMAGE": judge}), 0o644)
        atomic_write(directory / MANIFEST, metadata, 0o644)
        atomic_write(directory / "installation.json", json_bytes(asdict(installation)), 0o600)
        if install:
            install_system(stage, directory, installation, cron=application)
        started = datetime.now(UTC)
        state: dict[str, object] = {
            "revision": revision,
            "source": installation.selection.source,
            "manifest_sha256": hashlib.sha256(metadata).hexdigest(),
            "applied_at": started.isoformat(),
            "executor_changed": executor_changed,
            "health": "checking",
            "config_sha256": config_sha256,
        }
        if judge is not None:
            state["judge_image"] = judge
        if validator is not None:
            state["validator_image"] = validator
        atomic_write(directory / "applied-release.json", json_bytes(state))
        try:
            active = host.active(installation.service)
            restarted = activate or executor_changed or env_changed or not active
            if restarted:
                atomic_write(activation_path, json_bytes({"pending": True, "revision": revision}))
                host.restart(installation.service)
            health = check_health(root, installation.service, started, restarted=restarted, host=host)
            if restarted:
                atomic_write(
                    activation_path, json_bytes({"pending": False, "revision": revision, "pid": health["pid"]})
                )
            if application and not prepare_only and activate_application:
                host.compose(compose(directory, installation, "up", "-d", "--wait", "--wait-timeout", "180"))
                if "alloy" in config.get("COMPOSE_PROFILES", "").split(","):
                    # Bind-mounted configuration changes do not change Compose's service hash.
                    # Keep activation pending until Alloy has loaded the selected file.
                    host.compose(
                        compose(
                            directory,
                            installation,
                            "up",
                            "-d",
                            "--no-deps",
                            "--force-recreate",
                            "--wait",
                            "--wait-timeout",
                            "180",
                            "alloy",
                        )
                    )
                atomic_write(application_activation_path, json_bytes({"pending": False, "revision": revision}))
            state.update(
                health="healthy", executor_pid=health["pid"], application_started=application and not prepare_only
            )
        except Exception:
            state["health"] = "failed; ordinary repair required"
            atomic_write(directory / "applied-release.json", json_bytes(state))
            raise
        atomic_write(directory / "applied-release.json", json_bytes(state))
        print(json.dumps({"event": "release_applied", **state}), flush=True)


MINER_KEYS = ("ENVIRONMENT", "NETUID", "BITTENSOR_NETWORK", "HOST_WALLET_DIR")
MINER_CRON = "factory-horde-miner"


def miner_compose(directory: Path, *args: str, source: Path | None = None) -> list[str]:
    """Compose for a miner installation; its .env and the Pylon volume stay with the directory."""
    compose_file = (source or directory) / MINER.compose
    command = ["docker", "compose", "--project-directory", str(directory), "--env-file", str(directory / ".env")]
    return [*command, "-f", str(compose_file), *args]


def apply_miner(
    directory: Path, selection: Selection, *, install: bool, pinned: str | None = None, host: Host = SYSTEM
) -> None:
    """Install the miner's Compose file of one release with the miner image published for it, then start Pylon.

    Starting Pylon is idempotent: Compose recreates it only when its configuration changed. The submitter itself
    runs from cron after each update.

    Raises:
        ReleaseError: Configuration is missing, or the release or its image is not usable yet.
    """
    if os.getuid() == 0:
        raise ReleaseError("Run the miner installer/updater as the non-root Docker operator")
    config = read_env(directory / ".env")
    if missing := [key for key in MINER_KEYS if not config.get(key)]:
        raise ReleaseError(f"Explicit miner settings required in {directory / '.env'}: {', '.join(missing)}")
    with tempfile.TemporaryDirectory(prefix=".release-", dir=directory) as temporary:
        stage = Path(temporary)
        revision, metadata, content = stage_files(
            selection if pinned is None else replace(selection, ref=pinned), MINER, stage
        )
        if set(metadata) != {"schema", "platform", "files"}:
            raise ReleaseError("Incompatible miner release schema")
        if revision == "snapshot":
            raise ReleaseError("A miner installs published releases only")
        image = published_image(revision, f"{selection.registry}/{MINER.image}")
        pull(image)
        render_image(stage / MINER.compose, MINER, image)
        host.compose(miner_compose(directory, "config", "--quiet", source=stage))
        if install:
            user = pwd.getpwuid(os.getuid()).pw_name
            cron = (
                "SHELL=/bin/bash\nPATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n"
                # The submitter runs even when an update fails: it restores an envelope another writer dropped.
                f"*/5 * * * * {user} {directory}/installer/update_miner.sh {directory} >> {directory}/update.log 2>&1;"
                f" cd {directory} && docker compose run --rm -T submit >> {directory}/submit.log 2>&1\n"
            )
            atomic_write(stage / "cron", cron.encode(), 0o644)
        for installed in MINER.assets.values():
            mode = 0o555 if installed.endswith((".sh", ".py")) else 0o644
            atomic_write(directory / installed, (stage / installed).read_bytes(), mode)
        atomic_write(directory / "release-manifest.json", content, 0o644)
        atomic_write(directory / "installation.json", json_bytes({"selection": asdict(selection)}), 0o600)
        if install:
            host.install_cron(stage / "cron", MINER_CRON)
        state: dict[str, object] = {
            "revision": revision,
            "source": selection.source,
            "manifest_sha256": hashlib.sha256(content).hexdigest(),
            "applied_at": datetime.now(UTC).isoformat(),
            "miner_image": image,
        }
        state["pylon"] = "failed; ordinary repair required"
        try:
            host.compose(miner_compose(directory, "up", "-d", "--wait", "--wait-timeout", "180", "pylon"))
            state["pylon"] = "healthy"
        finally:
            atomic_write(directory / "applied-release.json", json_bytes(state))
        print(json.dumps({"event": "release_applied", **state}), flush=True)


def miner_main(arguments: argparse.Namespace) -> None:
    """Install or update a miner installation, handing off to the selected release's own updater first.

    Raises:
        ReleaseError: An installation names no release.
    """
    directory = canonical(cast(Path, arguments.directory))
    install = arguments.command == "miner-install"
    if install:
        if not arguments.ref:
            raise ReleaseError("Installation requires an explicit --ref")
        selection = Selection(arguments.ref, arguments.source or RAW_URL, arguments.git_url)
    else:
        installation = object_value(json.loads((directory / "installation.json").read_bytes()))
        selection = updated_selection(Selection.read(installation["selection"]), arguments)
    pinned = os.environ.get(HANDOFF)
    if not install and pinned is None:
        pinned, status = hand_off(selection, directory, MINER)
        if status is not None:
            sys.exit(status)
    with update_lock(directory):
        apply_miner(directory, selection, install=install, pinned=pinned)


def main() -> None:
    """CLI behind maintained shell entrypoints; the host needs no Python package installation.

    Raises:
        ReleaseError: Missing explicit installation options, caught and reported without a traceback.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    publish = commands.add_parser("manifest")
    publish.add_argument("source", type=Path)
    publish.add_argument("--check", action="store_true")
    for name in ("miner-install", "miner-update"):
        command = commands.add_parser(name)
        command.add_argument("directory", type=Path)
        command.add_argument("--ref")
        command.add_argument("--source")
        command.add_argument("--git-url", default=GIT_URL)
    for name in ("install", "update", "executor"):
        command = commands.add_parser(name)
        command.add_argument("directory", type=Path, nargs="?" if name == "executor" else None)
        command.add_argument("--env-file", type=Path)
        command.add_argument("--ref")
        command.add_argument("--source")
        command.add_argument("--git-url", default=GIT_URL)
        command.add_argument("--service", default="factory-horde-executor")
        command.add_argument("--project", default="factory-horde")
        command.add_argument("--localnet", action="store_true")
        command.add_argument("--prepare-only", action="store_true")
    arguments = parser.parse_args()
    try:
        if arguments.command == "manifest":
            manifest(canonical(cast(Path, arguments.source)), check=bool(arguments.check))
            return
        if arguments.command.startswith("miner-"):
            miner_main(arguments)
            return
        selected_directory = cast(Path | None, arguments.directory)
        if selected_directory is None:
            executor_env = read_env(canonical(cast(Path, arguments.env_file)))
            selected_directory = Path(executor_env["FACTORY_HORDE_DATA_ROOT"]).parent
        directory = canonical(selected_directory)
        pinned = os.environ.get(HANDOFF) if arguments.command == "update" else None
        if arguments.command == "update" and pinned is None and (directory / "installation.json").exists():
            pinned, status = hand_off(updated_selection(Installation.read(directory).selection, arguments), directory)
            if status is not None:
                sys.exit(status)
        with update_lock(directory):
            install = arguments.command != "update"
            application = arguments.command != "executor"
            if not install:
                previous = Installation.read(directory)
                selection = updated_selection(previous.selection, arguments)
                installation = Installation(
                    previous.service, previous.project, previous.localnet, selection, previous.identity
                )
                config = configuration(directory / ".env", directory, application=True, localnet=previous.localnet)
            else:
                env_path = (
                    directory / ".env" if (directory / ".env").exists() else cast(Path | None, arguments.env_file)
                )
                if env_path is None or not arguments.ref:
                    raise ReleaseError("Installation requires --env-file and an explicit --ref")
                config = configuration(
                    canonical(env_path), directory, application=application, localnet=bool(arguments.localnet)
                )
                installation = Installation(
                    arguments.service,
                    arguments.project,
                    bool(arguments.localnet),
                    Selection(arguments.ref, arguments.source or RAW_URL, arguments.git_url),
                    {key: config[key] for key in IDENTITY_KEYS},
                )
                atomic_write(directory / ".env", environment(config), 0o600)
            apply_release(
                directory,
                installation,
                config,
                install=install,
                application=application,
                prepare_only=bool(arguments.prepare_only),
                pinned=pinned,
            )
    except UpdateBusy as error:
        print(str(error), file=sys.stderr)
        sys.exit(75)
    except (OSError, ValueError, KeyError, ReleaseError) as error:
        print(f"Release failed: {error}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
