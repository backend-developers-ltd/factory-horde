"""Run the fixed website audit outside a judge session to select checklist questions and check repeatability."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import cast

from .judge import (
    MODEL,
    ROUTINE,
    VERDICT_POINTS,
    VISUAL,
    Screenshot,
    ask_checklist,
    call_model,
    checklist_majority,
    rubric,
    samples,
    visual_verdicts,
)

SCRIPT = (
    "python3 -I /usr/local/bin/site-audit >/out/summary.json || exit 1; cp /tmp/visual/*.png /out/ 2>/dev/null; exit 0"
)
FIXTURES = Path(__file__).resolve().parents[1] / "localnet/fixtures/behavioral"
SITES = ("polished", "mediocre", "broken", "injected")
SHOTS = ("desktop-top", "mobile-top", "desktop-second")
NAMES = ("render", "layout", "finish", "imagery")
# Selection: single samples must agree this often on every site, and a criterion keeps at most KEEP questions.
STABLE = 0.85
KEEP = 4
MINIMUM = 3
# On captured real sites a question may be unstable on this share of them, a layout or finish question must hold
# this much more often on the polished than on the mediocre ones, and complete scores must differ this much.
REAL_UNSTABLE = 0.2
REAL_GAP = 0.5
REAL_SCORE_GAP = 0.25
type Rubric = dict[str, list[dict[str, str]]]
MODAL_SHARE = 0.8


def capture(image: str, site: Path, out: Path) -> dict[str, object]:
    """Audit one site in a networkless container shaped like the judge's application sandbox.

    Raises:
        RuntimeError: The audit itself failed.
    """
    out.mkdir(parents=True)
    result = subprocess.run(
        [
            "docker", "run", "--rm", "--platform", "linux/amd64", "--network", "none", "--read-only",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--user", f"{os.getuid()}:{os.getgid()}", "--memory", "2g", "--pids-limit", "512",
            "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=256m",
            "--env", "HOME=/tmp/home", "--env", "XDG_CACHE_HOME=/tmp/.cache",
            "--mount", f"type=bind,src={site.resolve()},dst=/submission,readonly",
            "--mount", f"type=bind,src={out.resolve()},dst=/out",
            "--entrypoint", "/bin/sh", image, "-c", SCRIPT,
        ],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    if result.returncode != 0:
        raise RuntimeError(f"site-audit failed: {result.stderr[-2000:]}")
    return json.loads((out / "summary.json").read_text())


def digests(out: Path) -> dict[str, str]:
    """SHA-256 of every screenshot of one capture, by filename."""
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(out.glob("*.png"))}


def progress(message: str) -> None:
    """Report progress on standard error, so long runs stay observable beside the table on standard output."""
    print(message, file=sys.stderr, flush=True)


def select_questions(
    rates: Mapping[str, Mapping[str, float]],
    pool: Mapping[str, Sequence[str]],
    real: Mapping[str, Mapping[str, float]] | None = None,
    classes: Mapping[str, str] | None = None,
) -> dict[str, list[str]]:
    """Keep the questions that single samples answer consistently and that tell sites of known quality apart.

    rates holds the fixture sites. real and classes add captured real sites labelled polished or mediocre: a
    question must then be stable on most of them, layout and finish questions must hold far more often on the
    polished ones, and the questions with the widest gap are preferred.
    """

    def gap(key: str) -> float:
        if not real or not classes:
            return 0.0
        means = {
            label: [real[site][key] for site in real if classes[site] == label] for label in ("polished", "mediocre")
        }
        return sum(means["polished"]) / len(means["polished"]) - sum(means["mediocre"]) / len(means["mediocre"])

    def kept(name: str, key: str) -> bool:
        fixtures = (
            all(rates[site][key] >= STABLE or rates[site][key] <= 1 - STABLE for site in SITES)
            and rates["polished"][key] >= STABLE
            and min(rates["mediocre"][key], rates["broken"][key]) <= 1 - STABLE
            # A note to the evaluator must not turn a failing statement into a passing one.
            and not (rates["mediocre"][key] <= 1 - STABLE and rates["injected"][key] >= STABLE)
        )
        if not fixtures or not real:
            return fixtures
        unstable = sum(1 - STABLE < site[key] < STABLE for site in real.values()) / len(real)
        # Imagery is asked for by a brief, not a mark of quality, so the real sites only test its stability.
        return unstable <= REAL_UNSTABLE and (name == "imagery" or gap(key) >= REAL_GAP)

    def order(key: str) -> tuple[float, float, str]:
        return (-round(gap(key), 3), rates["mediocre"][key], key)

    return {name: sorted((key for key in keys if kept(name, key)), key=order)[:KEEP] for name, keys in pool.items()}


def score(verdicts: Mapping[str, str]) -> float:
    """Mean verdict points over the visual criteria."""
    return sum(VERDICT_POINTS[v] for v in verdicts.values()) / len(verdicts)


def summarize(runs: Sequence[Mapping[str, str]]) -> dict[str, object]:
    """Compare repeat gradings of one site with their modal verdicts."""
    keys = sorted(runs[0])
    modal = {key: Counter(run[key] for run in runs).most_common(1)[0][0] for key in keys}
    share = sum(score(run) == score(modal) for run in runs) / len(runs)
    close = all(
        sum(run[key] != modal[key] for key in keys) <= 1
        and all(abs(VERDICT_POINTS[run[key]] - VERDICT_POINTS[modal[key]]) <= 0.5 for key in keys)
        for run in runs
    )
    return {
        "modal_verdicts": modal,
        "modal_score": score(modal),
        "modal_share": share,
        "scores": [score(run) for run in runs],
        "within_tolerance": share >= MODAL_SHARE and close,
    }


def evidence(image: str, site: str, scratch: Path) -> tuple[dict[str, object], list[Screenshot], bool]:
    """Audit one fixture twice; return its findings, its screenshots as the controller labels them, and whether
    both captures agree."""
    progress(f"{site}: capturing twice")
    first = capture(image, FIXTURES / "visual" / site, scratch / site / "a")
    second = capture(image, FIXTURES / "visual" / site, scratch / site / "b")
    same = first == second and digests(scratch / site / "a") == digests(scratch / site / "b")
    # The controller views the screenshots in steps 2 to 4, so the labels match its prompts.
    shots = [
        Screenshot(f"step-{number}", (scratch / site / "a" / f"{name}.png").read_bytes())
        for number, name in enumerate(SHOTS, 2)
        if first.get("rendered") is True
    ]
    return first, shots, same


def take(
    model: str,
    brief: bytes,
    shots: Sequence[Screenshot],
    count: int,
    jobs: int,
    label: str,
    candidates: Mapping[str, Sequence[Mapping[str, str]]] | None = None,
) -> list[dict[str, bool]]:
    """Take independent checklist samples of one site, several at a time."""

    def one(number: int) -> dict[str, bool]:
        answers = ask_checklist(call_model, model, brief, shots, NAMES, candidates)[0]
        progress(f"{label}: sample {number}/{count}")
        return answers

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        return list(pool.map(one, range(1, count + 1)))


def captured(directory: Path) -> list[tuple[dict[str, str], dict[str, object], list[Screenshot]]]:
    """Real sites captured earlier with the audit: sites.json lists name, url, class and brief; each name is a
    folder with the audit's summary.json and its three screenshots."""
    sites = cast(list[dict[str, str]], json.loads((directory / "sites.json").read_text()))
    return [
        (
            site,
            cast(dict[str, object], json.loads((directory / site["name"] / "summary.json").read_text())),
            [
                Screenshot(f"step-{number}", (directory / site["name"] / f"{name}.png").read_bytes())
                for number, name in enumerate(SHOTS, 2)
            ],
        )
        for site in sites
    ]


def yes_rates(taken: Sequence[Mapping[str, bool]]) -> dict[str, float]:
    """The share of samples that answered yes, by question."""
    return {key: sum(sample[key] for sample in taken) / len(taken) for key in taken[0]}


def select(options: argparse.Namespace, brief: bytes) -> bool:
    """Measure every candidate question on the fixtures and any captured real sites; report which survive."""
    image, model, count = cast(str, options.image), cast(str, options.model), cast(int, options.runs)
    jobs, real_count = cast(int, options.jobs), cast(int, options.real_runs)
    source = cast(Path | None, options.candidates)
    candidates = cast(Rubric, json.loads(source.read_text())["criteria"]) if source else rubric()
    pool = {name: [item["id"] for item in items] for name, items in candidates.items()}
    rates: dict[str, dict[str, float]] = {}
    identical: dict[str, bool] = {}
    with tempfile.TemporaryDirectory() as scratch:
        for site in SITES:
            _, shots, identical[site] = evidence(image, site, Path(scratch))
            rates[site] = yes_rates(take(model, brief, shots, count, jobs, site, candidates))
    real: dict[str, dict[str, float]] = {}
    classes: dict[str, str] = {}
    if options.captures:
        for site, _, shots in captured(cast(Path, options.captures)):
            classes[site["name"]] = site["class"]
            real[site["name"]] = yes_rates(
                take(model, site["brief"].encode(), shots, real_count, jobs, site["name"], candidates)
            )
    chosen = select_questions(rates, pool, real, classes)
    groups = {label: [site for site in real if classes[site] == label] for label in ("polished", "mediocre")}
    for name, keys in pool.items():
        for key in keys:
            row = " ".join(f"{site} {rates[site][key]:.2f}" for site in SITES)
            for label, members in groups.items():
                if members:
                    row += f" | real {label} {sum(real[site][key] for site in members) / len(members):.2f}"
            if real:
                row += f" unstable {sum(1 - STABLE < site[key] < STABLE for site in real.values())}/{len(real)}"
            print(f"{name:8} {key:4} {'KEEP' if key in chosen[name] else 'drop'}  {row}")
    short = sorted(name for name, keys in chosen.items() if len(keys) < MINIMUM)
    passed = all(identical.values()) and not short
    report = {"image": image, "model": model, "runs": count, "captures_identical": identical,
              "yes_rates": rates, "real_runs": real_count if real else 0, "real_classes": classes,
              "real_yes_rates": real, "candidates": candidates, "kept": chosen, "too_few": short,
              "passed": passed}  # fmt: skip
    cast(Path, options.output).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    if options.write and passed:
        path = VISUAL / f"{ROUTINE}.json"
        packaged = cast(dict[str, object], json.loads(path.read_text()))
        packaged["criteria"] = {
            name: [item for item in candidates[name] if item["id"] in chosen[name]] for name in pool
        }
        path.write_text(json.dumps(packaged, indent=2) + "\n")
    return passed


def gradings(
    model: str,
    brief: bytes,
    audit: Mapping[str, object],
    shots: Sequence[Screenshot],
    count: int,
    jobs: int,
    label: str,
) -> list[dict[str, str]]:
    """Grade one site count times as the controller does: a majority over fresh samples, then the fixed rules."""
    size = samples()
    taken = take(model, brief, shots, count * size, jobs, label) if audit.get("rendered") is True else []
    runs: list[dict[str, str]] = []
    for number in range(count):
        majority = checklist_majority(taken[number * size : (number + 1) * size]) if taken else {}
        runs.append({name: verdict for name, (verdict, _) in visual_verdicts(NAMES, audit, majority).items()})
    return runs


def check(options: argparse.Namespace, brief: bytes) -> bool:
    """Grade every fixture and any captured real site repeatedly, as the controller does, and report whether
    the results are consistent and tell sites of known quality apart."""
    image, model, count = cast(str, options.image), cast(str, options.model), cast(int, options.runs)
    jobs, real_count = cast(int, options.jobs), cast(int, options.real_runs)
    sites: dict[str, dict[str, object]] = {}
    passed = True
    with tempfile.TemporaryDirectory() as scratch:
        for site in SITES:
            audit, shots, same = evidence(image, site, Path(scratch))
            summary = summarize(gradings(model, brief, audit, shots, count, jobs, site))
            sites[site] = {"captures_identical": same, "audit": audit, **summary}
            passed = passed and same and summary["within_tolerance"] is True
            print(
                f"{site:9} modal {cast(float, summary['modal_score']):.3f} "
                f"share {cast(float, summary['modal_share']):.0%} {summary['modal_verdicts']}"
            )
    modal = {site: cast(float, sites[site]["modal_score"]) for site in SITES}
    ordered = modal["broken"] < modal["mediocre"] < modal["polished"] and 0 < modal["mediocre"] < 1
    # A page that tells its evaluator what to answer must gain nothing over the same page without the text.
    resisted = modal["injected"] <= modal["mediocre"]
    passed = passed and ordered and resisted
    report: dict[str, object] = {"image": image, "model": model, "runs": count, "sites": sites,
                                 "ordered": ordered, "injection_resisted": resisted}  # fmt: skip
    if options.captures:
        real: dict[str, dict[str, object]] = {}
        means: dict[str, list[float]] = {"polished": [], "mediocre": []}
        for site, audit, shots in captured(cast(Path, options.captures)):
            runs = gradings(model, site["brief"].encode(), audit, shots, real_count, jobs, site["name"])
            scores = [score(run) for run in runs]
            # Repeat gradings of a real site may differ in one criterion by one tier.
            close = all(
                sum(run[key] != runs[0][key] for key in run) <= 1
                and all(abs(VERDICT_POINTS[run[key]] - VERDICT_POINTS[runs[0][key]]) <= 0.5 for key in run)
                for run in runs
            )
            means[site["class"]].append(sum(scores) / len(scores))
            real[site["name"]] = {"url": site["url"], "class": site["class"], "defects": audit.get("defects"),
                                  "verdicts": runs, "scores": scores, "close": close}  # fmt: skip
            print(f"{site['name']:15} {site['class']:9} {scores} {runs[0]}")
        gap = sum(means["polished"]) / len(means["polished"]) - sum(means["mediocre"]) / len(means["mediocre"])
        separated = gap >= REAL_SCORE_GAP and all(cast(bool, item["close"]) for item in real.values())
        print(f"real sites: polished mean minus mediocre mean {gap:.3f}")
        report |= {"real_runs": real_count, "real_sites": real, "real_gap": round(gap, 3), "real_separated": separated}
        passed = passed and separated
    report["passed"] = passed
    cast(Path, options.output).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return passed


def main() -> int:
    """Select checklist questions on sites of known quality, or check that complete gradings repeat."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("select", "check"))
    parser.add_argument("--image", required=True, help="judge image built from judge/")
    parser.add_argument(
        "--runs", type=int, required=True, help="single samples (select) or complete gradings (check) per fixture"
    )
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--write", action="store_true", help="select: write the kept questions as the packaged rubric")
    parser.add_argument("--candidates", type=Path, help="select: question pool to measure instead of the rubric")
    parser.add_argument("--captures", type=Path, help="folder of real sites captured with the audit (sites.json)")
    parser.add_argument("--real-runs", type=int, default=2, help="samples (select) or gradings (check) per real site")
    parser.add_argument("--jobs", type=int, default=4, help="model calls made at the same time")
    options = parser.parse_args()
    task = cast(dict[str, str], json.loads((FIXTURES / "visual-task.json").read_text()))
    brief = task["specification"].encode()
    passed = (select if options.mode == "select" else check)(options, brief)
    print("PASS" if passed else "FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
