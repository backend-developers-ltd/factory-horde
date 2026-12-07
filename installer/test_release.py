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
from collections.abc import Generator
from dataclasses import replace
from pathlib import Path

import pytest

from . import release

REPO = Path(__file__).resolve().parents[1]
# Hosts run the executor with /usr/bin/python3.14; the tests use the Python 3.14 running them, by its canonical
# path, as the updater requires of any configured EXECUTOR_PYTHON.
PYTHON = str(Path(sys.executable).resolve())


@pytest.fixture
def source(tmp_path: Path) -> Path:
    source = tmp_path / "source"
    for name in (*release.ASSETS, release.MANIFEST):
        target = source / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / name, target)
    return source


def test_repository_manifest_matches_committed_asset_bytes() -> None:
    release.manifest(REPO, check=True)


def test_one_resolved_revision_supplies_every_asset(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolutions: list[tuple[str, ...]] = []
    urls: list[str] = []
    revision = "a" * 40

    def resolve(args: release.Sequence[str], *, quiet: bool = False) -> str:
        resolutions.append(tuple(args))
        return revision + "\trefs/heads/deploy-config-candidate"

    def download(url: str) -> bytes:
        urls.append(url)
        prefix = "https://release.example/" + revision + "/"
        assert url.startswith(prefix)
        return (source / url.removeprefix(prefix)).read_bytes()

    monkeypatch.setattr(release, "run", resolve)
    monkeypatch.setattr(release, "fetch", download)
    selected, _ = release.stage_release(
        release.Selection("deploy-config-candidate", "https://release.example"), tmp_path / "stage"
    )
    assert selected == revision and len(resolutions) == 1 and len(urls) == len(release.ASSETS) + 1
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
def test_retry_finishes_pending_activation(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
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
    unit = tmp_path / "unit.service"
    unit.write_bytes(release.unit_content(source, destination, config))

    def path(value: str | Path) -> Path:
        return unit if str(value).startswith("/etc/systemd/system/") else Path(value)

    def prepare(*args: object) -> None:
        pass

    def active(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess([], 0, "", "")

    monkeypatch.setattr(release, "Path", path)
    monkeypatch.setattr(release, "prepare_system_files", prepare)
    monkeypatch.setattr(release.subprocess, "run", active)
    restarts: list[str] = []
    failing = True

    def run(args: release.Sequence[str], *, quiet: bool = False) -> str:
        if "--protocol-version" in args:
            return str(release.PROTOCOL)
        if "restart" in args:
            restarts.append("restart")
            if failing and failure == "restart":
                raise release.ReleaseError("restart failed with old process active")
        return ""

    original_write = release.atomic_write

    def write(path: Path, content: bytes, mode: int = 0o640) -> bool:
        changed = original_write(path, content, mode)
        if failing and failure == "replacement" and path == destination / "executor/executor.py":
            raise RuntimeError("interrupted after replacement")
        return changed

    def health(
        root: Path, service: str, since: object, *, restarted: bool = False, **kwargs: object
    ) -> dict[str, object]:
        assert restarted
        if failing and failure == "health":
            raise release.ReleaseError("old heartbeat")
        return {"pid": 456}

    monkeypatch.setattr(release, "run", run)
    monkeypatch.setattr(release, "atomic_write", write)
    monkeypatch.setattr(release, "check_health", health)
    with pytest.raises((RuntimeError, release.ReleaseError)):
        release.apply_release(destination, installation, config, install=False, application=False, prepare_only=False)
    marker = destination / "executor-activation.json"
    assert json.loads(marker.read_bytes())["pending"] is True
    before = len(restarts)
    failing = False
    release.apply_release(destination, installation, config, install=False, application=False, prepare_only=False)
    assert len(restarts) == before + 1
    assert json.loads(marker.read_bytes())["pending"] is False
    assert json.loads((destination / "applied-release.json").read_bytes())["executor_pid"] == 456


def test_activation_health_rejects_fresh_heartbeat_from_old_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    since = release.datetime.now(release.UTC)
    health = {
        "protocol_version": release.PROTOCOL,
        "pid": 123,
        "docker_ok": True,
        "observed_at": since.isoformat(),
        "started_at": "2020-01-01T00:00:00+00:00",
    }
    path = tmp_path / "control/executor-health.json"
    path.parent.mkdir()
    path.write_text(json.dumps(health))

    def current_pid(*args: object, **kwargs: object) -> str:
        return "123"

    monkeypatch.setattr(release, "run", current_pid)
    polls: list[float] = []

    def sleep(seconds: float) -> None:
        polls.append(seconds)
        health["started_at"] = since.isoformat()
        path.write_text(json.dumps(health))

    monkeypatch.setattr(release.time, "sleep", sleep)
    assert release.check_health(tmp_path, "factory-horde-test", since, restarted=True)["pid"] == 123
    assert polls == [1]


@pytest.mark.parametrize("failure", ["replacement", "compose", "prepare_only", "mounted_config"])
def test_retry_activates_application_after_assets_already_match(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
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
    unit = tmp_path / "unit.service"
    unit.write_bytes(release.unit_content(source, destination, config))

    def path(value: str | Path) -> Path:
        return unit if str(value).startswith("/etc/systemd/system/") else Path(value)

    def prepare(*args: object) -> None:
        pass

    def active(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess([], 0, "", "")

    def health(*args: object, **kwargs: object) -> dict[str, object]:
        return {"pid": 456}

    if failure == "mounted_config":
        config["COMPOSE_PROFILES"] = "alloy"
        env.write_bytes(release.environment(config))
    failing = False
    starts: list[tuple[str, ...]] = []

    def run(args: release.Sequence[str], *, quiet: bool = False) -> str:
        if "--protocol-version" in args:
            return str(release.PROTOCOL)
        if "up" in args:
            starts.append(tuple(args))
            if failing and (failure == "compose" or failure == "mounted_config" and "--force-recreate" in args):
                raise release.ReleaseError("Compose activation failed")
        return ""

    original_write = release.atomic_write
    compose_name = "envs/deployed/docker-compose.yml"

    def write(path: Path, content: bytes, mode: int = 0o640) -> bool:
        changed = original_write(path, content, mode)
        if failing and failure == "replacement" and path == destination / compose_name:
            raise RuntimeError("interrupted after Compose replacement")
        return changed

    monkeypatch.setattr(release, "Path", path)
    monkeypatch.setattr(release, "prepare_system_files", prepare)
    monkeypatch.setattr(release.subprocess, "run", active)
    monkeypatch.setattr(release, "check_health", health)
    monkeypatch.setattr(release, "run", run)
    monkeypatch.setattr(release, "atomic_write", write)
    release.apply_release(
        destination,
        installation,
        config,
        install=False,
        application=True,
        prepare_only=False,
    )
    activation_calls = 2 if failure == "mounted_config" else 1
    assert len(starts) == activation_calls
    if failure == "mounted_config":
        compose_name = "envs/deployed/alloy/config.alloy"
        assert starts[-1][-1] == "alloy"
        assert "--force-recreate" in starts[-1]
    candidate = source / compose_name
    candidate.write_text(candidate.read_text() + "\n# Updated release configuration\n")
    release.manifest(source, check=False)
    failing = True
    if failure == "prepare_only":
        release.apply_release(
            destination,
            installation,
            config,
            install=False,
            application=True,
            prepare_only=True,
        )
    else:
        with pytest.raises((RuntimeError, release.ReleaseError)):
            release.apply_release(
                destination,
                installation,
                config,
                install=False,
                application=True,
                prepare_only=False,
            )
    assert (destination / compose_name).read_bytes() == candidate.read_bytes()
    marker = destination / "application-activation.json"
    assert json.loads(marker.read_bytes())["pending"] is True
    if failure == "replacement":
        assert json.loads((destination / "applied-release.json").read_bytes())["application_started"] is True
    before = len(starts)
    failing = False
    release.apply_release(
        destination,
        installation,
        config,
        install=False,
        application=True,
        prepare_only=False,
    )
    assert len(starts) == before + activation_calls
    assert json.loads(marker.read_bytes())["pending"] is False
    state = json.loads((destination / "applied-release.json").read_bytes())
    assert state["health"] == "healthy" and state["application_started"] is True
    release.apply_release(
        destination,
        installation,
        config,
        install=False,
        application=True,
        prepare_only=False,
    )
    assert len(starts) == before + activation_calls


def serve(source: Path, monkeypatch: pytest.MonkeyPatch, revision: str) -> list[str]:
    """Serve the source tree as one release revision and record downloaded URLs."""
    urls: list[str] = []

    def download(url: str) -> bytes:
        urls.append(url)
        return (source / url.removeprefix(f"https://release.example/{revision}/")).read_bytes()

    monkeypatch.setattr(release, "fetch", download)
    return urls


def unexpected(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
    pytest.fail("unexpected handoff")


def newer_updater(source: Path) -> bytes:
    """Change the source updater and its manifest checksum consistently."""
    updater = (REPO / "installer/release.py").read_bytes() + b"\n# newer\n"
    (source / "installer/release.py").write_bytes(updater)
    manifest = json.loads((source / release.MANIFEST).read_text())
    manifest["files"]["installer/release.py"] = release.hashlib.sha256(updater).hexdigest()
    (source / release.MANIFEST).write_text(json.dumps(manifest))
    return updater


def test_matching_updater_applies_the_resolved_revision_itself(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    revision = "b" * 40
    urls = serve(source, monkeypatch, revision)
    monkeypatch.setattr(release.subprocess, "run", unexpected)
    selection = release.Selection(revision, "https://release.example")
    assert release.hand_off(selection, tmp_path) == (revision, None)
    assert len(urls) == 2


def test_newer_updater_applies_the_same_revision(source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    revision = "c" * 40
    serve(source, monkeypatch, revision)
    updater = newer_updater(source)
    calls: list[tuple[list[str], dict[str, str], bytes]] = []

    def child(command: list[str], *, env: dict[str, str], check: bool) -> subprocess.CompletedProcess[str]:
        calls.append((command, env, Path(command[2]).read_bytes()))
        return subprocess.CompletedProcess(command, 75)

    monkeypatch.setattr(release.subprocess, "run", child)
    monkeypatch.setattr(release.sys, "argv", ["release.py", "update", str(tmp_path)])
    assert release.hand_off(release.Selection(revision, "https://release.example"), tmp_path) == (revision, 75)
    [(command, env, staged)] = calls
    assert command[1:2] == ["-I"] and command[3:] == ["update", str(tmp_path)]
    assert env[release.HANDOFF] == revision and staged == updater
    assert not list(tmp_path.glob(".updater-*"))


def test_newer_updater_must_match_its_manifest(source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    revision = "d" * 40
    serve(source, monkeypatch, revision)
    newer_updater(source)
    (source / "installer/release.py").write_bytes(b"tampered")
    monkeypatch.setattr(release.subprocess, "run", unexpected)
    with pytest.raises(release.ReleaseError, match="checksum"):
        _ = release.hand_off(release.Selection(revision, "https://release.example"), tmp_path)


def test_update_command_hands_off_to_the_selected_updater(source: Path, tmp_path: Path) -> None:
    updater = b'import os\nprint("handed off", os.environ["FACTORY_HORDE_UPDATER_REVISION"])\nraise SystemExit(7)\n'
    (source / "installer/release.py").write_bytes(updater)
    manifest = json.loads((source / release.MANIFEST).read_text())
    manifest["files"]["installer/release.py"] = release.hashlib.sha256(updater).hexdigest()
    (source / release.MANIFEST).write_text(json.dumps(manifest))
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


# registry:3.1.3. Judges are pushed to it the way publish-judge.yml pushes them to GHCR.
REGISTRY_IMAGE = "docker.io/library/registry@sha256:29172d09b5bc18e830ee72cb587f969766f6305b479daacab52575e1bbc27469"


def docker(*args: str) -> str:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture(scope="module")
def registry() -> Generator[str]:
    """A real image registry on loopback; yields the judge repository in it.

    Raises:
        OSError: The registry did not start answering in time.
    """
    if os.environ.get("FH_REGISTRY_TEST") != "1":
        pytest.skip("Set FH_REGISTRY_TEST=1 to test the judge lookup against a local registry in Docker")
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
        yield f"{address}/backend-developers-ltd/factory-horde-judge"
    finally:
        subprocess.run(["docker", "rm", "--force", name], capture_output=True, check=False)
        # The updater pulled the published judges by digest; remove them with the registry.
        pulled = docker("image", "ls", "--quiet", "--filter", f"reference={address}/*/*").split()
        if pulled:
            subprocess.run(["docker", "image", "rm", "--force", *pulled], capture_output=True, check=False)


def publish_judge(repository: str, revision: str, content: str, workspace: Path) -> str:
    """Push a small image as the judge of one release commit and return its digest reference."""
    context = workspace / f"judge-{revision[:4]}-{content}"
    context.mkdir()
    (context / "judge.txt").write_text(content)
    (context / "Dockerfile").write_text("FROM scratch\nCOPY judge.txt /\n")
    tag = f"{repository}:sha-{revision}"
    docker("build", "--quiet", "--platform", "linux/amd64", "--tag", tag, str(context))
    pushed = docker("push", tag)
    digest = re.search(r"digest: (sha256:[a-f0-9]{64})", pushed)
    assert digest, pushed
    reference = f"{repository}@{digest.group(1)}"
    # Servers start without the image, so the updater has to pull it.
    subprocess.run(["docker", "image", "rm", tag, reference], capture_output=True, check=False)
    return reference


def pulled(reference: str) -> bool:
    return subprocess.run(["docker", "image", "inspect", reference], capture_output=True, check=False).returncode == 0


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - the base class names it
        pass


@pytest.fixture
def releases(tmp_path: Path) -> Generator[tuple[str, Path]]:
    """A loopback HTTP server holding one release tree per commit, as raw.githubusercontent.com does."""
    root = tmp_path / "releases"
    root.mkdir()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(QuietHandler, directory=str(root)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", root
    finally:
        server.shutdown()
        server.server_close()


def test_published_judge_is_the_digest_the_release_tag_names(registry: str, tmp_path: Path) -> None:
    revision = "1" * 40
    with pytest.raises(release.ReleaseError, match="No judge is published"):
        release.published_judge(revision, registry)
    judge = publish_judge(registry, revision, "first", tmp_path)
    assert release.published_judge(revision, registry) == judge
    # A republished tag names other bytes; servers read the tag once, when they apply the release.
    republished = publish_judge(registry, revision, "second", tmp_path)
    assert republished != judge and release.published_judge(revision, registry) == republished


class SimulatedHost(release.Host):
    """A host without systemd, sudo or a running application stack.

    Its executor service publishes health the way a started executor does, so the updater's own health
    check runs unchanged; Compose and system-file checks are recorded.
    """

    def __init__(self, units: Path, data_root: Path) -> None:
        self.units = units
        self.data_root = data_root
        self.pid = 0
        self.commands: list[list[str]] = []

    def unit(self, service: str) -> Path:
        return self.units / f"{service}.service"

    def verify(self, command: release.Sequence[str]) -> None:
        self.commands.append(list(command))

    def active(self, service: str) -> bool:
        if self.pid:
            self.heartbeat(started=False)
        return self.pid != 0

    def restart(self, service: str) -> None:
        self.pid += 1
        self.heartbeat(started=True)

    def main_pid(self, service: str) -> str:
        return str(self.pid)

    def compose(self, command: release.Sequence[str]) -> None:
        self.commands.append(list(command))

    def heartbeat(self, *, started: bool) -> None:
        path = self.data_root / "control/executor-health.json"
        now = release.datetime.now(release.UTC).isoformat()
        health: dict[str, object] = {"started_at": now}
        if path.exists() and not started:
            health = json.loads(path.read_bytes())
        health |= {"protocol_version": release.PROTOCOL, "pid": self.pid, "docker_ok": True, "observed_at": now}
        path.write_text(json.dumps(health))


def test_application_runs_the_judge_published_for_its_release(
    source: Path, releases: tuple[str, Path], registry: str, tmp_path: Path
) -> None:
    base, root = releases
    revision = "e" * 40
    shutil.copytree(source, root / revision)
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
        release.Selection(revision, base, judge=registry),
        {key: config[key] for key in release.IDENTITY_KEYS},
    )
    host = SimulatedHost(tmp_path / "units", Path(config["FACTORY_HORDE_DATA_ROOT"]))
    host.unit("factory-horde-test").parent.mkdir()
    host.unit("factory-horde-test").write_bytes(release.unit_content(source, destination, config))

    def apply(selected: release.Installation) -> None:
        release.apply_release(
            destination, selected, config, install=False, application=True, prepare_only=False, host=host
        )

    def starts() -> int:
        return sum("up" in command for command in host.commands)

    def installed_judge() -> str:
        return release.read_env(destination / release.JUDGE_FILE)["VALIDATOR_JUDGE_IMAGE"]

    # Before its judge is published, a release changes nothing.
    with pytest.raises(release.ReleaseError, match="No judge is published"):
        apply(installation)
    assert not (destination / "envs").exists() and not (destination / "applied-release.json").exists()
    judge = publish_judge(registry, revision, "first", tmp_path)
    assert not pulled(judge)
    apply(installation)
    assert installed_judge() == judge and pulled(judge)
    assert json.loads((destination / "applied-release.json").read_bytes())["judge_image"] == judge
    assert starts() == 1
    # The same release with the same judge leaves the application running.
    apply(installation)
    assert starts() == 1
    # A judge republished for the same commit restarts the application with it.
    republished = publish_judge(registry, revision, "second", tmp_path)
    apply(installation)
    assert starts() == 2 and installed_judge() == republished
    # A newer release waits for its judge, then applies as a whole.
    pending = "f" * 40
    shutil.copytree(source, root / pending)
    candidate = root / pending / "envs/deployed/docker-compose.yml"
    candidate.write_text(candidate.read_text() + "\n# Updated release configuration\n")
    release.manifest(root / pending, check=False)
    installed = {name: (destination / name).read_bytes() for name in (*release.ASSETS, release.JUDGE_FILE)}
    record = (destination / "applied-release.json").read_bytes()
    waiting = replace(installation, selection=replace(installation.selection, ref=pending))
    with pytest.raises(release.ReleaseError, match="No judge is published"):
        apply(waiting)
    assert {name: (destination / name).read_bytes() for name in installed} == installed
    assert (destination / "applied-release.json").read_bytes() == record
    newer = publish_judge(registry, pending, "third", tmp_path)
    apply(waiting)
    assert starts() == 3 and installed_judge() == newer
    assert (destination / "envs/deployed/docker-compose.yml").read_bytes() == candidate.read_bytes()
    # Only localnet, which selects its judge in .env, may install a local snapshot.
    snapshot = replace(installation, selection=release.Selection("snapshot", source.as_uri(), judge=registry))
    with pytest.raises(release.ReleaseError, match="Only localnet"):
        apply(snapshot)
