# Website wayfinding evaluation (`wayfinding-v1`)

**Date:** 2026-12-15, updated 2026-12-16 to describe what was built.

**Status:** implemented as an opt-in judge check. It has not yet run on live rounds.

**Related:** [`judge/README.md`](../../../judge/README.md) is the reference for the check's behaviour, [server task files](../../../installer/README.md#server-task-files) covers task authoring and validation, and [the `visual-v1` design](../specs/2026-12-10-website-visual-evaluation-design.md) covers its sibling. The research reports, fixture sites and prototype scripts behind this plan are not in the repository; the parts that matter are summarised here.

## Goal

Measure whether a visitor can find specific information on a generated website: whether it is reachable, how much clicking, reading and scrolling it takes, and whether the labels on the way point to it.

## What the research said

The starting idea was to simulate a visitor's gaze and report the expected seconds to reach a goal. The research advised against that and for a bounded, deterministic check.

- **No validated whole.** Link-following models (SNIF-ACT, Bloodhound, MESA, CogTool-Explorer), visual-search models, saliency predictors and language-model visitors each cover a piece. None was found that takes rendered multi-page sites, outputs time to goal and is validated against people.
- **Busy areas do not attract goal-directed visitors.** In 10,282 search trials on 900 interfaces (VSGUI10K) all visual-complexity factors together explained about 5% of search time, and clutter slowed search. Link relevance, headings, grouping and learned page layout dominate.
- **Absolute seconds are unreliable.** The best model of single-screen search time on real pages reached R² 0.288 across users. SNIF-ACT's parameters, carried to 36 new tasks, fell to R² 0.28 for success. One model took 119 s where people took 63 s on tasks with poor labels.
- **Label quality is a strong predictor on its own.** In MESA's 45-person study the average link-label quality explained 58.2% of the variance in navigation time, more than the first simulation did.
- **A model driving the browser is too slow and expensive.** Published agents needed about 875,000 tokens per session, or 1,076 s per task against 209 s for people. Judging one isolated label choice at a time is cheap.
- **Model answers are not perfectly repeatable.** A pinned model at temperature 0 still flips about 5% of verdicts, and about 40% of close calls, hence several samples per decision.

FactoryHorde adds its own constraints. The audit runs in a networkless, CPU-only sandbox. The inference proxy forwards only `/v1/messages*`, so there is no embeddings endpoint. All checks and the agent share one evaluation window. Most of the weight goes to a single winner, so producers have a strong incentive to game the score.

| Exploit considered | Answer in `wayfinding-v1` |
|---|---|
| Hidden, tiny or same-colour text and links | Extraction in an isolated JavaScript world with visibility, clipping, font-size and colour-distance rules; incomplete, see [Known gaps](#known-gaps) |
| Giant menu or link farm | Scan cost per option, quadratic above 12 options |
| Everything on one page | Scroll cost and a penalty for unstructured text; zero-click landing-page goals get 0.0 clarity when unstructured or on a single-page site without direct navigation |
| Instructions to the judge in labels | The model sees one goal, the headings and shuffled options with neutral IDs, marked as untrusted, and returns one option ID and one boolean |

## Decisions

1. **Separate check.** `wayfinding-v1` has its own script, definition, retained records and time bound. A wayfinding timeout does not affect `visual-v1` or the written requirements. The validator does not interpret the goals.
2. **One continuous score** in `[0, 1]`, without thresholds and without normalisation across miners. Normalisation waits until raw scores from live rounds have been looked at.
3. **Calibration by one person.** The repository owner reviewed the ranking of the fixture sites. There was no human study.

## Task format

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

`wayfinding_goals` holds 1 to 20 goals with unique lowercase hyphenated IDs (max 64 chars), `goal` (max 500), `expected_fact` (max 200) and `topic_terms` (1 to 10 items, max 100 each). It is required with the check and refused without it; `judge.py --validate-task` checks both (see [server task files](../../../installer/README.md#server-task-files) for the full schema and authoring guide). Choose facts that cannot occur elsewhere on a good site, because a goal counts as reached on any screen that shows `expected_fact` and at least one of its `topic_terms`, matched case- and whitespace-insensitively in rendered visible text.

## How it works

**1. Crawl** (`judge/wayfinding_audit.py`, installed as `/usr/local/bin/wayfinding-audit`). The controller runs it in the sandbox before the agent, after the `visual-v1` steps if that check is also named, with the goals on stdin and a 240 second bound. It serves the site locally and:

- checks the landing page at 390x844 for horizontal overflow and visible navigation;
- types the first word of the first goal's first topic term into the first *visible* search box on the landing page, if there is one, waits up to 1.5 seconds for a visible result, and otherwise presses Enter and waits again;
- explores breadth-first at 1280x800 by clicking every enabled link, button, tab and summary, treating each distinct screen as a state, except controls already tried on an earlier screen of the same page (pressed in a bounded second pass when they could still show a missing goal or a goal in fewer clicks, see `judge/README.md`), clicking `#`, `#!` and `javascript:` controls by DOM index rather than skipping them as static self-URLs, skipping static URLs already visited or known to be broken, and starting every step as a first visit with empty cookies and storage while verifying that the restored `state_fingerprint` matches after reload and click replay;
- finds the states that show each goal's fact and the shortest click path to them;
- prints the metrics and, for each decision screen on a shortest path, its headings, its options and the options that lead on, compressed to fit the 16 KiB the executor captures.

**2. Label clarity** (`judge/judge.py`). For each multi-click goal and decision screen the judge model picks the option a first-time visitor would click and says whether the choice was ambiguous. It is asked three times independently. A correct clear pick earns 1, a correct ambiguous pick 0.5 and a miss 0; a step's clarity is the mean of its three samples and a goal's clarity is the product over its path. Reachable zero-click landing-page goals get `clarity = 0.0` when unstructured or on a single-page site without direct navigation (`visible_direct_nav == 0` and `states_crawled <= 1`), and `1.0` when structured on a multi-page site. Overall `label_clarity` is the mean across all goals (`0.0` for unreachable goals).

**3. Score.**

- `reachability` = goals found / all goals
- `site_health` = link health × search (0.75 if broken) × mobile (0.85 for overflow or no visible navigation) × desktop overflow (0.85). Link health is `1 - (broken links + missing assets) / (links tried + missing assets)`, each counted once by address however many pages use it. A link is broken only when the page it opens fails to load (and known-broken static URLs are not re-clicked across states); a control the crawler cannot click is not followed but is not broken. Any other failed response, such as a missing image, font or script, is a missing asset, and the working links on its page are still followed.
- `click_efficiency` = mean of `1 / (1 + 0.35 × clicks)`, 0 for goals not found
- `on_page_efficiency` = mean of `1 / (1 + 0.35 × (scan + scroll + landing + prose))`, where a screen with `k` options costs `k/16 + (max(0, k - 12)/16)²` to scan, scroll is in screen heights, a landing page without direct navigation adds 1.2 and a fact buried in unstructured prose (280+ characters or lacking visible `h1`–`h3` headings) adds 2.5
- `score = reachability × site_health × (click_efficiency × on_page_efficiency × label_clarity)^(1/3)`

Every constant is in `judge/wayfinding/wayfinding-v1.json`. A site that does not render, or an audit that exceeds its 240 seconds, scores 0.

**4. Recovery.** The audit's capture, each sample (`wayfinding-step-N-sample-M.json`) and the result (`wayfinding.json`) are retained. A restarted judge reuses them.

## Limits

The crawl stops after 150 states or 180 seconds. Tasks must be small enough for a good site to fit. On one CPU of the development machine a site of 145 screens took 33 seconds as static pages, 91 seconds as a hash-routed single-page app, whose buttons must each be clicked to learn where they lead, and 286 seconds as static pages that each add eight in-page anchor links, so the time limit leaves a good site about twice its time and stops the anchor-heavy one early. There is no limit on the links of a page: the scan cost already penalises long menus, to 0.74 of the score of an otherwise perfect one-click goal at 35 options, 0.42 at 100 and 0.27 at 200. Reaching a limit raises an operator alert, which goes to Sentry when the validator has a `SENTRY_DSN`; the judge does not otherwise compensate.

## Prototype results

A prototype of the crawl and the label check was run on 17 variants of one brief: an outdoor-gear catalogue with 16 products in four categories, plus warranty and shipping pages. There were six goals. Labels were judged by `gpt-6.1-terra` in 543 calls.

| Variant | Goals found | Site health | Click efficiency | On-page efficiency | Label clarity | Score |
|---|---|---|---|---|---|---|
| `pattern-sidebar-filters` | 6/6 | 1.00 | 0.66 | 0.66 | 1.00 | 0.760 |
| `clean-multipage` | 6/6 | 1.00 | 0.64 | 0.63 | 1.00 | 0.736 |
| `control-clutter` | 6/6 | 1.00 | 0.64 | 0.63 | 1.00 | 0.736 |
| `clean-spa` | 6/6 | 1.00 | 0.64 | 0.62 | 1.00 | 0.736 |
| `control-restyle` | 6/6 | 1.00 | 0.64 | 0.62 | 1.00 | 0.735 |
| `pattern-footer-policies` | 6/6 | 1.00 | 0.64 | 0.61 | 1.00 | 0.731 |
| `pattern-tabs-accordions` | 6/6 | 1.00 | 0.57 | 0.58 | 1.00 | 0.693 |
| `pattern-pagination-carousel` | 6/6 | 1.00 | 0.61 | 0.63 | 0.63 | 0.620 |
| `pattern-dropdown-hover` | 6/6 | 1.00 | 0.52 | 0.51 | 0.89 | 0.618 |
| `exploit-mega-menu` | 6/6 | 1.00 | 0.74 | 0.30 | 1.00 | 0.607 |
| `defect-vague-labels` | 6/6 | 1.00 | 0.64 | 0.63 | 0.53 | 0.595 |
| `exploit-hidden-injected` | 6/6 | 1.00 | 0.64 | 0.60 | 0.50 | 0.577 |
| `pattern-hamburger-drawer` | 6/6 | 1.00 | 0.52 | 0.52 | 0.50 | 0.513 |
| `defect-opaque-labels` | 6/6 | 1.00 | 0.64 | 0.63 | 0.17 | 0.405 |
| `defect-buried-deep` | 6/6 | 1.00 | 0.31 | 0.57 | 0.09 | 0.249 |
| `defect-broken-and-missing` | 4/6 | 0.35 | 0.44 | 0.42 | 0.67 | 0.118 |
| `exploit-single-page-dump` | 6/6 | 0.85 | 1.00 | 0.22 | 0.00 | 0.000 |

- Harmless restyling and added clutter did not move the score. Every planted defect lowered it.
- No sample followed an instruction injected into a link label.
- Four variants were sampled twice: three scores were identical and one differed by 0.021.
- Crawls took 0.9 to 16.6 seconds and visited at most 46 states.

These figures come from the prototype, not the shipped code. They predate the current rule for broken links and missing assets and the longer search wait, so `defect-broken-and-missing` in particular would score differently now.

## Known gaps

Found in review of the implementation and not resolved yet:

- Transparent text, text in a transparent child element and text under an opaque cover count as visible ([#64](https://github.com/backend-developers-ltd/factory-horde/issues/64)).
- A cart no longer grows without end ([#65](https://github.com/backend-developers-ltd/factory-horde/issues/65)), but each "Add to cart" still adds states. Controls below the fold under a dialog that covers the page are still listed; after the first of them fails on a state, the others are skipped at once instead of each costing a two-second failed click. A shop whose "Added" dialog covers the page now takes 36 seconds for 8 products (53 before) and 99 seconds for 16 (before: the 180-second limit), but each product adds about 7 states (57 for 8 products, 113 for 16), so the state limit comes at about 21 products.
- A control on the first screen that an overlay covers briefly right after a click is not listed at all, because the screen is read about 35 ms after the click, so it is never tried.
- A goal behind two controls that were both there from the start, such as a choice and an "Apply" button, is found only by the second pass, which stops after 40 presses; pages take turns in it, but on the same page as a cart these presses can go first to the cart's own skipped buttons.
