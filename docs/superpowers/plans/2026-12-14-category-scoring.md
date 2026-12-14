# Category Scoring Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers-extended-cc:subagent-driven-development (recommended) or superpowers-extended-cc:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A judge score is the weighted mean of category scores (`functional` for the task's written requirements, plus one category per criterion of each check the task lists, such as `render`, `layout`, `finish` and `imagery` of `visual-v1`), the judge alone defines and scores the checks, every rule that decides `render` is readable in the check's JSON, and Grafana shows each miner's latest score per category.

**Architecture:** The validator stops knowing what a check contains. It freezes the task as written (`requirements`, `weights`, `checks`, `category_weights`) and the judge adds each listed check's criteria from its packaged definition (`judge/visual/visual-v1.json`), scores each category and combines them with the task's category weights. The judge writes the categories into `review.json` and `report.json`; the validator verifies the arithmetic, stores the category scores with the accepted result and exports them as a gauge. A new table panel in the central Grafana dashboard (repository `prometheus-grafana-monitoring`) reads that gauge.

**Tech Stack:** Python 3.14, pydantic records (validator), the judge controller (`judge/judge.py`, standard library only), Playwright audit script (`judge/site_audit.py`), prometheus_client, pytest, ruff, basedpyright, Grafana dashboard JSON.

---

## Start here (handoff from the planning session of 2026-12-14)

This plan was written in one session and is executed in another. Everything needed is in this file and the repository; nothing depends on the earlier conversation.

### State of the work

- Branch `category-scoring` in `/home/jan/Projects/reef/factory-horde`, created from `origin/master` at `837f0e8` (which contains #52, the visual evaluation, and #53/#54). Local only, not pushed. It holds this plan and its `.tasks.json`; no implementation has started.
- Branch `factory-horde-category-scores` in `/home/jan/Projects/reef/prometheus-grafana-monitoring`, created from `origin/master`. Local only, empty. Task 7 works there.
- Check before starting: `git -C /home/jan/Projects/reef/factory-horde branch --show-current` prints `category-scoring`; `git -C /home/jan/Projects/reef/prometheus-grafana-monitoring branch --show-current` prints `factory-horde-category-scores`.
- Untracked files that belong to the user and stay untracked and untouched: in factory-horde `docs/software-factory-*.md`, `tasks/`, `reports/`, `research_notes/`; in prometheus-grafana-monitoring `log_health_report.md` and the modified `prometheus-grafana-monitoring-certs` submodule pointer.

### Why this work exists

On Refinery (validator revision `837f0e8`, judge `sha256:c8642b04…`) the `visual-v1` check has run in every evaluation since round 585 (11 December 2026), yet all three demo factories score 0.885 to 1.0. Today the score is the mean over one flat list of requirements: the task's 9 written requirements plus the 4 visual criteria `CHECKS` in `validator/src/validator/coordinator.py` appends at admission. Each visual criterion is therefore worth 1/13, and failing one checklist question (which makes its criterion `partial`) costs only 0.038. The user wants the score to be the mean of categories instead, so that adding requirements to one category does not dilute the others, with configurable category weights.

### Decisions the user has taken (do not reopen them)

- The final score is the weighted mean of categories. `functional` is one category: the task's written requirements, scored as today's weighted mean of their verdict points (met 1, partial 0.5, unmet 0) with the task's `weights`. Each criterion of a check is its own category: `visual-v1` contributes `render`, `layout`, `finish` and `imagery`. A future check (for example `security-v1`) adds its categories the same way.
- `render` is a category of its own, like the other three visual criteria.
- Category weights live in the task JSON, as `category_weights` (category name to a positive integer of at most 1000; unnamed categories weigh 1). They are frozen per round with the task. They do not live in `visual-v1.json`.
- All scoring sits in the judge. The validator passes the task to the judge; the judge reads the written requirements from it and adds the criteria of each check the task asks for from its own packaged definition. `CHECKS` in `coordinator.py` is removed, and the validator keeps no copy of any check's categories or criteria.
- A misspelt check name or category weight key is therefore detected by the judge, not at admission. The judge reports it as an unavailable evaluation with a message naming the bad value. The user accepted this.
- Everything that decides `render` (its rules, thresholds and which rules are decisive), and the image presence requirement and the caps that decide `layout` and `imagery`, is written in `judge/visual/visual-v1.json` in plain language with its thresholds. `judge/site_audit.py` reads its thresholds from that file, so the readable rule and the measured rule cannot drift apart. `render` stays decided by the audit alone, without the model.
- Grafana gets a table: one row per miner and category with the score of the latest scored round. It lives in `grafana/dashboards/factory-horde/factory-horde-validator.json` of `prometheus-grafana-monitoring`, on branch `factory-horde-category-scores`.
- Scores of old rounds stay inspectable on the server. They already are: every round directory under `~/factory-horde/data/rounds/` is retained without pruning (32 days, 1.6 GB on Refinery on 14 December). After this change `report.json` and `review.json` in each evaluation directory carry the category scores, and the judge logs them in its `judge_reviewed` event.

### Decisions this plan takes (tell the user if one turns out wrong)

- A visual category's score stays the verdict points of its criterion (1, 0.5 or 0). Scoring it as the share of questions that hold (3 of 4 = 0.75) was discussed as an option and is not part of this plan.
- Category weights default to 1 for every category. With five equal categories the functional requirements count 1/5, and that applies from the first round after a release until the task file names other weights. The validator before this change rejects a task file with `category_weights` (unknown key), so the file cannot be changed in place ahead of the release. Task 9 therefore asks the user for the weights before the release (trade-off table there), stages the new task file as a hidden file and renames it as soon as the updater has applied the release. Production moves real emissions, so it gets the same steps explicitly.
- Check names and category names are lowercase words joined by hyphens (`^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$`). The validator checks this format, uniqueness, and that a task without `checks` weights no category other than `functional`.
- Category names must be unique across all checks a task lists; the judge refuses a collision as unavailable.
- `check_weights` is removed, not kept as an alias. This assumes no server task file uses it: the coordinator verifies that on both hosts before dispatching Task 3 (see "Check before Task 3" below) and again before each release (Task 9). If a file uses it, stop and tell the user.
- Scores before and after this change are not comparable, so score charts show a step at the changeover. The user expects this.
- Once a round is admitted with `checks` in its frozen policy, a validator from before this change cannot decode that round plan. Rolling the validator back after the release therefore needs the user's decision (Task 9 says so).
- Rounds admitted before the upgrade keep their judge image (frozen in the round plan) and their old flat policy. The validator keeps a legacy verification path for them: a review without `categories` is checked with today's flat arithmetic against a policy without `checks` and `category_weights`.
- The judge no longer understands `[visual-v1:…]` tags. A new judge image never sees an old policy, because each round freezes its judge image.
- The judge keeps the signatures of `rubric()`, `samples()`, `ask_checklist()`, `checklist_majority()` and `visual_verdicts(names, audit, majority)`, because the separate repository `factory-horde-website-validation-tool` imports them. Its `--write` option writes the old rubric format and will need a follow-up there (Task 8 reports this; it is not changed here).

### Read in this order

1. This plan: "Background", "Execution and models", "File map", then the tasks in order.
2. `AGENTS.md` and `knowledge/guidelines.coding-and-qa.md` for the repository's rules.
3. `judge/README.md` section "Visual criteria" for how the check runs today.
4. `spec/file-protocol.md` line 90 (evaluation policy) and line 88 (review), which Task 6 rewrites.

### Inputs still needed from the user

| When | What |
|---|---|
| Task 9, before the release | The category weights for the Refinery task file, if any (and later for production) |
| Task 9 | Trigger the release (push to `deploy-validator-refinery`); releases are triggered by the user, not by Claude |
| After both PRs | Merging the Grafana PR; the dashboard syncs from `master` |

### Check before Task 3 (coordinator, read-only)

On the Refinery and production validator hosts (routes in the user's memory notes `refinery-validator-host` and `production-hosts`): `grep -l '"check_weights"' ~/factory-horde/tasks/* ~/factory-horde/tasks/.??* 2>/dev/null` → no output on either host. Subagents do not open SSH sessions; Fable runs this itself.

### Where this plan is least certain

The code in this plan was written without being run. Keep the interfaces, names and acceptance criteria; fix code where a test or type check shows it is wrong. Known weak points:

- `judge/judge.py` `review()` is long and the edits in Task 2 touch its middle. Read it whole (lines 1190 to 1437 at `837f0e8`) before editing.
- The judge test helpers (`policy()`, `VISUAL_TASK`, `RENDERED`, `answers()`, `LAYOUT`, `audit_runner()`, `run_judge()`) in `judge/test_judge.py` are used by name below; read them (around lines 860 to 1000) and adapt.
- `latest_usable_round()` is assumed to return only results of miners with a score for every task; Task 5 restricts category scores to `mean_task_scores` keys in any case.
- The review-mode acceptance test to extend in Task 4 is `validator/tests/test_coordinator.py` around line 334 (`second_outcome` parametrisation); read how it writes `review.json`.

---

## Background

### How scoring works at `837f0e8`

1. `TaskDefinition.policy()` (`validator/src/validator/coordinator.py:120-134`) freezes `EvaluationPolicy` (`validator/src/validator/records.py:105-126`): `requirements` = written requirements followed by `CHECKS[name]` for each listed check, `weights` = one integer per requirement (`weights`, then `check_weights` per check).
2. `round_repository.py:80` publishes that policy as `/input/evaluation.json` for factories and judges.
3. The judge (`judge/judge.py`): `evaluation_policy()` (line 559) reads it; `review()` (line 1190) maps tagged criteria with `visual_criteria()` (line 822), runs the fixed audit and screenshots (`fixed_step()`, line 1110), grades them with `grade_visual()` (line 1130) and `visual_verdicts()` (line 917), lets the agent grade the rest, merges the verdicts and computes `score_requirements()` (line 553). It writes `review.json` (`requirements` with verdicts, `score`) and `report.json` (`score`).
4. The validator accepts the report in `ResultRepository._accept()` (`validator/src/validator/result_repository.py:127-175`) after `ReviewEvidence.matches()` (`records.py:416-431`) recomputed the flat weighted mean.
5. `weighing.mean_task_scores()` averages task scores per miner; `monitoring.py` exports `factory_horde_usable_score{miner_hotkey,factory}`.

### Where `render` is decided today

- Criterion text: `CHECKS` in `coordinator.py:49-50`.
- Defects: `judge/site_audit.py:314-320` (`assets`, `overflow`, `overlap`, `small_text`, `contrast`) with thresholds at lines 29-31 (`SMALL_TEXT_SHARE`, `CONTRAST_NODES`, `CONTRAST_SHARE`) and literals in the `MEASURE` JavaScript (font size `< 12` at line 79, minimum line box `> 2` at line 87, overlap share `0.3` at line 108, overflow `+ 1` at line 142, image size `>= 100` and `>= 22500` at line 127); the viewports are `DESKTOP`, `MOBILE` and `TABLET` at line 24.
- Verdict: `judge/judge.py:931-936` with `DECISIVE_DEFECTS` at line 42; caps for `layout` and `imagery` at lines 928-930; the image presence rule at lines 938-940.

### Score arithmetic after this change

For categories `c` with weight `w_c` (from `category_weights`, default 1) and score `s_c`:

- `s_functional = fsum(w_i × points_i) / sum(w_i)` over the written requirements, `w_i` from `weights` (default 1).
- `s_c` for a check category = `fsum(points_i) / n` over its criteria (each visual category has exactly one, so this is its verdict points).
- `score = fsum(w_c × s_c) / sum(w_c)`, categories in frozen order: `functional`, then each listed check's categories in the check definition's order.

Judge and validator both compute it with `math.fsum` in that order, so the floats are identical.

Worked example with equal weights, 9 written requirements and `visual-v1`: one unmet written requirement gives `s_functional = 8/9`, score `(8/9 + 4) / 5 = 0.9778`; one failed layout question gives `s_layout = 0.5`, score `(1 + 1 + 0.5 + 1 + 1) / 5 = 0.9`.

---

## Execution and models

Fable coordinates: it dispatches each task, reviews each result against the acceptance criteria and keeps the user-facing decisions. Subtasks go to the model named per task.

| Task | Model | Why |
|---|---|---|
| 1. Check definition and audit thresholds | Opus | Given format, multi-file but mechanical |
| 2. Judge category scoring | Fable | Long, stateful `review()` with recovery semantics |
| 3. Validator task file and policy | Opus | Given records and tests |
| 4. Validator review verification and accepted categories | Fable | Exact arithmetic and backward compatibility |
| 5. Category score gauge | Opus | Given code |
| 6. Documentation and protocol | Sonnet | Rewriting given passages |
| 7. Grafana table | Sonnet | Given JSON |
| 8. QA gates, container tests, PRs | Sonnet runs, Fable reviews | Running commands; review needs judgement |
| 9. Release and verification on Refinery | Fable with the user | User gates |

## File map

factory-horde:

- Modify `judge/visual/visual-v1.json`: becomes the complete check definition (categories, criteria texts, render rules, requirements, caps, questions, sample count).
- Modify `judge/site_audit.py`: reads its thresholds from the definition.
- Modify `judge/judge.py`: check loading, policy with `checks`/`category_weights`, category scoring, rule outcomes in `visual.json`, removal of tag handling.
- Modify `judge/test_judge.py`, `judge/test_site_audit.py`, `judge/test_website_judging.py` (only if it uses tags).
- Modify `judge/skills/static-website.md`: no more tags.
- Modify `validator/src/validator/records.py`: `EvaluationPolicy.checks`, `.category_weights`, `CategoryScore`, `ReviewEvidence.categories`, `JudgeReport.categories`, `AcceptedResult.categories`.
- Modify `validator/src/validator/coordinator.py`: `TaskDefinition` without `CHECKS`, `CHECK_TAG`, `check_weights`.
- Modify `validator/src/validator/result_repository.py`: pass and store categories.
- Modify `validator/src/validator/weighing.py`: `mean_category_scores()`.
- Modify `validator/src/validator/monitoring.py`: `RoundView.categories`, gauge `factory_horde_usable_category_score`.
- Modify tests `validator/tests/test_task_file.py`, `test_records.py`, `test_coordinator.py`, `test_monitoring.py`, plus a weighing test file (find the existing one with `grep -l mean_task_scores validator/tests`).
- Create `spec/fixtures/protocol-v1/report-categories.json`; modify `spec/fixtures/protocol-v1/README.md`.
- Modify docs: `AGENTS.md`, `judge/README.md`, `installer/README.md` (server task files), `spec/file-protocol.md`, `validator/README.md` (metrics list).

prometheus-grafana-monitoring:

- Modify `grafana/dashboards/factory-horde/factory-horde-validator.json`: new table panel.
- Modify `README.md`: the FactoryHorde dashboard paragraph.

---

### Task 1: Check definition and audit thresholds in `visual-v1.json`

**Goal:** `judge/visual/visual-v1.json` holds every rule, threshold, viewport, criterion text and question of `visual-v1` in readable form, and `site_audit.py` measures with the thresholds and viewports from that file.

**Files:**
- Modify: `judge/visual/visual-v1.json`
- Modify: `judge/site_audit.py:20-160, 305-345`
- Modify: `judge/judge.py` (only `rubric()` and `samples()` at lines 839-848, so existing callers keep working)
- Test: `judge/test_site_audit.py`, `judge/test_judge.py`

**Acceptance Criteria:**
- [ ] `visual-v1.json` has `check`, `samples`, `viewports` and an ordered `categories` list `render`, `layout`, `finish`, `imagery`; each has `name`, `criterion`, `decided_by` (`audit` or `checklist`); `render` has rules `R1`–`R5`; `layout` has cap `C1`; `imagery` has requirement `P1` and cap `C2`; checklist categories keep the existing questions `L1`–`L4`, `F1`–`F4`, `I1`–`I4` unchanged.
- [ ] `site_audit.py` contains no numeric literal that decides a render rule, `P1` or a viewport: small text, contrast, overflow tolerance, overlap share, minimum line box, image size and the three viewport sizes all come from the definition. Limits are keyed by rule id (`LIMITS.R4.max_share`), so two rules can use the same limit name. Literals that only bound the audit's work (at most 1000 lines, 200 probes) or feed fields no rule reads (`distorted`) stay.
- [ ] A test asserts that every width a rule, requirement or cap statement names ("At 1280 and 390 pixels wide") is the width of a viewport in the definition.
- [ ] The audit summary format is unchanged (same keys, same `defects` names).
- [ ] A test asserts that every `finding` of a render rule is a defect name the audit can report and vice versa.
- [ ] `rubric()` still returns `{category: [questions]}` for the checklist categories and `samples()` returns 5.

**Verify:** `uv run --frozen --project validator pytest judge/test_judge.py judge/test_site_audit.py -q` → passes (browser tests in `test_site_audit.py` skip without `FH_RUNNER_BROWSER_IMAGE`; Task 8 runs them).

**Steps:**

- [ ] **Step 1: Write the definition.** Replace `judge/visual/visual-v1.json` with the structure below. Copy the twelve `questions` objects verbatim from the current file (`criteria.layout`, `criteria.finish`, `criteria.imagery`), keeping ids and wording.

```json
{
  "check": "visual-v1",
  "samples": 5,
  "viewports": {"desktop": [1280, 800], "tablet": [768, 1024], "mobile": [390, 844]},
  "verdicts": {
    "audit": "met when every rule holds; unmet when more than one rule fails and at least one failing rule is decisive; partial otherwise",
    "checklist": "unmet when a requirement fails; otherwise met when every question holds, partial when at least half hold and unmet when fewer do; a triggered cap lowers met to partial",
    "not_rendered": "every category is unmet when no site renders, the page is blank or the audit exceeds its time bound"
  },
  "categories": [
    {
      "name": "render",
      "criterion": "The site renders without failed assets, horizontal overflow, overlapping text, illegibly small text or low-contrast text at desktop and mobile widths.",
      "decided_by": "audit",
      "rules": [
        {
          "id": "R1",
          "finding": "assets",
          "decisive": true,
          "statement": "Every request the page makes while loading succeeds. A missing /favicon.ico is ignored.",
          "limits": {}
        },
        {
          "id": "R2",
          "finding": "overflow",
          "decisive": true,
          "statement": "At 1280, 768 and 390 pixels wide the page is at most 1 pixel wider than the viewport.",
          "limits": {"tolerance_px": 1}
        },
        {
          "id": "R3",
          "finding": "overlap",
          "decisive": false,
          "statement": "At 1280 and 390 pixels wide no two painted lines of text of different elements overlap by 30% or more of the smaller line's area. Lines of 2 pixels or less in width or height, text in fixed or sticky layers, text faded out or clipped by an ancestor and text under an opaque cover are ignored.",
          "limits": {"min_overlap_share": 0.3, "min_box_px": 2}
        },
        {
          "id": "R4",
          "finding": "small_text",
          "decisive": false,
          "statement": "At 1280 and 390 pixels wide at most 20% of the text's characters are smaller than 12 pixels.",
          "limits": {"min_font_px": 12, "max_share": 0.2}
        },
        {
          "id": "R5",
          "finding": "contrast",
          "decisive": false,
          "statement": "At 1280 and 390 pixels wide, axe-core's colour-contrast rule does not fail on 3 or more elements that are also at least 5% of the page's text elements.",
          "limits": {"min_elements": 3, "min_share": 0.05}
        }
      ]
    },
    {
      "name": "layout",
      "criterion": "The page has a clear visual hierarchy and an orderly layout on desktop and mobile.",
      "decided_by": "checklist",
      "requires": [],
      "caps": [
        {
          "id": "C1",
          "finding": "mobile_overflow",
          "statement": "When the page is wider than the viewport at 390 pixels wide, layout is at most partial."
        }
      ],
      "questions": ["L1 to L4 from the current file, verbatim"]
    },
    {
      "name": "finish",
      "criterion": "Colour, typography and component styling are coherent and look finished.",
      "decided_by": "checklist",
      "requires": [],
      "caps": [],
      "questions": ["F1 to F4 from the current file, verbatim"]
    },
    {
      "name": "imagery",
      "criterion": "The page shows imagery that fits the brief and is well integrated.",
      "decided_by": "checklist",
      "requires": [
        {
          "id": "P1",
          "finding": "image_present",
          "statement": "At 1280 or 390 pixels wide the page shows at least one loaded img, inline svg, canvas or video, or an element with a CSS background image, that is at least 100 by 100 pixels and 22,500 square pixels. Otherwise imagery is unmet.",
          "limits": {"min_side_px": 100, "min_area_px": 22500}
        }
      ],
      "caps": [
        {
          "id": "C2",
          "finding": "broken_image",
          "statement": "When a visible image failed to load, imagery is at most partial."
        }
      ],
      "questions": ["I1 to I4 from the current file, verbatim"]
    }
  ]
}
```

(The `"questions": ["… verbatim"]` lines are placeholders for the copy, not literal content.)

- [ ] **Step 2: Write the failing tests** in `judge/test_site_audit.py` (no browser needed):

```python
from . import judge, site_audit


def test_render_rules_name_exactly_the_audit_findings() -> None:
    render = next(c for c in judge.check_categories("visual-v1") if c["name"] == "render")
    assert {rule["finding"] for rule in render["rules"]} == set(site_audit.AUDIT_FINDINGS)


def test_audit_thresholds_and_viewports_come_from_the_definition() -> None:
    assert site_audit.LIMITS == {
        "R2": {"tolerance_px": 1},
        "R3": {"min_overlap_share": 0.3, "min_box_px": 2},
        "R4": {"min_font_px": 12, "max_share": 0.2},
        "R5": {"min_elements": 3, "min_share": 0.05},
        "P1": {"min_side_px": 100, "min_area_px": 22500},
    }
    assert "const LIMITS = " in site_audit.measure_script()
    assert (site_audit.DESKTOP, site_audit.TABLET, site_audit.MOBILE) == ((1280, 800), (768, 1024), (390, 844))


def test_statements_name_only_the_definition_viewports() -> None:
    definition = judge.check_definition("visual-v1")
    widths = {str(size[0]) for size in cast(dict[str, list[int]], definition["viewports"]).values()}
    for category in judge.check_categories("visual-v1"):
        items = [*category.get("rules", []), *category.get("requires", []), *category.get("caps", [])]
        for item in cast(list[dict[str, object]], items):
            for phrase in re.findall(r"[Aa]t ([0-9, andor]+) pixels wide", cast(str, item["statement"])):
                assert set(re.findall(r"[0-9]+", phrase)) <= widths, item["id"]
```

(Add the `re` and `cast` imports. Every statement that names a width must use the form "at … pixels wide" so this test sees it; C1's statement does.)

and in `judge/test_judge.py`:

```python
def test_packaged_definition_keeps_the_rubric_interface() -> None:
    assert judge.samples() == 5
    assert list(judge.rubric()) == ["layout", "finish", "imagery"]
    assert [q["id"] for q in judge.rubric()["layout"]] == ["L1", "L2", "L3", "L4"]
```

Run `uv run --frozen --project validator pytest judge/test_site_audit.py judge/test_judge.py -q -k "definition or thresholds or render_rules"` → fails (`check_definition`, `check_categories`, `AUDIT_FINDINGS`, `LIMITS`, `measure_script` missing).

- [ ] **Step 3: Loader in `judge/judge.py`.** Replace `rubric()` and `samples()` (lines 839-848) and add the loader next to them:

```python
# The judge's checks and their packaged definitions; the validator only passes their names on.
CHECK_FILES = {"visual-v1": VISUAL / "visual-v1.json"}


def check_definition(name: str) -> dict[str, object]:
    """The packaged definition of one check.

    Raises:
        ReviewError: The check is unknown.
    """
    path = CHECK_FILES.get(name)
    if path is None:
        raise ReviewError(f"Unknown check: {name}")
    return cast(dict[str, object], json.loads(path.read_text()))


def check_categories(name: str) -> list[dict[str, object]]:
    """The categories of one check in their scoring order."""
    return cast(list[dict[str, object]], check_definition(name)["categories"])


def rubric() -> dict[str, list[dict[str, str]]]:
    """The packaged checklist questions by category."""
    return {
        cast(str, c["name"]): cast(list[dict[str, str]], c["questions"])
        for c in check_categories(ROUTINE)
        if c["decided_by"] == "checklist"
    }


def samples() -> int:
    """How many independent checklist samples decide each question."""
    return cast(int, check_definition(ROUTINE)["samples"])
```

`CHECKLISTS` (line 39) stays for now; Task 2 removes it.

- [ ] **Step 4: Thresholds and viewports in `judge/site_audit.py`.** Remove `SMALL_TEXT_SHARE`, `CONTRAST_NODES` and `CONTRAST_SHARE` (lines 27-31) and the literal `DESKTOP, MOBILE, TABLET = …` (line 24), and add:

```python
DEFINITION = json.loads((Path(__file__).with_name("visual") / f"{ROUTINE}.json").read_text())
# The defect names this audit reports; render's rules in the definition name exactly these.
AUDIT_FINDINGS = ("assets", "overflow", "overlap", "small_text", "contrast")
DESKTOP, TABLET, MOBILE = (
    cast(tuple[int, int], tuple(DEFINITION["viewports"][name])) for name in ("desktop", "tablet", "mobile")
)


def load_limits() -> dict[str, dict[str, float]]:
    """The limits of render's rules and imagery's requirement from the packaged definition, by their id."""
    return {
        item["id"]: item["limits"]
        for category in DEFINITION["categories"]
        for item in [*category.get("rules", []), *category.get("requires", [])]
        if item.get("limits")
    }


LIMITS = load_limits()


def measure_script() -> str:
    """The measuring script with the definition's limits bound as a constant."""
    return MEASURE.replace("(() => {", "(() => {\n  const LIMITS = " + json.dumps(LIMITS, sort_keys=True) + ";", 1)
```

In the `MEASURE` string replace the literals: `< 12` (line 79) with `< LIMITS.R4.min_font_px`; both `> 2` of the line box (line 87) with `> LIMITS.R3.min_box_px`; `0.3 *` (line 108) with `LIMITS.R3.min_overlap_share *`; `window.innerWidth + 1` (line 142) with `window.innerWidth + LIMITS.R2.tolerance_px`; in `large` (line 127) `r.width >= 100 && r.height >= 100 && r.width * r.height >= 22500` with `r.width >= LIMITS.P1.min_side_px && r.height >= LIMITS.P1.min_side_px && r.width * r.height >= LIMITS.P1.min_area_px`. Call `run(measure_script())` instead of `run(MEASURE)` (line 293). In the defect computation (lines 314-320) use `LIMITS["R4"]["max_share"]`, `LIMITS["R5"]["min_elements"]` and `LIMITS["R5"]["min_share"]`. The view labels `"1280"`, `"390"` and `"768"` (line 287) are keys of the unchanged summary format: derive them as `str(size[0])` from the three viewports instead of repeating the numbers, and keep the places that pick the desktop and mobile views by label consistent with that. Build the dictionary with the keys of `AUDIT_FINDINGS` in that order. In the image (`/usr/local/bin/site-audit`), `Path(__file__).with_name("visual")` is `/usr/local/bin/visual`, which `judge/Dockerfile:25` already populates.

- [ ] **Step 5: Run the tests** of Step 2 and the whole judge suite: `uv run --frozen --project validator pytest judge -q` → passes. Then `uv run --project validator ruff check judge && uv run --project validator ruff format --check judge && uv run --project validator basedpyright judge` from the repository root → clean.

- [ ] **Step 6: Commit**

```bash
git add judge/visual/visual-v1.json judge/site_audit.py judge/judge.py judge/test_site_audit.py judge/test_judge.py
git commit -m "Define every visual-v1 rule and threshold in its JSON"
```

---

### Task 2: Judge scores categories

**Goal:** The judge reads `checks` and `category_weights` from `evaluation.json`, adds each check's criteria from its definition, scores every category, writes the categories into `review.json`, `report.json` and its log, records each rule's outcome in `visual.json`, and no longer handles `[visual-v1:…]` tags.

**Files:**
- Modify: `judge/judge.py` (constants at lines 36-70, `score_requirements` at 553, `evaluation_policy` at 559-598, `visual_criteria` at 822-836, `checklist_schema`/`ask_checklist` at 850-911 where they use `CHECKLISTS`, `visual_verdicts` at 917-950, `grade_visual` at 1130-1187, `review` at 1190-1437, `evaluate_locked` at 1440-1489)
- Modify: `judge/skills/static-website.md:11`
- Test: `judge/test_judge.py`, `judge/test_website_judging.py` (only where it writes tagged policies)

**Acceptance Criteria:**
- [ ] `evaluation.json` with `requirements`, optional `weights`, optional `checks` and optional `category_weights` is accepted; an unknown check, a repeated check, a category weight key that names no category, a weight outside 1–1000 and two checks with the same category name each make the evaluation unavailable with a message naming the value.
- [ ] Criteria are numbered: written requirements 1..n, then each check's categories in definition order. The agent is shown only 1..n.
- [ ] `review.json` gains `categories`: a list of `{name, check, weight, requirements, score}` in that order; `score` equals the weighted category mean.
- [ ] `report.json` gains `categories`: `{name: score}` for a successful review; it has no `categories` key for fixture scores and failures.
- [ ] The `judge_reviewed` log event carries `categories`.
- [ ] `visual.json` gains `outcomes`: `{R1: true, …, C1: true, C2: true, P1: true}` (true = the rule holds, the cap is not triggered, the requirement is met), and reasons name the ids, e.g. `visual-v1 audit: R2, R4 fail (overflow, small_text)`.
- [ ] An audit summary with a defect that no render rule names makes the evaluation unavailable.
- [ ] `VISUAL_TAG`, `visual_criteria`, `ROUTINE_FINISH`, `DECISIVE_DEFECTS` and `CHECKLISTS` are gone; `score_requirements` is replaced by the category functions.
- [ ] A task with no checks scores exactly as before (one `functional` category).

**Verify:** `uv run --frozen --project validator pytest judge -q` → passes; `uv run --project validator basedpyright judge` → 0 errors.

**Steps:**

- [ ] **Step 1: Write the failing tests** in `judge/test_judge.py`. Read the helpers first: `policy(input_dir, requirements, **extra)` writes `evaluation.json`; extend it to pass `checks` and `category_weights` through `**extra` if it does not already. Replace every `VISUAL_TASK` that lists tagged criteria with written requirements plus `checks=["visual-v1"]`. New tests:

```python
def test_categories_score_the_weighted_mean(directories: Directories) -> None:
    policy(directories[0], ["Shows hours", "Shows address"], checks=["visual-v1"], category_weights={"functional": 3})
    model = FakeModel(
        answers(LAYOUT[1]), answers(LAYOUT[1]), answers(LAYOUT[1]), answers(), answers(),
        decision(),
        decision("finish", requirements=[assessed(1, "met"), assessed(2, "unmet")]),
    )
    assert run_judge(directories, model, audit_runner(directories, RENDERED)) == 0
    review = load(directories[2] / "review.json")
    categories = cast(list[dict[str, object]], review["categories"])
    assert [(c["name"], c["check"], c["weight"], c["requirements"], c["score"]) for c in categories] == [
        ("functional", None, 3, [1, 2], 0.5),
        ("render", "visual-v1", 1, [3], 1.0),
        ("layout", "visual-v1", 1, [4], 0.5),
        ("finish", "visual-v1", 1, [5], 1.0),
        ("imagery", "visual-v1", 1, [6], 1.0),
    ]
    assert review["score"] == (3 * 0.5 + 1 + 0.5 + 1 + 1) / 7
    report = load(directories[2] / "report.json")
    assert report["categories"] == {"functional": 0.5, "render": 1.0, "layout": 0.5, "finish": 1.0, "imagery": 1.0}
    assert report["score"] == review["score"]


def test_task_without_checks_scores_one_functional_category(directories: Directories) -> None:
    policy(directories[0], ["Add", "Remove"], weights=[3, 1])
    model = FakeModel(decision(), decision("finish", requirements=[assessed(1, "met"), assessed(2, "unmet")]))
    assert run_judge(directories, model, FakeRunner.default(directories)) == 0
    report = load(directories[2] / "report.json")
    assert report["score"] == 0.75 and report["categories"] == {"functional": 0.75}


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"checks": ["visual-v2"]}, "Unknown check: visual-v2"),
        ({"checks": ["visual-v1", "visual-v1"]}, "Repeated check"),
        ({"checks": ["visual-v1"], "category_weights": {"imagry": 2}}, "Unknown category in category_weights: imagry"),
        ({"category_weights": {"layout": 2}}, "Unknown category in category_weights: layout"),
        ({"checks": ["visual-v1"], "category_weights": {"render": 0}}, "Invalid category weight"),
    ],
)
def test_invalid_checks_or_category_weights_make_the_review_unavailable(
    directories: Directories, extra: dict[str, object], message: str
) -> None:
    policy(directories[0], ["Add"], **extra)
    run_judge(directories, FakeModel(), FakeRunner.default(directories))
    assert message in cast(str, load(directories[2] / "report.json")["failure"])


def test_rule_outcomes_and_reasons_name_the_definition_ids() -> None:
    audit = {**RENDERED, "defects": ["overflow", "small_text"], "overflow": {"1280": False, "390": True, "768": False}}
    majority = {key: True for key in ("L1", "L2", "L3", "L4", "F1", "F2", "F3", "F4", "I1", "I2", "I3", "I4")}
    verdicts = judge.visual_verdicts(["render", "layout", "finish", "imagery"], audit, majority)
    assert verdicts["render"] == ("unmet", "visual-v1 audit: R2, R4 fail (overflow, small_text)")
    assert verdicts["layout"] == ("partial", "visual-v1 checklist: 4 of 4 hold; capped by C1")
    outcomes = judge.visual_outcomes(audit)
    assert outcomes["R2"] is False and outcomes["R1"] is True and outcomes["C1"] is False and outcomes["P1"] is True


def test_an_audit_finding_without_a_rule_makes_the_review_unavailable() -> None:
    with pytest.raises(judge.ReviewError, match="unknown finding"):
        judge.visual_outcomes({**RENDERED, "defects": ["flicker"]})
```

Names such as `assessed()` and `FakeRunner.default()` stand for whatever the file uses today to build a finish requirement and a runner for a plain review; use those. Update the existing visual tests (`test_tagged_criteria_are_graded_by_the_fixed_routine`, `test_majority_of_samples_decides_a_question`, `test_site_that_does_not_render_is_unmet_without_checklist`, `test_agent_cannot_grade_a_tagged_criterion`, `test_untagged_tasks_run_without_the_routine`, `test_weights_follow_the_frozen_order_of_merged_verdicts`, `test_visual_tags_select_packaged_criteria`, `test_verdict_rules_combine_script_findings_and_majorities`, `test_visual_reasons_name_questions_and_findings_only`) to the new input form and reasons. Delete the tests of behaviour that no longer exists: tasks with only tagged criteria (the controller's own finish) and tag parsing. Run them → they fail.

- [ ] **Step 2: Policy.** Replace `evaluation_policy()` with:

```python
FUNCTIONAL = "functional"
NAME = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")


@dataclass(frozen=True)
class Category:
    """One scored category: the written requirements, or one criterion of a check."""

    name: str
    check: str | None
    weight: int
    ids: tuple[int, ...]


@dataclass(frozen=True)
class Policy:
    """The frozen evaluation input with every criterion the judge grades, in scoring order."""

    mode: str
    criteria: tuple[str, ...]
    model: str
    weights: tuple[int, ...] | None
    checks: tuple[str, ...]
    categories: tuple[Category, ...]

    @property
    def written(self) -> tuple[int, ...]:
        """The ids of the task's own requirements, which the agent grades."""
        return self.categories[0].ids


def valid_weight(value: object) -> bool:
    return type(value) is int and 1 <= value <= 1000


def evaluation_policy(input_dir: Path, specification: bytes) -> Policy:
    """Read the frozen policy and add the criteria of each check it lists.

    An older validator supplies one whole-task criterion.

    Raises:
        ReviewError: The policy is invalid, names an unknown check or weighs an unknown category.
    """
    try:
        policy = read_object(input_dir / "evaluation.json")
    except FileNotFoundError:
        requirement = specification.decode().strip()
        if not requirement:
            raise ReviewError("No criterion in the legacy specification") from None
        return Policy("review", (requirement,), MODEL, None, (), (Category(FUNCTIONAL, None, 1, (1,)),))
    mode, items = policy.get("mode"), policy.get("requirements")
    if (
        type(policy.get("protocol_version")) is not int
        or policy["protocol_version"] != 1
        or mode not in ("review", "fixture")
    ):
        raise ReviewError("Invalid evaluation policy version or mode")
    if not isinstance(items, list) or not items:
        raise ReviewError("No frozen criteria")
    criteria: list[str] = []
    for item in cast(list[object], items):
        if not isinstance(item, str) or not item.strip() or item != item.strip() or item in criteria:
            raise ReviewError("Invalid or repeated frozen criterion")
        criteria.append(item)
    model = policy.get("model", MODEL)
    if not isinstance(model, str) or MODEL_NAME.fullmatch(model) is None:
        raise ReviewError("Invalid frozen judging model")
    weights = policy.get("weights")
    if weights is not None and (
        not isinstance(weights, list)
        or len(cast(list[object], weights)) != len(criteria)
        or not all(valid_weight(w) for w in cast(list[object], weights))
    ):
        raise ReviewError("Invalid frozen weights")
    checks = policy.get("checks", [])
    if not isinstance(checks, list) or any(not isinstance(c, str) for c in cast(list[object], checks)):
        raise ReviewError("Invalid frozen checks")
    if len(set(cast(list[str], checks))) != len(cast(list[str], checks)):
        raise ReviewError("Repeated check")
    chosen = policy.get("category_weights", {})
    if not isinstance(chosen, dict) or not all(
        isinstance(k, str) and valid_weight(v) for k, v in cast(dict[object, object], chosen).items()
    ):
        raise ReviewError("Invalid category weight")
    chosen = cast(dict[str, int], chosen)
    written = len(criteria)
    categories = [Category(FUNCTIONAL, None, chosen.get(FUNCTIONAL, 1), tuple(range(1, written + 1)))]
    for check in cast(list[str], checks):
        for item in check_categories(check):  # raises for an unknown check
            name = cast(str, item["name"])
            if any(c.name == name for c in categories):
                raise ReviewError(f"Category {name} of {check} is already scored")
            criteria.append(cast(str, item["criterion"]))
            categories.append(Category(name, check, chosen.get(name, 1), (len(criteria),)))
    unknown = sorted(set(chosen) - {c.name for c in categories})
    if unknown:
        raise ReviewError(f"Unknown category in category_weights: {', '.join(unknown)}")
    return Policy(
        cast(str, mode),
        tuple(criteria),
        model,
        tuple(cast(list[int], weights)) if weights is not None else None,
        tuple(cast(list[str], checks)),
        tuple(categories),
    )
```

- [ ] **Step 3: Scoring.** Replace `score_requirements()` with:

```python
def category_scores(requirements: Sequence[Requirement], policy: Policy) -> list[float]:
    """Score each category: the written requirements by their weights, a check's criteria by their plain mean."""
    verdicts = {item.id: VERDICT_POINTS[item.verdict] for item in requirements}
    scores: list[float] = []
    for category in policy.categories:
        used = (policy.weights if category.check is None else None) or (1,) * len(category.ids)
        scores.append(math.fsum(w * verdicts[i] for w, i in zip(used, category.ids, strict=True)) / sum(used))
    return scores


def overall_score(policy: Policy, scores: Sequence[float]) -> float:
    """Average the category scores by their weights; the model never supplies a number itself."""
    weights = [category.weight for category in policy.categories]
    return math.fsum(w * s for w, s in zip(weights, scores, strict=True)) / sum(weights)


def category_records(policy: Policy, scores: Sequence[float]) -> list[dict[str, object]]:
    """The categories as `review.json` records them."""
    return [
        {"name": c.name, "check": c.check, "weight": c.weight, "requirements": list(c.ids), "score": s}
        for c, s in zip(policy.categories, scores, strict=True)
    ]
```

- [ ] **Step 4: Visual verdicts from the definition.** Delete `CHECKLISTS`, `DECISIVE_DEFECTS`, `VISUAL_TAG`, `ROUTINE_FINISH` and `visual_criteria()`. In `checklist_schema`/`ask_checklist`, iterate `rubric()` instead of `CHECKLISTS`. Replace `visual_verdicts()` with:

```python
# What the definition's requirements and caps refer to in the audit summary.
FINDINGS: dict[str, Callable[[Mapping[str, object]], bool]] = {
    "mobile_overflow": lambda audit: cast(dict[str, bool], audit["overflow"])["390"],
    "broken_image": lambda audit: bool(cast(dict[str, object], audit["imagery"])["broken"]),
    "image_present": lambda audit: cast(dict[str, object], audit["imagery"])["present"] is True,
}


def visual_outcomes(audit: Mapping[str, object]) -> dict[str, bool]:
    """Whether each rule holds, each requirement is met and each cap is not triggered, by definition id.

    Raises:
        ReviewError: The audit reported a finding that no rule names.
    """
    if audit.get("rendered") is not True:
        return {}
    defects = set(cast(list[str], audit["defects"]))
    outcomes: dict[str, bool] = {}
    named: set[str] = set()
    for category in check_categories(ROUTINE):
        for rule in cast(list[dict[str, object]], category.get("rules", [])):
            named.add(cast(str, rule["finding"]))
            outcomes[cast(str, rule["id"])] = rule["finding"] not in defects
        for item in cast(list[dict[str, object]], category.get("requires", [])):
            outcomes[cast(str, item["id"])] = FINDINGS[cast(str, item["finding"])](audit)
        for cap in cast(list[dict[str, object]], category.get("caps", [])):
            outcomes[cast(str, cap["id"])] = not FINDINGS[cast(str, cap["finding"])](audit)
    if defects - named:
        raise ReviewError(f"Visual audit reported an unknown finding: {', '.join(sorted(defects - named))}")
    return outcomes


def visual_verdicts(
    names: Sequence[str], audit: Mapping[str, object], majority: Mapping[str, bool]
) -> dict[str, tuple[Verdict, str]]:
    """Apply the definition's rules to the audit's findings and the checklist majorities."""
    if audit.get("rendered") is not True:
        why = "the audit exceeded its time bound" if audit.get("timed_out") else "no site rendered"
        return {name: ("unmet", f"{ROUTINE}: {why}") for name in names}
    outcomes = visual_outcomes(audit)
    verdicts: dict[str, tuple[Verdict, str]] = {}
    for category in check_categories(ROUTINE):
        name = cast(str, category["name"])
        if name not in names:
            continue
        if category["decided_by"] == "audit":
            rules = cast(list[dict[str, object]], category["rules"])
            failed = [r for r in rules if not outcomes[cast(str, r["id"])]]
            decisive = len(failed) > 1 and any(r["decisive"] for r in failed)
            verdict: Verdict = "met" if not failed else "unmet" if decisive else "partial"
            found = (
                "every rule holds"
                if not failed
                else f"{', '.join(cast(str, r['id']) for r in failed)} fail "
                f"({', '.join(cast(str, r['finding']) for r in failed)})"
            )
            verdicts[name] = (verdict, f"{ROUTINE} audit: {found}")
            continue
        missing = [cast(str, r["id"]) for r in cast(list[dict[str, object]], category["requires"]) if not outcomes[cast(str, r["id"])]]
        if missing:
            verdicts[name] = ("unmet", f"{ROUTINE} audit: {', '.join(missing)} not met")
            continue
        # The same source ask_checklist() asks from, so a caller that swaps rubric() gets matching verdicts.
        ids = [question["id"] for question in rubric()[name]]
        failed_ids = [key for key in ids if not majority[key]]
        yes = len(ids) - len(failed_ids)
        verdict = "met" if not failed_ids else "partial" if 2 * yes >= len(ids) else "unmet"
        reason = f"{ROUTINE} checklist: {yes} of {len(ids)} hold" + (f"; not {', '.join(failed_ids)}" if failed_ids else "")
        caps = [cast(str, c["id"]) for c in cast(list[dict[str, object]], category["caps"]) if not outcomes[cast(str, c["id"])]]
        if verdict == "met" and caps:
            verdict, reason = "partial", f"{reason}; capped by {', '.join(caps)}"
        verdicts[name] = (verdict, reason)
    return verdicts
```

The signature of `visual_verdicts` stays as it is because `factory-horde-website-validation-tool` calls it. That tool also replaces `judge.rubric` with candidate questions while measuring, so `ask_checklist()` and `visual_verdicts()` must both take the questions from `rubric()`, never directly from the definition.

- [ ] **Step 5: `grade_visual()`** keeps its flow. Add `"outcomes": visual_outcomes(audit)` to the `graded` record, next to `"verdicts"`.

- [ ] **Step 6: `review()`.** Change the signature to `review(specification, inventory, policy, review_path, identity, call, sandbox=RUNNER) -> tuple[float, dict[str, float]]` and use `policy.model`. Inside:
  - Replace `tagged = visual_criteria(criteria)` with `checked = {i: c.name for c in policy.categories if c.check == ROUTINE for i in c.ids}` (only `visual-v1` exists; a later check adds its own routine). Replace `agent_ids = …` with `agent_ids = list(policy.written) if checked else None`. Replace `criteria` with `policy.criteria` throughout.
  - Replace `tagged` with `checked` in the loop. Delete the `if not agent_ids: fixed = ROUTINE_FINISH` branch: the validator never freezes a task with checks and no written requirements, and `evaluation_policy` refuses an empty `requirements` list.
  - `VISUAL_NOTE` becomes: `"Criteria of the task's visual-v1 check are graded by a fixed routine before you start and are absent from criteria.json: never assess appearance for them. Its audit command and screenshots appear as your first steps; you may cite them for your own criteria, but the audit's server has stopped, so start your own to exercise the site.\n"`.
  - When merging visual verdicts at the finish, iterate `checked.items()` instead of `tagged.items()`.
  - Write `review.json` with `"score": overall_score(policy, scores)` and `"categories": category_records(policy, scores)`, where `scores = category_scores(items, policy)`.
  - In the final consistency check after the loop, recompute `items`, `scores` and `score` the same way and also require `evidence.get("categories") == category_records(policy, scores)`.
  - Print `{"event": "judge_reviewed", "model": …, "requirements": len(items), "score": score, "categories": {c.name: s for c, s in zip(policy.categories, scores)}}`.
  - Return `(score, {c.name: s for c, s in zip(policy.categories, scores, strict=True)})`.

- [ ] **Step 7: `evaluate_locked()`.** Use `policy = evaluation_policy(input_dir, specification)`; in fixture mode keep the random score and `categories = None`; otherwise `score, categories = review(specification, checked, policy, report_dir / "review.json", identity, call, sandbox)`. Publish the report as `{**identity, "checked_files": checked, "score": score, "failure": failure}` plus `"categories": categories` only when `categories is not None`. Check that `report_exit_code()` (line 359) accepts the extra key.

- [ ] **Step 8: Skill text.** In `judge/skills/static-website.md:11` replace "When the task has requirements tagged `[visual-v1:…]`" with "When the task lists the `visual-v1` check" and keep the rest of the sentence accurate (its criteria are absent from your criteria).

- [ ] **Step 9: Run** `uv run --frozen --project validator pytest judge -q` → passes; `uv run --project validator ruff check judge && uv run --project validator ruff format --check judge && uv run --project validator basedpyright judge` → clean. `grep -n "visual_criteria\|VISUAL_TAG\|ROUTINE_FINISH\|CHECKLISTS\|DECISIVE_DEFECTS\|score_requirements\|\[visual-v1:" judge/*.py judge/skills/*.md` → only test strings that assert absence, if any.

- [ ] **Step 10: Commit**

```bash
git add judge
git commit -m "Score the judge's categories from the checks a task lists"
```

---

### Task 3: Validator freezes checks and category weights as written

**Goal:** The task file and the frozen policy carry `checks` and `category_weights` as the operator wrote them; the validator no longer appends any check's criteria.

**Files:**
- Modify: `validator/src/validator/records.py:44-50` (types), `:105-126` (`EvaluationPolicy`)
- Modify: `validator/src/validator/coordinator.py:44-56` (remove `CHECKS`, `CHECK_TAG`), `:94-134` (`TaskDefinition`)
- Test: `validator/tests/test_task_file.py:12, 250-320`, `validator/tests/test_records.py:336-354`

**Acceptance Criteria:**
- [ ] `EvaluationPolicy` has optional `checks` (non-empty, distinct names) and `category_weights` (name to `Weight`), both left out of the JSON when absent, so stored round plans and `evaluation.json` of older rounds re-serialise byte-identically.
- [ ] `TaskDefinition` accepts `checks` and `category_weights`, rejects `check_weights`, a malformed name, a repeated check, an empty `checks` list, `checks` without written requirements, and `category_weights` naming anything but `functional` when the task lists no checks.
- [ ] The frozen policy's `requirements` are exactly the written requirements (or the specification when there are none); `weights` are exactly the task's `weights`.
- [ ] `CHECKS` and `CHECK_TAG` no longer exist anywhere in `validator/`.

**Verify:** `cd validator && uv run pytest tests/test_task_file.py tests/test_records.py -q` → passes.

**Steps:**

- [ ] **Step 1: Write the failing tests.** In `validator/tests/test_task_file.py` drop the `CHECKS` import and replace the tests at lines 258-320 with:

```python
def test_checks_and_category_weights_are_frozen_as_written(tmp_path: Path) -> None:
    task = {
        "specification": "bakery",
        "requirements": ["a", "b"],
        "weights": [3, 2],
        "checks": ["visual-v1"],
        "category_weights": {"functional": 4, "imagery": 2},
    }
    evaluation = _admit(tmp_path, task).tasks[0].evaluation
    assert evaluation.requirements == ("a", "b")
    assert evaluation.weights == (3, 2)
    assert evaluation.checks == ("visual-v1",)
    assert evaluation.category_weights == {"functional": 4, "imagery": 2}


def test_a_task_without_checks_freezes_no_check_fields(tmp_path: Path) -> None:
    dumped = _admit(tmp_path, {"specification": "cli", "requirements": ["a"]}).tasks[0].evaluation.model_dump(mode="json")
    assert "checks" not in dumped and "category_weights" not in dumped


@pytest.mark.parametrize(
    "task",
    [
        {"specification": "ok", "requirements": ["a"], "checks": ["visual-v1", "visual-v1"]},
        {"specification": "ok", "requirements": ["a"], "checks": []},
        {"specification": "ok", "requirements": ["a"], "checks": "visual-v1"},
        {"specification": "ok", "requirements": ["a"], "checks": ["Visual_v1"]},
        {"specification": "ok", "requirements": ["a"], "checks": ["visual-v1"], "check_weights": {"visual-v1": 2}},
        {"specification": "ok", "requirements": ["a"], "checks": ["visual-v1"], "category_weights": {"render": 0}},
        {"specification": "ok", "requirements": ["a"], "checks": ["visual-v1"], "category_weights": {"render": 1001}},
        {"specification": "ok", "requirements": ["a"], "checks": ["visual-v1"], "category_weights": {"Render": 2}},
        {"specification": "ok", "requirements": ["a"], "category_weights": {"layout": 2}},
        {"specification": "ok", "requirements": ["a"], "checks": ["visual-v1"], "weights": [1, 1]},
        {"specification": "ok", "checks": ["visual-v1"]},
    ],
)
def test_invalid_checks_block_admission(tmp_path: Path, task: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        _admit(tmp_path, task)
```

In `validator/tests/test_records.py` extend `test_weighted_policy_and_review_arithmetic` with:

```python
    staged = EvaluationPolicy(
        mode="review", requirements=("Add",), checks=("visual-v1",), category_weights={"functional": 2}
    )
    assert staged.model_dump(mode="json")["checks"] == ["visual-v1"]
    for bad in ({"checks": ()}, {"checks": ("a", "a")}, {"category_weights": {"x": 0}}, {"checks": ("A",)}):
        with pytest.raises(ValidationError):
            EvaluationPolicy(mode="review", requirements=("Add",), **bad)
```

Run → fails.

- [ ] **Step 2: Types and policy in `records.py`.** Next to `Criterion` and `Score`:

```python
# Check and category names: lowercase words joined by hyphens, such as visual-v1 or functional.
type Name = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")]
```

In `EvaluationPolicy` after `weights`:

```python
    # The judge's checks, in order; the judge adds their criteria and categories. Absent in older rounds.
    checks: Annotated[tuple[Name, ...], Field(min_length=1)] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    # Weight of each category in the score; categories it does not name weigh 1. Absent in older rounds.
    category_weights: dict[Name, Weight] | None = Field(default=None, exclude_if=lambda v: v is None)
```

and in `_weights_match` (rename to `_consistent`) add `if self.checks is not None and len(set(self.checks)) != len(self.checks): raise ValueError("Evaluation checks must be distinct")`.

- [ ] **Step 3: `TaskDefinition` in `coordinator.py`.** Delete `CHECKS` and `CHECK_TAG` (lines 44-56) and the `re` import if unused. Then:

```python
class TaskDefinition(Record):
    """Operator task data read once before admission intent is persisted."""

    specification: Annotated[str, Field(min_length=1, max_length=200_000)]
    requirements: tuple[Criterion, ...] = ()
    weights: tuple[Weight, ...] | None = None
    checks: Annotated[tuple[Name, ...], Field(min_length=1)] | None = None
    category_weights: dict[Name, Weight] | None = None

    @model_validator(mode="after")
    def _nonempty(self) -> Self:
        if not self.specification.strip():
            raise ValueError("Task specification is empty")
        if self.weights is not None and len(self.weights) != len(self.requirements):
            raise ValueError("Task weights must match its requirements")
        if self.checks is not None and len(set(self.checks)) != len(self.checks):
            raise ValueError("Task checks must be distinct")
        if self.checks and not self.requirements:
            raise ValueError("Tasks with checks need written requirements")
        # Only the judge knows a check's categories; without checks the written requirements are the only one.
        if not self.checks and set(self.category_weights or ()) - {"functional"}:
            raise ValueError("Without checks only the functional category can be weighted")
        return self

    def policy(self, mode: JudgeMode, model: str | None) -> EvaluationPolicy:
        """Freeze the task as written; the judge adds the criteria of its checks."""
        return EvaluationPolicy(
            mode=mode,
            model=model,
            requirements=self.requirements or (self.specification,),
            weights=self.weights,
            checks=self.checks,
            category_weights=self.category_weights,
        )
```

Import `Name` from `validator.records`.

- [ ] **Step 4: Run** `cd validator && uv run pytest -q` → passes, after fixing any other test that imported `CHECKS` (`grep -rn CHECKS validator/`). `uv run ruff check && uv run ruff format --check && uv run basedpyright` in `validator/` → clean.

- [ ] **Step 5: Commit**

```bash
git add validator
git commit -m "Freeze a task's checks and category weights as written"
```

---

### Task 4: Validator verifies category arithmetic and keeps category scores

**Goal:** The validator accepts a review only if its categories reproduce the frozen policy and the report's score and categories; accepted results keep the category scores; rounds admitted before the upgrade still verify with the flat rule.

**Files:**
- Modify: `validator/src/validator/records.py:381-445` (`JudgeReport`, `ReviewEvidence`, `AcceptedResult`)
- Modify: `validator/src/validator/result_repository.py:150-170`
- Create: `spec/fixtures/protocol-v1/report-categories.json`
- Test: `validator/tests/test_records.py`, `validator/tests/test_coordinator.py` (review-mode acceptance around line 334 and line 688)

**Acceptance Criteria:**
- [ ] `JudgeReport` and `AcceptedResult` have optional `categories: dict[Name, Score]`, omitted from JSON when absent; a report with `categories` and no score is invalid. The existing fixtures `report.json` and `accepted.json` still decode and re-encode unchanged.
- [ ] `ReviewEvidence` has optional `categories` (a list of `CategoryScore`). `matches(policy, score, categories)` accepts the new form only when: the first category is `functional` with ids 1..n and the review's first n requirements equal the policy's; the other categories' checks follow `policy.checks` in order and every listed check has at least one category; names are unique; the categories' ids together are exactly 1..len(requirements) in order; each weight equals `category_weights.get(name, 1)` and every `category_weights` key is a category; each category score reproduces from its verdicts; the overall score reproduces and equals both `score` and the review's `score`; and `categories` equals `{name: score}`.
- [ ] A review without `categories` verifies with today's flat rule only if the policy has neither `checks` nor `category_weights` and the report has no `categories`.
- [ ] `ResultRepository._accept()` passes `report.categories` to `matches()` and stores it in the `AcceptedResult`.

**Verify:** `cd validator && uv run pytest tests/test_records.py tests/test_coordinator.py -q` → passes.

**Steps:**

- [ ] **Step 1: Write the failing tests** in `validator/tests/test_records.py`:

```python
def _verdict(index: int, requirement: str, verdict: str) -> CriterionVerdict:
    return CriterionVerdict(id=index, requirement=requirement, verdict=verdict, reason="seen")


def test_category_review_arithmetic(plan: RoundPlan) -> None:
    policy = EvaluationPolicy(
        mode="review", requirements=("Add", "Remove"), weights=(3, 1),
        checks=("visual-v1",), category_weights={"functional": 2},
    )
    requirements = (
        _verdict(1, "Add", "met"),
        _verdict(2, "Remove", "unmet"),
        _verdict(3, "Renders", "partial"),
    )
    categories = (
        CategoryScore(name="functional", check=None, weight=2, requirements=(1, 2), score=0.75),
        CategoryScore(name="render", check="visual-v1", weight=1, requirements=(3,), score=0.5),
    )
    score = (2 * 0.75 + 0.5) / 3
    identity = request_for(plan, plan.cohort[0], "judge").model_dump(include=set(JobIdentity.model_fields))
    evidence = ReviewEvidence(
        **identity, model="claude-test-1", score=score, requirements=requirements, categories=categories
    )
    reported = {"functional": 0.75, "render": 0.5}
    assert evidence.matches(policy, score, reported)
    assert not evidence.matches(policy, score, {**reported, "render": 1.0})
    assert not evidence.matches(policy.model_copy(update={"category_weights": None}), score, reported)
    assert not evidence.matches(policy.model_copy(update={"category_weights": {"imagery": 2}}), score, reported)
    assert not evidence.matches(policy.model_copy(update={"checks": None}), score, reported)
    assert not evidence.matches(policy.model_copy(update={"requirements": ("Add", "Delete")}), score, reported)
    wrong = categories[0].model_copy(update={"score": 1.0})
    assert not evidence.model_copy(update={"categories": (wrong, categories[1])}).matches(policy, score, reported)
    # A review without categories is the flat rule of a judge from before categories, for older policies only.
    flat = ReviewEvidence(**identity, model="claude-test-1", score=0.75, requirements=requirements[:2])
    assert flat.matches(EvaluationPolicy(mode="review", requirements=("Add", "Remove"), weights=(3, 1)), 0.75, None)
    assert not flat.matches(policy, 0.75, None)


def test_report_categories_fixture_decodes() -> None:
    report = decode_record((FIXTURES / "report-categories.json").read_bytes(), JudgeReport)
    assert report.categories == {"functional": 0.75, "render": 1.0, "layout": 0.5, "finish": 1.0, "imagery": 1.0}
    failed = report.model_dump(mode="json") | {"score": None, "failure": "Review unavailable: x"}
    with pytest.raises(ValidationError):
        JudgeReport.model_validate(failed)
```

Change the existing calls `evidence.matches(policy, 0.75)` (and those at `test_coordinator.py:704-708`) to pass `None` as third argument. In `test_coordinator.py`, extend the review-mode acceptance test near line 334 with a case that writes a `review.json` with categories and a `report.json` with matching `categories`, and assert the stored `AcceptedResult.categories`; read how that test writes its files and follow it. Run → fails.

- [ ] **Step 2: Records.** In `records.py`:

```python
class CategoryScore(BaseModel):
    """One scored category of a review, as the judge computed it."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    name: Name
    check: Name | None
    weight: Weight
    requirements: Annotated[tuple[Annotated[int, Field(ge=1)], ...], Field(min_length=1)]
    score: Score
```

`JudgeReport` gains `categories: dict[Name, Score] | None = Field(default=None, exclude_if=lambda v: v is None)` and in `_consistent_score`: `if self.categories is not None and self.score is None: raise ValueError("categories need a score")`. `AcceptedResult` gains the same field. `ReviewEvidence` gains `categories: Annotated[tuple[CategoryScore, ...], Field(min_length=1)] | None = Field(default=None, exclude_if=lambda v: v is None)` and its `matches` becomes:

```python
    def matches(self, policy: EvaluationPolicy, score: float, categories: Mapping[str, float] | None) -> bool:
        """Reproduce the judge's score from its verdicts and the frozen policy."""
        if (policy.model is not None and self.model != policy.model) or any(
            item.id != index for index, item in enumerate(self.requirements, 1)
        ):
            return False
        if self.categories is None:
            # A judge from before categories: the flat weighted mean over the frozen requirements.
            if policy.checks is not None or policy.category_weights is not None or categories is not None:
                return False
            if tuple(item.requirement for item in self.requirements) != policy.requirements:
                return False
            weights = policy.weights or (1,) * len(self.requirements)
            total = sum(w * POINTS[item.verdict] for w, item in zip(weights, self.requirements, strict=True))
            return self.score == score == total / sum(weights)
        return self._categories_match(policy, score, categories)

    def _categories_match(
        self, policy: EvaluationPolicy, score: float, categories: Mapping[str, float] | None
    ) -> bool:
        written = len(policy.requirements)
        first, *others = self.categories or ()
        chosen = policy.category_weights or {}
        names = [category.name for category in self.categories or ()]
        if (
            first.name != "functional"
            or first.check is not None
            or first.requirements != tuple(range(1, written + 1))
            or tuple(item.requirement for item in self.requirements[:written]) != policy.requirements
            or tuple(dict.fromkeys(c.check for c in others)) != (policy.checks or ())
            or len(set(names)) != len(names)
            or set(chosen) - set(names)
            or [i for c in self.categories or () for i in c.requirements] != list(range(1, len(self.requirements) + 1))
            or any(c.weight != chosen.get(c.name, 1) for c in self.categories or ())
        ):
            return False
        points = [POINTS[item.verdict] for item in self.requirements]
        for category in self.categories or ():
            used = (policy.weights if category.check is None else None) or (1,) * len(category.requirements)
            expected = fsum(w * points[i - 1] for w, i in zip(used, category.requirements, strict=True)) / sum(used)
            if category.score != expected:
                return False
        weights = [c.weight for c in self.categories or ()]
        total = fsum(w * c.score for w, c in zip(weights, self.categories or (), strict=True)) / sum(weights)
        return self.score == score == total and categories == {c.name: c.score for c in self.categories or ()}
```

with module-level `POINTS = {"met": 1.0, "partial": 0.5, "unmet": 0.0}` and `from math import fsum`, `from collections.abc import Mapping`. The judge must build the functional score with the same expression (`math.fsum(w * points) / sum(w)`) and the same order, which Task 2 does.

- [ ] **Step 3: Acceptance** in `result_repository.py:150-170`: call `self.rounds.review(request).matches(policy, report.score, report.categories)` and add `categories=report.categories` to the `AcceptedResult(...)`.

- [ ] **Step 4: Fixture.** Create `spec/fixtures/protocol-v1/report-categories.json` as a copy of `report.json` with `"score": 0.85` and `"categories": {"functional": 0.75, "render": 1.0, "layout": 0.5, "finish": 1.0, "imagery": 1.0}`. Make the numbers consistent: with equal weights the mean of those five is `4.25 / 5 = 0.85`. Add a sentence to `spec/fixtures/protocol-v1/README.md`: "`report-categories.json` is a successful review report with its per-category scores."

- [ ] **Step 5: Run** `cd validator && uv run pytest -q && uv run ruff check && uv run ruff format --check && uv run basedpyright` → clean.

- [ ] **Step 6: Commit**

```bash
git add validator spec/fixtures/protocol-v1
git commit -m "Verify and keep the judge's category scores"
```

---

### Task 5: Category score gauge

**Goal:** The validator exports `factory_horde_usable_category_score{miner_hotkey,factory,category}` for the latest scored round: per miner and category, the mean over that miner's tasks that have the category.

**Files:**
- Modify: `validator/src/validator/weighing.py:111-117`
- Modify: `validator/src/validator/monitoring.py:53-62, 305-318, 430-437`
- Test: `validator/tests/test_monitoring.py`, the weighing test file (`grep -l mean_task_scores validator/tests`)

**Acceptance Criteria:**
- [ ] `mean_category_scores(accepted)` returns `{hotkey: {category: mean}}`, averaging each category over the miner's results that have it, ignoring results without categories, and only for miners in `mean_task_scores(accepted)`.
- [ ] The metrics output contains one `factory_horde_usable_category_score` series per miner and category with labels `miner_hotkey`, `factory` and `category`, and none when the scored round has no category scores.
- [ ] No round or job ID appears as a label.

**Verify:** `cd validator && uv run pytest tests/test_monitoring.py -q` and the weighing test file → pass.

**Steps:**

- [ ] **Step 1: Write the failing tests.** In the weighing test file:

```python
def test_category_scores_average_over_the_tasks_that_have_them(plan: RoundPlan) -> None:
    one, two = accepted(plan, score=0.9, categories={"functional": 1.0, "render": 0.5}), accepted(
        plan, score=0.5, categories={"functional": 0.5}
    )
    assert mean_category_scores([one, two]) == {Hotkey(one.miner_hotkey): {"functional": 0.75, "render": 0.5}}
    assert mean_category_scores([accepted(plan, score=0.5, categories=None)]) == {}
```

`accepted()` stands for the helper that file uses to build an `AcceptedResult` (both results for the same miner, different tasks); add a `categories` parameter to it. In `validator/tests/test_monitoring.py`:

```python
def test_category_scores_are_exported_per_miner_and_category(sampler: HealthSampler) -> None:
    sampler.round_view = RoundView(
        sequence=3, miners=1, start=START, end=START + timedelta(hours=1), usable_sequence=2,
        scores={"5Abc": 0.9}, factories={"5Abc": "example/factory"},
        categories={"5Abc": {"functional": 1.0, "render": 0.5}},
    )
    registry = CollectorRegistry()
    registry.register(HealthCollector(sampler))
    metrics = generate_latest(registry).decode()
    assert (
        'factory_horde_usable_category_score{category="render",factory="example/factory",miner_hotkey="5Abc"} 0.5'
        in metrics
    )
```

If `HealthSampler.sample()` must run first for the collector to work, call it before setting `round_view`. Run → fails.

- [ ] **Step 2: Implementation.** In `weighing.py`:

```python
def mean_category_scores(accepted: Sequence[AcceptedResult]) -> dict[Hotkey, dict[str, float]]:
    """Average each category over the tasks of an eligible miner that have it."""
    eligible = mean_task_scores(accepted)
    grouped: dict[Hotkey, dict[str, list[float]]] = {}
    for result in accepted:
        hotkey = Hotkey(result.miner_hotkey)
        if hotkey in eligible:
            for name, score in (result.categories or {}).items():
                grouped.setdefault(hotkey, {}).setdefault(name, []).append(score)
    return {
        key: {name: fsum(values) / len(values) for name, values in sorted(scores.items())}
        for key, scores in grouped.items()
    }
```

In `monitoring.py`: add `categories: Mapping[str, Mapping[str, float]] | None = None` to `RoundView`; in the sampler set `categories={str(k): v for k, v in mean_category_scores(usable[1]).items()} if usable else None`; in `_detail`, after the `usable_score` gauge:

```python
                if view.categories:
                    family = GaugeMetricFamily(
                        "factory_horde_usable_category_score",
                        "Accepted category score in the latest usable round, averaged over tasks",
                        labels=["miner_hotkey", "factory", "category"],
                    )
                    for hotkey, scores in sorted(view.categories.items()):
                        for name, value in sorted(scores.items()):
                            family.add_metric([hotkey, (view.factories or {}).get(hotkey, ""), name], value)
                    yield family
```

- [ ] **Step 3: Run** `cd validator && uv run pytest -q && uv run ruff check && uv run ruff format --check && uv run basedpyright` → clean.

- [ ] **Step 4: Commit**

```bash
git add validator
git commit -m "Export each miner's score per category"
```

---

### Task 6: Documentation and protocol

**Goal:** Every document that describes checks, task files, scoring, review and report records or metrics matches the new behaviour.

**Files:**
- Modify: `AGENTS.md` (the paragraph starting "The adaptive judge uses trusted guides" and the sentence "Admission freezes each task's requirements, including those appended by its checks, with their optional weights")
- Modify: `judge/README.md` section "Visual criteria" (first paragraph, the audit paragraph's threshold sentence, the verdict paragraph)
- Modify: `installer/README.md` section "Server task files" (the `checks` paragraph, the `weights`/`check_weights` paragraph and both examples) and the sentence "Factories are given the task as `/input/specification.md`…"
- Modify: `spec/file-protocol.md:50, 88, 90`
- Modify: `validator/README.md:105-117` (metrics list)

**Acceptance Criteria:**
- [ ] No document mentions `CHECKS`, `check_weights`, tagged requirements or `[visual-v1:` except as history in `docs/superpowers/` (`grep -rn "check_weights\|\[visual-v1:\|CHECKS" --include=*.md . | grep -v "docs/superpowers\|research_notes\|reports/\|personal_docs/\|\.venv\|node_modules\|check_weights\.py"` → no output; the last exclusion keeps the mentions of the script `localnet/check_weights.py` in `AGENTS.md` and `validator/README.md`, which stay).
- [ ] `installer/README.md` documents `category_weights` with the scoring formula, the default of 1, the `functional` name, the rule that without checks only `functional` can be weighted, that misspelt check or category names make every evaluation of the round unavailable (not blocked at admission), and an example.
- [ ] `judge/README.md` says that `visual-v1.json` is the complete definition, lists where `render`'s rules, `P1`, the caps and the viewports are, and that `visual.json` records `outcomes` by id.
- [ ] `installer/README.md` says that `/input/evaluation.json` names a check but no longer carries its criterion texts, and where a factory author finds them (`judge/visual/visual-v1.json`).
- [ ] `spec/file-protocol.md` describes the policy fields `checks` and `category_weights`, the `categories` of `review.json` and `report.json`, the category formula and the legacy verification path.
- [ ] `validator/README.md` lists `usable_category_score{miner_hotkey,factory,category}`.

**Verify:** the grep in the first criterion → no output; read each changed passage once against Tasks 1–5.

**Steps:**

- [ ] **Step 1: `installer/README.md`.** Replace the `checks` paragraph's second sentence onwards with: "`checks` lists fixed checks the judge runs on the submission, by name. The validator freezes the list as written; the judge adds each check's criteria from its own definition and grades them with a fixed routine instead of exploring the submission, while the agent tests the written requirements. `visual-v1`, the only check today, grades a static website's appearance in four categories: `render`, `layout`, `finish` and `imagery`; its definition, with every rule and threshold, is `judge/visual/visual-v1.json` and its routine is described in `judge/README.md`. A repeated name, an empty list, a value that is not a list or a name that is not lowercase words joined by hyphens makes the task invalid. A task with `checks` needs at least one written requirement. A check the judge does not know makes every evaluation of the round unavailable, so check the name before saving the file." Replace the weights paragraph and its example with:

"The score is the weighted mean of categories. `functional` is the written requirements: its score is `sum(weight × points) / sum(weights)` over them, with `weights` (one positive integer of at most 1000 per requirement, in order; without it every requirement counts equally) and the verdict points met 1, partial 0.5, unmet 0. Each criterion of a listed check is a category of its own, scored by its verdict points. `category_weights` maps category names to a positive integer weight of at most 1000; categories it does not name weigh 1. The task's score is `sum(category weight × category score) / sum(category weights)`. Without `checks`, only `functional` can be weighted. A name that is not a category of the task makes every evaluation of the round unavailable. A weights list of another length, a non-integer, zero, a value over 1000, or weights without requirements make the task invalid. This task counts its functional requirements as much as all four visual categories together:"

```json
{
  "specification": "Build a static website for a bakery ...",
  "requirements": ["Shows the opening hours", "Shows the address"],
  "checks": ["visual-v1"],
  "category_weights": {"functional": 4}
}
```

In the "Factories are given the task" sentence replace "The frozen requirements, with any weights," with "The frozen requirements, weights, checks and category weights", and add after that sentence: "It names each check but not its criteria; their texts and rules are in the judge's definition of the check (`judge/visual/visual-v1.json` in this repository)." Keep the rest of the passage (what the brief must state for `visual-v1`).

- [ ] **Step 2: `judge/README.md` "Visual criteria".** First paragraph: "They are the judge's `visual-v1` check, which a task file lists in `checks` (see the task-file instructions). The judge adds the check's four criteria, `render`, `layout`, `finish` and `imagery`, after the written requirements; each is a scoring category of its own (see below). Every miner of the cohort faces them, and the judge grades them with a fixed routine instead of the agent. The agent receives only the written requirements and is told not to assess appearance. `judge/visual/visual-v1.json` is the check's complete definition: the criterion texts, `render`'s rules `R1`–`R5` with their thresholds and which are decisive, imagery's requirement `P1`, the caps `C1` and `C2`, the viewports, the checklist questions and the sample count. The audit reads its thresholds and viewports from that file." In the audit paragraph replace "The thresholds are constants of the routine version." with "The thresholds are the `limits` of the rules in `visual-v1.json`." In the verdict paragraph replace the hard-coded description with a description of the definition's `verdicts` texts and the ids, and add: "`visual.json` also records `outcomes`, whether each rule holds, each requirement is met and each cap is not triggered, by id." Add a paragraph "Scoring": the category formula from installer/README, the `categories` in `review.json` and `report.json`, and that the judge's `judge_reviewed` log event carries them.

- [ ] **Step 3: `spec/file-protocol.md`.** Line 90: replace the sentence about checks appending tagged requirements and `check_weights` with the policy fields `checks` and `category_weights` (frozen as written, omitted when absent), the category order (functional, then each check's categories in its definition order) and the formula; state that the validator verifies identity, the written rubric, the category structure and the arithmetic, and that a review without `categories` is verified by the flat rule only for policies without `checks` and `category_weights`. Line 88: "Successful `/report/review.json` contains the verdicts, `categories` (`name`, `check`, `weight`, `requirements`, `score`) and the weighted category mean". Line 50 and the report row: `report.json` carries `categories` (category name to score) for a successful review.

- [ ] **Step 4: `AGENTS.md`.** Replace "Task files list the judge's fixed checks in `checks`; admission appends each check's tagged requirements from the `CHECKS` registry in `coordinator.py` (written requirements may not start with a check tag). The only check, `visual-v1`, appends four `[visual-v1:…]` criteria that bypass the agent:" with "Task files list the judge's fixed checks in `checks`, frozen as written; the judge adds each check's criteria from its packaged definition, and a score is the weighted mean of categories (`functional` for the written requirements, one per check criterion, weights from the task's `category_weights`). The only check, `visual-v1` (`judge/visual/visual-v1.json` defines its rules, thresholds and questions), adds four criteria that bypass the agent:". Replace "Admission freezes each task's requirements, including those appended by its checks, with their optional weights," with "Admission freezes each task's requirements, weights, checks and category weights,". In the observability paragraph add `usable_category_score` next to the scores.

- [ ] **Step 5: `validator/README.md`.** Add `usable_category_score{miner_hotkey,factory,category}` after `usable_score{miner_hotkey,factory}` with one clause: "the latest scored round's score per category, averaged over the miner's tasks that have it".

- [ ] **Step 6: Commit**

```bash
git add AGENTS.md judge/README.md installer/README.md spec/file-protocol.md validator/README.md
git commit -m "Document category scoring"
```

---

### Task 7: Grafana category score table

**Goal:** The FactoryHorde validator dashboard shows a table with one row per miner and category (plus each miner's overall score) of the latest scored round.

**Files:**
- Modify: `/home/jan/Projects/reef/prometheus-grafana-monitoring/grafana/dashboards/factory-horde/factory-horde-validator.json`
- Modify: `/home/jan/Projects/reef/prometheus-grafana-monitoring/README.md:235`

**Acceptance Criteria:**
- [ ] A `table` panel with id 61, title "Category scores", at `gridPos {x: 0, y: 51, w: 24, h: 9}` in the "Rounds and weights" row; every panel that had `y >= 51` moved down by 9; panel ids unique.
- [ ] Query A reads `factory_horde_usable_category_score`, query B `factory_horde_usable_score` relabelled as category `(overall)`, which sorts before every category name; both are instant queries in table format with the same label handling as the "Miner scores" panel (`unknown factory`, five-character hotkey).
- [ ] Columns: Factory, Hotkey, Category, Score; Score shown as percent with 1 decimal and a red/yellow/green background at 0.5 and 0.8; rows sorted by Factory, then Hotkey, then Category through the table's own `options.sortBy`, so each miner's rows stay together with `(overall)` first.
- [ ] The file is valid JSON (`python3 -m json.tool` succeeds) and the README paragraph mentions the table.

**Verify:** `cd /home/jan/Projects/reef/prometheus-grafana-monitoring && python3 -m json.tool grafana/dashboards/factory-horde/factory-horde-validator.json > /dev/null && echo ok` → `ok`.

**Steps:**

- [ ] **Step 1: Confirm the branch.** `git -C /home/jan/Projects/reef/prometheus-grafana-monitoring branch --show-current` → `factory-horde-category-scores`.

- [ ] **Step 2: Insert the panel** with this script (run from that repository's root; it keeps the file's two-space indentation and non-ASCII characters; check `git diff` afterwards for unintended reformatting and match the file's existing formatting if it differs):

```python
import json
from pathlib import Path

path = Path("grafana/dashboards/factory-horde/factory-horde-validator.json")
dashboard = json.loads(path.read_text())
selector = 'client_server_group="backend_developers_factory-horde", host=~"$host"'


def labelled(expr: str) -> str:
    return (
        'label_replace(label_replace(' + expr + ', "factory", "unknown factory", "factory", ""), '
        '"hotkey", "$1…", "miner_hotkey", "(.{5}).*")'
    )


source = {"type": "prometheus", "uid": "${datasource}"}
panel = {
    "type": "table",
    "title": "Category scores",
    "description": (
        "Judge score of each miner per category in the scored round, which sets the weights: functional for the "
        "task's written requirements and one category per criterion of each check the task lists (render, layout, "
        "finish and imagery for visual-v1), averaged over the miner's tasks. (overall) is the score the weights use."
    ),
    "datasource": source,
    "targets": [
        {
            "datasource": source,
            "expr": labelled(f"max by (miner_hotkey, factory, category) (factory_horde_usable_category_score{{{selector}}})"),
            "instant": True,
            "range": False,
            "format": "table",
            "refId": "A",
        },
        {
            "datasource": source,
            "expr": labelled(
                f'label_replace(max by (miner_hotkey, factory) (factory_horde_usable_score{{{selector}}}), '
                '"category", "(overall)", "miner_hotkey", ".*")'
            ),
            "instant": True,
            "range": False,
            "format": "table",
            "refId": "B",
        },
    ],
    "transformations": [
        {"id": "merge", "options": {}},
        {
            "id": "organize",
            "options": {
                "excludeByName": {"Time": True, "miner_hotkey": True},
                "indexByName": {"factory": 0, "hotkey": 1, "category": 2, "Value": 3},
                "renameByName": {"factory": "Factory", "hotkey": "Hotkey", "category": "Category", "Value": "Score"},
            },
        },
    ],
    "fieldConfig": {
        "defaults": {
            "unit": "percentunit",
            "decimals": 1,
            "min": 0,
            "max": 1,
            "thresholds": {
                "mode": "absolute",
                "steps": [
                    {"color": "red", "value": None},
                    {"color": "yellow", "value": 0.5},
                    {"color": "green", "value": 0.8},
                ],
            },
            "custom": {"align": "auto", "cellOptions": {"type": "auto"}},
        },
        "overrides": [
            {
                "matcher": {"id": "byName", "options": "Score"},
                "properties": [{"id": "custom.cellOptions", "value": {"type": "color-background", "mode": "basic"}}],
            }
        ],
    },
    # The sortBy transformation takes one field only; the table's own sort takes several.
    "options": {
        "showHeader": True,
        "cellHeight": "sm",
        "footer": {"show": False},
        "sortBy": [
            {"displayName": "Factory", "desc": False},
            {"displayName": "Hotkey", "desc": False},
            {"displayName": "Category", "desc": False},
        ],
    },
    "gridPos": {"x": 0, "y": 51, "w": 24, "h": 9},
    "id": 61,
}
assert all(p["id"] != 61 for p in dashboard["panels"])
for existing in dashboard["panels"]:
    if existing["gridPos"]["y"] >= 51:
        existing["gridPos"]["y"] += 9
position = next(i for i, p in enumerate(dashboard["panels"]) if p["id"] == 54) + 1
dashboard["panels"].insert(position, panel)
path.write_text(json.dumps(dashboard, indent=2, ensure_ascii=False) + "\n")
```

The merge transformation needs the two queries to share label columns: query B gains `category` through `label_replace`, so both have `factory`, `hotkey`, `miner_hotkey`, `category`. If the dashboard JSON has a `version` field that the repository bumps on edits, follow its convention (check `git log -p -1 -- grafana/dashboards/factory-horde/factory-horde-validator.json`).

- [ ] **Step 3: README.** In `README.md` line 235, after "rounds, scores and weights," add "a table of each miner's latest score per category,".

- [ ] **Step 4: Verify** with the command above; check that the panel ids are unique: `python3 -c "import json; p=json.load(open('grafana/dashboards/factory-horde/factory-horde-validator.json'))['panels']; ids=[x['id'] for x in p]; assert len(ids)==len(set(ids)); print('ok')"` → `ok`.

- [ ] **Step 5: Commit** (this repository uses conventional commit titles for this dashboard, e.g. `feat(factory-horde): …`):

```bash
git add grafana/dashboards/factory-horde/factory-horde-validator.json README.md
git commit -m "feat(factory-horde): show each miner's score per category on the validator dashboard"
```

---

### Task 8: QA gates, container tests and pull requests

**Goal:** All checks CI runs pass locally, the browser container tests pass with a judge image built from the branch, and both branches are pushed with a pull request against `master`.

**Files:** none new; fixes go where a check fails.

**Acceptance Criteria:**
- [ ] Validator: `cd validator && uv run ruff check && uv run ruff format --check && uv run basedpyright && uv run pytest -q` → all pass.
- [ ] Root projects: `uv run --project validator ruff check`, `uv run --project validator ruff format --check`, `uv run --project validator basedpyright` from the repository root → clean; `uv run --project validator pytest -q judge runner/tests executor` → passes.
- [ ] Container tests with a judge image built from this branch: `docker build --platform linux/amd64 -t fh-judge:category judge` then `FH_RUNNER_IMAGE_TEST=1 FH_RUNNER_BROWSER_IMAGE=fh-judge:category uv run --frozen --project validator pytest -q executor/test_application_runner.py judge/test_website_judging.py localnet/fixtures/behavioral/test_sites.py judge/test_site_audit.py` → passes (proxy-network tests skip).
- [ ] `grep -rn "check_weights\|CHECKS\b\|\[visual-v1:" judge validator/src localnet --include=*.py --include=*.json | grep -v "check_weights\.py"` → no output (fixture task files such as `localnet/fixtures/behavioral/site-task.json` use `checks`, not tags or `check_weights`; fix them if not).
- [ ] Both pull requests exist; neither branch is `master`; no commit carries a Co-Authored-By line.

**Verify:** `gh pr list --head category-scoring` and, in the monitoring repository, `gh pr list --head factory-horde-category-scores` → one open PR each.

**Steps:**

- [ ] **Step 1:** Run the checks above in order; fix failures in the task they belong to and commit each fix with a short title.
- [ ] **Step 2:** Review the full diff (`git diff origin/master...HEAD`) against the acceptance criteria of Tasks 1–7 (Fable).
- [ ] **Step 3:** Confirm the branch, then push and open the PR in factory-horde:

```bash
git -C /home/jan/Projects/reef/factory-horde branch --show-current   # must print category-scoring
git -C /home/jan/Projects/reef/factory-horde push -u origin category-scoring
gh pr create --base master --head category-scoring --title "Score tasks by category" --body "A task's score is now the weighted mean of its categories: functional for the written requirements and one per criterion of each check it lists (render, layout, finish and imagery for visual-v1). Category weights are set per task with category_weights. The judge owns the checks: the validator freezes the task as written and the judge adds the check criteria from judge/visual/visual-v1.json, which now spells out every render rule, threshold, requirement and cap. The validator verifies the category arithmetic, keeps the category scores with each accepted result and exports them as factory_horde_usable_category_score. Rounds admitted before the upgrade still verify with the old flat rule. check_weights is removed."
```

- [ ] **Step 4:** Same for the monitoring repository (branch `factory-horde-category-scores`, title "Show FactoryHorde category scores", body: one sentence on the new table and that it needs a validator with `factory_horde_usable_category_score`). Link the two PRs in each other's description.
- [ ] **Step 5:** Report to the user: the PR links, and what `factory-horde-website-validation-tool` needs before it is used again. Its `--write` writes the old `criteria` format of `visual-v1.json`. `behavioral_round.py` defines `VISUAL_TAG = "[visual-v1:"`: run `grep -rn "VISUAL_TAG\|\[visual-v1" /home/jan/Projects/reef/factory-horde-website-validation-tool --include=*.py --include=*.json` and list every place that finds visual criteria by their tag or writes tagged requirements, because review texts and task files no longer carry tags (the review's `categories` name them instead). `capture/live.py` executes `/usr/local/bin/site-audit` from the judge image and keeps working as long as the image has `/usr/local/bin/visual`. Its `check` and `select` paths keep working because the judge functions they import kept their signatures and both read questions through `rubric()`; confirm by running `uv run python validation_tool.py --help` in that repository against this branch only if the user asks. Do not change that repository in this plan.

---

### Task 9: Release and verification on Refinery (with the user)

**Goal:** The user has chosen the category weights before the release, they take effect as soon as the released validator runs, Refinery's evaluations carry category scores, and the gauge reaches the central Grafana.

**Files:** none in the repositories; on Refinery only `~/factory-horde/tasks/site.json` (through a staged hidden file) if the user chooses weights.

**Verify:** a `report.json` of the first round admitted after the release contains `categories` whose weights in `review.json` are the chosen ones, and the Grafana table shows rows for every miner.

**Acceptance Criteria:**
- [ ] Before the release, the task files on Refinery and production contain no `check_weights` (the command of "Check before Task 3", repeated; no output on either host).
- [ ] Before the release, the user has decided the category weights. If any, the new task file is staged on Refinery as a hidden file in `~/factory-horde/tasks/` (hidden files are not discovered) and has been validated with the judge image of the release.
- [ ] After the user pushes `deploy-validator-refinery` and the updater applies it (`~/factory-horde/applied-release.json` shows the merge commit), the staged file is renamed over `site.json` before the next admission, and the first round admitted afterwards has `report.json` files with `categories` and `review.json` with `categories` whose weights and `score` match.
- [ ] `curl -s localhost:<validator metrics port>/metrics | grep usable_category_score` on the Refinery host shows one series per miner and category after that round completes, and the Grafana table shows them.
- [ ] Production is released only as its own run of these steps, with weights the user chose for production.

**Steps:**

- [ ] **Step 1:** Repeat the `check_weights` check on both hosts (read-only).
- [ ] **Step 2:** Ask the user for the category weights before anything is released, showing this table for the current Refinery task (9 written requirements, `visual-v1`). Say that without `category_weights` the functional requirements count 1/5 from the first round after the release.

| `category_weights` | One functional requirement unmet | One visual criterion partial | All visual unmet, functional perfect |
|---|---|---|---|
| none (all 1) | 0.978 | 0.900 | 0.200 |
| `{"functional": 4}` | 0.944 | 0.938 | 0.500 |
| `{"functional": 2}` | 0.963 | 0.917 | 0.333 |

- [ ] **Step 3:** If the user chose weights, stage the file: copy `~/factory-horde/tasks/site.json` to a hidden file in the same directory (for example `.site.json.categories`) and add `category_weights` there. Do not touch `site.json` yet: the running validator rejects the unknown key, and an invalid task file blocks admission. If a `.site.json.next` is already staged there (memory note `visual-v1-task-rollout`), ask the user which file is the base.
- [ ] **Step 4:** Ask the user to merge the PR and push `deploy-validator-refinery`. Claude does not push release branches. Tell the user that after the first round is admitted with the new validator, rolling the validator back needs their decision: an older validator cannot decode a round plan whose policy has `checks`.
- [ ] **Step 5:** Once the updater has applied the release, validate the staged file with the released judge image before renaming it, because a misspelt check or category name is detected only by the judge and would make every evaluation of a round unavailable. Take the image from `~/factory-horde/judge.env` (`VALIDATOR_JUDGE_IMAGE`) and run, on the host, with the staged file mounted read-only:

```bash
docker run --rm --network none --entrypoint /usr/local/bin/python3 \
  -v "$HOME/factory-horde/tasks/.site.json.categories:/task.json:ro" "$JUDGE_IMAGE" -I -c '
import importlib.machinery, importlib.util, json, pathlib, tempfile
loader = importlib.machinery.SourceFileLoader("judge", "/usr/local/bin/factory-horde-judge")
judge = importlib.util.module_from_spec(importlib.util.spec_from_loader("judge", loader))
loader.exec_module(judge)
task = json.load(open("/task.json"))
policy = {"protocol_version": 1, "mode": "review", "requirements": task["requirements"]}
policy |= {key: task[key] for key in ("weights", "checks", "category_weights") if key in task}
directory = pathlib.Path(tempfile.mkdtemp())
(directory / "evaluation.json").write_text(json.dumps(policy))
frozen = judge.evaluation_policy(directory, b"")
print([(c.name, c.weight) for c in frozen.categories])
'
```

It must print every category with the intended weight; a `ReviewError` names the bad value. This command was written without being run: if importing the judge that way fails (for example because the module runs its entry point on import), check how `judge/test_judge.py` imports it and adapt. Then rename the staged file over `site.json` (`mv`, same directory) before the next admission (rounds start every two hours at :30). Without chosen weights, skip Steps 3 and 5.
- [ ] **Step 6:** Wait for a round admitted after the rename to complete, then inspect one evaluation directory: `python3 -c "import json,sys; r=json.load(open(sys.argv[1])); print(r['score'], r['categories'])" <round>/<miner>/tasks/<task>/evaluation/report.json`, the weights in its `review.json` categories and the `outcomes` in its `visual.json`. Check the gauge and the Grafana table.
- [ ] **Step 7:** Production moves real emissions and is its own run of Steps 1 to 6 after the user decides to release there: ask for production's weights first (they need not equal Refinery's), stage them into the task file that will be live after the release (the staged `.site.json.next` of memory note `visual-v1-task-rollout` uses `checks` without `check_weights`; with default weights it would count the functional requirements 1/5), validate with production's judge image, and rename only after production's updater has applied the release the user pushed.
