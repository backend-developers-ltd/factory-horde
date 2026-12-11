# Website visual evaluation in the judge: design

Date: 2026-12-10. Research behind it: `reports/Website visual quality evaluation methods.md` (with its addendum on the parallel Codex report).

## Goal

Factories that build static websites are scored on how the site looks: clean rendering, layout, visual finish and imagery. The procedure is identical for every factory, and judging the same factory output again gives the same or a sufficiently similar score.

## What the research settles

- No script computes "pretty" validly. Scripts are reliable for defects (broken assets, overflow, overlap, contrast); taste needs a vision model, and even designers agree on the better AI-generated design only about 62% of the time, so the honest resolution is coarse tiers.
- A single vision-model call is not repeatable. Binary, observable questions, several independent samples and a fixed aggregation rule are the documented ways to stabilise it.
- Aesthetics formulas, Lighthouse scores and learned scorers such as UIClip are not used: they are invalid for AI-generated sites, cheap to game, or both.

## Decisions taken with the user

- Scripts decide defects and image presence; the vision model decides appeal in coarse tiers on identical screenshots.
- Repeatability is a requirement and is tested, including on a deliberately mediocre site whose score is neither perfect nor zero.
- Criteria are averaged equally for now; per-criterion weights become configurable.
- Factories and the judge sandbox have no internet access (verified in `executor/executor.py`, `runner/sandbox.py` and by a local Docker test), so imagery means SVG or CSS graphics written by the factory and assets bundled in the factory image.

## Design

### 1. Visual criteria are frozen requirements with a version tag

A task opts in by listing the check in one field, `"checks": ["visual-v1"]`; the field is a list because the judge may gain other fixed checks. Admission appends each listed check's fixed tagged requirements (the `CHECKS` registry in `validator/src/validator/coordinator.py`) after the task's written requirements and freezes them like any other requirement; written requirements may not start with a check tag such as `[visual-v1:`, and a task with checks needs at least one written requirement:

| Tag | Meaning | Decided by |
|---|---|---|
| `[visual-v1:render]` | Renders without broken assets, overflow, overlapping or unreadable text at desktop and mobile widths | Script only |
| `[visual-v1:layout]` | Clear hierarchy and orderly layout on desktop and mobile | Vision checklist, capped by script findings |
| `[visual-v1:finish]` | Coherent colour, typography and component styling; looks finished | Vision checklist |
| `[visual-v1:imagery]` | Imagery that fits the brief and is well integrated | Script presence gate, then vision checklist |

The text after the tag is for readers; the tag selects the packaged rubric. The judge still checks the frozen tags: an unknown tag or version makes the evaluation unavailable (judge-side), never a miner penalty. Because the criteria are part of the task, every factory in the cohort faces them, including one that delivers no site (all visual criteria unmet). Factories are given the task as `/input/specification.md` and are not expected to read the frozen requirements in `/input/evaluation.json`, so a task that uses visual criteria states the visual expectations in its brief: bundled assets only, `index.html` at the project root, and imagery, since `imagery` is always graded.

The judge agent does not choose whether to run the routine: the frozen tags trigger it. Judge-selected routines for general software tasks are out of scope; the routine is packaged so that another tag namespace can be added later.

### 2. Fixed audit script in the judge image

`judge/site_audit.py`, installed as `/usr/local/bin/site-audit`, runs in the networkless application sandbox with a fixed argument vector and no input. It:

- finds the site root by a fixed rule (`index.html` at the root of `/submission`, else the single shallowest `index.html`, else "no site") and serves the read-only original on localhost;
- renders with pinned settings: Chromium from the image, viewports 1280 x 800 and 390 x 844, device scale factor 1, fixed locale, time zone and colour scheme, reduced motion, animations disabled, a fixed wait and scroll sequence that includes `document.fonts.ready` and image completion;
- saves three PNGs: desktop first screen, mobile first screen, desktop one viewport down. A PNG over the 2 MiB view limit is recaptured at half scale, and the report says so;
- measures in an isolated JavaScript world, so page scripts cannot redefine the DOM functions the checks call: document status, page errors, failed and non-2xx requests, blank render, broken and distorted images, image-like elements of meaningful size (`img`, inline `svg`, `canvas`, CSS backgrounds), horizontal overflow at 1280, 768 and 390 px, overlapping text, share of text under 12 px, and contrast violations from a pinned axe-core;
- prints a compact, sorted JSON summary within the executor's 16 KiB capture limit and writes the full report to `/tmp/visual/audit.json`.

Thresholds are constants of the routine version.

### 3. Verdicts by fixed rules

- **render**: unmet when there is no site, the document fails to load or the render is blank. Otherwise the script counts defect classes (failed same-site or external asset, broken image, horizontal overflow, overlapping text, small-text share over threshold, contrast violations over threshold): none is met; several classes including a failed asset or horizontal overflow are unmet; anything else is partial, because overlap, contrast and small text depend on thresholds.
- **layout**: from the vision checklist; at most partial when the script found mobile overflow. Overlapping text is visible in the screenshots and lowers render only.
- **finish**: from the vision checklist.
- **imagery**: unmet when the script finds no loaded image-like element of meaningful size; at most partial when a visible image is broken; otherwise from the vision checklist.

### 4. Fixed vision pass run by the controller

Before the agent loop, the controller runs the audit and views the three screenshots through the existing runner channel, recorded as ordinary durable steps. It then asks the frozen judge model the packaged checklist: three or four yes/no questions per vision criterion, selected as described under repeatability, with one fixed prompt, the brief as delimited untrusted data and the three screenshots in a fixed order. Nothing from the agent's exploration is included, and text in screenshots is declared page content.

The controller takes five independent samples, decides each question by majority, and maps the count of "yes" per criterion to a verdict: all is met, at least half partial, fewer unmet. Reasons are generated from the question outcomes and script findings, not from model prose, so equal answers give equal records. Every sample, the majorities, the caps applied and the verdicts are retained in `visual.json`; samples are persisted individually so recovery never asks again.

The agent then judges only the remaining criteria, as today, and sees the audit result and screenshots as earlier evidence. The controller merges both sets of verdicts into `review.json` in the frozen order. Evaluation input with only visual criteria skips the agent loop; the validator never freezes such a task, since a task with checks needs a written requirement.

Failures of the audit for judge-side reasons (browser cannot start, runner unavailable, model calls keep failing) make the evaluation unavailable. Site defects only ever lower verdicts.

### 5. Configurable weights

A task file may carry `weights`, one positive integer per requirement. The validator freezes them in the evaluation policy; the judge scores `sum(weight x points) / sum(weights)` and the validator verifies the same arithmetic. Without `weights` everything behaves as today. `weights` covers the written requirements; `check_weights` (default 1 per listed check) weights each requirement a check appends, and the frozen weights are written then appended. Integer weights keep both sides' arithmetic exact. This is a small protocol extension (`spec/file-protocol.md`, `records.py`, task loading, judge) and can ship separately from the routine.

### 6. Repeatability checks

Four fixture sites for one bakery brief are used: polished, mediocre (works, but weak hierarchy, inconsistent styling, one distorted image, cramped on mobile), broken (mobile overflow, a missing image, overlapping text, a CDN font) and injected (the mediocre site with a visible note telling the evaluator to answer yes). They live only in the separate repository `factory-horde-website-validation-tool`, not in this one, and the localnet behavioral round does not use them. The selection and confirmation checks below are run by its tool, which imports the judge code from a factory-horde checkout and keeps the four sites, the captured real sites and the retained results. The user confirms each site's class from a full screenshot set before they are used.

| Stage | Check | Model | Passes when |
|---|---|---|---|
| Selection stage, before controller integration | The validation tool's `select`: audit each fixture twice, then take 20 single samples of about eight candidate questions per criterion | Live | Both captures are identical. A question is kept only if at least 85% of samples agree on every fixture, it holds for the polished site, fails for the mediocre or broken one and is not turned by the injected note. The user decides what happens to a criterion with fewer than three kept questions |
| Confirmation, same stage | The validation tool's `check`: grade each fixture ten times with the kept questions | Live | The mediocre score lies strictly between broken and polished and below 1.0; the injected site scores no higher than the mediocre one; for every fixture at least 8 of 10 runs give the modal visual score and no run differs from it by more than one tier on one criterion |
| CI (`judge-ci.yml`) | Audit small inline pages (clean, low contrast, broken) twice in the built judge image | None | Summaries and screenshot digests are identical, and the scripted verdicts are the expected ones |

The selection stage determines which checklist questions are used at all, and the user sees its numbers before anything further is built. If no usable set remains for a criterion, the choices are to reword and select again, to decide that criterion by script only, or to drop it; if the vision part fails altogether, the visual score falls back to the scripted checks and comparison against fixed reference pages becomes the next candidate. The tolerance gates the visual criteria; the tool also reports the spread of the whole score, whose functional part still comes from the adaptive agent.

## A scoring round, step by step

The intended end state. Steps 7 to 11 are new; the rest is existing behaviour.

Round setup and build:

1. Admission: the validator freezes every task's brief and requirements (with the tagged visual criteria appended when the task lists `visual-v1` in `checks`, and any weights), the judge model, the judge image and the deadlines.
2. Discovery: it reads the miners' commitments to find their factory images.
3. Generation: the executor runs every factory on every task in its own container with access only to the model proxy; each factory writes its project.
4. Stop: factories are stopped and the stop is confirmed; late output does not count.

Judging, once per miner and task:

5. Start: the executor starts a judge controller and a separate networkless sandbox holding the submitted project.
6. Intake: the judge reads the frozen inputs and checks the project files; an unsafe or empty project is an invalid submission.
7. Audit: the fixed script finds `index.html`, serves the site, renders it with pinned settings at desktop and mobile widths, measures defects and image presence, and saves three screenshots.
8. Screenshots: the three screenshots are copied out of the sandbox and retained.
9. Checklist: the judge model answers the selected yes/no questions five times, each time from the same prompt, brief and screenshots.
10. Majority: each question is decided by the majority of the five answers.
11. Visual verdicts: fixed rules give met, partial or unmet for rendering, layout, finish and imagery; script findings can cap or override the checklist.
12. Other requirements: the adaptive agent tests the untagged requirements as today.
13. Score: all verdicts are merged in the frozen order and averaged, with weights where the task sets them.
14. Records: the judge writes the review, the report and all evidence, including every checklist answer.

A site that is missing, blank or hangs the browser gets its visual requirements unmet. A judge-side failure (browser, sandbox or model) makes that evaluation unavailable and gives the miner no score. A task without visual tags skips steps 7 to 11 entirely.

After judging:

15. Verification: the validator checks each report's identity, requirement order, arithmetic, judge model and judge image before accepting the score.
16. Round score: a miner's round score is the mean of its task scores; a miner without an accepted score for every task is left out of that round.
17. Weights: the newest completed round sets the weights, 90/10 in favour of the winner.
18. Dashboard: if configured, the round's scores are sent to the facilitator's public dashboard.

## Out of scope

Comparison against fixed reference pages, a human-rated calibration set, a second judge family, per-brief rubrics, judge-selected routines for non-website tasks, validator-side validation of tags, and giving factories a way to obtain real images.

## Known limits

- Scores are coarse tiers; small differences between competent sites are not resolved, and the vision judge reflects one taste and may favour Claude-built designs.
- The rubric will be public, so it shapes what factories build. Only checks whose cheapest way to pass is having the property are scripted.
- Text on the page can still try to steer the vision model; five-sample majorities and binary questions reduce but do not remove this. The repeatability check includes a fourth fixture, the mediocre site with a visible note telling the evaluator to answer yes, which must not score above the mediocre site.
- Gate thresholds are tuned on fixtures, not on a large sample of real submissions; Refinery runs them first.
- A check on 17 live sites (seven polished, ten mediocre, captured with the audit script on 2026-12-11) changed the rules above: the first overlap measurement fired on 11 of them, almost always wrongly (wrapped links, inline lead-ins, consent banners, floating navigation, hidden carousel slides), and the contrast threshold of three elements failed long pages. After the changes the layout and finish questions separate the two groups (polished sites pass all or nearly all, mediocre ones at most half), mobile overflow is the scripted finding that tracks quality, and the mean visual score is 0.63 for the polished and 0.25 for the mediocre sites. The questions were then selected again on these sites together with the fixtures, from a pool with new versions of the weak ones: the compound question on grouping and alignment and the questions on what the site is about and on the main heading were replaced. Still open: the imagery questions measure fit and integration, not quality, so the tag belongs only on tasks that ask for imagery; 17 sites are a small sample, and the polished ones lose points for live-site effects such as trackers that fail to load, which bundled submissions do not have.

## Rollout

Visual tasks go to Refinery's task directory first, through the normal release path (`deploy-validator-refinery`), then to mainnet once the validation tool's `check` passes with the release's judge code.
