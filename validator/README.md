# FactoryHorde Validator

The validator runs inside the common Compose stack. Nexus observes actual blocks
through Pylon and atomically records `control/chain-observation.json` in the shared
data root. This proves chain connectivity; it is not full executor/application
readiness. Dispatch defaults to disabled. Enabling it requires `VALIDATOR_HOTKEY`, `VALIDATOR_JUDGE_IMAGE` (in deployments, the updater supplies the judge published for the release) and the Pylon identity name/token, in addition to normal chain and data-root settings.

The pinned Nexus `mechanism-id` revision, Pylon versions and verified API checks are
documented in [dependency selection](../spec/dependency-selection.md).
The [file protocol](../spec/file-protocol.md) supplies typed records and atomic
publication. Host factory/judge execution and recovery are verified. The result
repository validates confirmed clean factory/judge termination and linked reports,
then persists an immutable decision and score. Its public Nexus store/provider
keeps original result IDs, Docker times and completion-block metadata across replay.
The factory and evaluation Nexus tasks share this provider and use separate instances
of a nonblocking file communicator. Input publishes or reobserves a frozen request;
poll ticks deliver results on the original context. Five consecutive file errors
emit an explicit framework error; unconfirmed jobs remain pending. A new context
can resubscribe to the same durable job without executing it again. Both tasks use
one attempt, distinct node IDs and Nexus-installed block clocks. Automatic round
input comes from the persisted wall-clock coordinator.

The coordinator saves `control/schedule.json` before discovery, including a pending
round identity and absolute deadlines. Restart completes that admission, prepares
the same inputs and reobserves the same jobs. Factory completion cannot launch a
judge before evaluation. Failed factories and missing required output receive a
retained skipped-evaluation reason. Due stops remain permanent even when observation
fails. A corrupt job does not prevent stopping other jobs. Old unresolved factories
or judges prevent another round; skipped slots are not replayed later.

Default windows are generation 3,600 seconds, confirmation 300 seconds and
evaluation 3,300 seconds. Evaluation reserves its final 300 seconds for judge stops;
stop grace defaults to 60 seconds. Configure `VALIDATOR_GENERATION_WINDOW`,
`VALIDATOR_CONFIRMATION_WINDOW`, `VALIDATOR_EVALUATION_WINDOW`,
`VALIDATOR_JUDGE_STOP_RESERVE` and `VALIDATOR_STOP_GRACE_SECONDS`; duration values
accept integer seconds or ISO durations. Existing plans keep their frozen timing
when configuration changes. Fully settled results may complete during evaluation,
but the next round still waits for its scheduled slot. Unresolved rounds may retain
usable scores after their end while continuing to hold admission.

With dispatch enabled, the head-to-head actor (`head_to_head.py`) ranks each round's
top group (solo scores within 0.1 of the best) once its judging has settled. For
every pair and every task whose solo evaluations both kept the visual check's three
screenshots, it asks the solo judge's model through `inference-proxy` which site
looks better, twice with the sites swapped, and retains the verdict in
`control/comparisons/`; speed is the factories' run time. It writes
`ranking.json` in the round directory, empty for fixture rounds or a top group of
one. A settled round completes only once that file exists, or at its end as before:
when the model cannot be reached, the pair is asked again every minute and the round
ends without a ranking. Weights still follow the highest solo score.

Rounds start back to back by default. `VALIDATOR_ROUND_INTERVAL` (at least one round
long) starts them that far apart instead, leaving the validator idle in between; a
changed interval applies after the start already scheduled. A slot is admitted late
only while its generation window is open; otherwise it is skipped, so the previous
round keeps supplying weights rather than an empty round.

`VALIDATOR_SCORE_REUSE_WINDOW` counts unchanged submissions again instead of rerunning
them. At admission, a task execution whose miner, image digest, frozen task (text and
scoring policy, including mode and model) and judge image match the previous completed
round's is marked `reused` when that round counted an accepted score for it, and the
judge that produced the score ran less than the window before this round. A reused
execution publishes no inputs or jobs; the round outcome counts the earlier accepted
result, or, when that result is gone or differs, excludes only that miner as
`evaluation_unavailable` and logs `reused_score_unavailable`, and the next round runs
the execution again. Repeated reuse keeps naming the evaluation that ran, so every unchanged
submission is evaluated again once the window has passed. Rejections and unavailable
evaluations are never reused. Empty disables reuse.

Run only one validator coordinator for a shared data root. Disabling dispatch stops
the coordinator, including stage reconciliation; retained executor requests still
obey their absolute deadlines. Re-enable the same root to resume its round.

A successful score of zero is eligible; failed, forced, nonzero, malformed or
unconfirmed outcomes carry no accepted score. Missing final reports become retained
failures. Unsafe or unreadable artifacts are rejected; genuine host I/O failures
remain unresolved. Accepted decisions survive loss of their raw report without redrawing a
score. Nexus routing targets are observation metadata; miner attribution comes from
the frozen business request. Weighing reads accepted hotkeys, not the router-based
count helpers. Queries use the newest completed round,
independently of epoch ranges used for framework queries. Completed rounds without
unresolved jobs, published requests, confirmed-stopped jobs and validated projections
never change, so each process verifies them once; later coordinator ticks and
readiness samples only revisit open work, keeping per-poll cost independent of history.

Weight writes are separately enabled with `VALIDATOR_WEIGHTS_ENABLED=true` and
Pylon identity credentials. Both Nexus weight opportunity and setter nodes use
`MECHANISM_ID`; the setter shares the factory/evaluation store provider. The gate
skips opportunities without usable registered scores. Only the newest completed
round counts; an older round never stands in for it. Each miner is evaluated
independently: one without an accepted score for every task (failed factory,
invalid submission, unavailable judge) is excluded from that round, and the round
is usable when any miner was fully evaluated and no published judge still lacks a result. Round completion logs validator-side
exclusions and rounds without scored miners at error level. Review rounds must
use the configured judge image. Successful zeros remain eligible.

After filtering accepted scores to registered hotkeys, give one highest-scoring miner 90% and divide 10% equally among the rest; a singleton receives 100%. Ties, including all-zero scores, choose the smallest SHA-256 digest of compact UTF-8 JSON `[str(round_id), miner_hotkey]`, with hotkey as the final collision tiebreaker. This is the accepted first-version implementation choice. Invalid submissions remain excluded, and registration is revalidated before returning the vector. A review round requires the configured judge image digest. No eligible recipients means a skipped write.

`VALIDATOR_WEIGHT_TEMPO` defaults to 360 blocks and must match the subnet;
`VALIDATOR_WEIGHT_EPOCH_OFFSET` defaults to zero. These opportunities do not control
round timing. `control/weight-calculation.json` records the latest calculated
request, not chain inclusion. The [independent localnet check](../localnet/README.md)
reads actual Subtensor weights at a fixed block and accounts for integer encoding.
These weights do not establish final emission percentages.

Use the [localnet guide](../localnet/README.md) to build the validator, bootstrap
isolated identities and start the application. The common Compose file selects the
published [immutable candidate](../envs/candidate/README.md); the developer helper
can instead supply a local image ID. [Task-17 acceptance](../spec/evidence/task17-acceptance.json)
passed on the existing user-selected VM; the [handoff](../docs/implementation-handoff.md)
links exact revisions and reproduction instructions.

The validator uses structured JSON logs. Common Compose disables trace export and
starts pinned Prometheus/node-exporter services with authenticated Pylon scraping.
A Nexus actor owns the validator HTTP thread on port 9101 and joins it on shutdown.
Prometheus scrapes `/metrics` on the Compose network; no validator HTTP port is
published to the host. The executor stays file-only. Its atomic
`control/executor-health.json` records process start/heartbeat, a bounded Docker
probe and completion of initial job observation. This never substitutes for each
job's terminal Docker evidence. Executor counters/histograms are forwarded from
`control/executor-metrics.json` through the same validator endpoint.

`/livez` answers while HTTP runs. `/readyz` returns JSON with individual checks and
HTTP 200 only when records are compatible/readable, owned control/result paths pass
an actual atomic write/fsync probe, the executor has reconciled, Docker and job
observations are current, and this validator runtime has received a chain beat.
Enabled dispatch additionally requires recent successful coordinator reconciliation.
HTTP 503 includes failing checks and diagnostic errors. Retained chain files cannot
satisfy initial connectivity. Checks expire after
`VALIDATOR_OBSERVATION_MAX_AGE_SECONDS` (default 30), including when actor polling
stalls but HTTP stays live. Common Compose uses this readiness URL for its health
check; an unhealthy state is diagnostic and does not itself stop detached jobs.

Metrics include `factory_horde_round_phase{phase}`, `active_jobs`, `unresolved_jobs`,
`blocked_next_round`, `usable_scores` and `usable_round_age_seconds`, all with the
`factory_horde_` prefix. Age is measured since the latest scored round completed;
`-1` means no such round. Scores here are accepted results; current registration
eligibility is checked separately by the weight gate. Executor/Docker/chain/monitor
age gauges expose stale observations. Interpret job/score gauges only when the
`records` readiness check passes. Labels contain bounded operations/outcomes,
checks and phases; job and round identities stay in records and logs.

For dashboards the same endpoint exports `round_sequence`, `round_miners`,
`round_start_timestamp_seconds`, `round_end_timestamp_seconds`,
`usable_round_sequence`, `usable_score{miner_hotkey,factory}` (the round score, the plain mean of the miner's
category scores, or of its task scores when a result has no category weights), `usable_category_score{miner_hotkey,factory,category}` (the latest scored round's score per
category, averaged over the miner's tasks that have it by each task's weight for it), `calculated_weight{miner_hotkey,factory}` and `weight_calculation_age_seconds` from records.
`factory` is the `OWNER/PACKAGE` of the image the miner committed for the round that produced the value, so a
miner that switches packages starts a new series and the old package keeps its history.
With Pylon identity credentials a separate Nexus actor reads current neurons about once a minute and
exports `chain_view_block`, `chain_validator_permit`,
`chain_validator_last_update_block` and `chain_incentive{miner_hotkey}` (nonzero
values only). Reads use one attempt with a five-second read timeout and cannot block readiness sampling. Failed reads clear the view; observations older than two minutes are omitted at scrape time. Miner
hotkeys and their factories are the only identity labels, bounded by the subnet's UIDs.

`job_terminal` executor logs distinguish pull cancellation/failure from an inspected
factory/judge exit. `job_unresolved` retains host uncertainty. Validator
`job_result_finalized` includes a rejection reason or successful acceptance;
`readiness_changed` explains blocked operation. Result/record operation counters
and histograms expose storage errors. `pylon_weight_submission_acknowledged` and
`factory_horde_pylon_submissions_total` mean only that Pylon accepted the request.
Independently verified effects remain the direct-chain evidence from
`localnet/check_weights.py`; no application metric claims chain inclusion.

Use the [monitoring check](../localnet/README.md#monitoring) to verify executor
staleness, result-store write failure and repair on an idle localnet.

## Observe and restart the accepted installation

Run from the repository root after the packaged acceptance setup. These commands
select that installation's common Compose files and isolated project:

```sh
TASK_INSTALL="$PWD/localnet/state/acceptance"
TASK_COMPOSE=(docker compose --project-name factory-horde-acceptance
  --env-file "$TASK_INSTALL/.env"
  -f "$TASK_INSTALL/envs/deployed/docker-compose.yml"
  -f "$TASK_INSTALL/localnet/compose.yml")
"${TASK_COMPOSE[@]}" ps
"${TASK_COMPOSE[@]}" logs --tail 20 validator
"${TASK_COMPOSE[@]}" exec -T validator /opt/venv/bin/python -c \
  "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:9101/readyz').read().decode())"
env -u UV_EXCLUDE_NEWER uv run --project validator python -m json.tool \
  "$TASK_INSTALL/data/control/schedule.json"
env -u UV_EXCLUDE_NEWER uv run --project validator python -m json.tool \
  "$TASK_INSTALL/data/control/weight-calculation.json"
rg --files "$TASK_INSTALL/data/rounds" | rg '(round|factory-result|result|report)\.json$'
```

Round JSON records the frozen deadlines, cohort, stage and unresolved IDs. Requests,
permanent stops and executor statuses live under `data/control/`; each miner's
round directory holds generated files, judge report and immutable accepted decision.
The weight-calculation file is a request; use the independent chain checker for
inclusion proof. The same host tree is mounted at `/var/lib/factory-horde` inside
the validator. Keep tokens and wallets out of logs and evidence exports.

To resume observation after a service interruption, keep the same data root,
wallets and chain volume, repair Docker/path permissions if necessary, then run:

```sh
sudo systemctl restart factory-horde-acceptance-executor
"${TASK_COMPOSE[@]}" restart validator
"${TASK_COMPOSE[@]}" up -d --no-deps --wait --wait-timeout 180 validator
```

Stopping/restarting the executor leaves detached work intact. Reconciliation reads
its retained Docker identities and terminal ledger. If an expected execution is
missing or its start remains ambiguous, preserve that unresolved record and stop
new admission while diagnosing it. Do not delete a request, permanent stop,
container or result to force progress. There is no operator command that invents
terminal evidence or authorizes a replacement execution.

To apply the installation's selected compatible revision, use
`"$TASK_INSTALL/installer/update_compose.sh" "$TASK_INSTALL"`. See the
[installer guide](../installer/README.md#release-assets-and-update-behavior) for
checksum publication, exact-unit permissions and repair after unhealthy updates.

For development, run the QA gates from `validator/`:

```sh
env -u UV_EXCLUDE_NEWER uv run ruff check --fix
env -u UV_EXCLUDE_NEWER uv run ruff format
env -u UV_EXCLUDE_NEWER uv run basedpyright
env -u UV_EXCLUDE_NEWER uv run pytest -q --tb=line -r f
```

Server task discovery uses `VALIDATOR_TASK_DIRECTORY` (the operator-owned host `TASK_DIRECTORY` in Compose). Admission freezes every non-hidden JSON task before discovery. Each miner receives a separate factory/judge execution for every task. Its score in each category is that category's mean over the tasks that have it, weighted by each task's weight for it, and its round score is the plain mean of its category scores; a miner with a report without category weights (fixture mode, or a judge before them) scores the mean of its task scores instead and has no category scores. The validator is agnostic to scoring mechanics: it freezes each task's scoring fields verbatim alongside `mode` and `model` into `/input/evaluation.json`, which only the judge sees, and accepts `report.json` (score and optional category scores with their weights) based on confirmed clean execution, job attribution, nonempty `checked_files`, and schema bounds. The judge owns all rubric validation, check expansion and category scoring. See the [operator task-file instructions](../installer/README.md#server-task-files). Behavioral evaluations retain per-step decisions, captured observations, assessments and final reasons; see the [judge guide](../judge/README.md).
