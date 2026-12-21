"""The head-to-head actor asks the model through the inference proxy and the round waits for its ranking."""

import json
from datetime import timedelta
from pathlib import Path

import httpx

from validator.coordinator import RoundCoordinator
from validator.head_to_head import HeadToHead
from validator.records import RoundPlan, request_for
from validator.result_repository import ResultRepository
from validator.round_repository import RoundRepository

from .test_coordinator import BEAT, JUDGE, START, TIMING, Fixture


def settled_round(tmp_path: Path) -> tuple[ResultRepository, RoundCoordinator, RoundPlan]:
    """Two miners with equal solo scores on one task with the visual check's screenshots, judging settled."""
    tasks, data = tmp_path / "tasks", tmp_path / "data"
    tasks.mkdir()
    data.mkdir()
    (tasks / "bakery.json").write_text(json.dumps({"specification": "A bakery website.", "requirements": ["menu"]}))
    repo = ResultRepository(RoundRepository(data), "review", JUDGE)
    fixture = Fixture(repo)
    coordinator = RoundCoordinator(repo, TIMING, JUDGE, fixture.discovery, task_directory=tasks, await_ranking=True)
    assert not coordinator.tick(START, BEAT).errors
    plan = repo.rounds.rounds()[0].plan
    for member in plan.cohort:
        fixture.status(request_for(plan, member, "factory"))
    assert not coordinator.tick(plan.deadlines.evaluation_start, BEAT).errors
    for member in plan.cohort:
        judge = request_for(plan, member, "judge")
        fixture.status(judge)
        repo.files.write_bytes(
            f"{judge.report_dir}/visual.json", b'{"resolved_models": ["judge-model"]}', immutable=True
        )
        for step in (2, 3, 4):
            repo.files.write_bytes(f"{judge.report_dir}/step-{step}.image.png", b"png", immutable=True)
    assert not coordinator.tick(plan.deadlines.evaluation_start + timedelta(seconds=1), BEAT).errors
    assert repo.rounds.rounds()[0].stage == "evaluation"
    return repo, coordinator, plan


def test_one_pair_is_asked_once_per_order_and_ranked(tmp_path: Path) -> None:
    repo, coordinator, plan = settled_round(tmp_path)
    requests: list[httpx.Request] = []

    def proxy(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200, json={"stop_reason": "end_turn", "content": [{"type": "text", "text": '{"better":"A"}'}]}
        )

    actor = HeadToHead(repo, "http://proxy", httpx.MockTransport(proxy))
    assert actor.tick() == "ranked"
    assert len(requests) == 2 and all(r.url == "http://proxy/v1/messages" for r in requests)
    body = json.loads(requests[0].content)
    assert body["model"] == "judge-model" and body["output_config"]["format"]["schema"]["properties"]["better"][
        "enum"
    ] == ["A", "B"]
    assert requests[0].headers["anthropic-version"] == "2023-06-01"
    assert not any(member.miner_hotkey in r.content.decode() for r in requests for member in plan.cohort)
    (verdict,) = repo.pair_verdicts()
    # "A" in both orders names each miner once, so looks are split.
    assert set(verdict.looks) == set(verdict.miners)
    ranking = repo.ranking(plan)
    assert ranking is not None and [m.points["total"] for m in ranking.ranked] == [50.0, 50.0]
    assert actor.tick() == "idle" and len(requests) == 2
    coordinator.tick(plan.deadlines.evaluation_start + timedelta(seconds=2), BEAT)
    assert repo.rounds.rounds()[0].stage == "complete"


def test_failing_proxy_leaves_no_ranking_and_the_round_ends_on_time(tmp_path: Path) -> None:
    repo, coordinator, plan = settled_round(tmp_path)
    actor = HeadToHead(repo, "http://proxy", httpx.MockTransport(lambda _: httpx.Response(502)))
    assert actor.tick() == "waiting"
    assert repo.ranking(plan) is None and not repo.pair_verdicts()
    coordinator.tick(plan.deadlines.round_end - timedelta(seconds=1), BEAT)
    assert repo.rounds.rounds()[0].stage == "evaluation"
    coordinator.tick(plan.deadlines.round_end, BEAT)
    assert repo.rounds.rounds()[0].stage == "complete"
