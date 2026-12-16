# FactoryHorde operator installation

The installer and updater use the common Compose application and one host systemd
executor. Historical localnet acceptance used the [immutable candidate](../envs/candidate/README.md). Refinery uses the same operator release path with its own chain settings and current published images. [End-to-end acceptance](../spec/evidence/task17-acceptance.json)
passed in a separate installation on the existing user-selected VM. Follow the
[packaged reproduction sequence](../localnet/README.md#packaged-candidate-acceptance-on-this-vm).
Mainnet subnet 12 uses [`production/`](../production/README.md).

## Published operator installation

Releases are pushed to `deploy-validator-<chain>` branches, as [the deployment procedures](../knowledge/validator.deploy.md) describe. On the operator host, select the branch explicitly and resolve it once before downloading the installer. The installation directory is runtime state, not a Git checkout.

```sh
RELEASE_REF=deploy-validator-production # deploy-validator-refinery on Refinery
RELEASE_SHA=$(git ls-remote https://github.com/backend-developers-ltd/factory-horde.git "refs/heads/$RELEASE_REF" | cut -f1)
test "${#RELEASE_SHA}" -eq 40
RELEASE_URL="https://raw.githubusercontent.com/backend-developers-ltd/factory-horde/$RELEASE_SHA"
BOOTSTRAP=$(mktemp -d)
curl -fsSL "$RELEASE_URL/installer/install.sh" -o "$BOOTSTRAP/install.sh"
curl -fsSL "$RELEASE_URL/installer/release.py" -o "$BOOTSTRAP/release.py"
# Prepare a literal operator environment file before running this command.
bash "$BOOTSTRAP/install.sh" "$HOME/factory-horde" --env-file "$HOME/operator.env" --ref "$RELEASE_REF"
```

The updater selects the validator and the judge published for the release commit, so no image setting exists on the server and a release needs no change there. Installations from before this may still have a `JUDGE_IMAGE` line in `.env`; it is no longer read, so delete it.

An installation that follows the previous release branch (`deploy-config-<chain>`) keeps following it until it is switched once, after it has applied a release with this updater: `~/factory-horde/installer/update_compose.sh ~/factory-horde --ref deploy-validator-<chain>`.

The first installation validates and applies a complete release; subsequent cron runs follow the chosen configuration branch. If a release changes the manifest's asset set, bootstrap the new installer as above and rerun installation against the existing directory; its `.env`, wallet paths and data are preserved.

## Requirements and ownership

Use Linux amd64, Python 3.14 at `/usr/bin/python3.14`, Docker with Compose 2.24 or newer, systemd,
cron, sudo, Git and Bash. Run installation as the non-root operator with Docker
access. `install.sh` takes an explicit environment file and release selection;
there is no default public network or subnet. The operator owns the installation,
shared data and workload output with matching numeric UID/GID. Default resources
are 512 MiB, one CPU, 128 PIDs, a 64 MiB `/tmp`, 32 executor workers and two-second polling.

The installation directory defaults its data root to `<installation>/data` and
mounts that root into the validator at `/var/lib/factory-horde`. Choosing
`$HOME/factory-horde` therefore gives `$HOME/factory-horde/data`. An explicit
`FACTORY_HORDE_DATA_ROOT` is supported outside localnet; localnet requires its
`data` and `wallets` below the isolated installation. Canonical absolute paths may
contain letters, numbers, slashes, dots, underscores and hyphens, with no symlinks.

The executor runs from `<installation>/executor/executor.py`, with only its resource
and factory network settings in `executor.env`. It has no package installation or virtual environment.
Its system unit uses the configured operator/primary group, Docker supplementary
group, `UMask=0027`, a read-only system/home view and writes only under its data
root. Docker access grants host-level control and belongs to the trusted executor.
The validator has no Docker socket or wallet mount. Pylon alone mounts wallets
read-only; workload containers receive only their assigned input/output/report paths.

Initial installation uses administrator privileges to install/enable the system
unit, a sudoers rule and `/etc/cron.d/<service>`. The fifteen-minute cron entry runs
as the non-root operator and writes `<installation>/update.log`. Its only added
sudo privilege is exactly:

```text
<operator> ALL=(root) NOPASSWD: /usr/bin/systemctl restart <service>.service
```

The updater uses `sudo -n`; it cannot depend on an interactive password or cached
sudo session. A system-unit or service identity/path change requires rerunning the
installer with administrator privileges. Runtime resource changes in `.env` update
`executor.env` and restart that same unit. There is no broad systemctl grant.

## Release assets and update behavior

`installer/release.py` is the standard-library helper behind the existing shell
entrypoints. A remote selection is either a full Git commit SHA or an explicit
`deploy-validator-*` branch. A branch resolves once with `git ls-remote`; all downloads
then use that same SHA. When that release ships a different `installer/release.py`, the installed updater checks it against the release manifest and lets it apply the same SHA, so a release's own update logic, such as new executor settings, takes effect in one run. `installer/release-manifest.json` lists the complete fixed
asset set and its SHA-256 hashes, protocol 1, Linux amd64 and Python 3.14 minimum.
`executor/executor.sha256` publishes the standalone checksum too.

Outside localnet, the release's validator and review judge come from the registry rather
than the manifest. Before changing anything, the updater asks `ghcr.io` (anonymously) for
the digests of `factory-horde-validator:sha-<release commit>` and
`factory-horde-judge:sha-<release commit>`, which `deploy-validator.yml` publishes for
every `deploy-validator-*` commit, and pulls both. If either is not published yet, the
update stops without changes and the next run retries. The validator's digest replaces
the `factory-horde-validator:release` placeholder in the installed
`envs/deployed/docker-compose.yml`, so the installed file pins it; the judge's is written
to `<installation>/judge.env`, which Compose passes to the validator as
`VALIDATOR_JUDGE_IMAGE`. `applied-release.json` records both as `validator_image` and
`judge_image`; a changed image restarts the application like a changed asset. Only
localnet may install a `file://` snapshot, since a snapshot has no published images;
localnet selects its validator and judge with `VALIDATOR_IMAGE` and `JUDGE_IMAGE`.

The updater locks the installation before downloading release assets; only the updater comparison happens earlier. A concurrent invocation exits
75 without changing installed assets. All downloads, checksums, executor protocol,
existing request/stop/status headers and Compose syntax are checked first. The
verified executor is copied to a temporary file on its destination filesystem,
fsynced, renamed atomically and directory-fsynced before the service restarts.
Configuration and updater assets come from the same verified selection. An unchanged
executor is not replaced/restarted unless activation is pending or the service is
inactive. Before replacing executor inputs, `executor-activation.json` durably
records pending activation. Retrying an interrupted or failed update completes the
restart even if installed bytes already match. Compatible detached workloads keep running;
requests, permanent stops, Docker identities and accepted scores remain in place.
Application updates similarly persist `application-activation.json` before replacing
Compose assets. Pending activation survives interrupted replacement, failed Compose
startup and preparation-only runs; it clears only after `docker compose up --wait`
succeeds. With the `alloy` profile enabled, activation also recreates Alloy to load its mounted configuration; a failure leaves activation pending for the next update. An ordinary update retries activation even when asset bytes already match.

Executor shutdown interrupts local Docker CLI process groups, including a pull
still waiting on the registry, and cancels queued workers. Interrupted calls remain
unresolved; detached containers keep running and the next executor reconciles the
same durable create/start/stop intent. The pull's normal timeout remains 600 seconds,
but shutdown checks it every 0.2 seconds. The system unit allows 30 seconds before
forced termination, within the default five-minute confirmation reserve. The unit
uses `KillMode=mixed`: TERM goes to the executor, which interrupts its clients;
systemd's forced termination still covers the whole service group. Installing
the changed unit requires installation privileges; ordinary updates do not replace
system units. The interruptible shutdown also works with an already installed unit.

After replacement, the updater requires a fresh protocol-compatible health record
from the current systemd PID with a successful Docker probe. After restart, its
process start time must also follow the activation attempt; a fresh heartbeat from
the old process cannot clear pending activation. Health failure exits
nonzero, leaves the selected file installed and records the failure in
`applied-release.json`. Repair the configuration or select a working release using
ordinary installation/update commands. There is no automatic rollback, rejected
release tracking or parallel old/new executor. Never delete execution evidence to
force progress.

`.env` remains operator-owned and is preserved on repeated installation. New
installations generate distinct Pylon identity, open-access and metrics tokens;
localnet also generates five miner tokens. Configuration is literal `KEY=value`,
optionally shell-quoted, without duplicate keys or variable/command expansions.
`installation.json` records the selected source/ref, the registry owner the release images
are published under (`ghcr.io/backend-developers-ltd` unless set otherwise), service, Compose project and
fixed service identity; `applied-release.json` records the applied manifest/revision
and health outcome. Do not edit downloaded Compose files: change repository sources
and regenerate their manifest before selecting a release.

For a developer source change, run from the repository root before committing:

```sh
env -u UV_EXCLUDE_NEWER uv run --project validator python installer/release.py manifest "$PWD"
env -u UV_EXCLUDE_NEWER uv run --project validator python installer/release.py manifest "$PWD" --check
```

The updater's tests need a Linux amd64 host; they run the updater and executor with the Python 3.14 that runs them:
`env -u UV_EXCLUDE_NEWER uv run --frozen --project validator pytest installer -q`. Nothing in the
updater is patched: releases download from a loopback HTTP server, branches resolve in a real Git
repository, and newer updaters really take over. Updates get a simulated host (`Host` in `release.py`)
instead of systemd, sudo and Compose; its executor publishes health, so the updater's health check runs
unchanged, and it can fail a restart, stay silent or fail Compose. With `FH_REGISTRY_TEST=1` and Docker,
the image tests also run: they start a local registry on the host network, push small images as a release's
validator and judge, and let the updater look them up and pull them.
CI runs them all on GitHub's latest Ubuntu runner.

A `file://` source with `--ref snapshot` is available for source-checkout development.
It has the same checksum validation but is not an immutable published candidate.
For remote operation, `--ref <full-commit-sha>` selects a fixed release; a
`deploy-validator-*` ref opts into following that branch on subsequent cron checks.

## Isolated installation from a source checkout

The repeatable real installer check builds a separate local chain, wallets, service
and common application stack, using the existing local validator image:

```sh
localnet/build-validator.sh
env -u UV_EXCLUDE_NEWER uv sync --project miner --group bootstrap
env -u UV_EXCLUDE_NEWER uv run --project validator python -m localnet.check_installer
```

It verifies clean/repeated installation, unchanged updates, failed HTTP downloads,
bad checksums, incompatible protocol, concurrent updater exclusion, replacement
while actual factories run, unchanged stops and accepted scores, visible health
failure and ordinary repair. It also runs an actual cron update as a fresh account
with Docker access and only the exact restart grant, checking that a different
system unit cannot be restarted. The check stops its application/executor and
removes its cron/sudoers entries; raw data, logs and chain volumes remain under
`localnet/state/installer-*`, with a public summary in `state/task15-installer.json`.
The temporary permission-check account is removed while its evidence home remains.

For manual use, the startup order is the same installer plus local-chain bootstrap:

1. Prepare a literal operator environment with `ENVIRONMENT=localnet`, `NETUID=2`,
   `BITTENSOR_NETWORK=ws://subtensor:9944`, `MECHANISM_ID=1`,
   `BLOCK_DURATION_SECONDS=0.25`, unused `SUBTENSOR_HOST_PORT`, `PYLON_HOST_PORT`,
   `PROMETHEUS_HOST_PORT` and `NODE_EXPORTER_HOST_PORT`, and an explicit `VALIDATOR_IMAGE` (the local-chain overlay runs it instead of a published release). Other identity/path/token
   defaults are generated. Dispatch and weight writes default to false.
2. Run `installer/install.sh /absolute/installation --env-file /absolute/operator.env
   --ref snapshot --source file:///absolute/source-checkout --service
   factory-horde-demo-executor --project factory-horde-demo --localnet --prepare-only`.
   This installs and starts the executor and prepares the application files/cron.
3. Start only Subtensor with `docker compose --project-name factory-horde-demo
   --env-file /absolute/installation/.env -f /absolute/installation/envs/deployed/docker-compose.yml
   -f /absolute/installation/localnet/compose.yml up -d --wait subtensor`.
4. Bootstrap with `env -u UV_EXCLUDE_NEWER uv run --project miner --group bootstrap
   python localnet/bootstrap.py --env-file /absolute/installation/.env`.
5. Run `/absolute/installation/installer/update_compose.sh /absolute/installation`
   to start the common application. Later invocations use the same command, optionally
   adding `--ref <new-revision>` to select a compatible update.

Prepare-only leaves the application stopped for bootstrap. The normal updater starts
it after bootstrap, including when no release bytes changed. The fifteen-minute cron
entry also invokes that normal updater, so complete bootstrap before its next run.
For an intentionally longer preparation, temporarily disable that installation's
cron entry as the administrator and restore it once bootstrap completes.

For executor-only development/fault fixtures, the existing interface remains:

```sh
installer/install-executor.sh "$PWD/localnet/.env" factory-horde-localnet-executor
systemctl status factory-horde-localnet-executor --no-pager
journalctl -u factory-horde-localnet-executor --no-pager -n 20
```

It validates the source manifest and installs next to the configured data root,
without installing an application cron job. Use the full installer for candidate
acceptance. `prepare-data-root.sh /absolute/data/root` remains the independent
ownership/permissions preparation command.

## Second mechanism beside ComputeHorde

FactoryHorde can run as a second mechanism on ComputeHorde's subnet, with the same miner and validator hotkeys. Both mechanisms share one commitment per hotkey; each rewrites only its own envelope (see [the commitment format](../miner/README.md#commitment-format)). Such a deployment needs:

- `MECHANISM_ID=1` in `.env`, so weights and chain metrics address FactoryHorde's mechanism.
- The shared validator hotkey in `VALIDATOR_HOTKEY`, signed through this installation's own Pylon; ComputeHorde's validator keeps its own.
- Pylon service 2.4.0 or newer, the first release with per-mechanism neuron reads, so incentive and last-update metrics report this mechanism instead of mechanism 0.
- ComputeHorde's miner on a release that accepts 512-byte commitments ([ComputeHorde#880](https://github.com/backend-developers-ltd/ComputeHorde/pull/880) or newer) on every shared miner hotkey before a FactoryHorde envelope with a full image reference is written, and `COMMITMENT_MAX_BYTES=200` for the submitter there. Releases before `ec106a6e` erase `<F:…>` within 5 minutes; later ones without 512-byte support stop updating their manifest beside a commitment over 128 bytes.
- Pylon 2.5.0 or newer, which writes and reads `BigRaw` commitments, for the validator and every miner, since commitments with full image references can exceed the 128 bytes Pylon writes as `RawN`; the validator's Pylon needs it to read them.
- Scheduled submitters on every miner (for example a 5-minute cron job), because a writer can overwrite the other mechanism's newest change from a stale read; a run that finds its envelope in place writes nothing.

## Task specification and inference proxy

Tasks are JSON files in `TASK_DIRECTORY` (see [server task files](#server-task-files)). Without `TASK_DIRECTORY`, new rounds use the built-in greeting task, which only localnet relies on. A round that is already admitted keeps the tasks it started with. The validator freezes each task's requirements, `JUDGE_MODE` and the optional `JUDGE_MODEL` (a Claude Code alias or full model ID; empty uses the judge image's default) at admission, so changing the model affects only new rounds. Review is the default. Use `JUDGE_MODE=fixture` explicitly for offline localnet checks. The judge image is the one published for the applied release commit (see [release assets](#release-assets-and-update-behavior)) and is frozen into each round at admission, so a new judge affects only new rounds. The updater starts the release's executor and waits for its health before it restarts Compose, so a judge that uses newer runner actions, such as the website `view` action, never reaches an executor that would refuse them.

Workloads run without a network by default. Factories that call Claude need the inference proxy, which three settings enable together:

- `COMPOSE_PROFILES=inference` (or `alloy,inference`) starts the `inference-proxy` service and creates the internal Docker network `factory-horde-inference`. This profile requires Docker Engine 28 or newer.
- `OPENROUTER_API_KEY` is an OpenRouter API key (`sk-or-…`), which pays for every factory's and judge's model requests. It stays in `.env` on the validator host, readable only by the operator, and reaches only the proxy container. It is never written to `executor.env` or given to a factory.
- `EXECUTOR_FACTORY_NETWORK=factory-horde-inference` makes the executor attach each factory and judge to its own internal network connected only to that configured network's inference proxy and give them `ANTHROPIC_BASE_URL` (`EXECUTOR_INFERENCE_URL`, default `http://inference-proxy:8080`) and the placeholder `CLAUDE_CODE_OAUTH_TOKEN=inference-proxy`. Review mode uses this proxy. A missing proxy setting makes the round ineligible for review weights. The same variable names the network in Compose, so one value keeps both sides in step.

`EXECUTOR_REGISTRY_NETWORK=factory-horde-registry` lets judges install a project's declared dependencies. The same profile starts `registry-proxy`, a Squid forward proxy that tunnels only to `pypi.org`, `files.pythonhosted.org` and `registry.npmjs.org`. For one fixed install command, the executor moves the judge's application sandbox from `--network none` onto a job-owned internal network whose only peer is that proxy. Every other sandbox process is killed first, pip runs isolated from the project and installs prebuilt wheels for plain index requirements only, and npm runs without lifecycle scripts or a configurable Git executable, so no project code runs while the network is attached. The executor verifies that the sandbox is back on `none` before any other command. Without this setting, install requests are answered as unavailable.

The network has no route to the internet or to the host. The proxy forwards only `/v1/messages*`, to OpenRouter's Anthropic-compatible endpoint (`https://openrouter.ai/api/v1/messages*`), replaces the `Authorization` header with the real key, removes the `oauth-…` beta that Claude Code asks for on its placeholder token from `anthropic-beta`, and answers 404 for any other path. Peer workloads are isolated on separate networks. The proxy applies no per-workload quota, so every factory and judge in a round draws on the same OpenRouter key; set a credit limit on the key in OpenRouter to cap spending. Application checks run in separate networkless containers with 256 MiB each for `/app` and `/tmp`; the executor must confirm their termination before accepting a judge exit.

Real factories usually also need more than the default resources: `EXECUTOR_MEMORY`, `EXECUTOR_PIDS_LIMIT` and `EXECUTOR_TMP_SIZE` (a size such as `64m` or `1g`) apply to factories and judges alike, and memory and PIDs also to each judge's application sandbox. Website judging runs headless Chromium there, which with its Playwright driver and a static server peaked at about 100 tasks and 450 MiB, so the defaults of 128 and `512m` leave little headroom; the production and Refinery examples set 512 and `2g`. `EXECUTOR_JUDGE_RESERVE_SECONDS` (default 180) ends each judge's shared sandbox time budget that long before the judge deadline, leaving time for its final assessment.

`EXECUTOR_MAX_RUNNING_JOBS` (default 4) caps how many factory or judge containers exist at once; a judge's application sandbox shares its slot. Round deadlines never stretch, so set it high enough for every job of a stage (miners × tasks) to run together, within the host's memory and CPU. A job waiting for a slot reports `Waiting for a workload slot` and logs `workload_slot_wait` at error level; one whose window ends before it starts logs `job_never_created`, and its miner is excluded from the round as a validator-side gap (`miner_excluded` at error level), not as a rejected submission. Terminal jobs whose containers Docker left in the created state do not hold a slot.

Stopped factory, judge and judge-application containers are kept for `EXECUTOR_CONTAINER_RETENTION_HOURS` (default 168, one week) so their `docker logs` remain available when a job needs investigating. The executor prunes older ones hourly (`containers_pruned`, or `container_prune_failed` at error level).

Each networked workload gets its own small internal network. Docker's default address pools allow only about 31 networks per host, so give it a dedicated pool before raising the limit, for example in `/etc/docker/daemon.json`:

```json
{
  "bip": "172.17.0.1/16",
  "default-address-pools": [{"base": "10.200.0.0/16", "size": 24}],
  "live-restore": true
}
```

That allows 256 new networks of 254 hosts each; existing networks keep their subnets and `bip` pins the default bridge. Choose a base that overlaps no existing network or host route (`ip -4 route`). `live-restore` keeps containers running across later daemon restarts, but the restart that applies this file still stops all containers unless it was already enabled, so apply it when no factory or judge is running (`docker ps --filter label=factory_horde.job_id` is empty). Validate first with `sudo dockerd --validate --config-file /etc/docker/daemon.json`, then `sudo systemctl restart docker`. Enable the profile and the key before or together with `EXECUTOR_FACTORY_NETWORK`: while the network does not exist, Docker refuses to start factory and judge containers and those jobs fail without a score.

## Error alerts

With `SENTRY_DSN` in `.env` the validator sends every error it logs to that Sentry project, for example `judge_alert`, `judge_evaluation_unavailable`, `miner_excluded` and `round_without_weights`. Leave it empty to only log them.

## Score reports

With `SCORE_REPORT_URL` and `SCORE_REPORT_TOKEN` in `.env` the validator reports each completed round to a
facilitator, which shows the scores on its public subnet dashboard. The body and responses are in
[`spec/score-report.md`](../spec/score-report.md). The URL is the facilitator's `https://<host>/api/v0/scores/reports/`,
and the token is a secret shared with the facilitator's operator, who sets it together with `VALIDATOR_HOTKEY` in the
facilitator's settings (see the [facilitator README](../facilitator/README.md#subnet-dashboard)). Set both or neither; reporting also needs
`VALIDATOR_HOTKEY`, and the validator refuses to start with a URL whose path does not end with `/`. Reporting is voluntary and never affects rounds or weights: the validator reads the retained
records, sends at most ten rounds a minute, oldest first, so rounds already kept are backfilled, and records each
acknowledgement in `control/reports/`. A failed report is retried later; a report the facilitator rejects (400 or
409) is logged at error level and sent again only after a restart. `factory_horde_score_reports_total{outcome}`
counts `acknowledged`, `rejected`, `failed` and `unreachable` reports, and `factory_horde_score_report_seconds`
measures each request.

## Monitoring and recovery

Common Compose uses pinned Prometheus and node-exporter images. Prometheus scrapes
host metrics, validator port 9101 and authenticated Pylon metrics. Its UI binds only
to host loopback. The validator owns `/metrics`, `/livez` and `/readyz` through Nexus;
the executor stays file-only. Readiness distinguishes missing/stale chain, executor
or Docker observations, unreconciled work, incompatible records and unwritable
control/result paths. Pylon acknowledgement is not independent chain proof.

`COMPOSE_PROFILES=alloy` in `.env` adds Grafana Alloy, which scrapes the same three targets and pushes them as OTLP to the company monitoring stack, where they are read in the central Grafana. Without the profile Alloy does not start and nothing leaves the host. The profile needs these `.env` values:

- `METRICS_UPSTREAM_USER` and `METRICS_UPSTREAM_PASSWORD`: the deployment's login on the monitoring server, created there with `./scripts/add_loki_target.sh <server_group> <env>` from `prometheus-grafana-monitoring`.
- `METRICS_UPSTREAM_URL`: the OTLP gateway, `https://alloy.reef.pl` by default.

The login also needs an entry in that repository's `scripts/otel_inventory.yml`; the gateway refuses logins without one. The gateway stamps `client_server_group`, `environment`, `host` and the other identity labels from the inventory, so this repository sets none of them. Series arrive in Mimir as `job="factory-horde/<job>"` (`node-exporter`, `pylon`, `validator`) with the scrape address as `instance`; filter on `host` to select the machine. Alloy's scrape converter carries no HELP or TYPE, so every family arrives as a gauge; values, `rate()` and `histogram_quantile()` are unaffected. The Alloy configuration is the release asset [`envs/deployed/alloy/config.alloy`](../envs/deployed/alloy/config.alloy).

Per-miner validator series are labelled with the miner hotkey. The permit, last weight update and incentive come from one Pylon neuron read a minute; Pylon does not expose the weights stored on chain or pending commit-reveal commits, so the validator exports calculated weights and the resulting incentive instead. Evaluated image digests stay in the records. The local Prometheus keeps up to 1 GB of samples. node-exporter runs in the host network namespace, so its network metrics describe the host's interfaces. It listens only on the default Docker bridge address (`docker0`, which `host.docker.internal` resolves to) on `NODE_EXPORTER_HOST_PORT` (default 9100), not on public interfaces; it refuses to start without a `docker0` IPv4 address.

Trace export and remote-write remain disabled; only the `alloy` profile needs upstream
credentials. See [validator operations](../validator/README.md), the
[file protocol](../spec/file-protocol.md), and [localnet monitoring](../localnet/README.md#monitoring).
Keep unresolved requests, stops, ledgers, containers and results for diagnosis.
Restoring Docker access and restarting the same service resumes reconciliation;
missing expected executions are not permission to create replacements.

### Server task files

The installer creates its default `tasks/` directory as the operator without replacing its contents. Set `TASK_DIRECTORY` to an absolute operator-owned directory. The validator discovers every non-hidden `*.json` file directly in that directory at each new admission; no `TASK_FILE` selector is needed. Filenames are descriptive operator choices, such as `todo.json` or `calculator.json`; `current.json` has no special meaning. Each file contains one JSON object with `specification`, an optional ordered `requirements` list, optional `weights` and an optional `check_weight` object. The directory is mounted read-only at `/tasks` and passed to the validator as `VALIDATOR_TASK_DIRECTORY`.

All discovered tasks run for every miner in every round, with separate factory and judge executions and isolated input/output directories per task. Admission freezes the complete task set before discovery and persists every execution identity before publishing work. Recovery uses that snapshot, including when source files are edited, added or removed. The round score is the equal-weight mean of a miner’s task scores. A miner must have an accepted score for every task to participate; any missing score, whether from a submission failure or unavailable judging, excludes only that miner, and the other miners are still weighted. Existing 90/10 allocation and tie handling apply to the mean scores.

Rounds start back to back unless `ROUND_INTERVAL_SECONDS` (at least one round: `GENERATION_SECONDS + CONFIRMATION_SECONDS + EVALUATION_SECONDS`) starts them that far apart; the validator idles in between, and a changed value applies after the start already scheduled. A slot the validator misses until its generation window has closed is skipped, and the previous round keeps supplying weights. Every factory and judge pays for its inference, so `SCORE_REUSE_SECONDS` avoids rerunning unchanged submissions: when the previous round counted an accepted score for a miner's task and the miner's image digest, the task file (name and content, with `JUDGE_MODE` and `JUDGE_MODEL`) and the judge image are unchanged, the new round counts that score again without running the factory or judge, as long as the judge that produced it ran less than `SCORE_REUSE_SECONDS` before. Each unchanged submission is therefore evaluated again once per window; rejected submissions and unavailable evaluations always run again. Both settings are empty by default. The production and Refinery examples start a round every 6 hours and reuse scores for a day, so a new image is evaluated within 6 hours and an unchanged one once a day.

A task is judged only through what the judge can run in its networkless application sandbox: Python, Node.js, POSIX shell and headless Chromium with Playwright, plus declared PyPI wheels and npm packages through the registry proxy. For a static website, ask for ready-to-serve files with an `index.html` in a stated directory, no build step and no resources from other hosts, which fail offline; state visual requirements in terms the judge can check on a screenshot, such as a viewport width. `localnet/fixtures/behavioral/site-task.json` is an example.

`check_weight` maps names to weights and decides both which fixed checks the judge runs and how much each part of the score counts. A key that names one of the judge's checks, such as `visual-v1` or `wayfinding-v1`, runs that check. The key `task-requirements` weighs the task's written `requirements`, which are always scored: it is the only key with a default, 1 when absent. Any other key, such as a misspelt check, is refused. The validator freezes the task's scoring fields verbatim; the judge validates them, adds each check's internal criteria from its own definition after the written requirements, with checks in name order, and grades them with a fixed routine instead of exploring the submission, while the agent tests the written requirements. Two checks exist today: `visual-v1` is a single visual category that grades a static website's appearance across four internal criteria (`render`, `layout`, `finish`, `imagery`; defined in `judge/visual/visual-v1.json`); `wayfinding-v1` is a single numeric category measuring website navigation and information findability (`judge/wayfinding/wayfinding-v1.json`) and requires a non-empty `wayfinding_goals` array (`id`, `goal`, `expected_fact`, `topic_terms`) in the task file (`wayfinding_goals` without `wayfinding-v1` is refused). Both routines are described in `judge/README.md`. A `wayfinding-v1` task must be small enough for a good site to be crawled within 65 screens and 45 seconds, counting every page and every menu, tab or dialog a click opens; a crawl that reaches a limit keeps its score but logs a `judge_alert` error (see [Error alerts](#error-alerts)). Because scoring is solely the judge's domain, scoring-field errors (unknown `check_weight` keys, empty or untrimmed requirements, invalid weights, names or `wayfinding_goals`) are detected by the judge rather than at admission and make every evaluation of the round unavailable; validate a candidate file against the installation's judge image with `( . ./judge.env && docker run --rm -v /path/to/task.json:/task.json:ro "$VALIDATOR_JUDGE_IMAGE" --validate-task /task.json )` (or `uv run --project validator python judge/judge.py --validate-task <task.json>` in a repository checkout) before saving it. Factories are given the task as `/input/specification.md`. They see nothing about how it is scored: requirements, weights, checks and `wayfinding_goals` reach only the judge, in an `/input/evaluation.json` that the validator writes after the factory has stopped. The texts and rules of each check are public, in the judge's definition of the check (`judge/visual/visual-v1.json` and `judge/wayfinding/wayfinding-v1.json` in this repository). So for `visual-v1` the brief must state what the routine assumes: every asset is bundled in the project or drawn as SVG or CSS (the site is rendered offline), `index.html` is in the project root, and the site must look professionally designed at 1280 and 390 pixels wide without horizontal scrolling. `imagery` is always graded, so the brief must ask for imagery. A factory that delivers no site gets every visual and wayfinding criterion unmet. For example, abridged, a bakery task reads:

```json
{
  "specification": "Build a static website for Maple Street Bakery ... index.html in the project root ... Include imagery of the bakery's products. Bundle every asset or draw graphics as SVG or CSS; nothing may be loaded from another host.",
  "requirements": ["The home page lists the opening hours Tuesday to Sunday, 7:00 to 15:00."],
  "check_weight": {"task-requirements": 1, "visual-v1": 1}
}
```

The task's score is the weighted mean of categories. `task-requirements` is the written requirements: its score is `sum(weight × points) / sum(weights)` over them, with `weights` (one positive integer of at most 1000 per requirement, in the order of `requirements`; without it every requirement counts equally) and the verdict points met 1, partial 0.5, unmet 0. Each named check is one category of its own (e.g. `visual-v1`), scored by the plain mean of its internal criteria's verdict points (`(render + layout + finish + imagery) / 4` for `visual-v1`). The weights in `check_weight` are positive integers of at most 1000; a check's internal criteria, such as `render`, cannot be weighted. The task's score is then `sum(category weight × category score) / sum(category weights)`. Without `check_weight` no check runs and the requirements, reported as `task-requirements`, are the whole score. With equal category weights and `visual-v1`, one unmet requirement out of nine scores `(8/9 + 1) / 2 ≈ 0.944` and one failed `layout` question (making `visual-v1` score `(1 + 0.5 + 1 + 1) / 4 = 0.875`) scores `(1 + 0.875) / 2 = 0.9375`. This task weights its written requirements twice as much as `visual-v1`:

```json
{
  "specification": "Build a static website for a bakery ...",
  "requirements": ["Shows the opening hours", "Shows the address"],
  "check_weight": {"task-requirements": 2, "visual-v1": 1}
}
```

Write a complete replacement to a hidden or non-JSON temporary file, then rename it atomically to its final `.json` name. An empty configured directory, malformed JSON, an empty or oversized `specification`, or a reserved validator field (`mode`, `model`) blocks new admissions while existing work continues to reconcile. Omitting `requirements` (when neither `check_weight` nor `weights` is set) uses the whole specification; an empty `requirements` list or untrimmed requirement text is rejected by the judge. Task files are operator data and are not release assets. When upgrading an installation that used `TASK_FILE`, retain `TASK_DIRECTORY` and remove the obsolete `TASK_FILE` setting. `TASK_SPECIFICATION` and `TASK_REQUIREMENTS` are likewise obsolete: move their task into a JSON file in `TASK_DIRECTORY` and remove both settings.
