"""Nexus-owned health sampling and HTTP lifetime; no executor network interface."""

import json
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, override
from uuid import UUID

import structlog
from nexus.v1 import (
    ActorBuilder,
    BlockBeat,
    Context,
    ContextStore,
    EventHandler,
    MessagesToSend,
    NexusException,
    NodeSinks,
    PipeToBus,
    ReceiveEvent,
    Sink,
    SinkName,
    Transform,
    TransformActor,
    WeightSettingSuccess,
)
from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, Counter, Histogram, generate_latest
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily, HistogramMetricFamily, Metric
from pylon_client.artanis import Config, MechanismId, PylonClient, PylonTimeout
from tenacity import Retrying, stop_after_attempt

from validator.coordinator import RoundTick
from validator.health import ExecutorHealth, ExecutorMetrics, Readiness, fresh
from validator.records import Record, RoundPlan, StopRequest, is_job_filename
from validator.result_records import JobResult, ResultProjection
from validator.result_repository import ResultRepository
from validator.weighing import WeightCalculation, round_scores

_logger = structlog.get_logger(__name__)
_events = Counter("factory_horde_health_checks_total", "Application readiness observations", ("outcome",))
_latency = Histogram("factory_horde_health_check_seconds", "Application readiness sampling duration")
_submissions = Counter("factory_horde_pylon_submissions_total", "Pylon acknowledgements, not chain inclusion")
_submission_latency = Histogram("factory_horde_submission_observation_seconds", "Acknowledgement recording duration")
_CHAIN_VIEW_SECONDS = 60
_chain_events = Counter("factory_horde_chain_view_total", "Dashboard chain reads", ("outcome",))
_chain_latency = Histogram("factory_horde_chain_view_seconds", "Dashboard chain read duration")


@dataclass(frozen=True)
class RoundView:
    """Latest round and its usable scores for dashboards; never part of readiness."""

    sequence: int
    miners: int
    start: datetime
    end: datetime
    usable_sequence: int | None = None
    scores: Mapping[str, float] | None = None
    factories: Mapping[str, str] | None = None
    categories: Mapping[str, Mapping[str, float]] | None = None


def factory_names(plan: RoundPlan | None) -> dict[str, str]:
    """Name each miner's factory by the `OWNER/PACKAGE` path of the image it committed for this round."""
    if plan is None:
        return {}
    return {m.miner_hotkey: m.image.partition("@")[0].removeprefix("ghcr.io/") for m in plan.cohort}


@dataclass(frozen=True)
class ChainView:
    """What the chain reports for this subnet through Pylon; no weight row is available there."""

    block: int
    permit: bool | None
    last_update: int | None
    incentives: Mapping[str, float]


def read_chain_view(config: Config, netuid: int, validator_hotkey: str | None, mechanism_id: MechanismId) -> ChainView:
    """Read current neurons, with this mechanism's incentive and last update, through the identity API.

    Raises:
        ValueError: The configured identity no longer selects this subnet.
    """
    config = config.model_copy(
        update={
            "timeout": PylonTimeout(connect=3, read=5, write=3, pool=3),
            "retry": Retrying(stop=stop_after_attempt(1), reraise=True),
        }
    )
    with PylonClient(config) as client:
        response = client.v1.identity.get_latest_neurons(mechanism_id=mechanism_id)
        if client.v1.identity.netuid != netuid:
            raise ValueError("Pylon identity belongs to a different subnet")
    own = next((n for n in response.neurons.values() if n.hotkey == validator_hotkey), None)
    return ChainView(
        block=response.block.number,
        permit=None if own is None else bool(own.validator_permit),
        last_update=None if own is None else int(own.last_update),
        incentives={str(n.hotkey): float(n.incentive) for n in response.neurons.values() if n.incentive > 0},
    )


@dataclass(frozen=True)
class ChainSample:
    """Disposable dashboard evidence, including failed observations."""

    observed_at: datetime
    view: ChainView | None


class ChainViewNode(Transform[datetime, ChainSample], ActorBuilder):
    """Read dashboard chain state independently of readiness.

    sink sink: polling tick
    source ok: cached or refreshed dashboard observation
    source error: unexpected actor failure
    """

    def __init__(self, read: Callable[[], ChainView]):
        super().__init__("factory-horde-chain-view")
        self.read = read

    @override
    def build_actor(self, *, pipe_to_bus: PipeToBus, context_store: ContextStore) -> ChainViewActor:
        return ChainViewActor(self, pipe_to_bus, context_store)


class ChainViewActor(TransformActor[datetime, ChainSample]):
    """Nexus owns the bounded network read and its disposable cache."""

    def __init__(self, spec: ChainViewNode, pipe_to_bus: PipeToBus, context_store: ContextStore):
        super().__init__(spec, pipe_to_bus, context_store)
        self.node = spec
        self.sample: ChainSample | None = None

    @override
    def _transform(self, ctx: Context, payload: datetime) -> ChainSample:
        now = datetime.now(UTC)
        if self.sample is not None and fresh(self.sample.observed_at, now, _CHAIN_VIEW_SECONDS):
            return self.sample
        with _chain_latency.time():
            try:
                view = self.node.read()
            except Exception as error:
                _chain_events.labels("error").inc()
                _logger.warning("chain_view_unavailable", error=str(error))
                view = None
            else:
                _chain_events.labels("ok").inc()
        self.sample = ChainSample(now, view)
        return self.sample


class HealthSampler:
    """Inspect records and writable paths without Docker or network operations."""

    def __init__(self, repository: ResultRepository, dispatch_enabled: bool, max_age: float):
        self.repository = repository
        self.dispatch_enabled = dispatch_enabled
        self.max_age = max_age
        self.chain_sample: ChainSample | None = None
        self.round_view: RoundView | None = None
        self.weights: WeightCalculation | None = None
        self.weight_factories: Mapping[str, str] = {}
        self.chain_at: datetime | None = None
        self.coordinator_at: datetime | None = None
        self.coordinator_errors: tuple[str, ...] = ()
        self.snapshot: Readiness | None = None
        self.executor_metrics: ExecutorMetrics | None = None
        # Verified once: confirmed-stopped jobs with a result, and validated immutable projections.
        self.stopped_jobs: set[UUID] = set()
        self.projections: set[str] = set()

    def sample(self, now: datetime) -> Readiness:
        """An unreadable component fails its check while other evidence stays visible."""
        with _latency.time():
            snapshot = self._sample(now)
            previous = self.snapshot
            self.snapshot = snapshot
            _events.labels("ready" if all(snapshot.checks.values()) else "not_ready").inc()
            if previous is None or (previous.checks, previous.phase, previous.blocked_next_round) != (
                snapshot.checks,
                snapshot.phase,
                snapshot.blocked_next_round,
            ):
                _logger.info("readiness_changed", **snapshot.model_dump(mode="json"))
            return snapshot

    def _sample(self, now: datetime) -> Readiness:
        files = self.repository.files
        checks = Readiness(
            observed_at=now,
            checks={
                "chain": fresh(self.chain_at, now, self.max_age),
                "records": False,
                "writable_paths": False,
                "executor": False,
                "docker": False,
                "reconciled": False,
                "job_observations": False,
                "coordinator": not self.dispatch_enabled
                or (fresh(self.coordinator_at, now, self.max_age) and not self.coordinator_errors),
            },
        ).checks
        errors = list(self.coordinator_errors)
        snapshot = Readiness(
            observed_at=now, checks=checks, chain_observed_at=self.chain_at, coordinator_observed_at=self.coordinator_at
        )
        paths = {
            "control",
            "rounds",
            *(
                f"control/{name}"
                for name in (
                    "requests",
                    "stops",
                    "projections",
                    "rounds",
                    "discovery",
                    "skipped-evaluations",
                    "factory-eligibility",
                )
            ),
        }
        try:
            health = files.read("control/executor-health.json", ExecutorHealth)
            metrics = files.read("control/executor-metrics.json", ExecutorMetrics)
            if metrics.pid != health.pid:
                raise ValueError("Executor health and metrics belong to different processes")
            self.executor_metrics = metrics
            checks["executor"] = fresh(health.observed_at, now, self.max_age) and fresh(
                metrics.observed_at, now, self.max_age
            )
            checks["docker"] = health.docker_ok and fresh(health.docker_observed_at, now, self.max_age)
            checks["reconciled"] = health.reconciled and health.rejected_requests == 0
            snapshot = snapshot.model_copy(
                update={"executor_observed_at": health.observed_at, "docker_observed_at": health.docker_observed_at}
            )
            if health.docker_error:
                errors.append("docker: " + health.docker_error)
        except (OSError, ValueError) as error:
            self.executor_metrics = None
            errors.append(f"executor: {error}")
        try:
            rounds = self.repository.rounds.rounds()
            plans = {record.plan.round_id: record.plan for record in rounds}
            # Probe writability only where work can still be written: open rounds and the newest one.
            for record in rounds:
                if record.stage != "complete" or record.unresolved_jobs or record is rounds[-1]:
                    paths.add(record.plan.directory)
                    paths.update(f"{record.plan.directory}/{m.miner_hotkey}" for m in record.plan.cohort)
            active = unresolved = 0
            blocked = False
            observed = True
            for request in self.repository.rounds.requests():
                if request.job_id in self.stopped_jobs:
                    continue
                self.repository.authorize(request)
                status = self.repository.rounds.status(request)
                result = self.repository.read(request)
                try:
                    stop = files.read(f"control/stops/{request.job_id}.json", StopRequest)
                    if not stop.same_job(request):
                        raise ValueError("Stop record differs from request")
                except FileNotFoundError:
                    pass
                if status is not None and status.confirmed_stopped and result is not None:
                    self.stopped_jobs.add(request.job_id)
                if status is None or not status.confirmed_stopped:
                    active += 1
                    current = status is not None and fresh(status.observed_at, now, self.max_age)
                    observed = observed and (current or fresh(request.created_at, now, self.max_age))
                    if status is not None and status.state == "failed":
                        checks["reconciled"] = False
                    unresolved += int(status is None or status.execution == "unresolved" or not current)
                    blocked = blocked or now >= plans[request.round_id].deadlines.round_end
            for name in files.list_names("control/projections"):
                if is_job_filename(name) and name not in self.projections:
                    projection = files.read(f"control/projections/{name}", ResultProjection)
                    if str(projection.result_id) + ".json" != name:
                        raise ValueError("Projection filename differs from result ID")
                    result = files.read(projection.result_path, JobResult)
                    if (
                        result.result_id != projection.result_id
                        or projection.result_path != self.repository.result_path(result.request)
                    ):
                        raise ValueError("Projection differs from canonical result")
                    self.repository.authorize(result.request)
                    self.projections.add(name)
            usable = self.repository.latest_usable_round()
            scored = {str(key): score for key, score in round_scores(usable[1]).items()} if usable else None
            completed_at = next((r.completed_at for r in rounds if usable and r.plan == usable[0]), None)
            snapshot = snapshot.model_copy(
                update={
                    "phase": rounds[-1].stage if rounds else "idle",
                    "active_jobs": active,
                    "unresolved_jobs": unresolved,
                    "blocked_next_round": blocked,
                    "usable_scores": len(scored or ()),
                    "usable_round_completed_at": completed_at,
                }
            )
            self.round_view = (
                RoundView(
                    sequence=rounds[-1].plan.sequence,
                    miners=len({m.miner_hotkey for m in rounds[-1].plan.cohort}),
                    start=rounds[-1].plan.deadlines.start,
                    end=rounds[-1].plan.deadlines.round_end,
                    usable_sequence=usable[0].sequence if usable else None,
                    scores={key: score.score for key, score in scored.items()} if scored is not None else None,
                    factories=factory_names(usable[0]) if usable else None,
                    categories={k: s.categories for k, s in scored.items() if s.categories is not None}
                    if scored is not None
                    else None,
                )
                if rounds
                else None
            )
            try:
                self.weights = files.read("control/weight-calculation.json", WeightCalculation)
                self.weight_factories = factory_names(plans.get(self.weights.round_id))
            except FileNotFoundError, ValueError:
                # Legacy softmax diagnostics are disposable; accepted results remain intact.
                self.weights = None
            checks["records"] = True
            checks["job_observations"] = observed
            checks["reconciled"] = checks["reconciled"] and not blocked
        except (OSError, ValueError) as error:
            self.round_view = self.weights = None
            errors.append(f"records: {error}")
        try:
            for path in sorted(paths):
                files.replace(f"{path}/.readiness.json", Record())
            checks["writable_paths"] = True
        except (OSError, ValueError) as error:
            errors.append(f"writable_paths: {error}")
        return snapshot.model_copy(update={"checks": checks, "errors": tuple(errors)})


class HealthCollector:
    """Application gauges and executor metrics on the single validator scrape path.

    Miner hotkeys label series, bounded by the subnet's UIDs; job and round identities stay in records.
    Scores and calculated weights also carry the factory that earned them, so a miner's new package
    starts a new series instead of inheriting the old package's history.
    """

    def __init__(self, sampler: HealthSampler):
        self.sampler = sampler

    def collect(self) -> Iterable[Metric]:
        """Compute freshness at scrape time so a stalled actor cannot stay ready."""
        now = datetime.now(UTC)
        snapshot = self.sampler.snapshot
        ready = GaugeMetricFamily("factory_horde_ready", "Application readiness, independent of HTTP liveness")
        checks = snapshot.current_checks(now, self.sampler.max_age, self.sampler.dispatch_enabled) if snapshot else {}
        ready.add_metric([], int(bool(checks) and all(checks.values())))
        yield ready
        if snapshot is None:
            return
        check_metric = GaugeMetricFamily(
            "factory_horde_readiness_check", "Individual readiness checks", labels=["check"]
        )
        for name, ok in checks.items():
            check_metric.add_metric([name], int(ok))
        yield check_metric
        phase = GaugeMetricFamily("factory_horde_round_phase", "Latest persisted round phase", labels=["phase"])
        for name in ("idle", "generation", "stopping", "evaluation", "complete"):
            phase.add_metric([name], int(snapshot.phase == name))
        yield phase
        for name, value in (
            ("active_jobs", snapshot.active_jobs),
            ("unresolved_jobs", snapshot.unresolved_jobs),
            ("blocked_next_round", int(snapshot.blocked_next_round)),
            ("usable_scores", snapshot.usable_scores),
        ):
            yield GaugeMetricFamily("factory_horde_" + name, name.replace("_", " "), value=value)
        for name, observed in (
            ("executor", snapshot.executor_observed_at),
            ("docker", snapshot.docker_observed_at),
            ("chain", snapshot.chain_observed_at),
            ("monitor", snapshot.observed_at),
            ("usable_round", snapshot.usable_round_completed_at),
        ):
            yield GaugeMetricFamily(
                "factory_horde_" + name + "_age_seconds",
                "Age in seconds; -1 means absent",
                value=(now - observed).total_seconds() if observed else -1,
            )
        yield from self._detail(now)
        metrics = self.sampler.executor_metrics
        if metrics is None:
            return
        counter = CounterMetricFamily(
            "factory_horde_executor_operations", "Host Docker operations", labels=["operation", "outcome"]
        )
        for item in metrics.factory_horde_executor_operations_total:
            counter.add_metric([item.operation, item.outcome], item.value)
        yield counter
        histogram = HistogramMetricFamily(
            "factory_horde_executor_operation_seconds", "Host Docker latency", labels=["operation"]
        )
        for item in metrics.factory_horde_executor_operation_seconds:
            histogram.add_metric(
                [item.operation], [(str(b), n) for b, n in zip(item.bounds, item.buckets, strict=True)], item.sum
            )
        yield histogram

    def _detail(self, now: datetime) -> Iterable[Metric]:
        """Latest round, scores, calculated weights and chain view; absent evidence yields no series."""

        def gauge(name: str, text: str, value: float) -> Metric:
            return GaugeMetricFamily("factory_horde_" + name, text, value=value)

        def by_miner(name: str, text: str, values: Mapping[str, float]) -> Metric:
            family = GaugeMetricFamily("factory_horde_" + name, text, labels=["miner_hotkey"])
            for hotkey, value in sorted(values.items()):
                family.add_metric([hotkey], value)
            return family

        def by_factory(name: str, text: str, values: Mapping[str, float], factories: Mapping[str, str]) -> Metric:
            family = GaugeMetricFamily("factory_horde_" + name, text, labels=["miner_hotkey", "factory"])
            for hotkey, value in sorted(values.items()):
                family.add_metric([hotkey, factories.get(hotkey, "")], value)
            return family

        view = self.sampler.round_view
        if view is not None:
            yield gauge("round_sequence", "Latest persisted round number", view.sequence)
            yield gauge("round_miners", "Miners admitted to the latest round", view.miners)
            yield gauge("round_start_timestamp_seconds", "Latest round start", view.start.timestamp())
            yield gauge("round_end_timestamp_seconds", "Latest round end", view.end.timestamp())
            if view.usable_sequence is not None and view.scores is not None:
                yield gauge("usable_round_sequence", "Round that supplies current scores", view.usable_sequence)
                yield by_factory(
                    "usable_score",
                    "Round score in the latest usable round: the mean of its category scores, else of its task scores",
                    view.scores,
                    view.factories or {},
                )
            if view.categories:
                family = GaugeMetricFamily(
                    "factory_horde_usable_category_score",
                    "Category score in the latest usable round, averaged over tasks by their category weights",
                    labels=["miner_hotkey", "factory", "category"],
                )
                for hotkey, scores in sorted(view.categories.items()):
                    for name, value in sorted(scores.items()):
                        family.add_metric([hotkey, (view.factories or {}).get(hotkey, ""), name], value)
                yield family
        weights = self.sampler.weights
        if weights is not None:
            yield by_factory(
                "calculated_weight",
                "Latest calculated weight, not chain inclusion",
                weights.weights,
                self.sampler.weight_factories,
            )
            yield gauge(
                "weight_calculation_age_seconds",
                "Age of the latest weight calculation",
                (now - weights.calculated_at).total_seconds(),
            )
        sample = self.sampler.chain_sample
        chain = sample.view if sample and fresh(sample.observed_at, now, 2 * _CHAIN_VIEW_SECONDS) else None
        if chain is not None:
            yield gauge("chain_view_block", "Block of the latest chain view", chain.block)
            if chain.permit is not None and chain.last_update is not None:
                yield gauge("chain_validator_permit", "Validator permit on chain", int(chain.permit))
                yield gauge("chain_validator_last_update_block", "Validator's last weight update", chain.last_update)
            yield by_miner("chain_incentive", "Nonzero incentive on chain", chain.incentives)


class MonitoringNode(Transform[datetime, Readiness], ActorBuilder):
    """Own sampling and an HTTP server with read-only operational endpoints.

    sink sink: wall-clock sampling tick
    sink block: real block beat in this runtime
    sink round: coordinator reconciliation outcome
    sink failure: coordinator failure
    sink submission: Pylon acknowledgement, never independent chain proof
    sink chain_view: optional dashboard observation
    source ok: current readiness snapshot
    source error: unexpected monitor failure
    """

    def __init__(self, repository: ResultRepository, dispatch_enabled: bool, host: str, port: int, max_age: float):
        super().__init__("factory-horde-monitoring")
        self.sampler = HealthSampler(repository, dispatch_enabled, max_age)
        self.host, self.port = host, port
        self.chain_view = Sink[ChainSample](f"{self.id}-chain-view", owner_node=self)
        self.block = Sink[BlockBeat](f"{self.id}-block", owner_node=self)
        self.round = Sink[RoundTick](f"{self.id}-round", owner_node=self)
        self.failure = Sink[NexusException](f"{self.id}-failure", owner_node=self)
        self.submission = Sink[WeightSettingSuccess](f"{self.id}-submission", owner_node=self)

    @override
    def sinks(self) -> NodeSinks:
        return NodeSinks(
            {
                **super().sinks().sinks,
                SinkName("chain_view"): self.chain_view,
                SinkName("block"): self.block,
                SinkName("round"): self.round,
                SinkName("failure"): self.failure,
                SinkName("submission"): self.submission,
            }
        )

    @override
    def build_actor(self, *, pipe_to_bus: PipeToBus, context_store: ContextStore) -> MonitoringActor:
        return MonitoringActor(self, pipe_to_bus, context_store)


class MonitoringActor(TransformActor[datetime, Readiness]):
    """The actor starts and joins its HTTP thread; handlers never access Docker."""

    def __init__(self, spec: MonitoringNode, pipe_to_bus: PipeToBus, context_store: ContextStore):
        super().__init__(spec, pipe_to_bus, context_store)
        self.node = spec
        self.server: HTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.collector = HealthCollector(spec.sampler)

    @override
    def handlers(self) -> dict[Sink[Any], EventHandler]:
        return {
            **super().handlers(),
            self.node.chain_view: self.handle_chain_view,
            self.node.block: self.handle_block,
            self.node.round: self.handle_round,
            self.node.failure: self.handle_failure,
            self.node.submission: self.handle_submission,
        }

    def handle_chain_view(self, _ctx: Context, event: ReceiveEvent[ChainSample]) -> MessagesToSend:
        """Receive dashboard evidence without performing network work."""
        self.node.sampler.chain_sample = event.payload
        return ()

    def handle_block(self, _ctx: Context, _event: ReceiveEvent[BlockBeat]) -> MessagesToSend:
        """Ignore retained chain files when establishing initial connectivity."""
        self.node.sampler.chain_at = datetime.now(UTC)
        return ()

    def handle_round(self, _ctx: Context, event: ReceiveEvent[RoundTick]) -> MessagesToSend:
        """Observe reconciliation independently of task callbacks."""
        self.node.sampler.coordinator_at = datetime.now(UTC)
        self.node.sampler.coordinator_errors = event.payload.errors
        return ()

    def handle_failure(self, _ctx: Context, event: ReceiveEvent[NexusException]) -> MessagesToSend:
        """A failed coordinator remains unready until its next successful reconciliation."""
        self.node.sampler.coordinator_errors = (str(event.payload),)
        return ()

    def handle_submission(self, _ctx: Context, _event: ReceiveEvent[WeightSettingSuccess]) -> MessagesToSend:
        """Expose the scope of the upstream success signal without claiming chain inclusion."""
        with _submission_latency.time():
            _submissions.inc()
            _logger.info("pylon_weight_submission_acknowledged", independently_verified=False)
        return ()

    @override
    def _transform(self, ctx: Context, payload: datetime) -> Readiness:
        return self.node.sampler.sample(datetime.now(UTC))

    @override
    def on_start(self) -> None:
        sampler = self.node.sampler

        class Handler(BaseHTTPRequestHandler):
            @override
            def setup(self) -> None:
                self.request.settimeout(3)
                super().setup()

            def do_GET(self) -> None:
                """Only disposable snapshots and metrics are served; no file mutations."""
                status, content_type = 200, "application/json"
                if self.path == "/metrics":
                    body, content_type = generate_latest(), CONTENT_TYPE_LATEST
                elif self.path == "/livez":
                    body = b'{"live":true}\n'
                elif self.path == "/readyz":
                    snapshot = sampler.snapshot
                    checks = (
                        snapshot.current_checks(datetime.now(UTC), sampler.max_age, sampler.dispatch_enabled)
                        if snapshot
                        else {}
                    )
                    status = 200 if checks and all(checks.values()) else 503
                    body = json.dumps(
                        {
                            "ready": status == 200,
                            "checks": checks,
                            "observation": snapshot.model_dump(mode="json") if snapshot else None,
                        }
                    ).encode()
                else:
                    status, body = 404, b'{"error":"not found"}\n'
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            @override
            def log_message(self, format: str, *args: object) -> None:
                pass

        self.server = HTTPServer((self.node.host, self.node.port), Handler)
        REGISTRY.register(self.collector)
        self.thread = threading.Thread(target=self.server.serve_forever, name="factory-horde-monitoring-http")
        self.thread.start()

    @override
    def on_stop(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        if self.thread is not None:
            self.thread.join(timeout=5)
        REGISTRY.unregister(self.collector)
