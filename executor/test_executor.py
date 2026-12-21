"""Standalone executor protocol, uncertainty and durable at-most-once checks, against a fake docker CLI."""

import hashlib
import json
import os
import subprocess
import sys
import tarfile
import zlib
from collections.abc import Generator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import override
from uuid import uuid4

import pytest
from freezegun import freeze_time
from testpath import MockCommand

from validator.health import ExecutorHealth, ExecutorMetrics
from validator.records import JobStatus

from .executor import (
    BUILDER_SYSCALLS,
    BUILDER_UID,
    BUILDKIT_IMAGE,
    CAPTURE_LIMIT,
    IMAGE_LIMIT,
    PNG_SIGNATURE,
    POSTGRES_IMAGE,
    PRUNE_INTERVAL_SECONDS,
    PULL_RETRY_DELAYS,
    REDIS_IMAGE,
    REQUIREMENT,
    RESERVED_LABELS,
    SECCOMP,
    WEB_APP,
    ApplicationRunner,
    Capture,
    Docker,
    DockerError,
    DockerRejected,
    Executor,
    Files,
    ProtocolError,
    Request,
    Settings,
    WebApplication,
    archive_builder_home,
    builder_profile,
    configure,
    encode,
    now,
    object_value,
    parse,
    png_dimensions,
    sandbox_file,
    timestamp,
)
from .fake_docker import NEVER, Daemon, daemon_script

FIXTURES = Path(__file__).resolve().parents[1] / "spec/fixtures/protocol-v1"
EXECUTOR = Path(__file__).with_name("executor.py")


@pytest.fixture
def job_request() -> Request:
    value = parse((FIXTURES / "factory-request.json").read_bytes())
    value.update(created_at=now(), deadline=(datetime.now(UTC) + timedelta(minutes=5)).isoformat())
    return Request.load(value, str(value["job_id"]) + ".json")


@pytest.fixture
def daemon(tmp_path_factory: pytest.TempPathFactory) -> Generator[Daemon]:
    """A fake Docker daemon behind the `docker` command on PATH; its state survives executor restarts."""
    home = tmp_path_factory.mktemp("docker")
    daemon = Daemon(home)
    with MockCommand("docker", content=daemon_script(home)):
        try:
            yield daemon
        finally:
            daemon.release_all()


@pytest.fixture
def settings(tmp_path: Path, job_request: Request, daemon: Daemon) -> Settings:
    """A prepared job tree on the fake daemon; failed pulls are retried without waiting."""
    manifest = parse((FIXTURES / "input-manifest.json").read_bytes())
    Files(tmp_path).write(f"{job_request.input_dir}/task.json", manifest)
    (tmp_path / job_request.input_dir / "specification.md").write_bytes((FIXTURES / "specification.md").read_bytes())
    (tmp_path / job_request.output_dir).mkdir()
    return Settings(tmp_path, os.getuid(), os.getgid(), pull_retry_delays=(0.0,) * len(PULL_RETRY_DELAYS))


@pytest.fixture
def executor(settings: Settings) -> Executor:
    return Executor(settings)


def status(executor: Executor, job_request: Request) -> JobStatus:
    return JobStatus.model_validate_json(executor.files.read_bytes(f"control/statuses/{job_request.job_id}.json"))


def count(daemon: Daemon, *command: str) -> int:
    return len(daemon.calls(*command))


def test_health_separates_heartbeat_from_daemon_and_reconciliation(executor: Executor, daemon: Daemon) -> None:
    daemon.offline()
    executor.health({"unobserved"}, 0)
    health = ExecutorHealth.model_validate_json(executor.files.read_bytes("control/executor-health.json"))
    assert health.observed_at >= health.started_at
    assert not health.docker_ok and not health.reconciled
    executor.observed_jobs.add("unobserved")
    executor.health({"unobserved"}, 0)
    health = ExecutorHealth.model_validate_json(executor.files.read_bytes("control/executor-health.json"))
    assert health.reconciled and not health.docker_ok
    executor.health({"unobserved"}, 1)
    health = ExecutorHealth.model_validate_json(executor.files.read_bytes("control/executor-health.json"))
    assert not health.reconciled and health.rejected_requests == 1


def test_executor_metrics_match_validator_bridge(executor: Executor) -> None:
    executor.metrics.observe("pull", "ok", 0.75)
    with ThreadPoolExecutor(max_workers=1) as pool:
        executor.poll(pool)
    metrics = ExecutorMetrics.model_validate_json(executor.files.read_bytes("control/executor-metrics.json"))
    pulls = [entry.value for entry in metrics.factory_horde_executor_operations_total if entry.operation == "pull"]
    assert pulls == [1]
    (histogram,) = [item for item in metrics.factory_horde_executor_operation_seconds if item.operation == "pull"]
    assert histogram.count == 1 and histogram.sum == 0.75 and histogram.buckets[-1] == 1


@pytest.mark.parametrize(("operation", "outcome"), [("ps", "ok"), ("application", "timeout")])
def test_capacity_and_sandbox_timeout_metrics_keep_the_bridge_valid(
    executor: Executor, operation: str, outcome: str
) -> None:
    executor.metrics.observe(operation, outcome, 1)
    with ThreadPoolExecutor(max_workers=1) as pool:
        executor.poll(pool)
    ExecutorMetrics.model_validate_json(executor.files.read_bytes("control/executor-metrics.json"))


def test_durable_exit_survives_new_executor_without_docker(
    executor: Executor, daemon: Daemon, job_request: Request
) -> None:
    executor.step(job_request)
    executor.step(job_request)
    executor.step(job_request)
    assert status(executor, job_request).execution == "running"
    daemon.finish(job_request.name)
    executor.step(job_request)
    terminal = status(executor, job_request)
    assert terminal.application_succeeded and count(daemon, "start") == 1
    daemon.offline()
    restarted = Executor(executor.settings)
    restarted.step(job_request)
    assert status(restarted, job_request) == terminal
    assert count(daemon, "create") == count(daemon, "start") == 1


def test_absent_or_unavailable_expected_execution_never_means_stopped(
    executor: Executor, daemon: Daemon, job_request: Request
) -> None:
    executor.step(job_request)
    daemon.remove(job_request.name)
    executor.step(job_request)
    assert not status(executor, job_request).confirmed_stopped
    assert "missing" in (status(executor, job_request).reason or "")
    daemon.offline()
    executor.step(job_request)
    assert status(executor, job_request).execution == "unresolved"
    assert count(daemon, "create") == 1 and count(daemon, "start") == 0


def test_transient_pull_failure_is_retried(executor: Executor, daemon: Daemon, job_request: Request) -> None:
    daemon.fail("pull", "fixture transient pull failure", times=len(executor.settings.pull_retry_delays))
    executor.step(job_request)
    assert count(daemon, "pull") == len(PULL_RETRY_DELAYS) + 1 and count(daemon, "create") == 1


def test_pull_failure_permanently_prevents_start(executor: Executor, daemon: Daemon, job_request: Request) -> None:
    # Every attempt of the first step fails; a later pull would succeed.
    daemon.fail("pull", "fixture pull failure", times=len(executor.settings.pull_retry_delays) + 1)
    executor.step(job_request)
    failed = status(executor, job_request)
    assert failed.state == "failed" and failed.execution == "never_started" and failed.confirmed_stopped
    executor.step(job_request)
    assert status(executor, job_request) == failed and count(daemon, "create") == 0


def test_conflicting_request_preserves_terminal_evidence(
    executor: Executor, daemon: Daemon, job_request: Request
) -> None:
    daemon.fail("pull", "fixture pull failure")
    executor.step(job_request)
    original = status(executor, job_request)
    changed = Request.load(
        {**job_request.record, "image": job_request.image.replace("a" * 64, "b" * 64)}, job_request.job_id + ".json"
    )
    with pytest.raises(ProtocolError, match="Conflicting"):
        executor.step(changed)
    assert status(executor, job_request) == original


@pytest.mark.parametrize("path", sorted(FIXTURES.glob("invalid-request-*.json")), ids=lambda path: path.stem)
def test_invalid_request_contract(path: Path) -> None:
    with pytest.raises((ValueError, KeyError)):
        Request.load(parse(path.read_bytes()), "11111111-1111-4111-8111-111111111111.json")


def test_nofollow_io_and_atomic_immutability(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    files = Files(root)
    files.write("record.json", {"value": 1}, immutable=True)
    with pytest.raises(ProtocolError):
        files.write("record.json", {"value": 2}, immutable=True)
    assert files.read_bytes("record.json") == encode({"value": 1})
    (root / "outside").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(OSError):
        files.write("outside/escaped.json", {"value": 2})
    (root / "link.json").symlink_to(root / "record.json")
    with pytest.raises((OSError, ProtocolError)):
        files.write("link.json", {"value": 2})
    os.mkfifo(root / "pipe")
    with pytest.raises(ProtocolError, match="regular"):
        files.read_bytes("pipe")
    assert not (tmp_path / "escaped.json").exists()


def test_strict_json() -> None:
    with pytest.raises(ProtocolError):
        parse('{"key":1,"key":2}')
    with pytest.raises(ProtocolError):
        parse('{"key":NaN}')
    with pytest.raises(json.JSONDecodeError):
        parse('{"key":')


def cancel(executor: Executor, request: Request) -> None:
    executor.files.write(
        f"control/stops/{request.job_id}.json",
        {**request.identity(), "requested_at": now(), "reason": "operator"},
        immutable=True,
    )


@pytest.mark.parametrize("phase", ["reserved", "created", "expired"])
def test_cancel_before_execution_is_permanent(
    executor: Executor, daemon: Daemon, job_request: Request, phase: str
) -> None:
    if phase == "created":
        executor.step(job_request)
    if phase == "expired":
        record = {
            **job_request.record,
            "created_at": (datetime.now(UTC) - timedelta(minutes=2)).isoformat(),
            "deadline": (datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
        }
        job_request = Request.load(record, job_request.job_id + ".json")
    else:
        cancel(executor, job_request)
    executor.step(job_request)
    terminal = status(executor, job_request)
    assert terminal.confirmed_stopped and terminal.execution == "never_started"
    replacement = Executor(executor.settings)
    replacement.step(job_request)
    assert status(replacement, job_request) == terminal and count(daemon, "start") == 0


@pytest.mark.parametrize("phase", ["created", "running", "exited"])
def test_restart_reconciles_actual_execution_without_replacement(
    executor: Executor, daemon: Daemon, job_request: Request, phase: str
) -> None:
    executor.step(job_request)
    if phase != "created":
        executor.step(job_request)
    if phase == "exited":
        daemon.finish(job_request.name)
    replacement = Executor(executor.settings)
    replacement.step(job_request)
    replacement.step(job_request)
    assert count(daemon, "create") == count(daemon, "start") == 1
    assert status(replacement, job_request).execution == ("exited" if phase == "exited" else "running")


def test_ambiguous_start_cannot_acknowledge_cancel_or_retry(
    executor: Executor, daemon: Daemon, job_request: Request
) -> None:
    executor.step(job_request)
    identifier = daemon.container_id(job_request.name)
    executor.save_ledger(job_request, {"phase": "start_attempted", "container_id": identifier, "closed": False})
    cancel(executor, job_request)
    executor.step(job_request)
    observed = status(executor, job_request)
    assert observed.execution == "unresolved" and observed.startup_forbidden
    assert not observed.confirmed_stopped and count(daemon, "start") == 0


def test_same_name_with_replacement_id_is_unresolved(executor: Executor, daemon: Daemon, job_request: Request) -> None:
    executor.step(job_request)
    daemon.replace(job_request.name)
    executor.step(job_request)
    assert not status(executor, job_request).confirmed_stopped
    assert count(daemon, "start") == 0 and count(daemon, "create") == 1


def signals(daemon: Daemon) -> list[str]:
    return [call[2] for call in daemon.calls("kill")]


def test_grace_survives_restart_and_force_stop_requires_inspection(
    executor: Executor, daemon: Daemon, job_request: Request
) -> None:
    daemon.ignore_term()
    executor.step(job_request)
    executor.step(job_request)
    cancel(executor, job_request)
    executor.step(job_request)
    assert signals(daemon) == ["TERM"] and not status(executor, job_request).confirmed_stopped
    ledger = executor.files.read(f"control/executor/{job_request.job_id}.json")
    ledger["stop_by"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    executor.save_ledger(job_request, ledger)
    replacement = Executor(executor.settings)
    replacement.step(job_request)
    terminal = status(replacement, job_request)
    assert signals(daemon) == ["TERM", "KILL"]
    assert terminal.confirmed_stopped and terminal.forced and terminal.exit_code == 137
    assert not terminal.application_succeeded


def test_pending_pull_has_no_early_cancellation_ack(executor: Executor, daemon: Daemon, job_request: Request) -> None:
    daemon.hold("pull")
    executor.files.write(f"control/requests/{job_request.job_id}.json", job_request.record, immutable=True)
    with ThreadPoolExecutor(max_workers=5) as pool:
        executor.poll(pool)
        assert daemon.held("pull")
        cancel(executor, job_request)
        for _ in range(3):
            executor.poll(pool)
        assert not status(executor, job_request).confirmed_stopped
        assert len(executor.active) == 1
        daemon.release("pull")
        executor.active[job_request.job_id].result(timeout=5)
    assert status(executor, job_request).confirmed_stopped and count(daemon, "create") == 0
    replacement = Executor(executor.settings)
    replacement.step(job_request)
    assert count(daemon, "start") == 0 and count(daemon, "create") == 0


@pytest.mark.parametrize("cancelled", [False, True])
def test_sigterm_interrupts_held_pull_before_restart(
    executor: Executor,
    daemon: Daemon,
    job_request: Request,
    cancelled: bool,
) -> None:
    root = executor.settings.root
    daemon.hold("pull")
    executor.files.write(f"control/requests/{job_request.job_id}.json", job_request.record)
    env = {**os.environ, "EXECUTOR_POLL_SECONDS": "0.05"}
    command = [sys.executable, "-I", str(EXECUTOR), "--root", str(root)]
    with subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as process:
        try:
            assert daemon.held("pull"), "Executor never entered the held pull"
            assert not status(executor, job_request).confirmed_stopped
            if cancelled:
                cancel(executor, job_request)
            process.terminate()
            _, stderr = process.communicate(timeout=3)
            assert process.returncode == 0, stderr
            # The pull was never answered, so nothing was created or started.
            assert count(daemon, "create") == count(daemon, "start") == 0
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
    daemon.release("pull")
    assert not status(executor, job_request).confirmed_stopped
    replacement = Executor(executor.settings)
    replacement.step(job_request)
    replacement.step(job_request)
    assert count(daemon, "create") == count(daemon, "start") == (0 if cancelled else 1)
    replacement.step(job_request)
    assert status(replacement, job_request).execution == ("never_started" if cancelled else "running")


def test_signalled_docker_client_cannot_prove_pull_failure(executor: Executor, daemon: Daemon) -> None:
    daemon.interrupt("pull")
    with pytest.raises(DockerError, match="interrupted"):
        executor.docker.call("pull", timeout=3)


def test_slow_pull_does_not_block_other_cancelled_jobs(
    executor: Executor, daemon: Daemon, job_request: Request
) -> None:
    daemon.hold("pull")
    executor.files.write(f"control/requests/{job_request.job_id}.json", job_request.record)
    others: list[Request] = []
    for _ in range(4):
        job_id = str(uuid4())
        record = {**job_request.record, "job_id": job_id, "factory_job_id": job_id}
        request = Request.load(record, job_id + ".json")
        executor.files.write(f"control/requests/{job_id}.json", record)
        cancel(executor, request)
        others.append(request)
    with ThreadPoolExecutor(max_workers=5) as pool:
        executor.poll(pool)
        assert daemon.held("pull")
        for request in others:
            executor.active[request.job_id].result(timeout=5)
            assert status(executor, request).confirmed_stopped
        assert not executor.active[job_request.job_id].done()
        daemon.release("pull")
        executor.active[job_request.job_id].result(timeout=5)
    assert count(daemon, "create") == 1


def test_future_request_cannot_start_early(executor: Executor, daemon: Daemon, job_request: Request) -> None:
    record = {**job_request.record, "created_at": (datetime.now(UTC) + timedelta(minutes=1)).isoformat()}
    request = Request.load(record, job_request.job_id + ".json")
    executor.step(request)
    assert status(executor, request).state == "pending" and count(daemon, "create") == 0


def test_cancel_during_create_never_acknowledges_outstanding_startup(
    executor: Executor, daemon: Daemon, job_request: Request
) -> None:
    # The daemon creates the container before its response reaches the executor.
    daemon.hold("create")
    executor.files.write(f"control/requests/{job_request.job_id}.json", job_request.record)
    with ThreadPoolExecutor(max_workers=5) as pool:
        executor.poll(pool)
        assert daemon.held("create")
        cancel(executor, job_request)
        executor.poll(pool)
        assert not status(executor, job_request).confirmed_stopped
        daemon.release("create")
        executor.active[job_request.job_id].result(timeout=5)
    executor.step(job_request)
    terminal = status(executor, job_request)
    assert terminal.confirmed_stopped and terminal.execution == "never_started"
    assert count(daemon, "start") == 0 and count(daemon, "create") == 1
    replacement = Executor(executor.settings)
    replacement.step(job_request)
    assert status(replacement, job_request) == terminal and count(daemon, "start") == 0


def test_zero_grace_still_sends_term_before_kill(executor: Executor, daemon: Daemon, job_request: Request) -> None:
    job_request = Request.load({**job_request.record, "stop_grace_seconds": 0}, job_request.job_id + ".json")
    daemon.ignore_term()
    executor.step(job_request)
    executor.step(job_request)
    cancel(executor, job_request)
    executor.step(job_request)
    assert signals(daemon) == ["TERM"] and not status(executor, job_request).confirmed_stopped
    executor.step(job_request)
    assert signals(daemon) == ["TERM", "KILL"] and status(executor, job_request).confirmed_stopped


@pytest.mark.parametrize("phase", ["start_attempted", "start_rejected"])
@pytest.mark.parametrize("cancelled", [False, True])
def test_runtime_start_rejection_is_terminal_after_restart(
    executor: Executor, daemon: Daemon, job_request: Request, phase: str, cancelled: bool
) -> None:
    executor.step(job_request)
    # What Docker records when the runtime cannot start the container's process.
    daemon.update(
        job_request.name,
        Status="created",
        Running=False,
        ExitCode=127,
        StartedAt=NEVER,
        FinishedAt=NEVER,
        Error="failed to create task: executable file not found",
    )
    identifier = daemon.container_id(job_request.name)
    executor.save_ledger(job_request, {"phase": phase, "container_id": identifier, "closed": cancelled})
    replacement = Executor(executor.settings)
    replacement.step(job_request)
    failed = status(replacement, job_request)
    assert failed.confirmed_stopped and failed.execution == "never_started" and failed.state == "failed"
    replacement.step(job_request)
    assert status(replacement, job_request) == failed and count(daemon, "start") == 0


@pytest.mark.parametrize("operation", ["create", "start"])
def test_completed_cli_rejection_is_persisted_before_reconciliation(
    executor: Executor, daemon: Daemon, job_request: Request, operation: str
) -> None:
    if operation == "start":
        executor.step(job_request)
    daemon.fail(operation, "Error response from daemon: operation rejected")
    executor.step(job_request)
    ledger = executor.files.read(f"control/executor/{job_request.job_id}.json")
    assert ledger["phase"] == operation + "_rejected" and ledger["closed"] is True
    replacement = Executor(executor.settings)
    replacement.step(job_request)
    observed = status(replacement, job_request)
    # A failed start response alone cannot prove the daemon did not execute it.
    assert observed.confirmed_stopped == (operation == "create")
    # The rejected call is the only start the daemon received, so nothing ever started.
    assert count(daemon, "start") == (operation == "start")


class RecordingFiles(Files):
    """Shared files that record the path of every record publication."""

    def __init__(self, root: Path):
        super().__init__(root)
        self.writes: list[str] = []

    @override
    def write(self, relative: str, value: dict[str, object], *, immutable: bool = False) -> None:
        self.writes.append(relative)
        super().write(relative, value, immutable=immutable)


def advance(executor: Executor, pool: ThreadPoolExecutor, request: Request) -> None:
    """Let one poll schedule the job and wait for its step."""
    executor.poll(pool)
    executor.active[request.job_id].result(timeout=5)


@pytest.mark.parametrize("restarted", [False, True])
@pytest.mark.parametrize("outcome", ["never_started", "exited"])
def test_completed_jobs_leave_polling_after_durable_reconciliation(
    settings: Settings,
    daemon: Daemon,
    job_request: Request,
    restarted: bool,
    outcome: str,
) -> None:
    files = RecordingFiles(settings.root)
    executor = Executor(settings, files=files)
    files.write(f"control/requests/{job_request.job_id}.json", job_request.record, immutable=True)
    if outcome == "never_started":
        daemon.fail("pull", "fixture pull failure")
    with ThreadPoolExecutor(max_workers=1) as pool:
        advance(executor, pool, job_request)
        if outcome == "exited":
            advance(executor, pool, job_request)
            daemon.finish(job_request.name)
            advance(executor, pool, job_request)
    terminal = status(executor, job_request)
    assert terminal.execution == outcome
    if restarted:
        executor = Executor(settings, files=files)
        # Reconcile a durable decision whose public status needs repair.
        (settings.root / f"control/statuses/{job_request.job_id}.json").unlink()
        with ThreadPoolExecutor(max_workers=1) as pool:
            advance(executor, pool, job_request)
        assert status(executor, job_request) == terminal
    files.writes.clear()
    with ThreadPoolExecutor(max_workers=1) as pool:
        for _ in range(3):
            executor.poll(pool)
            assert not executor.active
    assert all(job_request.job_id not in name for name in files.writes)
    assert executor.files.read("control/executor-health.json")["reconciled"] is True


class UnavailableTerminalStatusFiles(Files):
    """Shared files on which publishing one job's terminal status fails until repaired."""

    def __init__(self, root: Path, request: Request):
        super().__init__(root)
        self.status = f"control/statuses/{request.job_id}.json"
        self.failing = True

    @override
    def write(self, relative: str, value: dict[str, object], *, immutable: bool = False) -> None:
        if self.failing and relative == self.status and value["execution"] == "never_started":
            raise OSError("terminal status unavailable")
        super().write(relative, value, immutable=immutable)


def test_terminal_publication_failure_stays_scheduled_until_repaired(
    settings: Settings, daemon: Daemon, job_request: Request
) -> None:
    files = UnavailableTerminalStatusFiles(settings.root, job_request)
    executor = Executor(settings, files=files)
    daemon.fail("pull", "fixture pull failure")
    files.write(f"control/requests/{job_request.job_id}.json", job_request.record, immutable=True)
    with ThreadPoolExecutor(max_workers=1) as pool:
        advance(executor, pool, job_request)
        assert job_request.job_id not in executor.completed_jobs
        assert status(executor, job_request).execution == "unresolved"
        files.failing = False
        advance(executor, pool, job_request)
        executor.poll(pool)
        assert not executor.active
    assert status(executor, job_request).execution == "never_started"


def create_arguments(executor: Executor, daemon: Daemon, request: Request, settings: Settings) -> list[str]:
    """The create command that the executor sends for request under settings."""
    Docker(settings, executor.files, executor.metrics, executor.shutdown).create(request)
    daemon.remove(request.name)
    return daemon.calls("create")[-1]


def values(arguments: Sequence[str], flag: str) -> list[str]:
    return [arguments[index + 1] for index, argument in enumerate(arguments) if argument == flag]


@pytest.fixture
def judge_request(settings: Settings, job_request: Request) -> Request:
    value = parse((FIXTURES / "judge-request.json").read_bytes())
    value.update(created_at=now(), deadline=(datetime.now(UTC) + timedelta(minutes=5)).isoformat())
    request = Request.load(value, str(value["job_id"]) + ".json")
    assert request.report_dir is not None
    (settings.root / request.report_dir).mkdir()
    return request


def test_default_workloads_stay_offline_without_environment(
    executor: Executor, daemon: Daemon, job_request: Request, judge_request: Request
) -> None:
    for request in (job_request, judge_request):
        arguments = create_arguments(executor, daemon, request, executor.settings)
        assert values(arguments, "--network") == ["none"]
        assert values(arguments, "--tmpfs") == ["/tmp:rw,nosuid,nodev,size=64m"]
        assert values(arguments, "--env") == (
            [f"FACTORY_HORDE_JUDGE_IMAGE={request.image}"] if request.kind == "judge" else []
        )
        assert arguments[-1] == request.image
    assert not daemon.calls("network")


def test_factories_and_judges_join_the_inference_network(
    executor: Executor, daemon: Daemon, job_request: Request, judge_request: Request
) -> None:
    daemon.network("factory-horde-inference", proxy="inference-proxy")
    settings = Settings(
        executor.settings.root,
        os.getuid(),
        os.getgid(),
        tmp_size="1g",
        factory_network="factory-horde-inference",
        inference_url="http://proxy.example:8080",
    )
    factory = create_arguments(executor, daemon, job_request, settings)
    assert values(factory, "--network") == [job_request.name + "-inference"]
    assert values(factory, "--env") == [
        "ANTHROPIC_BASE_URL=http://proxy.example:8080",
        "CLAUDE_CODE_OAUTH_TOKEN=inference-proxy",
    ]
    assert values(factory, "--tmpfs") == ["/tmp:rw,nosuid,nodev,size=1g"] and factory[-1] == job_request.image
    judge = create_arguments(executor, daemon, judge_request, settings)
    assert values(judge, "--network") == [judge_request.name + "-inference"]
    assert values(judge, "--env") == [f"FACTORY_HORDE_JUDGE_IMAGE={judge_request.image}", *values(factory, "--env")]
    assert values(judge, "--tmpfs") == ["/tmp:rw,nosuid,nodev,size=1g"] and judge[-1] == judge_request.image
    unchanged = create_arguments(executor, daemon, job_request, executor.settings)
    assert [a for a in factory if a not in unchanged] == [
        job_request.name + "-inference",
        "/tmp:rw,nosuid,nodev,size=1g",
        "--env",
        "ANTHROPIC_BASE_URL=http://proxy.example:8080",
        "--env",
        "CLAUDE_CODE_OAUTH_TOKEN=inference-proxy",
    ]
    # Each workload's own internal, gateway-isolated network reaches only the proxy.
    for request in (job_request, judge_request):
        with daemon.state() as state:
            network = state["networks"][request.name + "-inference"]
        assert network["Internal"] is True
        assert network["Options"] == {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"}
        assert network["Labels"] == {"factory_horde.request_sha256": request.digest}
        assert list(network["Containers"]) == [daemon.container_id("factory-horde-inference-proxy-1")]


WORKLOAD_KEYS = ("EXECUTOR_FACTORY_NETWORK", "EXECUTOR_INFERENCE_URL", "EXECUTOR_TMP_SIZE")


def configured(root: Path, monkeypatch: pytest.MonkeyPatch, environment: dict[str, str]) -> Settings:
    for key in (
        *WORKLOAD_KEYS,
        "EXECUTOR_JUDGE_RESERVE_SECONDS",
        "EXECUTOR_MAX_RUNNING_JOBS",
        "EXECUTOR_CONTAINER_RETENTION_HOURS",
        "EXECUTOR_REGISTRY_NETWORK",
        "EXECUTOR_BUILD_SECONDS",
    ):
        monkeypatch.delenv(key, raising=False)
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    return configure(["--root", str(root)])


def test_environment_selects_workload_network_and_tmp_size(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    default = configured(tmp_path, monkeypatch, {})
    assert (default.factory_network, default.inference_url, default.tmp_size) == (
        "",
        "http://inference-proxy:8080",
        "64m",
    )
    selected = ("factory-horde-inference", "https://proxy.example/base", "1g")
    settings = configured(tmp_path, monkeypatch, dict(zip(WORKLOAD_KEYS, selected, strict=True)))
    assert (settings.factory_network, settings.inference_url, settings.tmp_size) == selected
    assert default.judge_reserve_seconds == 180 and default.max_running_jobs == 4
    assert configured(tmp_path, monkeypatch, {"EXECUTOR_MAX_RUNNING_JOBS": "6"}).max_running_jobs == 6
    assert configured(tmp_path, monkeypatch, {"EXECUTOR_JUDGE_RESERVE_SECONDS": "300"}).judge_reserve_seconds == 300
    assert default.build_seconds == 300
    assert configured(tmp_path, monkeypatch, {"EXECUTOR_BUILD_SECONDS": "420"}).build_seconds == 420
    assert default.container_retention_hours == 168
    assert (
        configured(tmp_path, monkeypatch, {"EXECUTOR_CONTAINER_RETENTION_HOURS": "48"}).container_retention_hours == 48
    )
    assert default.pull_retry_delays == PULL_RETRY_DELAYS


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("EXECUTOR_FACTORY_NETWORK", "host"),
        ("EXECUTOR_FACTORY_NETWORK", "bridge"),
        ("EXECUTOR_FACTORY_NETWORK", "none"),
        ("EXECUTOR_FACTORY_NETWORK", "container:other"),
        ("EXECUTOR_FACTORY_NETWORK", "--privileged"),
        ("EXECUTOR_FACTORY_NETWORK", "name=inference,alias=other"),
        ("EXECUTOR_FACTORY_NETWORK", "two words"),
        ("EXECUTOR_INFERENCE_URL", ""),
        ("EXECUTOR_INFERENCE_URL", "inference-proxy:8080"),
        ("EXECUTOR_INFERENCE_URL", "http://inference-proxy:8080 --privileged"),
        ("EXECUTOR_TMP_SIZE", ""),
        ("EXECUTOR_TMP_SIZE", "0m"),
        ("EXECUTOR_TMP_SIZE", "64"),
        ("EXECUTOR_TMP_SIZE", "64m,exec"),
        ("EXECUTOR_JUDGE_RESERVE_SECONDS", "-1"),
        ("EXECUTOR_MAX_RUNNING_JOBS", "0"),
        ("EXECUTOR_CONTAINER_RETENTION_HOURS", "0"),
        ("EXECUTOR_BUILD_SECONDS", "0"),
        ("EXECUTOR_REGISTRY_NETWORK", "host"),
        ("EXECUTOR_REGISTRY_NETWORK", "two words"),
    ],
)
def test_invalid_workload_settings_are_rejected_at_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], key: str, value: str
) -> None:
    with pytest.raises(SystemExit) as error:
        configured(tmp_path, monkeypatch, {key: value})
    assert error.value.code == 2 and "error:" in capsys.readouterr().err and not list(tmp_path.iterdir())


def test_rejected_application_create_answers_judge_and_allows_terminal_status(
    executor: Executor, daemon: Daemon, judge_request: Request
) -> None:
    identifier = daemon.workload(judge_request)
    executor.save_ledger(judge_request, {"phase": "start_attempted", "closed": False, "container_id": identifier})
    daemon.fail("create", "Error response from daemon: no space left on device")
    channel = f"control/runners/{judge_request.job_id}"
    executor.files.write(f"{channel}/1.request.json", {"id": "step-1", "argv": ["ls"], "stdin": "", "observation": "x"})
    executor.step(judge_request)
    response = executor.files.read(f"{channel}/1.response.json")
    assert "no space left on device" in str(object_value(response["result"])["failure"])
    executor.step(judge_request)
    assert executor.files.read(f"{channel}/1.response.json") == response and count(daemon, "create") == 1
    daemon.finish(judge_request.name)
    executor.step(judge_request)
    terminal = status(executor, judge_request)
    assert terminal.execution == "exited" and terminal.confirmed_stopped


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        ("proxy missing", "Expected one inference-proxy on the configured network"),
        ("address pools exhausted", "all predefined address pools have been fully subnetted"),
    ],
)
def test_network_preparation_failure_stays_retryable(
    settings: Settings, daemon: Daemon, job_request: Request, failure: str, reason: str
) -> None:
    executor = Executor(replace(settings, factory_network="factory-horde-inference"))
    if failure == "proxy missing":
        daemon.network("factory-horde-inference")
    else:
        daemon.network("factory-horde-inference", proxy="inference-proxy")
        daemon.fail("network create", "Error response from daemon: " + reason, times=1)
    executor.step(job_request)
    ledger = executor.files.read(f"control/executor/{job_request.job_id}.json")
    assert ledger["phase"] == "reserved" and ledger["closed"] is False
    observed = status(executor, job_request)
    assert observed.execution == "unresolved" and reason in (observed.reason or "") and count(daemon, "create") == 0
    if failure == "proxy missing":
        daemon.proxy("factory-horde-inference", "inference-proxy")
    executor.step(job_request)
    assert count(daemon, "create") == 1
    assert executor.files.read(f"control/executor/{job_request.job_id}.json")["phase"] == "created"


def test_judge_budget_is_frozen_once_with_a_reserve(settings: Settings, judge_request: Request) -> None:
    executor = Executor(replace(settings, judge_reserve_seconds=60))
    executor.docker.prepare(judge_request)
    channel = f"control/runners/{judge_request.job_id}"
    budget = executor.files.read(f"{channel}/budget.json")
    assert timestamp(budget["sandbox_deadline"]) == judge_request.deadline - timedelta(seconds=60)
    replace_docker = Docker(
        replace(executor.settings, judge_reserve_seconds=1), executor.files, executor.metrics, executor.shutdown
    )
    replace_docker.prepare(judge_request)
    assert executor.files.read(f"{channel}/budget.json") == budget
    runner = ApplicationRunner(executor, judge_request, {})
    assert runner.sandbox_deadline() == judge_request.deadline - timedelta(seconds=60)


def test_workloads_log_to_json_files_with_their_job_id(executor: Executor, judge_request: Request) -> None:
    arguments = executor.docker.prepare(judge_request)
    options = [arguments[index + 1] for index, value in enumerate(arguments) if value in ("--log-driver", "--log-opt")]
    assert options == ["json-file", "max-size=10m", "max-file=3", "labels=factory_horde.job_id"]


def test_reserve_never_exceeds_half_of_the_judge_duration(settings: Settings, judge_request: Request) -> None:
    executor = Executor(replace(settings, judge_reserve_seconds=86400))
    executor.docker.prepare(judge_request)
    created = timestamp(judge_request.record["created_at"])
    half = judge_request.deadline - (judge_request.deadline - created) / 2
    assert ApplicationRunner(executor, judge_request, {}).sandbox_deadline() == half


def spend_budget(executor: Executor, request: Request) -> None:
    executor.files.write(
        f"control/runners/{request.job_id}/budget.json",
        {"protocol_version": 1, "sandbox_deadline": (datetime.now(UTC) - timedelta(seconds=1)).isoformat()},
    )


def test_spent_budget_returns_an_unexecuted_capture(executor: Executor, judge_request: Request) -> None:
    spend_budget(executor, judge_request)
    outcome = ApplicationRunner(executor, judge_request, {}).execute(
        {"id": "step-3", "argv": ["ls"], "stdin": "", "observation": "x"}
    )
    assert outcome["id"] == "step-3" and outcome["budget_exhausted"] is True and outcome["exit_code"] == -1


def test_jobs_wait_for_a_workload_slot(
    settings: Settings, daemon: Daemon, job_request: Request, capsys: pytest.CaptureFixture[str]
) -> None:
    executor = Executor(replace(settings, max_running_jobs=2))
    first, second = str(uuid4()), str(uuid4())
    daemon.other_job(first)
    daemon.other_job(second)
    executor.step(job_request)
    executor.step(job_request)
    waiting = status(executor, job_request)
    assert waiting.state == "pending" and waiting.reason == "Waiting for a workload slot"
    assert count(daemon, "create") == 0
    assert capsys.readouterr().out.count('"workload_slot_wait"') == 1
    daemon.remove("factory-horde-" + second)
    executor.step(job_request)
    assert count(daemon, "create") == 1


def test_a_job_holding_a_slot_is_never_blocked(settings: Settings, daemon: Daemon, job_request: Request) -> None:
    executor = Executor(replace(settings, max_running_jobs=1))
    daemon.workload(job_request)
    assert executor.slot_available(job_request)
    daemon.remove(job_request.name)
    daemon.other_job(str(uuid4()))
    assert not executor.slot_available(job_request)


def test_labels_of_a_projects_image_hold_no_slot(settings: Settings, daemon: Daemon, job_request: Request) -> None:
    executor = Executor(replace(settings, max_running_jobs=1))
    labels = {"factory_horde.job_id": f"{uuid4()} {uuid4()} a b"}
    daemon.put(f"factory-horde-{uuid4()}-web", "f" * 64, "image", labels, "running")
    assert executor.slot_available(job_request)
    daemon.other_job(str(uuid4()))
    assert not executor.slot_available(job_request)


def test_a_terminal_job_left_in_created_state_releases_its_slot(
    settings: Settings, daemon: Daemon, job_request: Request
) -> None:
    executor = Executor(replace(settings, max_running_jobs=1))
    rejected = str(uuid4())
    daemon.other_job(rejected, status="created")
    executor.files.write(f"control/executor/{rejected}.json", {"phase": "start_rejected", "closed": True})
    assert not executor.slot_available(job_request)
    executor.files.write(
        f"control/executor/{rejected}.json", {"phase": "start_rejected", "closed": True, "terminal": {}}
    )
    assert executor.slot_available(job_request)


def test_a_job_never_created_before_its_deadline_is_logged_as_error(
    settings: Settings, daemon: Daemon, job_request: Request, capsys: pytest.CaptureFixture[str]
) -> None:
    executor = Executor(replace(settings, max_running_jobs=1))
    daemon.other_job(str(uuid4()))
    executor.step(job_request)
    cancel(executor, job_request)
    executor.step(job_request)
    assert status(executor, job_request).execution == "never_started"
    logged = [json.loads(line) for line in capsys.readouterr().out.splitlines() if "job_never_created" in line]
    assert logged == [
        {"event": "job_never_created", "level": "error", "job_id": job_request.job_id, "waited_for_slot": True}
    ]


def test_install_without_a_registry_network_is_reported_not_attempted(
    executor: Executor, judge_request: Request
) -> None:
    outcome = ApplicationRunner(executor, judge_request, {}).execute(
        {"id": "step-1", "install": {"ecosystem": "pypi", "manifest": "requirements.txt"}, "observation": "x"}
    )
    assert outcome["install_unavailable"] is True and outcome["exit_code"] == 1 and outcome["id"] == "step-1"


@pytest.mark.parametrize(
    "line",
    ["requests", "requests==2.32.3", "Flask[async] >=3, <4", "numpy~=2.1; python_version >= '3.12'", "a.b_c-d"],
)
def test_plain_index_requirements_are_accepted(line: str) -> None:
    assert REQUIREMENT.fullmatch(line)


@pytest.mark.parametrize(
    "line",
    [
        "./pkg",
        "-e ./pkg",
        "--no-binary :all:",
        "-r other.txt",
        "-c constraints.txt",
        "--index-url https://example.com",
        "requests @ https://example.com/requests.zip",
        "git+https://example.com/repo.git",
        "/abs/pkg",
        "pkg.whl \\",
    ],
)
def test_options_paths_and_urls_are_not_requirements(line: str) -> None:
    assert REQUIREMENT.fullmatch(line) is None


@pytest.mark.parametrize(
    "install",
    [
        {"ecosystem": "cargo", "manifest": "Cargo.toml"},
        {"ecosystem": "npm", "manifest": "requirements.txt"},
        {"ecosystem": "pypi", "manifest": "../requirements.txt"},
        {"ecosystem": "pypi"},
    ],
)
def test_invalid_install_requests_are_rejected(executor: Executor, judge_request: Request, install: object) -> None:
    with pytest.raises(ProtocolError):
        ApplicationRunner(executor, judge_request, {}).execute({"id": "step-1", "install": install, "observation": "x"})


@pytest.mark.parametrize("observation", [None, "x" * 262144])
def test_install_requests_need_a_bounded_observation(
    executor: Executor, judge_request: Request, observation: object
) -> None:
    install = {"ecosystem": "pypi", "manifest": "requirements.txt"}
    with pytest.raises(ProtocolError):
        ApplicationRunner(executor, judge_request, {}).execute(
            {"id": "step-1", "install": install, "observation": observation}
        )


def chunk(kind: bytes, data: bytes) -> bytes:
    return len(data).to_bytes(4) + kind + data + zlib.crc32(kind + data).to_bytes(4)


def png(width: int = 1280, height: int = 800, *, idat: bytes = b"pixels", tail: bytes | None = None) -> bytes:
    """A structurally valid PNG (the executor never decodes pixels), optionally with a replaced ending."""
    header = chunk(b"IHDR", width.to_bytes(4) + height.to_bytes(4) + b"\x08\x06\0\0\0")
    ending = chunk(b"IEND", b"") if tail is None else tail
    return PNG_SIGNATURE + header + (chunk(b"IDAT", idat) if idat else b"") + ending


class ViewRunner(ApplicationRunner):
    """Answers the sandbox exec with a fixed capture, or without one runs the real capture."""

    def __init__(self, executor: Executor, request: Request, captured: Capture | None):
        super().__init__(executor, request, {})
        self.captured = captured
        self.calls: list[tuple[list[str], int]] = []

    @override
    def capture(
        self,
        arguments: list[str],
        stdin: str,
        environment: list[str] | None = None,
        workdir: str | None = None,
        stdout_limit: int = CAPTURE_LIMIT,
        container: tuple[str, str] | None = None,
    ) -> Capture | None:
        self.calls.append((arguments, stdout_limit))
        if self.captured is None:
            return super().capture(arguments, stdin, environment, workdir, stdout_limit, container)
        return self.captured


def viewed(
    executor: Executor,
    request: Request,
    captured: Capture | None,
    path: str = "/tmp/shot.png",
) -> dict[str, object]:
    runner = ViewRunner(executor, request, captured)
    outcome = runner.execute({"id": "step-2", "view": {"path": path}, "observation": "See the page"})
    assert runner.calls[0][0][:3] == ["/usr/local/bin/python3", "-I", "-c"] and runner.calls[0][0][-1] == path
    assert runner.calls[0][1] == IMAGE_LIMIT + 1
    return outcome


def exec_capture(exit_code: int = 0, stdout: bytes = b"", stderr: bytes = b"") -> Capture:
    return Capture(exit_code, False, False, stdout, stderr, False, False, 0.2)


def test_viewed_screenshot_is_published_by_digest(executor: Executor, judge_request: Request) -> None:
    data = png()
    outcome = viewed(executor, judge_request, exec_capture(stdout=data))
    image = object_value(outcome["image"])
    assert image == {
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "width": 1280,
        "height": 800,
        "media_type": "image/png",
    }
    assert outcome["id"] == "step-2" and outcome["exit_code"] == 0 and outcome["stdout"] == ""
    assert outcome["view"] == {"path": "/tmp/shot.png"}
    channel = f"control/runners/{judge_request.job_id}"
    assert executor.files.read_bytes(f"{channel}/images/{image['sha256']}.png", IMAGE_LIMIT) == data


@pytest.mark.parametrize(
    ("captured", "reason"),
    [
        (exec_capture(stdout=b"<html>"), "The file is not a PNG image"),
        (exec_capture(stdout=png(9000, 10)), "PNG width and height must each be 1 to 8000 pixels"),
        (exec_capture(stdout=png()[:-5]), "The PNG image is damaged"),
        (exec_capture(3), f"The file exceeds {IMAGE_LIMIT} bytes"),
        (exec_capture(4), "The path is not a regular file"),
        (exec_capture(1, stderr=b"FileNotFoundError: /tmp/shot.png"), "FileNotFoundError: /tmp/shot.png"),
    ],
)
def test_unshowable_files_are_reported_to_the_model_without_an_image(
    executor: Executor, judge_request: Request, captured: Capture, reason: str
) -> None:
    outcome = viewed(executor, judge_request, captured)
    assert outcome["exit_code"] != 0 and outcome["stderr"] == reason and outcome["stdout"] == ""
    assert "image" not in outcome
    assert not (executor.files.root / f"control/runners/{judge_request.job_id}/images").exists()


def test_view_after_the_budget_is_spent_executes_nothing(executor: Executor, judge_request: Request) -> None:
    spend_budget(executor, judge_request)
    # The real capture runs: a spent budget returns before any Docker request.
    outcome = viewed(executor, judge_request, None)
    assert outcome["budget_exhausted"] is True and outcome["exit_code"] == -1 and "image" not in outcome


@pytest.mark.parametrize(
    "command",
    [
        {"id": "step-1", "view": {"path": "/etc/passwd"}, "observation": "x"},
        {"id": "step-1", "view": {"path": "/tmp/../etc/passwd"}, "observation": "x"},
        {"id": "step-1", "view": {"path": "tmp/shot.png"}, "observation": "x"},
        {"id": "step-1", "view": {"path": "/tmp/shot.png", "mode": "full"}, "observation": "x"},
        {"id": "step-1", "view": {"path": "/tmp/shot.png"}, "stdin": "", "observation": "x"},
        {"id": "", "view": {"path": "/tmp/shot.png"}, "observation": "x"},
        {"id": "step-1", "view": {"path": "/tmp/shot.png"}, "observation": "x" * 262144},
    ],
)
def test_invalid_view_requests_are_rejected(
    executor: Executor, judge_request: Request, command: dict[str, object]
) -> None:
    with pytest.raises(ProtocolError):
        ApplicationRunner(executor, judge_request, {}).execute(command)


@pytest.mark.parametrize(
    ("path", "accepted"),
    [
        ("/tmp/shots/home.png", True),
        ("/app/out.png", True),
        ("/tmp", False),
        ("/tmp/", False),
        ("/app/./x.png", False),
        ("/app//x.png", False),
        ("/proc/self/environ", False),
        ("/tmp/a\nb.png", False),
    ],
)
def test_viewable_paths_stay_in_the_writable_sandbox(path: str, accepted: bool) -> None:
    assert sandbox_file(path) is accepted


def test_png_dimensions_come_from_the_header() -> None:
    assert png_dimensions(png(320, 200)) == (320, 200)
    assert png_dimensions(png(0, 200)) == "PNG width and height must each be 1 to 8000 pixels"
    assert png_dimensions(PNG_SIGNATURE) == "The file is not a PNG image"


def test_png_dimensions_need_an_intact_chunk_structure() -> None:
    valid = png()
    corrupt = bytearray(valid)
    corrupt[-20] ^= 0xFF  # inside the IDAT data, so its CRC no longer matches
    damaged = [
        bytes(corrupt),
        valid[:-12],  # truncated before IEND
        valid + b"trailing",
        png(idat=b""),  # no image data
        png(tail=b"\0\0\0\x10IEND"),  # a chunk longer than the file
    ]
    assert all(png_dimensions(data) == "The PNG image is damaged" for data in damaged)


def test_binary_files_publish_once_beyond_the_record_bound(executor: Executor) -> None:
    data = b"x" * (2 * 1024 * 1024)
    executor.files.write_bytes("control/blob.bin", data, immutable=True)
    executor.files.write_bytes("control/blob.bin", data, immutable=True)
    assert executor.files.read_bytes("control/blob.bin", len(data)) == data
    with pytest.raises(ProtocolError):
        executor.files.read_bytes("control/blob.bin")
    with pytest.raises(ProtocolError):
        executor.files.write_bytes("control/blob.bin", b"y" * len(data), immutable=True)


def prunes(daemon: Daemon) -> list[list[str]]:
    return daemon.calls("container", "prune")


def test_stopped_containers_are_pruned_hourly_after_the_retention(settings: Settings, daemon: Daemon) -> None:
    executor = Executor(replace(settings, container_retention_hours=48))
    with freeze_time() as clock, ThreadPoolExecutor(max_workers=1) as pool:
        executor.poll(pool)
        clock.tick(PRUNE_INTERVAL_SECONDS - 1)
        executor.poll(pool)
        assert [args[-3] for args in prunes(daemon)] == [
            "label=factory_horde.job_id",
            "label=factory_horde.runner",
        ]
        assert all(args[-1] == "until=48h" for args in prunes(daemon))
        clock.tick(1)
        executor.poll(pool)
    assert len(prunes(daemon)) == 4


def test_prune_failure_never_stops_polling(
    executor: Executor, daemon: Daemon, capsys: pytest.CaptureFixture[str]
) -> None:
    daemon.fail("container prune", "Error response from daemon: a prune operation is already running")
    with ThreadPoolExecutor(max_workers=1) as pool:
        executor.poll(pool)
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines() if "prune" in line]
    assert [event["event"] for event in events] == ["container_prune_failed"] * 2
    assert ExecutorHealth.model_validate_json(executor.files.read_bytes("control/executor-health.json")).reconciled


@pytest.fixture
def web_job(settings: Settings, judge_request: Request) -> Request:
    """The judge job of a web application task."""
    manifest = parse((FIXTURES / "input-manifest-web-app.json").read_bytes())
    Files(settings.root).write(f"{judge_request.input_dir}/task.json", manifest)
    return judge_request


def stack_images(daemon: Daemon) -> list[str]:
    return [call[-1] for call in daemon.calls("pull") if call[-1] in (BUILDKIT_IMAGE, POSTGRES_IMAGE, REDIS_IMAGE)]


def test_web_application_jobs_pull_only_missing_service_images(
    executor: Executor, daemon: Daemon, job_request: Request, web_job: Request
) -> None:
    daemon.network("factory-horde-registry", proxy="registry-proxy")
    executor = Executor(replace(executor.settings, registry_network="factory-horde-registry"))
    daemon.image(POSTGRES_IMAGE)
    executor.step(job_request)
    assert stack_images(daemon) == [REDIS_IMAGE]
    executor.step(web_job)
    assert stack_images(daemon) == [REDIS_IMAGE, BUILDKIT_IMAGE]
    for request in (job_request, web_job):
        assert executor.files.read(f"control/executor/{request.job_id}.json")["app_type"] == WEB_APP


@pytest.mark.parametrize("app_type", [None, "static_website"])
def test_other_tasks_run_without_services(
    executor: Executor, daemon: Daemon, job_request: Request, app_type: str | None
) -> None:
    if app_type is not None:
        manifest = parse((FIXTURES / "input-manifest.json").read_bytes())
        executor.files.write(f"{job_request.input_dir}/task.json", {**manifest, "app_type": app_type})
    for _ in range(3):
        executor.step(job_request)
    assert status(executor, job_request).execution == "running" and stack_images(daemon) == []
    assert "app_type" not in executor.files.read(f"control/executor/{job_request.job_id}.json")
    assert daemon.names("containers") == [job_request.name] and not daemon.calls("network")


def full_stack_factory(executor: Executor, daemon: Daemon, request: Request, *, inference: bool) -> Executor:
    """An executor with a registry proxy, and inference if asked, for the factory of a web application task."""
    manifest = parse((FIXTURES / "input-manifest-web-app.json").read_bytes())
    executor.files.write(f"{request.input_dir}/task.json", manifest)
    daemon.network("factory-horde-registry", proxy="registry-proxy")
    settings = replace(executor.settings, registry_network="factory-horde-registry")
    if inference:
        daemon.network("factory-horde-inference", proxy="inference-proxy")
        settings = replace(settings, factory_network="factory-horde-inference", inference_url="http://proxy:8080")
    return Executor(settings)


@pytest.mark.parametrize("inference", [True, False])
def test_full_stack_factory_runs_beside_its_services_and_the_registries(
    executor: Executor, daemon: Daemon, job_request: Request, inference: bool
) -> None:
    executor = full_stack_factory(executor, daemon, job_request, inference=inference)
    network = job_request.name + ("-inference" if inference else "-stack")
    executor.step(job_request)
    created = daemon.calls("create")[-1]
    password = executor.files.read(f"control/executor/{job_request.job_id}.json")["web_password"]
    assert isinstance(password, str) and len(password) == 32
    assert values(created, "--network") == [network]
    assert values(created, "--env") == [
        *(["ANTHROPIC_BASE_URL=http://proxy:8080", "CLAUDE_CODE_OAUTH_TOKEN=inference-proxy"] if inference else []),
        f"DATABASE_URL=postgresql://app:{password}@db:5432/app",
        "REDIS_URL=redis://cache:6379",
        "PIP_PROXY=http://registry-proxy:3128",
        "npm_config_https_proxy=http://registry-proxy:3128",
    ]
    joined = [call for call in daemon.calls("network", "connect") if call[-2] == network]
    assert values(joined[-1], "--alias") == ["registry-proxy"]
    executor.step(job_request)
    for part in ("db", "cache"):
        service = daemon.container(f"{job_request.name}-{part}")
        assert service is not None and service["State"]["Running"]
        assert set(service["NetworkSettings"]["Networks"]) == {network}
        (call,) = [call for call in daemon.calls("create") if values(call, "--name") == [f"{job_request.name}-{part}"]]
        assert values(call, "--network-alias") == [part]
        assert (f"POSTGRES_PASSWORD={password}" in values(call, "--env")) == (part == "db")
    assert [call[1] for call in daemon.calls("exec")] == [f"{job_request.name}-db", f"{job_request.name}-cache"]
    (factory_start,) = [call for call in daemon.calls("start") if call[-1] == job_request.name]
    assert daemon.calls("start").index(factory_start) == len(daemon.calls("start")) - 1
    executor.step(job_request)
    daemon.finish(job_request.name)
    executor.step(job_request)
    assert status(executor, job_request).application_succeeded
    assert [name for name in daemon.names("containers") if name.startswith(job_request.name)] == [job_request.name]
    assert network not in daemon.names("networks")


def test_full_stack_factory_starts_only_once_its_services_answer(
    executor: Executor, daemon: Daemon, job_request: Request
) -> None:
    executor = full_stack_factory(executor, daemon, job_request, inference=True)
    executor.step(job_request)
    daemon.fail("exec", "Postgres is still starting", times=1)
    executor.step(job_request)
    unresolved = status(executor, job_request)
    assert unresolved.execution == "unresolved" and "Postgres did not become ready" in (unresolved.reason or "")
    assert not [call for call in daemon.calls("start") if call[-1] == job_request.name]
    executor.step(job_request)
    executor.step(job_request)
    assert status(executor, job_request).execution == "running"
    # The first services were replaced by empty ones before the factory started.
    assert count(daemon, "create") == 5
    assert [name for name in daemon.names("containers") if name.startswith(job_request.name + "-")] == [
        job_request.name + "-cache",
        job_request.name + "-db",
    ]


def test_full_stack_factory_needs_a_registry_network(executor: Executor, daemon: Daemon, job_request: Request) -> None:
    executor = full_stack_factory(executor, daemon, job_request, inference=False)
    executor = Executor(replace(executor.settings, registry_network=""))
    executor.step(job_request)
    unresolved = status(executor, job_request)
    assert count(daemon, "create") == 0 and "EXECUTOR_REGISTRY_NETWORK" in (unresolved.reason or "")


def test_full_stack_factory_closed_before_creation_leaves_no_network(
    executor: Executor, daemon: Daemon, job_request: Request
) -> None:
    executor = full_stack_factory(executor, daemon, job_request, inference=False)
    daemon.fail("network connect", "Error response from daemon: the proxy is restarting", times=1)
    executor.step(job_request)
    assert status(executor, job_request).execution == "unresolved" and job_request.name + "-stack" in daemon.names(
        "networks"
    )
    cancel(executor, job_request)
    executor.step(job_request)
    cancelled = status(executor, job_request)
    assert cancelled.state == "cancelled" and cancelled.execution == "never_started"
    assert count(daemon, "create") == 0 and job_request.name + "-stack" not in daemon.names("networks")


def test_missing_service_image_prevents_a_web_application_judge(
    executor: Executor, daemon: Daemon, web_job: Request
) -> None:
    daemon.fail("pull", "toomanyrequests: You have reached your pull rate limit")
    executor.step(web_job)
    failed = status(executor, web_job)
    assert failed.execution == "never_started" and "toomanyrequests" in (failed.reason or "")


def test_unknown_app_type_never_starts(executor: Executor, daemon: Daemon, job_request: Request) -> None:
    manifest = parse((FIXTURES / "input-manifest.json").read_bytes())
    executor.files.write(f"{job_request.input_dir}/task.json", {**manifest, "app_type": "mobile_app"})
    executor.step(job_request)
    assert count(daemon, "create") == 0 and "manifest" in (status(executor, job_request).reason or "")


def running_web_application(executor: Executor, daemon: Daemon, request: Request) -> dict[str, object]:
    """What a killed executor leaves: a running judge, its sandbox and the application's containers and networks."""
    ledger: dict[str, object] = {
        "phase": "start_attempted",
        "closed": False,
        "container_id": daemon.workload(request),
        "app_type": WEB_APP,
    }
    runner = ApplicationRunner(executor, request, ledger)
    assert runner.web is not None
    runner.start()
    for part in ("builder", "postgres", "redis", "web"):
        runner.web.create(part, "image", "--network", runner.web.network)
    daemon.image(runner.web.image)
    executor.docker.internal_network(request, runner.web.build_network)
    ledger["app_command"] = 1
    executor.save_ledger(request, ledger)
    return ledger


def test_web_application_sandbox_joins_the_applications_network(
    executor: Executor, daemon: Daemon, web_job: Request
) -> None:
    running_web_application(executor, daemon, web_job)
    sandbox = daemon.container(web_job.name + "-app")
    assert sandbox is not None and set(sandbox["NetworkSettings"]["Networks"]) == {web_job.name + "-stack"}
    (created,) = [call for call in daemon.calls("network", "create") if call[-1] == web_job.name + "-stack"]
    assert "--internal" in created and "com.docker.network.bridge.gateway_mode_ipv4=isolated" in created


def test_judge_ends_only_once_its_web_application_is_removed(
    executor: Executor, daemon: Daemon, web_job: Request
) -> None:
    running_web_application(executor, daemon, web_job)
    other = "factory-horde-other-web"
    daemon.put(other, "f" * 64, "image", {"factory_horde.stack": "another job"}, "running")
    daemon.finish(web_job.name)
    daemon.fail("rm", "Error response from daemon: device or resource busy", times=1)
    restarted = Executor(executor.settings)
    restarted.step(web_job)
    assert status(restarted, web_job).execution == "unresolved"
    restarted.step(web_job)
    assert status(restarted, web_job).execution == "exited"
    assert daemon.names("containers") == sorted([web_job.name, web_job.name + "-app", other])
    assert daemon.names("networks") == [] and f"factory-horde-build:{web_job.job_id}" not in daemon.images()


def test_interrupted_web_application_start_is_not_replayed(
    executor: Executor, daemon: Daemon, web_job: Request
) -> None:
    running_web_application(executor, daemon, web_job)
    channel = f"control/runners/{web_job.job_id}"
    executor.files.write(f"{channel}/1.request.json", {"id": "step-1", "app": "start", "observation": "x"})
    creates = count(daemon, "create")
    Executor(executor.settings).step(web_job)
    answer = executor.files.read(f"{channel}/1.response.json")
    assert "cannot be replayed" in str(object_value(answer["result"])["failure"]) and count(daemon, "create") == creates
    assert daemon.names("containers") == [web_job.name, web_job.name + "-app"]


@pytest.mark.parametrize(
    ("ledger", "command"),
    [
        ({}, {"app": "start"}),
        ({"app_type": WEB_APP}, {"app": "stop"}),
        ({"app_type": WEB_APP}, {"app": "restart"}),
        ({"app_type": WEB_APP, "web_state": "running"}, {"app": "start"}),
        ({"app_type": WEB_APP, "web_state": "build_failed"}, {"app": "logs"}),
        ({"app_type": WEB_APP}, {"app": "start", "image": "other"}),
        ({"app_type": WEB_APP}, {"install": {"ecosystem": "pypi", "manifest": "requirements.txt"}}),
    ],
    ids=["other-task", "action", "before-start", "twice", "not-built", "extra-field", "install"],
)
def test_invalid_web_application_requests(
    executor: Executor, daemon: Daemon, judge_request: Request, ledger: dict[str, object], command: dict[str, object]
) -> None:
    with pytest.raises(ProtocolError):
        ApplicationRunner(executor, judge_request, ledger).execute({"id": "step-1", "observation": "x", **command})
    assert daemon.calls() == []


@pytest.mark.parametrize(
    ("setting", "profile"), [("1\n", "factory-horde-builder"), ("0\n", "unconfined"), (None, "unconfined")]
)
def test_builder_has_its_own_profile_only_where_user_namespaces_are_restricted(
    tmp_path: Path, setting: str | None, profile: str
) -> None:
    restriction = tmp_path / "apparmor_restrict_unprivileged_userns"
    if setting is not None:
        restriction.write_text(setting)
    assert builder_profile(restriction) == profile


def test_the_builders_home_belongs_to_a_user_unknown_to_the_host_and_holds_the_login(tmp_path: Path) -> None:
    for user, token in (("", ""), ("operator", "read-only")):
        archive_builder_home(tmp_path / "home.tar", user, token)
        with tarfile.open(tmp_path / "home.tar") as archive:
            entries = {entry.name: entry for entry in archive}
            contents = {
                name: content.read().decode()
                for name, entry in entries.items()
                if (content := archive.extractfile(entry)) is not None
            }
        assert contents.pop("etc/passwd") == f"builder:x:{BUILDER_UID}:{BUILDER_UID}::/home/builder:/bin/sh\n"
        assert contents.pop("etc/subuid") == contents.pop("etc/subgid") == "builder:1880000000:65536\n"
        assert contents.pop("etc/group") == f"builder:x:{BUILDER_UID}:\n"
        owned = {name for name, entry in entries.items() if entry.uid == entry.gid == BUILDER_UID}
        assert owned == {name for name in entries if name.startswith("home/")}
        if not user:
            assert contents == {}
            continue
        ((path, config),) = contents.items()
        assert path == "home/builder/.docker/config.json" and entries[path].mode == 0o600
        assert json.loads(config) == {
            "auths": {"https://index.docker.io/v1/": {"auth": "b3BlcmF0b3I6cmVhZC1vbmx5"}}  # operator:read-only
        }


def test_docker_hub_login_is_complete_and_never_shown(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("EXECUTOR_DOCKER_HUB_USER", "operator")
    with pytest.raises(SystemExit):
        configure(["--root", str(tmp_path)])
    monkeypatch.setenv("EXECUTOR_DOCKER_HUB_TOKEN", "dckr_pat_secret")
    settings = configure(["--root", str(tmp_path)])
    assert settings.docker_hub_token == "dckr_pat_secret" and "dckr_pat_secret" not in repr(settings)


def test_only_the_builder_may_use_namespaces_and_neither_takes_disk_space_unseen() -> None:
    rules = [object_value(rule) for rule in json.loads(SECCOMP.read_bytes())["syscalls"]]
    allowed = {
        name
        for rule in rules
        if rule["action"] == "SCMP_ACT_ALLOW" and "args" not in rule
        for name in json.loads(json.dumps(rule["names"]))
    }
    assert allowed.isdisjoint(BUILDER_SYSCALLS) and {"read", "write", "execve", "setuid"} <= allowed
    assert "fallocate" not in {*allowed, *BUILDER_SYSCALLS}


@pytest.fixture
def application(executor: Executor, daemon: Daemon, web_job: Request) -> WebApplication:
    """A web application that is built and whose services run."""
    web = ApplicationRunner(executor, web_job, {"app_type": WEB_APP, "web_password": "secret"}).web
    assert web is not None
    executor.docker.internal_network(web_job, web.network)
    return web


def test_the_applications_container_takes_no_reserved_label_from_its_image(
    daemon: Daemon, application: WebApplication
) -> None:
    assert application.launch() is None
    container = daemon.container(application.web)
    assert container is not None and container["State"]["Running"] is True
    labels = container["Config"]["Labels"]
    assert {name: labels[name] for name in RESERVED_LABELS} == dict.fromkeys(RESERVED_LABELS, "")


@pytest.mark.parametrize(
    ("times", "outcome"), [(1, None), (2, "The container could not start: something unheard of")], ids=["once", "twice"]
)
def test_an_image_refused_twice_is_the_projects_fault_when_another_one_runs(
    daemon: Daemon, application: WebApplication, times: int, outcome: str | None
) -> None:
    daemon.fail("start", "something unheard of", times=times)
    assert application.launch() == outcome
    assert (application.request.name + "-probe") not in daemon.names("containers")


@pytest.mark.parametrize("command", ["create", "start"])
def test_a_refusal_of_every_image_is_this_hosts_failure(
    daemon: Daemon, application: WebApplication, command: str
) -> None:
    daemon.fail(command, "no space left on device")
    with pytest.raises(DockerRejected, match="no space left on device"):
        application.launch()


def test_a_built_image_that_disappeared_is_this_hosts_failure(daemon: Daemon, application: WebApplication) -> None:
    daemon.fail("create", "Error response from daemon: No such image: factory-horde-build:x", times=1)
    with pytest.raises(DockerRejected, match="No such image"):
        application.launch()


def test_web_application_needs_a_registry_network(executor: Executor, judge_request: Request) -> None:
    runner = ApplicationRunner(executor, judge_request, {"app_type": WEB_APP})
    with pytest.raises(DockerError, match="EXECUTOR_REGISTRY_NETWORK"):
        runner.execute({"id": "step-1", "app": "start", "observation": "x"})


def test_build_and_startup_metrics_keep_the_bridge_valid(executor: Executor) -> None:
    for operation in ("build", "app_start", "cp", "load", "image", "logs", "rm"):
        executor.metrics.observe(operation, "ok", 1)
    with ThreadPoolExecutor(max_workers=1) as pool:
        executor.poll(pool)
    ExecutorMetrics.model_validate_json(executor.files.read_bytes("control/executor-metrics.json"))
