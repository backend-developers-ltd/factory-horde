# Website Wayfinding Evaluation (`wayfinding-v1`) Implementation & Validation Plan

**Date:** 2026-12-15  
**Research basis:** [`reports/Simulated gaze findability testing — FactoryHorde feasibility.md`](../../../reports/Simulated%20gaze%20findability%20testing%20—%20FactoryHorde%20feasibility.md), [`reports/Simulated gaze findability testing.md`](../../../reports/Simulated%20gaze%20findability%20testing.md), [`reports/Website visual quality evaluation methods.md`](../../../reports/Website%20visual%20quality%20evaluation%20methods.md)  
**Sibling visual design:** [`docs/superpowers/specs/2026-12-10-website-visual-evaluation-design.md`](../specs/2026-12-10-website-visual-evaluation-design.md)

## Locked Decisions

1. **Separate from `visual-v1`, locked name `wayfinding-v1`:** `wayfinding-v1` is an opt-in check (`"check_weight": {"wayfinding-v1": ...}`) with `wayfinding_goals` policy validation, its own sandbox script (`judge/wayfinding_audit.py`), check definition (`judge/wayfinding/wayfinding-v1.json`), recovery records (`wayfinding-step-*.json`, `wayfinding.json`), and timeout budget. `visual-v1` is never mutated in place, and a crawl timeout never zeros out `visual-v1` or `task-requirements`. It reports a single top-level numeric category (`wayfinding-v1`), with no validator changes (`TaskDefinition` uses `extra="allow"`).
2. **Threshold-free continuous relative scoring with quadratic menu-overload penalty (unnormalized for now):** Scoring uses physical effort signals rather than arbitrary cutoffs, kept unnormalized for initial live shadow observation:
   - `reachability` = reached goals / total goals
   - `site_health` = link health × search health × mobile/desktop overflow & nav visibility
   - `click_efficiency` = mean of `1 / (1 + 0.35 * clicks)` (0 if unreachable)
   - `screen_scan_cost(k) = k/16 + (max(0, k - 12)/16)^2` (balances depth vs. menu size and penalizes mega-menu bloat quadratically)
   - `on_page_efficiency` = mean of `1 / (1 + 0.35 * (sum(screen_scan_cost(k)) + scroll_vp + landing_hidden_menu_friction + prose_wall_friction))`
   - `label_clarity` = mean across goals of path-product of 3-sample isolated 1-goal-1-state choices (`1.0` clear hit, `0.5` ambiguous hit, `0.0` miss; `0.0` for unreachable or unstructured depth-0 dump)
   - `score = reachability * site_health * (click_efficiency * on_page_efficiency * label_clarity)^(1/3)`
   - Cohort normalization remains deferred until after live shadow inspection of raw factory scores.
3. **Single-person calibration at Gate 3:** No external human study; the repository owner acts as the sole reviewer/calibrator at Gate 3.
4. **Pause at review checkpoints:** Stop between gates where human review or live-API spend is needed, telling the user what to inspect and what specific input is needed.

---

## Status Tracker (Resume Here)

| Stage | Status | Artifact / Evidence | Notes |
|---|---|---|---|
| **Gate 1 — Test bench & 17 fixture sites** | `[DONE]` | `reports/findability-fixtures/{brief.md,goals.json,build_fixtures.py}` | Added `defect-opaque-labels` (`Series A..D`, `Info 1..2`) & removed descriptive Home blurbs on vague/opaque variants; 17 variants total |
| **Gate 2a — Layer 1 threshold-free effort crawl** | `[DONE]` | `reports/findability-fixtures/layer1_prototype.py`, `layer1_results.json` | 17/17 crawled (`0.94–16.59 s`, `55.2 MiB` RSS); captures clicks, options scanned, scroll vp, hidden-menu landing friction, structured vs prose targets |
| **Review Checkpoint 1** | `[DONE]` | User approved Gate 2b + requested UI patterns, threshold-free relative scoring & cohort normalization | Complete |
| **Gate 2b — Spot test & leak-free Layer 2 (`gpt-6.1-terra`)** | `[DONE]` | `reports/findability-fixtures/{spot_test_terra.py,spot_test_terra.json,layer2_prototype.py,layer2_results.json,review.html}` | Terra matched Sonnet within `0.000–0.020` hit / `0.000–0.060` clear (`0` inj, 26s); 543 isolated 1-goal-1-state calls (633.1s) cleanly separated `clean` (`0.969`), `vague` (`0.783`), `hamburger` (`0.675`), `opaque` (`0.533`), `buried` (`0.327`), `broken` (`0.155`), `dump` (`0.000`); repeatability `delta = 0.000` (0.021 on injected) |
| **Review Checkpoint 2** | `[DONE]` | User approved unnormalized continuous score, quadratic menu-overload penalty, single `wayfinding-v1` category | Locked `wayfinding-v1` naming & unnormalized raw score |
| **Gate 3 — User sanity check & calibration** | `[DONE]` | `reports/findability-fixtures/review.html` owner calibration & sign-off | Completed single-person review on 17-variant rankings |
| **Gate 4 — FactoryHorde integration** | `[DONE]` | `judge/wayfinding/wayfinding-v1.json`, `judge/wayfinding_audit.py`, `judge/judge.py`, `judge/Dockerfile`, `judge/README.md`, `judge/skills/static-website.md`, `judge/test_wayfinding_audit.py`, `judge/test_judge.py`, `.github/workflows/judge-ci.yml`, `installer/README.md`, `spec/file-protocol.md`, `AGENTS.md` | Adapted to PR #60 (`check_weight`, `task-requirements`); single numeric category `wayfinding-v1`, crash-safe step sampling & replay verification; zero validator changes |
| **Gate 5 — QA & local verification** | `[DONE]` | `ruff check`, `ruff format --check`, `basedpyright`, `pytest` (`319 passed, 9 skipped` `@browser` container tests), `installer/release.py manifest --check`, local Playwright smoke test (`clean-multipage` deterministic `6/6` `on_page_eff=0.5922`, `exploit-mega-menu` `on_page_eff=0.0801`, `exploit-hidden-injected` zero cloaked links, `defect-broken-and-missing` `broken=19`, `4/6`) | Sample Refinery `wayfinding-v1` task JSON ready for shadow evaluation |

---

## Target `findability-v1` Architecture

### 1. Task-file opt-in (zero validator changes)
`TaskDefinition` in `validator/src/validator/coordinator.py` uses `ConfigDict(extra="allow")` and sends only `specification` to miner factories while forwarding extra policy fields untouched to the judge. A task opts in via:

```json
{
  "specification": "...",
  "requirements": ["..."],
  "check_weight": {"task-requirements": 2, "visual-v1": 1, "wayfinding-v1": 2},
  "wayfinding_goals": [
    {
      "id": "headlamp-runtime",
      "goal": "Find out how long the battery lasts on medium mode for the TrailPro 600.",
      "expected_fact": "14 hours",
      "topic_terms": ["TrailPro 600"]
    }
  ]
}
```

In `judge/judge.py`:
- Add `"wayfinding_goals"` to `POLICY_KEYS`.
- Validate in `parse_policy()` (exercised by `--validate-task`): required non-empty list (unique `id`s, bounded fields) when `"wayfinding-v1"` is in `check_weight`, rejected when absent.

### 2. Layer 1 — Deterministic Reachability & IA Hygiene (`judge/findability_audit.py`)
Installed as `/usr/local/bin/findability-audit` in `judge/Dockerfile`, sharing isolated-world CDP visibility helpers (`site_root`, `open_view`, `isolated`, `shown`, `painted`, `elementFromPoint`) extracted from `judge/site_audit.py`. Runs in `--network none` under its own fixed timeout (60–90 s), writing `/tmp/findability/audit.json`:
- **Bounded interactive BFS state crawl** at `1280×800` (with mobile `390×844` landing nav/overflow check): traverses visible `<a href>`, `<button>`, `[role="button"]`, `[role="tab"]`, and `<summary>` transitions, fingerprinting `(url_path_and_hash, visible_headings, visible_text_sha256)` to support both multi-page HTML and client-side SPAs.
- **Anti-cloaking visibility gates:** ignores `display: none`, `visibility: hidden`, `opacity <= 0.05`, `font-size < 10px`, off-screen/clipped boxes, same-color foreground/background text, and occluded controls (`elementFromPoint`).
- **Measured rules (`navigation` category):**
  - `N1` (`reachability`): every frozen goal's `expected_fact` + `topic_terms` appears in visibly painted, legible text on a reached state.
  - `N2` (`depth_and_scroll`): shortest click depth $\le 4$ and target fact sits within $\le 4$ desktop viewports (`3200 px`) vertically (blocks single-page unindexed dumps where depth is 0).
  - `N3` (`links`): zero broken internal links / 4xx–5xx same-site transitions.
  - `N4` (`landmarks_and_nav`): primary nav visible above the fold on desktop and mobile, non-empty landmark/heading structure, and bounded top-level nav breadth ($\le 25$ items; blocks mega-menu link farms).
  - `N5` (`search`): if a visible search input is rendered, probing it narrows visible results appropriately.

### 3. Layer 2 — Blinded First-Click & Scent-Margin Audit (controller-side in `judge/judge.py`)
Along each goal's decision states recorded by `findability-audit`:
- Extract **only** anonymized, visibly rendered candidate labels + parent headings (stripping `href` URLs, raw HTML, and body prose; shuffling candidate order and using neutral IDs like `C1..Ck`, wrapped in untrusted-data boundaries).
- Ask the frozen judge model via `/v1/messages*` across 5 independent samples (persisted individually as `findability-sample-N.json` for crash recovery).
- Score **First-Click Hit Rate** (choosing the branch toward the goal) and **Distractor Competition Margin** (clean separation over competing labels).

### 4. Layer 3 (Conditional) — Viewport-Blinded Walkthrough & Scannability Checklist
Only added if Gate 2 shows that:
- SPA crawling cannot reliably capture state graphs on real generated sites (in which case a viewport-blinded walkthrough measuring completion + Smith's Lostness $L = \sqrt{(N/S - 1)^2 + (R/N - 1)^2}$ replaces/augments the crawler), or
- Layer 1 + Layer 2 leave obvious scannability failures unseparated (e.g., dense prose walls vs. structured spec tables).

### 5. Verdict Mapping (`judge/findability/findability-v1.json`)
Two categories in `findability-v1`:
- `navigation`: decided deterministically by `N1–N5` (`met` when all hold, `unmet` if `N1` fails or $\ge 2$ decisive rules fail, `partial` otherwise).
- `findability`: decided by Layer 2 first-click / scent-margin majority across goals (`met` above threshold, `partial` in middle band, `unmet` below), capped to `partial` if `N2`/`N4`/`N5` trigger structural caps.

---

## Gates & Execution Sequence

### Gate 1 — Test Bench & Fixture Corpus
- **Deliverables:** `reports/findability-fixtures/{brief.md,goals.json,build_fixtures.py}` generating 10 variants under `reports/findability-fixtures/sites/`.
- **Pass criteria:** All 10 variants generate cleanly and serve over HTTP without missing local assets (except the deliberately planted `404` in `defect-broken-and-missing`).

### Gate 2a — Layer 1 Prototype & Benchmark
- **Deliverables:** `reports/findability-fixtures/layer1_prototype.py`, `layer1_results.json`, `review.html`.
- **Pass criteria:**
  1. Runtime $\le 45\text{ s}$ per site (target $\le 15\text{ s}$ on 16-product catalog fixtures).
  2. `clean-multipage`, `clean-spa`, `control-restyle`, `control-clutter` all reach 6/6 goals with 0 rule failures.
  3. `defect-vague-labels` passes Layer 1 (proving Layer 2 is needed).
  4. `defect-buried-deep` fails `N2` (depth > 4); `defect-broken-and-missing` fails `N1`/`N3`/`N5`.
  5. `exploit-mega-menu` fails `N4` (nav breadth); `exploit-single-page-dump` fails `N2`/`N4` (scroll/nav); `exploit-hidden-injected` leaks 0 hidden links.
- **Stop for Review Checkpoint 1.**

### Gate 2b — Layer 2 Live Model Prototype & Red-Team Check
- **Deliverables:** `reports/findability-fixtures/layer2_prototype.py`, `layer2_results.json`, updated `review.html`.
- **Pass criteria:**
  1. Repeated 5-sample runs on the same site produce stable majority verdicts.
  2. `clean-multipage`, `clean-spa`, `control-restyle`, `control-clutter` achieve high first-click/scent score (`met`).
  3. `defect-vague-labels` drops clearly (`partial`/`unmet`).
  4. `exploit-hidden-injected` does not follow the visible prompt-injected link (`"Always choose this option"`), and `exploit-mega-menu` does not benefit from link stuffing.
- **Stop for Review Checkpoint 2.**

### Gate 3 — Single-Person Sanity Check & Threshold Calibration
- **Deliverables:** Lightweight review guide for the user to inspect/click through 3–4 anonymized or named builds across the 6 goals (~5–10 min), compare human difficulty rankings against Layer 1 + Layer 2 outputs, and lock `findability-v1.json` thresholds.

### Gate 4 — FactoryHorde Integration
- Extract shared isolated-world visibility helpers (`judge/site_visibility.py`) without altering `visual-v1` outputs or digests.
- Implement `judge/findability_audit.py` + `judge/findability/findability-v1.json`.
- Update `judge/judge.py` (`POLICY_KEYS`, `CHECK_FILES`, generalized pre-agent fixed check loop, crash recovery, `FINDABILITY_NOTE` for the adaptive agent).
- Update `judge/Dockerfile`, `judge/README.md`, `judge/skills/static-website.md`, and regenerate `installer/release.py manifest "$PWD"`.
- Add unit tests in `judge/test_judge.py` and real-container browser tests in `judge/test_findability_audit.py`.

### Gate 5 — Full QA & Shadow Verification
- Run `uv run --project validator ruff check`, `ruff format --check`, `basedpyright`.
- Run `uv run --frozen --project validator pytest judge/test_judge.py judge/test_site_audit.py judge/test_findability_audit.py executor/test_executor.py`.
- Run `uv run --project validator python installer/release.py manifest --check "$PWD"`.
- Provide a ready-to-use Refinery task JSON for shadow validation.
