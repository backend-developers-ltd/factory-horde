"""Voluntary facilitator score reports: the shared contract, acknowledgement, retries and wiring."""

import json
import socket
import threading
from collections.abc import Generator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import override

import pytest
from nexus.v1 import Hotkey, ReceiveEvent, SubnetBuilder
from pydantic import SecretStr, ValidationError

from validator.main import Settings, Validator
from validator.record_files import decode_record
from validator.records import (
    AcceptedResult,
    CohortMember,
    EvaluationPolicy,
    RankedMiner,
    RoundPlan,
    RoundRanking,
    RoundRecord,
    request_for,
)
from validator.result_repository import RoundOutcome
from validator.score_report import (
    ReportAcknowledgement,
    ReportIdentity,
    ScoreReporter,
    ScoreReportNode,
    build_report,
)
from validator.weighing import winner_weights

from .test_results import BEAT, FIXTURES, Pair
from .test_results import pair as pair

CONTRACT = FIXTURES.parent / "score-report-v1/round.json"
IDENTITY = ReportIdentity("5HGjWAeFDfFCWPsjFQdVV2Msvz2XtMktvgocEZcCj68kUMaw", 12, 1)
TOKEN = SecretStr("validator-token")
ALICE = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
BOB = "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty"
CHARLIE = "5FLSigC9HGRKVhB9FiEo4Y3koPsNmBmLJbpXg2mp1hXcS59Y"
DAVE = "5DAAnrj7VHTznn2AWBemMuyBwZWs6FNFjdyVXUeYum3PTXFy"


def four_miner_round() -> RoundRecord:
    """The protocol v1 round reviewed with four miners, as the contract fixture describes it."""
    base = decode_record((FIXTURES / "round.json").read_bytes(), RoundRecord).plan
    others = (
        CohortMember(miner_hotkey=BOB, uid=3, image="ghcr.io/example/other-factory@sha256:" + "d" * 64),
        CohortMember(miner_hotkey=CHARLIE, uid=4, image="ghcr.io/example/third-factory@sha256:" + "e" * 64),
        CohortMember(miner_hotkey=DAVE, uid=5, image="ghcr.io/example/fourth-factory@sha256:" + "f" * 64),
    )
    plan = RoundPlan.model_validate(
        base.model_dump()
        | {
            "cohort": (*base.cohort, *others),
            "evaluation": EvaluationPolicy(mode="review"),
        }
    )
    completed = plan.deadlines.round_end + timedelta(seconds=30)
    return RoundRecord(plan=plan, stage="complete", completed_at=completed)


def accepted(
    plan: RoundPlan,
    hotkey: str,
    score: float,
    categories: dict[str, float] | None = None,
    weights: dict[str, int] | None = None,
) -> AcceptedResult:
    member = next(m for m in plan.cohort if m.miner_hotkey == hotkey)
    request = request_for(plan, member, "judge")
    base = decode_record((FIXTURES / "accepted.json").read_bytes(), AcceptedResult)
    return AcceptedResult.model_validate(
        base.model_dump()
        | {
            "job_id": request.job_id,
            "factory_job_id": request.factory_job_id,
            "miner_hotkey": hotkey,
            "score": score,
            "categories": categories,
            "category_weights": weights,
            "result_id": request.projection_id,
        }
    )


def test_report_is_the_shared_contract_fixture() -> None:
    record = four_miner_round()
    # Alice's task score weighs the requirements three times; her round score is the plain category mean.
    alice = accepted(
        record.plan,
        ALICE,
        0.875,
        {"visual-v1": 0.5, "task-requirements": 1.0},
        {"task-requirements": 3, "visual-v1": 1},
    )
    bob = accepted(
        record.plan, BOB, 0.5, {"task-requirements": 0.5, "visual-v1": 0.5}, {"task-requirements": 1, "visual-v1": 1}
    )
    outcome = RoundOutcome((alice, bob), {CHARLIE: "submission_rejected", DAVE: "evaluation_unavailable"})
    report = build_report(record, outcome, IDENTITY)
    assert json.loads(report.model_dump_json()) == json.loads(CONTRACT.read_text())
    assert report.model_dump_json().index('"task-requirements"') < report.model_dump_json().index('"visual-v1"')


def test_ranked_report_is_the_shared_contract_fixture() -> None:
    record = four_miner_round()
    alice = accepted(
        record.plan,
        ALICE,
        0.875,
        {"visual-v1": 0.5, "task-requirements": 1.0},
        {"task-requirements": 3, "visual-v1": 1},
    )
    bob = accepted(
        record.plan, BOB, 0.5, {"task-requirements": 0.5, "visual-v1": 0.5}, {"task-requirements": 1, "visual-v1": 1}
    )
    outcome = RoundOutcome((alice, bob), {CHARLIE: "submission_rejected", DAVE: "evaluation_unavailable"})
    ranking = RoundRanking(
        round_id=record.plan.round_id,
        calculated_at=record.plan.deadlines.round_end,
        ranked=(
            RankedMiner(miner_hotkey=ALICE, points={"total": 65.0, "looks": 35.0, "speed": 30.0}),
            RankedMiner(miner_hotkey=BOB, points={"total": 35.0, "looks": 35.0, "speed": 0.0}),
        ),
    )
    seconds = {ALICE: 362.0, BOB: 540.0}
    report = build_report(record, outcome, IDENTITY, ranking, lambda member: seconds.get(member.miner_hotkey))
    assert json.loads(report.model_dump_json()) == json.loads((CONTRACT.parent / "round-ranked.json").read_text())


def test_round_judged_before_category_weights_is_reported_as_it_was_scored() -> None:
    record = four_miner_round()
    # The earlier judge weighed Alice's requirements three times in her task score and reported no weights.
    alice = accepted(record.plan, ALICE, 0.75, {"task-requirements": 1.0, "visual-v1": 0.0})
    bob = accepted(record.plan, BOB, 0.625, {"task-requirements": 0.625, "visual-v1": 0.625})
    outcome = RoundOutcome((alice, bob), {CHARLIE: "submission_rejected", DAVE: "evaluation_unavailable"})
    report = build_report(record, outcome, IDENTITY)
    assert report.winner == ALICE
    assert {m.hotkey: m.score for m in report.miners} == {ALICE: 0.75, BOB: 0.625, CHARLIE: None, DAVE: None}
    # The body is the one a validator before categories sent, so a round it already stored is not a conflict.
    assert all("categories" not in miner for miner in json.loads(report.model_dump_json())["miners"])


def test_reported_winner_is_the_weighted_winner_on_ties() -> None:
    record = four_miner_round()
    outcome = RoundOutcome(
        tuple(accepted(record.plan, hotkey, 0.5) for hotkey in (ALICE, BOB, CHARLIE, DAVE)),
    )
    report = build_report(record, outcome, IDENTITY)
    weights = winner_weights({Hotkey(m.hotkey): 0.5 for m in report.miners}, record.plan.round_id)
    assert report.winner == max(weights, key=lambda key: weights[key])
    assert {m.outcome for m in report.miners} == {"scored"}


def test_round_without_scores_has_no_winner() -> None:
    record = four_miner_round()
    report = build_report(record, RoundOutcome((), {ALICE: "missing_result"}), IDENTITY)
    assert report.winner is None
    assert [(m.hotkey, m.score, m.categories, m.outcome) for m in report.miners] == [
        (DAVE, None, None, "missing_result"),
        (BOB, None, None, "missing_result"),
        (CHARLIE, None, None, "missing_result"),
        (ALICE, None, None, "missing_result"),
    ]


type Received = tuple[str | None, dict[str, object]]


@dataclass
class Facilitator:
    """A real HTTP endpoint that records reports and answers with queued statuses (201 once they run out)."""

    url: str
    statuses: list[int] = field(default_factory=list[int])
    received: list[Received] = field(default_factory=list[Received])


@pytest.fixture
def facilitator() -> Generator[Facilitator]:
    state = Facilitator("")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            state.received.append((self.headers["Validator-Token"], json.loads(body)))
            self.send_response(state.statuses.pop(0) if state.statuses else 201)
            self.send_header("Content-Length", "0")
            self.end_headers()

        @override
        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    state.url = f"http://127.0.0.1:{server.server_port}/api/v0/scores/reports/"
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def complete(pair: Pair) -> RoundRecord:
    original = pair.repo.rounds.rounds()[0]
    record = RoundRecord(plan=original.plan, stage="complete", completed_at=original.plan.deadlines.round_end)
    pair.repo.rounds.save_round(record)
    return record


def reporter(pair: Pair, url: str) -> ScoreReporter:
    return ScoreReporter(pair.repo, IDENTITY, url, TOKEN)


def test_completed_round_is_sent_once_and_never_after_restart(pair: Pair, facilitator: Facilitator) -> None:
    pair.repo.finalize(pair.judge, BEAT)
    record = complete(pair)

    tick = reporter(pair, facilitator.url).report()

    assert tick.acknowledged == (record.plan.round_id,)
    [(token, body)] = facilitator.received
    assert token == "validator-token"
    assert body == {
        "version": 1,
        "validator_hotkey": IDENTITY.validator_hotkey,
        "netuid": 12,
        "mechanism_id": 1,
        "round_id": "33333333-3333-4333-8333-333333333333",
        "sequence": 1,
        "start": "2026-10-01T12:00:00Z",
        "end": "2026-10-01T14:00:00Z",
        "completed_at": "2026-10-01T14:00:00Z",
        "judge_mode": "fixture",
        "winner": ALICE,
        "miners": [
            {
                "hotkey": ALICE,
                "uid": 2,
                "image": "ghcr.io/example/factory@sha256:" + "a" * 64,
                "score": 0.0,
                "outcome": "scored",
            }
        ],
    }
    acknowledgement = pair.repo.files.read(f"control/reports/{record.plan.round_id}.json", ReportAcknowledgement)
    assert acknowledgement.round_id == record.plan.round_id
    assert reporter(pair, facilitator.url).report().acknowledged == ()
    assert len(facilitator.received) == 1


def test_open_and_pending_rounds_wait(pair: Pair, facilitator: Facilitator) -> None:
    assert reporter(pair, facilitator.url).report().acknowledged == ()
    # Complete, but its published judge has no retained result yet.
    complete(pair)
    assert reporter(pair, facilitator.url).report().acknowledged == ()
    assert facilitator.received == []
    pair.repo.finalize(pair.judge, BEAT)
    assert len(reporter(pair, facilitator.url).report().acknowledged) == 1


def test_unavailable_facilitator_is_retried(pair: Pair, facilitator: Facilitator) -> None:
    pair.repo.finalize(pair.judge, BEAT)
    complete(pair)
    sender = reporter(pair, facilitator.url)
    facilitator.statuses[:] = [500, 401]
    assert sender.report().acknowledged == ()
    assert sender.report().acknowledged == ()
    assert len(sender.report().acknowledged) == 1
    assert len(facilitator.received) == 3


def test_unreachable_facilitator_is_not_an_error(pair: Pair) -> None:
    pair.repo.finalize(pair.judge, BEAT)
    complete(pair)
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
    assert reporter(pair, f"http://127.0.0.1:{port}/").report().acknowledged == ()


@pytest.mark.parametrize("status", [400, 409])
def test_rejected_report_waits_for_restart(pair: Pair, facilitator: Facilitator, status: int) -> None:
    pair.repo.finalize(pair.judge, BEAT)
    record = complete(pair)
    sender = reporter(pair, facilitator.url)
    facilitator.statuses[:] = [status]
    assert sender.report().acknowledged == ()
    assert sender.report().acknowledged == ()
    assert len(facilitator.received) == 1
    assert reporter(pair, facilitator.url).report().acknowledged == (record.plan.round_id,)


def test_actor_reports_at_most_once_per_interval(pair: Pair, facilitator: Facilitator) -> None:
    pair.repo.finalize(pair.judge, BEAT)
    complete(pair)
    facilitator.statuses[:] = [500, 500]
    node = ScoreReportNode(reporter(pair, facilitator.url), interval=timedelta(hours=1))
    builder = SubnetBuilder(nodes=[node])
    actor = node.build_actor(pipe_to_bus=builder.pipe_to_bus, context_store=builder.context_store)
    with builder.context_store.create_context() as ctx:
        event = ReceiveEvent(ctx_id=ctx.id, target=node.sink, payload=datetime.now(UTC))
        actor.handle(ctx, event)
        actor.handle(ctx, event)
    assert len(facilitator.received) == 1


def settings(tmp_path: Path, **values: object) -> Settings:
    base = {"NETUID": 12, "data_root": tmp_path, "pylon_service_address": "http://pylon.test"}
    return Settings.model_validate(base | {"pylon_open_access_token": "t"} | values)


def test_reports_are_wired_only_when_configured(tmp_path: Path) -> None:
    def reporters(validator: Validator) -> list[ScoreReportNode]:
        return [s.owner_node for s in validator.subnet_flow.sinks if isinstance(s.owner_node, ScoreReportNode)]

    assert reporters(Validator(settings(tmp_path, SCORE_REPORT_URL="", SCORE_REPORT_TOKEN=""))) == []
    configured = settings(
        tmp_path,
        MECHANISM_ID=1,
        VALIDATOR_HOTKEY=IDENTITY.validator_hotkey,
        SCORE_REPORT_URL="https://facilitator.test/api/v0/scores/reports/",
        SCORE_REPORT_TOKEN="validator-token",
    )
    validator = Validator(configured)
    [node] = reporters(validator)
    assert "factory-horde-score-reports" in {
        sink.owner_node.id for sink in validator.subnet_flow.sinks if sink.owner_node
    }
    assert node.reporter.identity == IDENTITY
    assert node.reporter.url == "https://facilitator.test/api/v0/scores/reports/"
    assert node.reporter.token.get_secret_value() == "validator-token"


@pytest.mark.parametrize(
    "values",
    [
        {"SCORE_REPORT_URL": "https://facilitator.test/", "VALIDATOR_HOTKEY": IDENTITY.validator_hotkey},
        {"SCORE_REPORT_TOKEN": "validator-token", "VALIDATOR_HOTKEY": IDENTITY.validator_hotkey},
        {"SCORE_REPORT_URL": "https://facilitator.test/", "SCORE_REPORT_TOKEN": "validator-token"},
        {
            "SCORE_REPORT_URL": "https://facilitator.test/api/v0/scores/reports",
            "SCORE_REPORT_TOKEN": "validator-token",
            "VALIDATOR_HOTKEY": IDENTITY.validator_hotkey,
        },
    ],
)
def test_incomplete_report_configuration_is_rejected(tmp_path: Path, values: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        settings(tmp_path, **values)
