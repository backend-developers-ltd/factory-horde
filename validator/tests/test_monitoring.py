"""Readiness must distinguish liveness, durable execution safety and write availability."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, Thread

import httpx
import pytest
from nexus.v1 import NexusException, ReceiveEvent, SubnetBuilder
from prometheus_client import CollectorRegistry, generate_latest

from validator.health import ExecutorHealth, ExecutorMetrics, OperationCount, OperationHistogram
from validator.monitoring import (
    ChainSample,
    ChainView,
    ChainViewNode,
    HealthCollector,
    HealthSampler,
    MonitoringNode,
    RoundView,
)
from validator.records import request_for
from validator.result_repository import ResultRepository
from validator.round_repository import RoundRepository
from validator.weighing import WeightCalculation

from . import test_coordinator
from .test_coordinator import START, Fixture
from .test_results import BEAT


def executor_health(sampler: HealthSampler, now: datetime, *, docker_ok: bool = True) -> None:
    files = sampler.repository.files
    files.mkdir("control/projections")
    files.mkdir("control/requests")
    files.replace(
        "control/executor-health.json",
        ExecutorHealth(
            started_at=now,
            observed_at=now,
            pid=123,
            docker_observed_at=now,
            docker_ok=docker_ok,
            docker_error=None if docker_ok else "daemon unavailable",
            reconciled=True,
            rejected_requests=0,
            active_workers=0,
        ),
    )
    files.replace(
        "control/executor-metrics.json",
        ExecutorMetrics(
            observed_at=now,
            pid=123,
            active_workers=0,
            factory_horde_executor_operations_total=(OperationCount(operation="pull", outcome="ok", value=1),),
            factory_horde_executor_operation_seconds=(
                OperationHistogram(
                    operation="pull",
                    sum=0.75,
                    count=1,
                    bounds=(0.1, 0.5, 1.0, 5.0, 30.0, 120.0, 600.0, "+Inf"),
                    buckets=(0, 0, 1, 1, 1, 1, 1, 1),
                ),
            ),
        ),
    )


@pytest.fixture
def sampler(tmp_path: Path) -> HealthSampler:
    result = HealthSampler(ResultRepository(RoundRepository(tmp_path), "fixture"), False, 30)
    executor_health(result, START)
    result.chain_at = START
    return result


def test_fresh_readiness_and_metrics_forward_executor_histograms(sampler: HealthSampler) -> None:
    now = datetime.now(UTC)
    executor_health(sampler, now)
    sampler.chain_at = now
    snapshot = sampler.sample(now)
    assert all(snapshot.current_checks(now, 30, False).values())
    assert snapshot.phase == "idle" and snapshot.usable_scores == 0
    registry = CollectorRegistry()
    registry.register(HealthCollector(sampler))
    metrics = generate_latest(registry).decode()
    assert 'factory_horde_executor_operations_total{operation="pull",outcome="ok"} 1.0' in metrics
    assert 'factory_horde_executor_operation_seconds_bucket{le="+Inf",operation="pull"} 1.0' in metrics
    assert "factory_horde_ready 1.0" in metrics
    assert "job_id=" not in metrics and "hotkey=" not in metrics and "round_id=" not in metrics
    assert "factory_horde_round_sequence" not in metrics and "factory_horde_chain_view" not in metrics


def test_stale_executor_and_failed_or_stale_docker_are_distinct(sampler: HealthSampler) -> None:
    sampler.chain_at = START + timedelta(seconds=40)
    stale = sampler.sample(sampler.chain_at)
    assert not stale.checks["executor"] and not stale.checks["docker"] and stale.checks["chain"]
    executor_health(sampler, sampler.chain_at, docker_ok=False)
    failed = sampler.sample(sampler.chain_at)
    assert failed.checks["executor"] and not failed.checks["docker"]
    assert "docker: daemon unavailable" in failed.errors
    executor_health(sampler, sampler.chain_at)
    files = sampler.repository.files
    health = files.read("control/executor-health.json", ExecutorHealth)
    files.replace("control/executor-health.json", health.model_copy(update={"docker_observed_at": START}))
    stale_docker = sampler.sample(sampler.chain_at)
    assert stale_docker.checks["executor"] and not stale_docker.checks["docker"]


def test_incompatible_or_malformed_records_fail_readiness(sampler: HealthSampler) -> None:
    files = sampler.repository.files
    files.write_bytes("control/executor-health.json", b'{"protocol_version":2}', immutable=False)
    assert not sampler.sample(START).checks["executor"]
    executor_health(sampler, START)
    files.write_bytes("control/requests/11111111-1111-4111-8111-111111111111.json", b"{}", immutable=False)
    assert not sampler.sample(START).checks["records"]


def test_blocked_next_round_and_stale_job_observations_are_visible(sampler: HealthSampler) -> None:
    fixture = Fixture(sampler.repository, count=1)
    plan = fixture.start()
    fixture.status(request_for(plan, plan.cohort[0], "factory"), finished=False)
    fixture.coordinator().tick(plan.deadlines.round_end, BEAT)
    executor_health(sampler, plan.deadlines.round_end)
    sampler.chain_at = plan.deadlines.round_end
    snapshot = sampler.sample(plan.deadlines.round_end)
    assert snapshot.blocked_next_round and snapshot.active_jobs == snapshot.unresolved_jobs == 1
    assert snapshot.phase == "complete"
    assert not snapshot.checks["reconciled"] and not snapshot.checks["job_observations"]


def test_actual_result_projection_write_failure_and_repair(sampler: HealthSampler) -> None:
    path = sampler.repository.files.root / "control/projections"
    path.chmod(0o500)
    try:
        failed = sampler.sample(START)
        assert not failed.checks["writable_paths"]
        assert any("writable_paths:" in error for error in failed.errors)
    finally:
        path.chmod(0o750)
    assert all(sampler.sample(START).checks.values())


def test_latest_usable_round_includes_successful_zero_scores(sampler: HealthSampler) -> None:
    fixture = Fixture(sampler.repository, count=1)
    plan = fixture.start()
    member = plan.cohort[0]
    fixture.status(request_for(plan, member, "factory"))
    fixture.coordinator().tick(plan.deadlines.evaluation_start, BEAT)
    judge = request_for(plan, member, "judge")
    fixture.status(judge)
    # The task weighs visual-v1 three times (score 0.75); the round score is the plain category mean, 0.5.
    report = sampler.repository.rounds.report(judge).model_copy(
        update={
            "score": 0.75,
            "categories": {"task-requirements": 0.0, "visual-v1": 1.0},
            "category_weights": {"task-requirements": 1, "visual-v1": 3},
        }
    )
    sampler.repository.files.replace(f"{judge.report_dir}/report.json", report)
    completed = plan.deadlines.round_end - timedelta(seconds=1)
    fixture.coordinator().tick(completed, BEAT)
    executor_health(sampler, completed)
    sampler.chain_at = completed
    snapshot = sampler.sample(completed)
    assert snapshot.usable_scores == 1 and snapshot.usable_round_completed_at == completed
    assert snapshot.active_jobs == snapshot.unresolved_jobs == 0
    assert all(snapshot.checks.values())
    sampler.repository.files.replace(
        "control/weight-calculation.json",
        WeightCalculation(
            round_id=plan.round_id,
            calculated_at=completed,
            membership_block=1,
            epoch_start=0,
            epoch_end=360,
            winner=member.miner_hotkey,
            uids={member.miner_hotkey: member.uid},
            weights={member.miner_hotkey: 1.0},
        ),
    )
    sampler.chain_sample = ChainSample(
        datetime.now(UTC), ChainView(block=7, permit=True, last_update=5, incentives={member.miner_hotkey: 1.0})
    )
    sampler.sample(completed)
    registry = CollectorRegistry()
    registry.register(HealthCollector(sampler))
    metrics = generate_latest(registry).decode()
    label = f'{{miner_hotkey="{member.miner_hotkey}"}}'
    factory = f'{{factory="example/factory",miner_hotkey="{member.miner_hotkey}"}}'
    assert sampler.round_view is not None and sampler.round_view.scores is not None
    assert sampler.round_view.scores[member.miner_hotkey] == 0.5
    for line in (
        f"factory_horde_round_sequence {float(plan.sequence)}",
        "factory_horde_round_miners 1.0",
        f"factory_horde_usable_round_sequence {float(plan.sequence)}",
        f"factory_horde_usable_score{factory} 0.5",
        f'factory_horde_usable_category_score{{category="task-requirements",{factory[1:]} 0.0',
        f'factory_horde_usable_category_score{{category="visual-v1",{factory[1:]} 1.0',
        f"factory_horde_calculated_weight{factory} 1.0",
        "factory_horde_chain_validator_permit 1.0",
        "factory_horde_chain_validator_last_update_block 5.0",
        f"factory_horde_chain_incentive{label} 1.0",
    ):
        assert line in metrics
    assert "job_id=" not in metrics and "round_id=" not in metrics
    sampler.chain_sample = ChainSample(datetime.now(UTC) - timedelta(seconds=121), sampler.chain_sample.view)
    assert "factory_horde_chain_view" not in generate_latest(registry).decode()


def test_scores_keep_the_factory_of_the_round_that_earned_them(
    sampler: HealthSampler, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = Fixture(sampler.repository, count=1)
    plan = fixture.start()
    member = plan.cohort[0]
    fixture.status(request_for(plan, member, "factory"))
    fixture.coordinator().tick(plan.deadlines.evaluation_start, BEAT)
    fixture.status(request_for(plan, member, "judge"))
    fixture.coordinator().tick(plan.deadlines.round_end - timedelta(seconds=1), BEAT)
    # The miner commits a new package; its round is still running, so round one supplies the scores.
    monkeypatch.setattr(test_coordinator, "IMAGE", "ghcr.io/example/renamed@sha256:" + "b" * 64)
    now = START + test_coordinator.TIMING.interval
    assert not fixture.coordinator().tick(now, BEAT).errors
    renamed = next(r.plan for r in sampler.repository.rounds.rounds() if r.plan.sequence == 2)
    assert renamed.cohort[0].image.startswith("ghcr.io/example/renamed@")
    sampler.sample(now)
    registry = CollectorRegistry()
    registry.register(HealthCollector(sampler))
    metrics = generate_latest(registry).decode()
    assert f'factory_horde_usable_score{{factory="example/factory",miner_hotkey="{member.miner_hotkey}"}}' in metrics
    assert "example/renamed" not in metrics


def test_category_scores_are_exported_per_miner_and_category(sampler: HealthSampler) -> None:
    sampler.sample(START)
    registry = CollectorRegistry()
    registry.register(HealthCollector(sampler))
    view = RoundView(
        sequence=3,
        miners=1,
        start=START,
        end=START + timedelta(hours=1),
        usable_sequence=2,
        scores={"5Abc": 0.9},
        factories={"5Abc": "example/factory"},
    )
    sampler.round_view = view
    assert "factory_horde_usable_category_score" not in generate_latest(registry).decode()
    sampler.round_view = replace(view, categories={"5Abc": {"task-requirements": 1.0, "visual-v1": 0.5}})
    metrics = generate_latest(registry).decode()
    for line in (
        'factory_horde_usable_category_score{category="task-requirements",factory="example/factory",'
        'miner_hotkey="5Abc"} 1.0',
        'factory_horde_usable_category_score{category="visual-v1",factory="example/factory",miner_hotkey="5Abc"} 0.5',
    ):
        assert line in metrics
    assert "job_id=" not in metrics and "round_id=" not in metrics


def test_http_lifecycle_needs_current_chain_and_reconciliation_and_expires(sampler: HealthSampler) -> None:
    now = datetime.now(UTC)
    node = MonitoringNode(sampler.repository, True, "127.0.0.1", 0, 30)
    executor_health(node.sampler, now)
    builder = SubnetBuilder(nodes=[node])
    actor = node.build_actor(pipe_to_bus=builder.pipe_to_bus, context_store=builder.context_store)
    actor.on_start()
    try:
        assert actor.server is not None
        address = f"http://127.0.0.1:{actor.server.server_port}"
        assert httpx.get(address + "/livez").status_code == 200
        assert httpx.get(address + "/readyz").status_code == 503
        node.sampler.sample(now)
        assert not node.sampler.snapshot or not node.sampler.snapshot.checks["chain"]
        with builder.context_store.create_context() as ctx:
            actor.handle_block(ctx, ReceiveEvent(ctx_id=ctx.id, target=node.block, payload=BEAT))
            node.sampler.coordinator_at = datetime.now(UTC)
            node.sampler.sample(datetime.now(UTC))
            assert httpx.get(address + "/readyz").status_code == 200
            actor.handle_failure(
                ctx,
                ReceiveEvent(ctx_id=ctx.id, target=node.failure, payload=NexusException("result-store unavailable")),
            )
            node.sampler.sample(datetime.now(UTC))
            assert httpx.get(address + "/readyz").status_code == 503
            node.sampler.coordinator_errors = ()
            node.sampler.sample(datetime.now(UTC))
        snapshot = node.sampler.snapshot
        assert snapshot is not None
        node.sampler.snapshot = snapshot.model_copy(update={"observed_at": now - timedelta(seconds=60)})
        assert httpx.get(address + "/readyz").status_code == 503
        assert httpx.get(address + "/livez").status_code == 200
        assert "factory_horde_ready 0.0" in httpx.get(address + "/metrics").text
    finally:
        actor.on_stop()
    assert actor.thread is not None and not actor.thread.is_alive()


def test_slow_dashboard_read_does_not_block_readiness(sampler: HealthSampler) -> None:
    entered, release = Event(), Event()

    def read() -> ChainView:
        entered.set()
        if not release.wait(5):
            raise TimeoutError("Test did not release the dashboard query")
        raise OSError("Pylon unavailable")

    node = ChainViewNode(read)
    builder = SubnetBuilder(nodes=[node])
    actor = node.build_actor(pipe_to_bus=builder.pipe_to_bus, context_store=builder.context_store)
    with builder.context_store.create_context() as ctx:
        event = ReceiveEvent(ctx_id=ctx.id, target=node.sink, payload=datetime.now(UTC))
        thread = Thread(target=lambda: actor.handle(ctx, event))
        thread.start()
        try:
            assert entered.wait(2)
            now = datetime.now(UTC)
            executor_health(sampler, now)
            sampler.chain_at = sampler.coordinator_at = now
            assert all(sampler.sample(now).checks.values())
            assert thread.is_alive()
        finally:
            release.set()
            thread.join(timeout=5)
        assert not thread.is_alive()
        assert actor.sample is not None and actor.sample.view is None
        # Failed reads are also throttled, independently of the polling frequency.
        entered.clear()
        assert actor.handle(ctx, event)
        assert not entered.is_set()
