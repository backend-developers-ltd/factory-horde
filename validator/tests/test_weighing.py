"""Accepted-score lifetime, stable weighting, current registration and mandatory skip gate."""

import math
from dataclasses import dataclass, field
from datetime import timedelta
from fractions import Fraction
from pathlib import Path
from uuid import uuid4

import pytest
from nexus.v1 import (
    BlockNumber,
    Epoch,
    Hotkey,
    ReceiveEvent,
    SetWeightsBeat,
    SetWeightsBeatNode,
    SubnetBuilder,
    WeightsCalculationBundle,
    WeightSetterNode,
)
from pylon_client.artanis.v1 import GetNeuronsResponse

from validator.main import Settings, Validator
from validator.record_files import decode_record
from validator.records import AcceptedResult, RoundPlan, RoundRecord, request_for
from validator.result_repository import ResultRepository
from validator.result_store import FileTaskResultStore
from validator.round_repository import RoundRepository
from validator.weighing import (
    Membership,
    NoUsableScores,
    RegistrationChanged,
    RoundScore,
    Weigher,
    WeightCalculation,
    round_scores,
    winner_weights,
)
from validator.weight_gate import WeightGate

from .test_coordinator import Fixture
from .test_results import BEAT, FIXTURES, Pair
from .test_results import pair as pair

A, B, C = (Hotkey("5" + value * 47) for value in "abc")
EPOCH = Epoch(BlockNumber(999_000), BlockNumber(999_359))


@pytest.mark.parametrize("scores", [{A: 0}, {A: 0.5, B: 0.5}, {A: 0, B: 0, C: 0}, {A: 0.1, B: 0.8, C: 1}])
def test_requested_vectors_and_stable_ties(scores: dict[Hotkey, float]) -> None:
    round_id = uuid4()
    weights = winner_weights(scores, round_id)
    assert weights == winner_weights(dict(reversed(list(scores.items()))), round_id)
    assert sorted(weights.values()) == (
        [1] if len(scores) == 1 else [0.1 / (len(scores) - 1)] * (len(scores) - 1) + [0.9]
    )
    winner = max(weights, key=lambda key: weights[key])
    assert scores[winner] == max(scores.values())


def test_exact_two_and_five_miner_vectors() -> None:
    assert winner_weights({A: 1, B: 0}, uuid4()) == {A: 0.9, B: 0.1}
    keys = [Hotkey("5" + letter * 47) for letter in "abcde"]
    scores = {key: float(key == A) for key in keys}
    assert winner_weights(scores, uuid4()) == {key: 0.9 if key == A else 0.025 for key in keys}


@pytest.mark.parametrize("scores", [{}, {A: math.nan}, {A: math.inf}, {A: -0.1}, {A: 1.1}])
def test_empty_or_invalid_scores(scores: dict[Hotkey, float]) -> None:
    with pytest.raises(ValueError):
        winner_weights(scores, uuid4())


@dataclass
class MembershipReader:
    values: list[Membership] = field(default_factory=list)
    calls: int = 0

    def read(self) -> Membership:
        selected = self.values[min(self.calls, len(self.values) - 1)]
        self.calls += 1
        return selected


def accepted(pair: Pair) -> tuple[Weigher, MembershipReader]:
    pair.repo.finalize(pair.judge, BEAT)
    original = pair.repo.rounds.rounds()[0]
    pair.repo.rounds.save_round(
        RoundRecord(plan=original.plan, stage="complete", completed_at=original.plan.deadlines.round_end)
    )
    membership = MembershipReader([Membership(1000, {Hotkey(pair.judge.miner_hotkey): 2})])
    return Weigher(FileTaskResultStore(pair.repo), membership.read), membership


def bundle(weigher: Weigher) -> WeightsCalculationBundle:
    return WeightsCalculationBundle(EPOCH, weigher.store)


def test_scores_outlive_epochs_and_repeated_opportunities_do_not_redraw(pair: Pair) -> None:
    weigher, membership = accepted(pair)
    before = pair.repo.files.read_bytes(pair.repo.result_path(pair.judge))
    assert weigher.calculate(bundle(weigher)) == {pair.judge.miner_hotkey: 1.0}
    assert weigher.calculate(bundle(weigher)) == {pair.judge.miner_hotkey: 1.0}
    assert membership.calls == 4
    assert pair.repo.files.read_bytes(pair.repo.result_path(pair.judge)) == before
    calculation = pair.repo.files.read("control/weight-calculation.json", WeightCalculation)
    assert calculation.epoch_start == EPOCH.first_block and calculation.round_id == pair.judge.round_id


def test_review_weights_exclude_retained_legacy_random_scores(pair: Pair) -> None:
    accepted(pair)
    assert ResultRepository(pair.repo.rounds, "review").latest_usable_round() is None


def test_new_empty_round_never_reuses_previous_history(pair: Pair) -> None:
    weigher, _ = accepted(pair)
    old = pair.repo.rounds.rounds()[0].plan
    plan = RoundPlan.model_validate(
        old.model_dump()
        | {
            "round_id": uuid4(),
            "sequence": old.sequence + 1,
            "cohort": (),
            "deadlines": old.deadlines.model_copy(
                update={
                    name: value + timedelta(days=1)
                    for name, value in old.deadlines.model_dump().items()
                    if name != "protocol_version"
                }
            ),
        }
    )
    specification = pair.repo.files.read_bytes(f"{old.directory}/specification.md").decode()
    pair.repo.rounds.prepare_round(plan, specification)
    pair.repo.rounds.save_round(RoundRecord(plan=plan, stage="complete", completed_at=plan.deadlines.round_end))
    with pytest.raises(NoUsableScores):
        weigher.calculate(bundle(weigher))


def test_failures_and_absent_history_have_no_weight_mapping(pair: Pair) -> None:
    failed = pair.judge_status.model_copy(update={"state": "failed", "exit_code": 7, "reason": "fixture"})
    pair.repo.files.replace(f"control/statuses/{pair.judge.job_id}.json", failed)
    weigher, _ = accepted(pair)
    with pytest.raises(NoUsableScores):
        weigher.calculate(bundle(weigher))
    assert not (pair.repo.files.root / "control/weight-calculation.json").exists()


def test_vanished_hotkey_and_reused_uid_do_not_transfer_score(pair: Pair) -> None:
    weigher, membership = accepted(pair)
    membership.values = [Membership(1001, {A: 2})]
    with pytest.raises(NoUsableScores):
        weigher.calculate(bundle(weigher))


def test_registration_changes_during_calculation_cancel_submission(pair: Pair) -> None:
    weigher, membership = accepted(pair)
    membership.values.append(Membership(1001, {A: 2}))
    with pytest.raises(RegistrationChanged):
        weigher.calculate(bundle(weigher))
    assert not (pair.repo.files.root / "control/weight-calculation.json").exists()


def test_wrong_store_cannot_bypass_shared_repository(pair: Pair) -> None:
    weigher, _ = accepted(pair)
    with pytest.raises(ValueError, match="share"):
        weigher.calculate(WeightsCalculationBundle(EPOCH, FileTaskResultStore(pair.repo)))


def test_gate_suppresses_empty_then_passes_registered_scores_on_primary_context(pair: Pair) -> None:
    reader = MembershipReader([Membership(1000, {Hotkey(pair.judge.miner_hotkey): 2})])
    node = WeightGate(Weigher(FileTaskResultStore(pair.repo), reader.read))
    builder = SubnetBuilder(nodes=[node])
    actor = node.build_actor(pipe_to_bus=builder.pipe_to_bus, context_store=builder.context_store)
    with builder.context_store.create_context() as ctx:
        beat = SetWeightsBeat(EPOCH, EPOCH.first_block)
        event = ReceiveEvent(ctx_id=ctx.id, target=node.sink, payload=beat)
        assert actor.handle(ctx, event) == ()
        assert reader.calls == 0
        accepted(pair)
        passed = actor.handle(ctx, event)
        assert (
            not isinstance(passed, tuple)
            and passed.source is node.ok
            and passed.ctx_id == ctx.id
            and passed.payload is beat
        )


def test_gate_reports_membership_errors_instead_of_emitting_empty_weights(pair: Pair) -> None:
    weigher, _ = accepted(pair)

    def unavailable() -> Membership:
        raise OSError("membership unavailable")

    node = WeightGate(Weigher(weigher.store, unavailable))
    builder = SubnetBuilder(nodes=[node])
    actor = node.build_actor(pipe_to_bus=builder.pipe_to_bus, context_store=builder.context_store)
    with builder.context_store.create_context() as ctx:
        result = actor.handle(
            ctx, ReceiveEvent(ctx_id=ctx.id, target=node.sink, payload=SetWeightsBeat(EPOCH, EPOCH.first_block))
        )
        assert not isinstance(result, tuple) and result.source is node.error


def test_public_membership_attribution_is_checked(pair: Pair) -> None:
    neuron = pair.target.model_copy(update={"hotkey": A})
    response = GetNeuronsResponse.model_validate(
        {"block": {"number": 10, "hash": "0x" + "c" * 64}, "neurons": {A: neuron}}
    )
    assert Membership.from_response(response).uids == {A: neuron.uid}
    with pytest.raises(ValueError, match="attribution"):
        Membership.from_response(response.model_copy(update={"neurons": {B: neuron}}))
    with pytest.raises(ValueError, match="duplicate"):
        Membership.from_response(
            response.model_copy(update={"neurons": {A: neuron, B: neuron.model_copy(update={"hotkey": B})}})
        )


def test_graph_wires_same_mechanism_and_store(tmp_path: Path) -> None:
    settings = Settings.model_validate(
        {
            "NETUID": 2,
            "MECHANISM_ID": 1,
            "data_root": tmp_path,
            "pylon_service_address": "http://pylon.test",
            "pylon_open_access_token": "test",
            "pylon_identity_name": "validator",
            "pylon_identity_token": "test",
            "weights_enabled": True,
        }
    )
    validator = Validator(settings)
    nodes = {sink.owner_node for sink in validator.subnet_flow.sinks}
    opportunity = next(node for node in nodes if isinstance(node, SetWeightsBeatNode))
    setter = next(node for node in nodes if isinstance(node, WeightSetterNode))
    gate = next(node for node in nodes if isinstance(node, WeightGate))
    assert opportunity.mechanism_id == setter.mechanism_id == 1
    assert setter.task_result_store_provider is validator.tasks.store_provider
    assert gate.weigher.store is validator.tasks.store_provider.get_task_result_store()


def _result(
    miner: Hotkey, score: float, categories: dict[str, float] | None, weights: dict[str, int] | None = None
) -> AcceptedResult:
    base = decode_record((FIXTURES / "accepted.json").read_bytes(), AcceptedResult)
    return AcceptedResult.model_validate(
        base.model_dump()
        | {"miner_hotkey": miner, "score": score, "categories": categories, "category_weights": weights}
    )


def test_round_score_is_the_mean_of_task_weighted_category_scores() -> None:
    tasks = [
        _result(A, 0.9, {"task-requirements": 0.9, "visual-v1": 0.7}, {"task-requirements": 1, "visual-v1": 2}),
        _result(A, 0.7, {"task-requirements": 0.7, "visual-v1": 0.85}, {"task-requirements": 3, "visual-v1": 1}),
        _result(A, 0.5, {"task-requirements": 0.6, "wayfinding-v1": 0.5}, {"task-requirements": 1, "wayfinding-v1": 5}),
    ]
    scored = round_scores(tasks)[A]
    assert scored.categories == {
        "task-requirements": pytest.approx(0.72),
        "visual-v1": pytest.approx(0.75),
        "wayfinding-v1": 0.5,
    }
    assert list(scored.categories or ()) == ["task-requirements", "visual-v1", "wayfinding-v1"]
    assert scored.score == pytest.approx(0.6567, abs=5e-5)
    assert scored.score == pytest.approx((Fraction(18, 25) + Fraction(3, 4) + Fraction(1, 2)) / 3)


def test_a_category_counts_only_the_tasks_that_have_it() -> None:
    one = _result(A, 0.9, {"task-requirements": 1.0, "visual-v1": 0.5}, {"task-requirements": 1, "visual-v1": 4})
    two = _result(A, 0.5, {"task-requirements": 0.5}, {"task-requirements": 1})
    assert round_scores([one, two]) == {A: RoundScore(0.625, {"task-requirements": 0.75, "visual-v1": 0.5})}


@pytest.mark.parametrize("weight", [1, 3, 6, 9])
def test_a_weight_does_not_change_a_single_task_score(weight: int) -> None:
    # The two miners tie at 0.35; weighting one task's category must not untie them by rounding.
    weights = {"task-requirements": weight, "visual-v1": 1}
    results = [
        _result(A, 0.0, {"task-requirements": 0.2, "visual-v1": 0.5}, weights),
        _result(B, 0.0, {"task-requirements": 0.7, "visual-v1": 0.0}, weights),
    ]
    assert round_scores(results) == {
        A: RoundScore(0.35, {"task-requirements": 0.2, "visual-v1": 0.5}),
        B: RoundScore(0.35, {"task-requirements": 0.7, "visual-v1": 0.0}),
    }


def test_proportional_weights_score_the_same() -> None:
    def scored(scale: int) -> RoundScore:
        one = _result(A, 0.0, {"task-requirements": 0.2}, {"task-requirements": scale})
        two = _result(A, 0.0, {"task-requirements": 0.7}, {"task-requirements": 2 * scale})
        return round_scores([one, two])[A]

    assert scored(1) == scored(3)


def test_results_without_category_weights_score_the_task_mean() -> None:
    # A judge before category weights: the round was scored by the task scores, whatever its categories.
    earlier = [
        _result(A, 0.75, {"task-requirements": 1.0, "visual-v1": 0.0}),
        _result(B, 0.625, {"task-requirements": 0.625, "visual-v1": 0.625}),
    ]
    assert round_scores(earlier) == {A: RoundScore(0.75, None), B: RoundScore(0.625, None)}
    plain = [_result(A, score, None) for score in (0.1, 0.2, 0.7)]
    assert round_scores(plain) == {A: RoundScore(math.fsum((0.1, 0.2, 0.7)) / 3, None)}
    weighted = _result(A, 0.9, {"task-requirements": 1.0, "visual-v1": 0.5}, {"task-requirements": 1, "visual-v1": 1})
    assert round_scores([weighted, _result(A, 0.5, None)]) == {A: RoundScore(0.7, None)}


def test_round_scores_keep_miners_apart() -> None:
    results = [
        _result(A, 0.75, {"task-requirements": 1.0, "visual-v1": 0.0}, {"task-requirements": 3, "visual-v1": 1}),
        _result(B, 0.4, None),
    ]
    assert round_scores(results) == {
        A: RoundScore(0.5, {"task-requirements": 1.0, "visual-v1": 0.0}),
        B: RoundScore(0.4, None),
    }


def test_weigher_picks_the_winner_by_category_mean(tmp_path: Path) -> None:
    repo = ResultRepository(RoundRepository(tmp_path), "fixture")
    fixture = Fixture(repo)
    plan = fixture.start()
    first, second = plan.cohort
    for member in plan.cohort:
        fixture.status(request_for(plan, member, "factory"))
    fixture.coordinator().tick(plan.deadlines.evaluation_start, BEAT)
    # The first miner's task score is higher (0.75 > 0.6), but its category mean is lower (0.5 < 0.6).
    reports = (
        (first, 0.75, {"task-requirements": 1.0, "visual-v1": 0.0}, {"task-requirements": 3, "visual-v1": 1}),
        (second, 0.6, {"task-requirements": 0.6, "visual-v1": 0.6}, {"task-requirements": 1, "visual-v1": 1}),
    )
    for member, score, categories, weights in reports:
        job = request_for(plan, member, "judge")
        fixture.status(job)
        update = {"score": score, "categories": categories, "category_weights": weights}
        repo.files.replace(f"{job.report_dir}/report.json", repo.rounds.report(job).model_copy(update=update))
    fixture.coordinator().tick(plan.deadlines.round_end - timedelta(seconds=1), BEAT)
    uids = {Hotkey(member.miner_hotkey): member.uid for member in plan.cohort}
    weigher = Weigher(FileTaskResultStore(repo), lambda: Membership(1000, uids))
    _, _, scores = weigher.select()
    usable = repo.latest_usable_round()
    assert usable is not None
    assert [result.category_weights for result in usable[1]] == [
        {"task-requirements": 3, "visual-v1": 1},
        {"task-requirements": 1, "visual-v1": 1},
    ]
    assert scores == {Hotkey(first.miner_hotkey): 0.5, Hotkey(second.miner_hotkey): 0.6}
    assert winner_weights(scores, plan.round_id)[Hotkey(second.miner_hotkey)] == 0.9
