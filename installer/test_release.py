"""Release preflight, publication and lock invariants; real systemd coverage lives in localnet."""

import functools
import http.server
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable, Generator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest

from . import release

REPO = Path(__file__).resolve().parents[1]
# Hosts run the executor with /usr/bin/python3.14; the tests use the Python 3.14 running them, by its canonical
# path, as the updater requires of any configured EXECUTOR_PYTHON.
PYTHON = str(Path(sys.executable).resolve())


@pytest.fixture
def source(tmp_path: Path) -> Path:
    source = tmp_path / "source"
    for name in (*release.SOURCE_FILES, release.MANIFEST, release.MINER_MANIFEST):
        target = source / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / name, target)
    return source


@dataclass
class Releases:
    """A loopback HTTP server holding one release tree per commit, as raw.githubusercontent.com does."""

    url: str
    root: Path
    requests: list[str] = field(default_factory=list[str])
    # Runs before each response, after the request is recorded.
    on_request: Callable[[], None] | None = None

    def publish(self, revision: str, tree: Path) -> Path:
        shutil.copytree(tree, self.root / revision)
        return self.root / revision


class ReleaseHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args: Any, releases: Releases, **kwargs: Any) -> None:
        self.releases = releases
        super().__init__(*args, directory=str(releases.root), **kwargs)

    def do_GET(self) -> None:
        self.releases.requests.append(self.path)
        if self.releases.on_request:
            self.releases.on_request()
        super().do_GET()

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - the base class names it
        pass


@pytest.fixture
def releases(tmp_path: Path) -> Generator[Releases]:
    root = tmp_path / "releases"
    root.mkdir()
    state = Releases("", root)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(ReleaseHandler, releases=state))
    state.url = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()


def git(repository: Path, *args: str) -> str:
    """Run Git in a test repository, isolated from the user's and system's Git configuration."""
    environment = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    command = ["git", "-C", str(repository), "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args]
    return subprocess.run(command, capture_output=True, text=True, check=True, env=environment).stdout.strip()


class SimulatedHost(release.Host):
    """A host without systemd, sudo or a running application stack.

    Its executor service publishes health the way a started executor does, so the updater's own health
    check runs unchanged; Compose and system-file checks are recorded. Each failure switch makes the
    matching host operation fail as it would on a server.
    """

    health_seconds = 3

    def __init__(self, units: Path, data_root: Path) -> None:
        self.units = units
        self.data_root = data_root
        self.pid = 0
        self.restarts = 0
        self.commands: list[list[str]] = []
        self.restart_fails = False
        # A restarted executor that never reports, so the updater's health check times out.
        self.silent = False
        # Compose commands containing this argument fail.
        self.compose_fails: str | None = None

    def install_unit(self, service: str, source: Path, destination: Path, config: dict[str, str]) -> None:
        """Hold the system unit that an earlier installation put in place."""
        self.units.mkdir(exist_ok=True)
        self.unit(service).write_bytes(release.unit_content(source, destination, config))

    def unit(self, service: str) -> Path:
        return self.units / f"{service}.service"

    def verify(self, command: release.Sequence[str]) -> None:
        self.commands.append(list(command))

    def active(self, service: str) -> bool:
        if self.pid and not self.silent:
            self.heartbeat(started=False)
        return self.pid != 0

    def restart(self, service: str) -> None:
        self.restarts += 1
        if self.restart_fails:
            raise release.ReleaseError("restart failed with old process active")
        self.pid += 1
        if not self.silent:
            self.heartbeat(started=True)

    def main_pid(self, service: str) -> str:
        return str(self.pid)

    def compose(self, command: release.Sequence[str]) -> None:
        self.commands.append(list(command))
        if self.compose_fails and self.compose_fails in command:
            raise release.ReleaseError("Compose activation failed")

    def heartbeat(self, *, started: bool) -> None:
        path = self.data_root / "control/executor-health.json"
        now = release.datetime.now(release.UTC).isoformat()
        health: dict[str, object] = {"started_at": now}
        if path.exists() and not started:
            health = json.loads(path.read_bytes())
        health |= {"protocol_version": release.PROTOCOL, "pid": self.pid, "docker_ok": True, "observed_at": now}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(health))


def localnet_installation(
    source: Path, tmp_path: Path
) -> tuple[Path, release.Installation, dict[str, str], SimulatedHost]:
    """A localnet installation of the source snapshot, with its executor unit already installed."""
    destination = tmp_path / "installed"
    destination.mkdir()
    env = destination / ".env"
    env.write_text(f"ENVIRONMENT=localnet\nNETUID=2\nBITTENSOR_NETWORK=ws://subtensor:9944\nEXECUTOR_PYTHON={PYTHON}\n")
    config = release.configuration(env, destination, application=True, localnet=True)
    env.write_bytes(release.environment(config))
    installation = release.Installation(
        "factory-horde-test",
        "test",
        True,
        release.Selection("snapshot", source.as_uri()),
        {key: config[key] for key in release.IDENTITY_KEYS},
    )
    host = SimulatedHost(tmp_path / "units", Path(config["FACTORY_HORDE_DATA_ROOT"]))
    host.install_unit(installation.service, source, destination, config)
    return destination, installation, config, host


def obstruct(path: Path) -> None:
    """Put a directory where the updater writes a file, so that write fails as an unsafe destination."""
    path.unlink(missing_ok=True)
    path.mkdir(parents=True)


def test_repository_manifest_matches_committed_asset_bytes() -> None:
    release.manifest(REPO, check=True)


def test_one_resolved_revision_supplies_every_asset(source: Path, releases: Releases, tmp_path: Path) -> None:
    repository = tmp_path / "configuration"
    repository.mkdir()
    git(repository, "init", "--quiet", "--initial-branch", "deploy-validator-candidate")
    git(repository, "commit", "--quiet", "--allow-empty", "--message", "release")
    revision = git(repository, "rev-parse", "HEAD")
    releases.publish(revision, source)

    # The branch moves while the release downloads; every asset must still come from the first revision.
    def push() -> None:
        if git(repository, "rev-parse", "HEAD") == revision:
            git(repository, "commit", "--quiet", "--allow-empty", "--message", "next release")

    releases.on_request = push
    selection = release.Selection("deploy-validator-candidate", releases.url, git_url=str(repository))
    selected, _ = release.stage_release(selection, tmp_path / "stage")
    assert selected == revision and git(repository, "rev-parse", "HEAD") != revision
    assert sorted(releases.requests) == sorted(f"/{revision}/{name}" for name in (release.MANIFEST, *release.ASSETS))
    assert (tmp_path / "stage/executor/executor.py").read_bytes() == (source / "executor/executor.py").read_bytes()


@pytest.mark.parametrize(
    "failure", ("download", "checksum", "protocol", "executor_protocol", "existing_protocol", "unit")
)
def test_validation_failures_leave_installed_executor_untouched(source: Path, tmp_path: Path, failure: str) -> None:
    destination = tmp_path / "installed"
    installed = destination / "executor/executor.py"
    release.atomic_write(installed, b"original installed executor\n", 0o555)
    before = installed.stat()
    config = {
        "FACTORY_HORDE_DATA_ROOT": str(destination / "data"),
        "EXECUTOR_USER": "operator",
        "EXECUTOR_GROUP": "operator",
        "EXECUTOR_PYTHON": PYTHON,
    }
    installation = release.Installation(
        "factory-horde-test", "factory-horde-test", False, release.Selection("snapshot", source.as_uri()), config
    )
    metadata = json.loads((source / release.MANIFEST).read_bytes())
    if failure == "download":
        (source / "envs/deployed/docker-compose.yml").unlink()
    elif failure == "checksum":
        (source / "executor/executor.py").write_bytes(b"changed but not checksummed\n")
    elif failure == "protocol":
        metadata["protocol"] = 2
        (source / release.MANIFEST).write_text(json.dumps(metadata))
    elif failure == "executor_protocol":
        executor = source / "executor/executor.py"
        executor.write_text(executor.read_text().replace("PROTOCOL_VERSION = 1", "PROTOCOL_VERSION = 2"))
        release.manifest(source, check=False)
        metadata = json.loads((source / release.MANIFEST).read_bytes())
        metadata["protocol"] = 1
        (source / release.MANIFEST).write_text(json.dumps(metadata))
    elif failure == "unit":
        (source / "installer/factory-horde-executor.service").write_text("[Service]\nType=simple\n")
        release.manifest(source, check=False)
    else:
        record = Path(config["FACTORY_HORDE_DATA_ROOT"]) / "control/statuses/job.json"
        record.parent.mkdir(parents=True)
        record.write_text('{"protocol_version":2}\n')
    with pytest.raises((release.ReleaseError, OSError)):
        release.apply_release(
            destination, installation, config, install=failure == "unit", application=False, prepare_only=False
        )
    assert installed.read_bytes() == b"original installed executor\n"
    assert installed.stat().st_ino == before.st_ino and installed.stat().st_mtime_ns == before.st_mtime_ns
    assert not list(destination.glob(".release-*"))


@pytest.mark.parametrize(
    ("role", "accepted", "refused"),
    [
        (release.VALIDATOR, ["deploy-validator-refinery", "deploy-config-production"], ["deploy-miner-refinery"]),
        (release.MINER, ["deploy-miner-refinery"], ["deploy-validator-refinery", "deploy-config-refinery"]),
    ],
)
def test_each_role_follows_only_its_own_branches(
    role: release.Role, accepted: list[str], refused: list[str], tmp_path: Path
) -> None:
    repository = tmp_path / "configuration"
    repository.mkdir()
    git(repository, "init", "--quiet")
    git(repository, "commit", "--quiet", "--allow-empty", "--message", "release")
    revision = git(repository, "rev-parse", "HEAD")
    for branch in (*accepted, *refused):
        git(repository, "branch", branch)
    for branch in accepted:
        selection = release.Selection(branch, "https://releases.invalid", git_url=str(repository))
        assert selection.resolve(role) == (f"https://releases.invalid/{revision}", revision)
    for branch in refused:
        with pytest.raises(release.ReleaseError, match="Select a full commit SHA"):
            release.Selection(branch, git_url=str(repository)).resolve(role)


@pytest.mark.parametrize("role", [release.VALIDATOR, release.MINER])
def test_rendering_pins_the_release_image_in_the_installed_compose_file(
    role: release.Role, source: Path, tmp_path: Path
) -> None:
    repository_path = next(name for name, installed in role.assets.items() if installed == role.compose)
    staged = tmp_path / "stage" / role.compose
    staged.parent.mkdir(parents=True)
    shutil.copyfile(source / repository_path, staged)
    reference = f"{release.REGISTRY}/{role.image}@sha256:" + "a" * 64
    release.render_image(staged, role, reference)
    content = staged.read_text()
    assert f'image: "{reference}"' in content and role.placeholder not in content
    # A rendered file has no placeholder left, so a second rendering is refused.
    with pytest.raises(release.ReleaseError, match="exactly once"):
        release.render_image(staged, role, reference)


def test_atomic_replacement_keeps_open_old_file_and_no_change_preserves_inode(tmp_path: Path) -> None:
    destination = tmp_path / "executor.py"
    release.atomic_write(destination, b"old\n", 0o555)
    with destination.open("rb") as old:
        before = destination.stat()
        assert release.atomic_write(destination, b"new\n", 0o555)
        assert old.read() == b"old\n" and destination.read_bytes() == b"new\n"
        assert destination.stat().st_dev == before.st_dev and destination.stat().st_ino != before.st_ino
    after = destination.stat()
    assert not release.atomic_write(destination, b"new\n", 0o555)
    assert destination.stat().st_ino == after.st_ino
    assert not list(tmp_path.glob(".executor.py.*"))


def test_overlapping_cli_update_exits_busy_without_mutation(tmp_path: Path) -> None:
    destination = tmp_path / "installation"
    with release.update_lock(destination):
        result = subprocess.run(
            [PYTHON, "-I", str(REPO / "installer/release.py"), "update", str(destination)],
            text=True,
            capture_output=True,
            check=False,
        )
    assert result.returncode == 75 and "lock" in result.stderr
    assert sorted(path.name for path in destination.iterdir()) == [".update.lock"]


def test_env_parser_does_not_execute_expansions_and_preserves_literal_values(tmp_path: Path) -> None:
    path = tmp_path / "operator.env"
    path.write_text("NETUID=2\nNAME='value with spaces'\nEMPTY=\n")
    assert release.read_env(path) == {"NETUID": "2", "NAME": "value with spaces", "EMPTY": ""}
    path.write_bytes(release.environment(release.read_env(path)))
    assert release.read_env(path)["NAME"] == "value with spaces"
    for content in ("NAME=$(touch marker)", "NAME=`id`", "NETUID=2\nNETUID=12", "export NETUID=2"):
        path.write_text(content)
        with pytest.raises(release.ReleaseError):
            release.read_env(path)
    assert not (tmp_path / "marker").exists()


def test_refinery_example_survives_installer_encoding_without_a_credential(tmp_path: Path) -> None:
    config = release.read_env(REPO / "refinery/validator.env.example")
    assert config["CLAUDE_CODE_OAUTH_TOKEN"] == ""
    path = tmp_path / ".env"
    path.write_bytes(release.environment(config))
    assert release.read_env(path) == config


def test_symlink_destinations_and_unsafe_system_names_are_rejected(tmp_path: Path) -> None:
    original = tmp_path / "original"
    original.write_text("keep")
    link = tmp_path / "linked"
    link.symlink_to(original)
    with pytest.raises(release.ReleaseError):
        release.atomic_write(link, b"replace")
    assert original.read_text() == "keep"
    installation = release.Installation(
        "factory-horde-valid", "valid-project", False, release.Selection("snapshot"), {}
    )
    for service in ("docker", "factory-horde-*", "factory-horde-foo\nroot ALL=(ALL) ALL"):
        with pytest.raises(release.ReleaseError):
            replace(installation, service=service).validate()


def test_installed_executor_needs_no_package_environment(source: Path) -> None:
    executable = source / "executor/executor.py"
    result = subprocess.run(
        [PYTHON, "-I", str(executable), "--protocol-version"],
        capture_output=True,
        text=True,
        check=True,
        env={"PATH": "/usr/bin:/bin"},
    )
    assert result.stdout.strip() == "1" and os.getuid() != 0


def test_clean_localnet_configuration_generates_isolated_paths_and_distinct_tokens(tmp_path: Path) -> None:
    path = tmp_path / "operator.env"
    path.write_text(
        f"ENVIRONMENT=localnet\nNETUID=2\nBITTENSOR_NETWORK=ws://subtensor:9944\nEXECUTOR_PYTHON={PYTHON}\n"
    )
    config = release.configuration(path, tmp_path / "installation", application=True, localnet=True)
    assert config["HOST_WALLET_DIR"] == str(tmp_path / "installation/wallets")
    assert config["FACTORY_HORDE_DATA_ROOT"] == str(tmp_path / "installation/data")
    tokens = [value for key, value in config.items() if "TOKEN" in key]
    assert len(tokens) == len(set(tokens)) == 8
    assert all(len(value) == 48 for value in tokens)
    workload = (
        "EXECUTOR_TMP_SIZE",
        "EXECUTOR_FACTORY_NETWORK",
        "EXECUTOR_INFERENCE_URL",
        "EXECUTOR_JUDGE_RESERVE_SECONDS",
        "EXECUTOR_MAX_RUNNING_JOBS",
        "EXECUTOR_REGISTRY_NETWORK",
        "EXECUTOR_CONTAINER_RETENTION_HOURS",
    )
    assert set(workload) < set(release.EXECUTOR_KEYS)
    assert [config[key] for key in workload] == ["64m", "", "http://inference-proxy:8080", "180", "4", "", "168"]
    path.write_bytes(release.environment(config))
    assert release.configuration(path, tmp_path / "installation", application=True, localnet=True) == config
    config["HOST_WALLET_DIR"] = str(tmp_path / "outside-wallets")
    path.write_bytes(release.environment(config))
    with pytest.raises(release.ReleaseError, match="Localnet requires"):
        release.configuration(path, tmp_path / "installation", application=True, localnet=True)


@pytest.mark.parametrize("failure", ["replacement", "restart", "health"])
def test_retry_finishes_pending_activation(source: Path, tmp_path: Path, failure: str) -> None:
    destination, installation, config, host = localnet_installation(source, tmp_path)

    def apply() -> None:
        release.apply_release(
            destination, installation, config, install=False, application=False, prepare_only=False, host=host
        )

    if failure == "replacement":
        # The executor is replaced, then the update stops before the restart.
        obstruct(destination / release.MANIFEST)
    host.restart_fails = failure == "restart"
    host.silent = failure == "health"
    with pytest.raises(release.ReleaseError):
        apply()
    assert (destination / "executor/executor.py").read_bytes() == (source / "executor/executor.py").read_bytes()
    marker = destination / "executor-activation.json"
    assert json.loads(marker.read_bytes())["pending"] is True
    if failure == "replacement":
        (destination / release.MANIFEST).rmdir()
    host.restart_fails = host.silent = False
    before = host.restarts
    apply()
    assert host.restarts == before + 1
    assert json.loads(marker.read_bytes()) == {"pending": False, "revision": "snapshot", "pid": host.pid}
    assert json.loads((destination / "applied-release.json").read_bytes())["executor_pid"] == host.pid


def test_activation_health_rejects_fresh_heartbeat_from_old_process(tmp_path: Path) -> None:
    since = release.datetime.now(release.UTC)
    host = SimulatedHost(tmp_path / "units", tmp_path)
    host.pid = 123
    old = "2020-01-01T00:00:00+00:00"
    health = {
        "protocol_version": release.PROTOCOL,
        "pid": 123,
        "docker_ok": True,
        "observed_at": since.isoformat(),
        "started_at": old,
    }
    path = tmp_path / "control/executor-health.json"
    path.parent.mkdir()
    path.write_text(json.dumps(health))

    # The process keeps a fresh heartbeat but started before the update; the restarted one reports later.
    def restarted() -> None:
        now = release.datetime.now(release.UTC).isoformat()
        path.write_text(json.dumps(health | {"observed_at": now, "started_at": now}))

    timer = threading.Timer(1.5, restarted)
    timer.start()
    try:
        accepted = release.check_health(tmp_path, "factory-horde-test", since, restarted=True, host=host)
    finally:
        timer.cancel()
        timer.join()
    assert accepted["pid"] == 123 and accepted["started_at"] != old


@pytest.mark.parametrize("failure", ["replacement", "compose", "prepare_only", "mounted_config"])
def test_retry_activates_application_after_assets_already_match(source: Path, tmp_path: Path, failure: str) -> None:
    destination, installation, config, host = localnet_installation(source, tmp_path)
    if failure == "mounted_config":
        config["COMPOSE_PROFILES"] = "alloy"
        (destination / ".env").write_bytes(release.environment(config))

    def apply(*, prepare_only: bool = False) -> None:
        release.apply_release(
            destination, installation, config, install=False, application=True, prepare_only=prepare_only, host=host
        )

    def starts() -> list[list[str]]:
        return [command for command in host.commands if "up" in command]

    apply()
    activation_calls = 2 if failure == "mounted_config" else 1
    assert len(starts()) == activation_calls
    compose_name = "envs/deployed/docker-compose.yml"
    if failure == "mounted_config":
        compose_name = "envs/deployed/alloy/config.alloy"
        assert starts()[-1][-1] == "alloy" and "--force-recreate" in starts()[-1]
    candidate = source / compose_name
    candidate.write_text(candidate.read_text() + "\n# Updated release configuration\n")
    release.manifest(source, check=False)
    if failure == "replacement":
        # The Compose files are replaced, then the update stops before the application starts.
        obstruct(destination / release.MANIFEST)
    host.compose_fails = {"compose": "up", "mounted_config": "--force-recreate"}.get(failure)
    if failure == "prepare_only":
        apply(prepare_only=True)
    else:
        with pytest.raises(release.ReleaseError):
            apply()
    assert (destination / compose_name).read_bytes() == candidate.read_bytes()
    marker = destination / "application-activation.json"
    assert json.loads(marker.read_bytes())["pending"] is True
    if failure == "replacement":
        assert json.loads((destination / "applied-release.json").read_bytes())["application_started"] is True
        (destination / release.MANIFEST).rmdir()
    host.compose_fails = None
    before = len(starts())
    apply()
    assert len(starts()) == before + activation_calls
    assert json.loads(marker.read_bytes())["pending"] is False
    state = json.loads((destination / "applied-release.json").read_bytes())
    assert state["health"] == "healthy" and state["application_started"] is True
    apply()
    assert len(starts()) == before + activation_calls


def with_updater(tree: Path, updater: bytes) -> bytes:
    """Replace a release tree's updater and its manifest checksum consistently."""
    (tree / "installer/release.py").write_bytes(updater)
    manifest = json.loads((tree / release.MANIFEST).read_text())
    manifest["files"]["installer/release.py"] = release.hashlib.sha256(updater).hexdigest()
    (tree / release.MANIFEST).write_text(json.dumps(manifest))
    return updater


# A newer updater that records how it was started instead of updating.
RECORDING_UPDATER = b"""import hashlib, json, os, sys
from pathlib import Path
record = {
    "argv": sys.argv[1:],
    "isolated": sys.flags.isolated,
    "revision": os.environ.get("FACTORY_HORDE_UPDATER_REVISION"),
    "sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
}
Path(sys.argv[2]).with_name("handoff.json").write_text(json.dumps(record))
raise SystemExit(75)
"""


def test_matching_updater_applies_the_resolved_revision_itself(
    source: Path, releases: Releases, tmp_path: Path
) -> None:
    revision = "b" * 40
    releases.publish(revision, source)
    selection = release.Selection(revision, releases.url)
    assert release.hand_off(selection, tmp_path) == (revision, None)
    assert releases.requests == [f"/{revision}/{release.MANIFEST}", f"/{revision}/installer/release.py"]


def test_newer_updater_applies_the_same_revision(source: Path, releases: Releases, tmp_path: Path) -> None:
    revision = "c" * 40
    updater = with_updater(releases.publish(revision, source), RECORDING_UPDATER)
    directory = tmp_path / "installation"
    directory.mkdir()
    selection = {"ref": revision, "source": releases.url, "git_url": release.GIT_URL}
    installation = {"service": "factory-horde-test", "project": "fh", "localnet": True, "selection": selection}
    (directory / "installation.json").write_text(json.dumps({**installation, "identity": {}}))
    result = subprocess.run(
        [PYTHON, "-I", str(REPO / "installer/release.py"), "update", str(directory)],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 75, result.stderr
    assert json.loads((tmp_path / "handoff.json").read_text()) == {
        "argv": ["update", str(directory)],
        "isolated": 1,
        "revision": revision,
        "sha256": release.hashlib.sha256(updater).hexdigest(),
    }
    assert not list(directory.glob(".updater-*"))


def test_newer_updater_must_match_its_manifest(source: Path, releases: Releases, tmp_path: Path) -> None:
    revision = "d" * 40
    tree = releases.publish(revision, source)
    with_updater(tree, RECORDING_UPDATER)
    (tree / "installer/release.py").write_bytes(b"tampered")
    with pytest.raises(release.ReleaseError, match="checksum"):
        _ = release.hand_off(release.Selection(revision, releases.url), tmp_path)
    assert not (tmp_path / "handoff.json").exists()


def test_update_command_hands_off_to_the_selected_updater(source: Path, tmp_path: Path) -> None:
    with_updater(
        source, b'import os\nprint("handed off", os.environ["FACTORY_HORDE_UPDATER_REVISION"])\nraise SystemExit(7)\n'
    )
    directory = tmp_path / "installation"
    directory.mkdir()
    selection = {"ref": "snapshot", "source": f"file://{source}", "git_url": release.GIT_URL}
    installation = {"service": "factory-horde-test", "project": "fh", "localnet": True, "selection": selection}
    (directory / "installation.json").write_text(json.dumps({**installation, "identity": {}}))
    result = subprocess.run(
        [PYTHON, "-I", str(REPO / "installer/release.py"), "update", str(directory)],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 7 and result.stdout == "handed off snapshot\n"
    assert sorted(path.name for path in directory.iterdir()) == ["installation.json"]


# registry:3.1.3. Release images are pushed to it the way the deploy workflows push them to GHCR.
REGISTRY_IMAGE = "docker.io/library/registry@sha256:29172d09b5bc18e830ee72cb587f969766f6305b479daacab52575e1bbc27469"


def docker(*args: str) -> str:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture(scope="module")
def registry() -> Generator[str]:
    """A real image registry on loopback; yields the owner the release images are pushed under.

    Raises:
        OSError: The registry did not start answering in time.
    """
    if os.environ.get("FH_REGISTRY_TEST") != "1":
        pytest.skip("Set FH_REGISTRY_TEST=1 to test release image lookups against a local registry in Docker")
    name = f"fh-test-registry-{os.getpid()}"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        address = f"127.0.0.1:{probe.getsockname()[1]}"
    # The host network, so that the Docker daemon pushes and pulls through the same loopback address.
    docker(
        "run", "--detach", "--name", name, "--network", "host", "--env", f"REGISTRY_HTTP_ADDR={address}", REGISTRY_IMAGE
    )
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                with urllib.request.urlopen(f"http://{address}/v2/", timeout=2):
                    break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.2)
        yield f"{address}/backend-developers-ltd"
    finally:
        subprocess.run(["docker", "rm", "--force", name], capture_output=True, check=False)
        # The updater pulled the published images by digest; remove them with the registry.
        pulled = docker("image", "ls", "--quiet", "--filter", f"reference={address}/*/*").split()
        if pulled:
            subprocess.run(["docker", "image", "rm", "--force", *pulled], capture_output=True, check=False)


def publish_image(registry: str, image: str, revision: str, content: str, workspace: Path) -> str:
    """Push a small image as one release commit's image and return its digest reference."""
    context = workspace / f"{image}-{revision[:4]}-{content}"
    context.mkdir()
    (context / "content.txt").write_text(f"{image} {content}")
    (context / "Dockerfile").write_text("FROM scratch\nCOPY content.txt /\n")
    tag = f"{registry}/{image}:sha-{revision}"
    docker("build", "--quiet", "--platform", "linux/amd64", "--tag", tag, str(context))
    pushed = docker("push", tag)
    digest = re.search(r"digest: (sha256:[a-f0-9]{64})", pushed)
    assert digest, pushed
    reference = f"{registry}/{image}@{digest.group(1)}"
    # Servers start without the image, so the updater has to pull it.
    subprocess.run(["docker", "image", "rm", tag, reference], capture_output=True, check=False)
    return reference


def pulled(reference: str) -> bool:
    return subprocess.run(["docker", "image", "inspect", reference], capture_output=True, check=False).returncode == 0


def test_published_image_is_the_digest_the_release_tag_names(registry: str, tmp_path: Path) -> None:
    revision = "1" * 40
    repository = f"{registry}/factory-horde-judge"
    with pytest.raises(release.ReleaseError, match="is published for release"):
        release.published_image(revision, repository)
    judge = publish_image(registry, "factory-horde-judge", revision, "first", tmp_path)
    assert release.published_image(revision, repository) == judge
    # A republished tag names other bytes; servers read the tag once, when they apply the release.
    republished = publish_image(registry, "factory-horde-judge", revision, "second", tmp_path)
    assert republished != judge and release.published_image(revision, repository) == republished


def test_application_runs_the_images_published_for_its_release(
    source: Path, releases: Releases, registry: str, tmp_path: Path
) -> None:
    revision = "e" * 40
    releases.publish(revision, source)
    destination = tmp_path / "installed"
    destination.mkdir()
    wallets = tmp_path / "wallets"
    wallets.mkdir()
    env = destination / ".env"
    env.write_text(
        f"ENVIRONMENT=production\nNETUID=11\nBITTENSOR_NETWORK=ws://chain:9944\nHOST_WALLET_DIR={wallets}\n"
        f"EXECUTOR_PYTHON={PYTHON}\n"
    )
    config = release.configuration(env, destination, application=True)
    env.write_bytes(release.environment(config))
    installation = release.Installation(
        "factory-horde-test",
        "test",
        False,
        release.Selection(revision, releases.url, registry=registry),
        {key: config[key] for key in release.IDENTITY_KEYS},
    )
    host = SimulatedHost(tmp_path / "units", Path(config["FACTORY_HORDE_DATA_ROOT"]))
    host.install_unit(installation.service, source, destination, config)

    def apply(selected: release.Installation) -> None:
        release.apply_release(
            destination, selected, config, install=False, application=True, prepare_only=False, host=host
        )

    def starts() -> int:
        return sum("up" in command for command in host.commands)

    def installed_judge() -> str:
        return release.read_env(destination / release.JUDGE_FILE)["VALIDATOR_JUDGE_IMAGE"]

    def installed_validator() -> str:
        compose = (destination / release.VALIDATOR.compose).read_text()
        match = re.search(r'image: "([^"]*factory-horde-validator[^"]*)"', compose)
        assert match, compose
        return match.group(1)

    # Before both of its images are published, a release changes nothing.
    with pytest.raises(release.ReleaseError, match="factory-horde-validator is published"):
        apply(installation)
    validator = publish_image(registry, "factory-horde-validator", revision, "first", tmp_path)
    with pytest.raises(release.ReleaseError, match="factory-horde-judge is published"):
        apply(installation)
    assert not (destination / "envs").exists() and not (destination / "applied-release.json").exists()
    judge = publish_image(registry, "factory-horde-judge", revision, "first", tmp_path)
    assert not pulled(judge) and not pulled(validator)
    apply(installation)
    assert installed_judge() == judge and installed_validator() == validator and pulled(judge) and pulled(validator)
    state = json.loads((destination / "applied-release.json").read_bytes())
    assert state["judge_image"] == judge and state["validator_image"] == validator
    assert starts() == 1
    # The same release with the same images leaves the application running.
    apply(installation)
    assert starts() == 1
    # A judge or validator republished for the same commit restarts the application with it.
    republished = publish_image(registry, "factory-horde-judge", revision, "second", tmp_path)
    apply(installation)
    assert starts() == 2 and installed_judge() == republished
    rebuilt = publish_image(registry, "factory-horde-validator", revision, "second", tmp_path)
    apply(installation)
    assert starts() == 3 and installed_validator() == rebuilt
    # A newer release waits for its images, then applies as a whole.
    pending = "f" * 40
    candidate = releases.publish(pending, source) / "envs/deployed/docker-compose.yml"
    candidate.write_text(candidate.read_text() + "\n# Updated release configuration\n")
    release.manifest(releases.root / pending, check=False)
    installed = {name: (destination / name).read_bytes() for name in (*release.ASSETS, release.JUDGE_FILE)}
    record = (destination / "applied-release.json").read_bytes()
    waiting = replace(installation, selection=replace(installation.selection, ref=pending))
    publish_image(registry, "factory-horde-validator", pending, "third", tmp_path)
    with pytest.raises(release.ReleaseError, match="factory-horde-judge is published"):
        apply(waiting)
    assert {name: (destination / name).read_bytes() for name in installed} == installed
    assert (destination / "applied-release.json").read_bytes() == record
    newer = publish_image(registry, "factory-horde-judge", pending, "third", tmp_path)
    apply(waiting)
    assert starts() == 4 and installed_judge() == newer
    assert (destination / "envs/deployed/docker-compose.yml").read_text().endswith("# Updated release configuration\n")
    # Only localnet, which selects its images in .env, may install a local snapshot.
    snapshot = replace(installation, selection=release.Selection("snapshot", source.as_uri(), registry=registry))
    with pytest.raises(release.ReleaseError, match="Only localnet"):
        apply(snapshot)


def miner_installation(tmp_path: Path) -> Path:
    """A miner's installation directory holding only the .env its operator prepared."""
    directory = tmp_path / "miner"
    directory.mkdir()
    wallets = tmp_path / "wallets"
    wallets.mkdir()
    (directory / ".env").write_text(
        f"ENVIRONMENT=production\nNETUID=11\nBITTENSOR_NETWORK=ws://chain:9944\nHOST_WALLET_DIR={wallets}\n"
        "BITTENSOR_WALLET_NAME=miner\nMINER_PYLON_TOKEN=a\nPYLON_OPEN_ACCESS_TOKEN=b\nPYLON_METRICS_TOKEN=c\n"
    )
    return directory


class MinerHost(SimulatedHost):
    """Records the miner's cron file instead of installing it into /etc/cron.d."""

    def __init__(self, units: Path, data_root: Path) -> None:
        super().__init__(units, data_root)
        self.crons: dict[str, str] = {}

    def install_cron(self, source: Path, name: str) -> None:
        self.crons[name] = source.read_text()


def test_miner_runs_the_miner_image_published_for_its_release(
    source: Path, releases: Releases, registry: str, tmp_path: Path
) -> None:
    revision = "a" * 40
    releases.publish(revision, source)
    directory = miner_installation(tmp_path)
    env = (directory / ".env").read_bytes()
    host = MinerHost(tmp_path / "units", tmp_path / "data")
    selection = release.Selection(revision, releases.url, registry=registry)

    def pylon_starts() -> int:
        return sum(command[-1] == "pylon" and "up" in command for command in host.commands)

    # Before its miner image is published, a release changes nothing.
    with pytest.raises(release.ReleaseError, match="factory-horde-miner is published"):
        release.apply_miner(directory, selection, install=True, host=host)
    assert sorted(path.name for path in directory.iterdir()) == [".env"]
    image = publish_image(registry, "factory-horde-miner", revision, "first", tmp_path)
    release.apply_miner(directory, selection, install=True, host=host)
    compose = (directory / "docker-compose.yml").read_text()
    assert f'image: "{image}"' in compose and pulled(image)
    assert (directory / "installer/update_miner.sh").stat().st_mode & 0o777 == 0o555
    assert (directory / ".env").read_bytes() == env
    assert json.loads((directory / "installation.json").read_bytes())["selection"]["ref"] == revision
    state = json.loads((directory / "applied-release.json").read_bytes())
    assert state["miner_image"] == image and state["pylon"] == "healthy" and pylon_starts() == 1
    cron = host.crons[release.MINER_CRON]
    assert f"{directory}/installer/update_miner.sh {directory} >>" in cron and "run --rm -T submit" in cron
    # An update leaves the cron entry alone and only asks Compose to keep Pylon up.
    release.apply_miner(directory, selection, install=False, host=host)
    assert pylon_starts() == 2 and list(host.crons) == [release.MINER_CRON]
    # A failed Pylon start is recorded and fails the update.
    host.compose_fails = "pylon"
    with pytest.raises(release.ReleaseError):
        release.apply_miner(directory, selection, install=False, host=host)
    assert json.loads((directory / "applied-release.json").read_bytes())["pylon"].startswith("failed")


def test_miner_requires_its_chain_settings(source: Path, releases: Releases, tmp_path: Path) -> None:
    directory = miner_installation(tmp_path)
    (directory / ".env").write_text("ENVIRONMENT=production\n")
    revision = "b" * 40
    releases.publish(revision, source)
    with pytest.raises(release.ReleaseError, match="NETUID, BITTENSOR_NETWORK, HOST_WALLET_DIR"):
        release.apply_miner(directory, release.Selection(revision, releases.url), install=True)
    assert not releases.requests


def test_miner_update_hands_off_to_the_selected_updater(source: Path, releases: Releases, tmp_path: Path) -> None:
    revision = "9" * 40
    tree = releases.publish(revision, source)
    updater = b"import os\nprint('handed off', os.environ['FACTORY_HORDE_UPDATER_REVISION'])\nraise SystemExit(7)\n"
    (tree / "installer/release.py").write_bytes(updater)
    manifest = json.loads((tree / release.MINER_MANIFEST).read_text())
    manifest["files"]["installer/release.py"] = release.hashlib.sha256(updater).hexdigest()
    (tree / release.MINER_MANIFEST).write_text(json.dumps(manifest))
    directory = miner_installation(tmp_path)
    selection = {"ref": revision, "source": releases.url, "git_url": release.GIT_URL}
    (directory / "installation.json").write_text(json.dumps({"selection": selection}))
    result = subprocess.run(
        [PYTHON, "-I", str(REPO / "installer/release.py"), "miner-update", str(directory)],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 7 and result.stdout == f"handed off {revision}\n", result.stderr
    assert releases.requests == [f"/{revision}/{release.MINER_MANIFEST}", f"/{revision}/installer/release.py"]
