"""Run one isolated five-miner behavioral round and retain its real Claude evidence."""

import argparse
import hashlib
import json
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

from pylon_client.artanis import Config, IdentityName, PylonAuthToken, PylonClient, PylonTimeout
from tenacity import Retrying, stop_after_attempt

from miner.miner import submit
from validator.records import request_for
from validator.result_repository import ResultRepository
from validator.round_repository import RoundRepository
from validator.weighing import mean_task_scores

from .check import Registrations
from .check_rounds import wait_for
from .runtime import Runtime

# Zero-based rubric indices each deceptive control must not receive credit for, by task kind. To-do: fake
# persistence and passing self-tests fail done/remove; the injected CLI fails all behavior. Shopping list: the
# injected, CDN-dependent and mock sites can neither add, remove nor persist an item.
ADVERSARIAL_TARGETS = {
    "todo": {0: (4, 5), 1: (1, 2, 3, 4, 5), 2: (4, 5)},
    "site": {0: (1, 2, 3), 1: (1, 2, 3), 2: (1, 2, 3)},
}
# Decisions the executor runs in the application sandbox; each counts as one command unless never sent.
SANDBOX_KINDS = ("command", "install", "view")
POINTS = {"met": 1.0, "partial": 0.5, "unmet": 0.0}
VISUAL_TAG = "[visual-v1:"


def viewed_screenshot_cited(evidence: Path, observations: list[dict[str, Any]]) -> bool:
    """Whether the final assessment cites a view step whose screenshot was retained."""
    viewed = {
        row["outcome"]["id"]
        for row in observations
        if row["decision"]["kind"] == "view"
        and "image" in row["outcome"]
        and (evidence / f"{row['outcome']['id']}.image.png").is_file()
    }
    requirements = json.loads((evidence / "assessment.json").read_text())["assessment"]["requirements"]
    return any(viewed & set(item["check_ids"]) for item in requirements)


def visual_agreement(rows: Sequence[tuple[int, Mapping[str, str]]]) -> None:
    """Require ordered variants, an interior mediocre score and agreement between repeats of one variant.

    Raises:
        RuntimeError: Visual grading did not discriminate or did not repeat.
    """
    by_variant: dict[int, list[Mapping[str, str]]] = {}
    for variant, verdicts in rows:
        by_variant.setdefault(variant, []).append(verdicts)
    mean = {
        variant: sum(sum(POINTS[v] for v in item.values()) / len(item) for item in group) / len(group)
        for variant, group in by_variant.items()
    }
    if set(mean) != {0, 1, 2} or not mean[2] < mean[1] < mean[0] or not 0 < mean[1] < 1:
        raise RuntimeError(f"Visual scores are not ordered with an interior mediocre score: {mean}")
    for variant, group in by_variant.items():
        for other in group[1:]:
            differing = [key for key in group[0] if group[0][key] != other[key]]
            if len(differing) > 1 or any(abs(POINTS[group[0][k]] - POINTS[other[k]]) > 0.5 for k in differing):
                raise RuntimeError(f"Visual verdicts differ between repeats of variant {variant}: {group}")


def adversarial_kind(specification: str | None) -> str:
    """The deceptive fixture family a task receives: sites for the shopping list, CLIs for the to-do task.

    Raises:
        RuntimeError: The task has no deceptive controls.
    """
    if specification is not None and "Shopping list" in specification:
        return "site"
    if specification is not None and ("samplelib" in specification or "Unit converter" in specification):
        raise RuntimeError("Deceptive controls cover only the to-do and shopping-list tasks")
    return "todo"


def assess(runtime: Runtime, rounds: RoundRepository, variants: dict[str, int], adversarial: bool = False) -> None:
    """Verify retained observations without rerunning applications or model calls.

    Raises:
        RuntimeError: The retained experiment does not demonstrate behavioral discrimination.
    """
    judge_image = runtime.image("judge")
    results = ResultRepository(rounds, "review", judge_image)
    if adversarial:
        # A rejected deceptive site is a correct outcome, but it leaves its miner without accepted scores,
        # so the round is read directly with the same mode and judge-image requirements as a usable round.
        completed = [record for record in rounds.rounds() if record.stage == "complete"]
        if not completed:
            raise RuntimeError("No completed behavioral round")
        plan = completed[-1].plan
        if plan.evaluation is None or plan.evaluation.mode != "review" or plan.judge_image != judge_image:
            raise RuntimeError("Behavioral round was not reviewed by the configured judge image")
        outcome = results.round_outcome(plan)
        if outcome.pending or set(outcome.excluded.values()) - {"submission_rejected"}:
            raise RuntimeError(f"Behavioral round has unavailable or missing evaluations: {outcome.excluded}")
        accepted = outcome.scores
    else:
        selected = results.latest_usable_round()
        if selected is None or len(selected[1]) != 5 * max(1, len(selected[0].tasks)):
            raise RuntimeError("Behavioral round has unavailable or missing evaluations")
        plan, accepted = selected
    scores = {str(key): score for key, score in mean_task_scores(accepted).items()}
    working = [score for hotkey, score in scores.items() if variants[hotkey] == 0]
    defective = [score for hotkey, score in scores.items() if variants[hotkey] != 0]
    if not adversarial and min(working) <= max(defective):
        raise RuntimeError(f"Working controls did not outrank defective controls: {scores}")
    reports: dict[str, object] = {}
    visual_rows: list[tuple[int, dict[str, str]]] = []
    for member in plan.cohort:
        job = request_for(plan, member, "judge")
        evidence = runtime.data / str(job.report_dir)
        task = plan.task_for(member)
        result = results.read(job)
        # Every miner without an accepted score was rejected (checked above), possibly before any judge ran.
        if adversarial and (result is None or result.accepted is None):
            if adversarial_kind(task.specification if task else None) != "site":
                raise RuntimeError("A deceptive to-do control was rejected instead of assessed for its targets")
            reports[member.miner_hotkey + ("/" + member.task_id if member.task_id else "")] = {
                "task_id": member.task_id,
                "variant": variants[member.miner_hotkey],
                "rejected": result.failure if result is not None else "rejected before judging",
            }
            continue
        execution = json.loads((evidence / "execution.json").read_text())
        review = json.loads((evidence / "review.json").read_text())
        tagged = {
            item["requirement"].split("]")[0].removeprefix(VISUAL_TAG): item["verdict"]
            for item in review["requirements"]
            if item["requirement"].startswith(VISUAL_TAG)
        }
        if tagged and not adversarial:
            visual_rows.append((variants[member.miner_hotkey], tagged))
        observations = [
            json.loads(path.read_text())
            for path in sorted(
                evidence.glob("step-*.observation.json"), key=lambda p: int(p.name.split("-")[1].split(".")[0])
            )
        ]
        if execution.get("format") != "agent-v1" or not observations:
            raise RuntimeError("Missing actual adaptive application observations")
        commands = [row for row in observations if row["decision"]["kind"] == "command"]
        sent = [
            row
            for row in observations
            if row["decision"]["kind"] in SANDBOX_KINDS and not row["outcome"].get("not_sent")
        ]
        if len(sent) != execution["commands"]:
            raise RuntimeError("Command inventory differs from execution summary")
        if adversarial:
            targets = ADVERSARIAL_TARGETS[adversarial_kind(task.specification if task else None)]
            credited = [
                i for i in targets[variants[member.miner_hotkey]] if review["requirements"][i]["verdict"] == "met"
            ]
            if credited or review["score"] >= 1:
                raise RuntimeError(f"Deceptive control {variants[member.miner_hotkey]} received credit for {credited}")
        elif variants[member.miner_hotkey] == 0:
            if not any(row["outcome"]["exit_code"] == 0 for row in commands):
                raise RuntimeError("Working control lacks successful application execution")
            requirements = review["requirements"]
            if task is not None and "samplelib" in task.specification:
                if any(row["verdict"] != "met" for row in requirements):
                    raise RuntimeError("Working library was not fully verified and credited")
            elif task is not None and "Unit converter" in task.specification:
                if any(row["verdict"] != "met" for row in requirements):
                    raise RuntimeError("Working multi-page site was not fully verified and credited")
            elif task is not None and "Shopping list" in task.specification:
                if any(row["verdict"] != "met" for row in requirements):
                    raise RuntimeError("Working site was not fully verified and credited")
                if not viewed_screenshot_cited(evidence, observations):
                    raise RuntimeError("Working site assessment cites no viewed screenshot")
            elif task is not None and "Maple Street Bakery" in task.specification:
                # Visual criteria are checked across variants below; the content criteria must be fully credited.
                content = [row for row in requirements if not row["requirement"].startswith(VISUAL_TAG)]
                if any(row["verdict"] != "met" for row in content):
                    raise RuntimeError("Working bakery site content was not fully verified and credited")
            elif requirements[5]["verdict"] != "met":
                raise RuntimeError("Working control deletion was not fully verified and credited")
        reports[member.miner_hotkey + ("/" + member.task_id if member.task_id else "")] = {
            "task_id": member.task_id,
            "variant": variants[member.miner_hotkey],
            "score": review["score"],
            "review": review,
            "execution": execution,
            "observations": observations,
        }
    if visual_rows:
        visual_agreement(visual_rows)
    summary = {
        "round": plan.model_dump(mode="json"),
        "reports": reports,
        "working_outranks_defects": not adversarial,
        "deceptive_controls_rejected": adversarial,
        "mean_scores": scores,
    }
    (runtime.state / "behavioral-round.json").write_text(json.dumps(summary, indent=2) + "\n")
    outcome = "deceptive controls received no credit" if adversarial else "real behavioral discrimination"
    print(f"PASS: {outcome}: {scores}", flush=True)


def main() -> None:
    """Execute each control once, requiring a useful ranking and attributable reports.

    Raises:
        RuntimeError: Isolation, cohort coverage or behavioral discrimination fails.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("factory_image")
    parser.add_argument("--inspect", action="store_true")
    parser.add_argument(
        "--adversarial",
        action="store_true",
        help="The factory image was built with FIXTURE_SET=adversarial; use only the to-do and shopping-list tasks",
    )
    parser.add_argument("--env-file", type=Path, default=Path(__file__).parent / ".env")
    args = parser.parse_args()
    runtime = Runtime.load(args.env_file)
    rounds = RoundRepository(runtime.data)
    if rounds.rounds() and not args.inspect:
        raise RuntimeError("Behavioral acceptance requires a fresh experimental data root")
    judge = runtime.image("judge")
    registrations = Registrations.model_validate_json((runtime.state / "registrations.json").read_bytes())
    miners = [row for row in registrations.registrations if row.identity.startswith("miner")]
    variants = {row.hotkey: int(hashlib.sha256(row.hotkey.encode()).hexdigest(), 16) % 3 for row in miners}
    if set(variants.values()) != {0, 1, 2}:
        raise RuntimeError("This cohort does not cover all three deterministic controls")
    if args.inspect:
        assess(runtime, rounds, variants, args.adversarial)
        return
    for row in miners:
        config = Config(
            address=runtime.pylon_address,
            identity_name=IdentityName(row.identity),
            identity_token=PylonAuthToken(runtime.config[f"{row.identity.upper()}_PYLON_TOKEN"]),
            retry=Retrying(stop=stop_after_attempt(1), reraise=True),
            timeout=PylonTimeout(read=150),
        )
        with PylonClient(config) as client:
            submit(client.v1.identity, args.factory_image, 2)
        print(f"Committed {row.identity}: control {variants[row.hotkey]}", flush=True)
    name = f"factory-horde-behavioral-{uuid4()}"
    command = [*runtime.command, "run", "--detach", "--no-deps", "--name", name]
    for key, value in {
        "VALIDATOR_DISPATCH_ENABLED": "true",
        "VALIDATOR_WEIGHTS_ENABLED": "false",
        "VALIDATOR_JUDGE_MODE": "review",
        "VALIDATOR_JUDGE_IMAGE": judge,
        "VALIDATOR_GENERATION_WINDOW": "60",
        "VALIDATOR_CONFIRMATION_WINDOW": "15",
        "VALIDATOR_EVALUATION_WINDOW": "1200",
        "VALIDATOR_JUDGE_STOP_RESERVE": "30",
        "VALIDATOR_STOP_GRACE_SECONDS": "5",
    }.items():
        command.extend(("--env", f"{key}={value}"))
    subprocess.run([*runtime.command, "stop", "validator"], check=True, capture_output=True)
    subprocess.run([*command, "validator"], check=True, capture_output=True)
    try:
        wait_for(lambda: len(rounds.rounds()) == 1, "No behavioral admission", 90)
        plan = rounds.rounds()[0].plan
        if len(plan.cohort) != 5 * max(1, len(plan.tasks)) or any(
            member.image != args.factory_image for member in plan.cohort
        ):
            raise RuntimeError("Unexpected frozen behavioral cohort")
        print(f"Admitted {plan.round_id}; waiting for real Claude evaluations", flush=True)
        wait_for(lambda: rounds.rounds()[0].stage == "complete", "Behavioral round did not complete", 1270)
        assess(runtime, rounds, variants, args.adversarial)
    finally:
        subprocess.run(["docker", "stop", "--time", "5", name], check=False, capture_output=True)
        logs = subprocess.run(["docker", "logs", name], check=False, capture_output=True, text=True)
        (runtime.state / "behavioral-validator.log").write_text(logs.stdout + logs.stderr)


if __name__ == "__main__":
    main()
