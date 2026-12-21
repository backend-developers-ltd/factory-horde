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
- Pylon 2.5.1 or newer on a chain at Subtensor runtime 509 or later (mainnet since block 9,750,433, 18 December 2026): the runtime's metadata exceeds 1 MiB, and older releases accept no larger WebSocket message, so every chain call times out.
- Scheduled submitters on every miner (for example a 5-minute cron job), because a writer can overwrite the other mechanism's newest change from a stale read; a run that finds its envelope in place writes nothing.

## Task specification and inference proxy

Tasks are JSON files in `TASK_DIRECTORY` (see [server task files](#server-task-files)). Without `TASK_DIRECTORY`, new rounds use the built-in greeting task, which only localnet relies on. A round that is already admitted keeps the tasks it started with. The validator freezes each task's requirements, `JUDGE_MODE` and the optional `JUDGE_MODEL` (a Claude Code alias or full model ID; empty uses the judge image's default) at admission, so changing the model affects only new rounds. Review is the default. Use `JUDGE_MODE=fixture` explicitly for offline localnet checks. The judge image is the one published for the applied release commit (see [release assets](#release-assets-and-update-behavior)) and is frozen into each round at admission, so a new judge affects only new rounds. The updater starts the release's executor and waits for its health before it restarts Compose, so a judge that uses newer runner actions, such as the website `view` action, never reaches an executor that would refuse them.

Workloads run without a network by default. Factories that call Claude need the inference proxy, which three settings enable together:

- `COMPOSE_PROFILES=inference` (or `alloy,inference`) starts the `inference-proxy` service and creates the internal Docker network `factory-horde-inference`. This profile requires Docker Engine 28 or newer.
- `OPENROUTER_API_KEY` is an OpenRouter API key (`sk-or-…`), which pays for every factory's and judge's model requests. It stays in `.env` on the validator host, readable only by the operator, and reaches only the proxy container. It is never written to `executor.env` or given to a factory.
- `EXECUTOR_FACTORY_NETWORK=factory-horde-inference` makes the executor attach each factory and judge to its own internal network connected only to that configured network's inference proxy and give them `ANTHROPIC_BASE_URL` (`EXECUTOR_INFERENCE_URL`, default `http://inference-proxy:8080`) and the placeholder `CLAUDE_CODE_OAUTH_TOKEN=inference-proxy`. Review mode uses this proxy. A missing proxy setting makes the round ineligible for review weights. The same variable names the network in Compose, so one value keeps both sides in step.

`EXECUTOR_REGISTRY_NETWORK=factory-horde-registry` lets judges install a project's declared dependencies. The same profile starts `registry-proxy`, a Squid forward proxy that tunnels only to `pypi.org`, `files.pythonhosted.org`, `registry.npmjs.org` and Docker Hub, which only the builds of [web applications](#web-application-tasks) use. For one fixed install command, the executor moves the judge's application sandbox from `--network none` onto a job-owned internal network whose only peer is that proxy. Every other sandbox process is killed first, pip runs isolated from the project and installs prebuilt wheels for plain index requirements only, and npm runs without lifecycle scripts or a configurable Git executable, so no project code runs in the sandbox while the network is attached. The executor verifies that the sandbox is back on `none` before any other command. Without this setting, install requests are answered as unavailable and web application tasks cannot be evaluated.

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
host metrics, validator port 9101, authenticated Pylon metrics and the OpenRouter usage
exporter. Its UI binds only
to host loopback. The validator owns `/metrics`, `/livez` and `/readyz` through Nexus;
the executor stays file-only. Readiness distinguishes missing/stale chain, executor
or Docker observations, unreconciled work, incompatible records and unwritable
control/result paths. Pylon acknowledgement is not independent chain proof.

`COMPOSE_PROFILES=alloy` in `.env` adds Grafana Alloy, which scrapes the same four targets and pushes them as OTLP to the company monitoring stack, where they are read in the central Grafana. Without the profile Alloy does not start and nothing leaves the host. The profile needs these `.env` values:

- `METRICS_UPSTREAM_USER` and `METRICS_UPSTREAM_PASSWORD`: the deployment's login on the monitoring server, created there with `./scripts/add_loki_target.sh <server_group> <env>` from `prometheus-grafana-monitoring`.
- `METRICS_UPSTREAM_URL`: the OTLP gateway, `https://alloy.reef.pl` by default.

The login also needs an entry in that repository's `scripts/otel_inventory.yml`; the gateway refuses logins without one. The gateway stamps `client_server_group`, `environment`, `host` and the other identity labels from the inventory, so this repository sets none of them. Series arrive in Mimir as `job="factory-horde/<job>"` (`node-exporter`, `pylon`, `validator`, `openrouter-usage`) with the scrape address as `instance`; filter on `host` to select the machine. Alloy's scrape converter carries no HELP or TYPE, so every family arrives as a gauge; values, `rate()` and `histogram_quantile()` are unaffected. The Alloy configuration is the release asset [`envs/deployed/alloy/config.alloy`](../envs/deployed/alloy/config.alloy).

The `openrouter-usage-exporter` service reports what is left of the OpenRouter budget. With `OPENROUTER_API_KEY` set it reads `GET https://openrouter.ai/api/v1/key` with that key once a minute; a regular key suffices, whereas the account balance (`/api/v1/credits`) would need a management key. Every budget that applies to the key (OpenRouter's `budgets`, such as the workspace budget and the key's own credit limit) is exported by `scope` and `reset_interval` (daily, weekly, monthly or lifetime) as `openrouter_budget_limit_usd`, `openrouter_budget_spend_usd`, `openrouter_budget_remaining_usd` and `openrouter_budget_reset_timestamp_seconds`, and `openrouter_budget_effective{scope,reset_interval}` is 1 for the budget that blocks requests first. `openrouter_key_usage_usd{period="daily"|"weekly"|"monthly"}` is the key's spend in the current UTC period. `openrouter_key_state{state}` is 1 for exactly one of `ok`, `exhausted` (a budget has nothing left), `rejected` (HTTP 401, 402 or 403, e.g. a revoked key) and `unreachable` (no response or another error), with the last HTTP status in `openrouter_key_response_status` (0 without a response) and the time of the read in `openrouter_key_observed_timestamp_seconds`. A truncated or malformed response replaces the previous metrics with `unreachable` until the next poll. The exporter only reads the key's state: a key it reports as `ok` can still be refused when the account itself runs out of credits. Without the key it runs but exports nothing; the validator never receives the key.

With the profile Alloy also sends logs to Loki at `LOKI_URL` (no default; without it only metrics are sent) with the same login, from which Loki takes the server group and `env`: the output of this Compose project's validator and Pylon, the executor's journal (`factory-horde-*.service` units) and the output of the factory and judge containers, which is miners' code output. Streams carry `service_namespace="factory-horde"`, a known JSON `level` and `service_name` `validator`, `pylon`, `executor` or `workload` (factory and judge alike, the job ID in the structured metadata field `job_id`). Alloy gets no Docker socket: it reads Docker's `json-file` logs from a read-only `/var/lib/docker/containers`, where Docker writes the Compose project and service (validator, Pylon) or the job ID (factories and judges) into every line; other containers on the host are dropped. That directory also holds every container's settings, the OpenRouter key in `inference-proxy` included; Alloy can read them but does not send them. It also reads `/var/log/journal` and `/etc/machine-id`. Read positions survive Alloy's recreate in the `alloy-data` volume. A stopped workload's file stays until the retention below removes the container, so short jobs are read after they end. Docker skips output beyond the 3 × 10 MB limit, and Alloy reads only the newest file, so a burst that rotates the file before Alloy reads it loses lines. Docker splits lines over 16 KB into several entries. Containers started before the executor switched to `json-file` keep Docker's `local` format and are not sent. On its first start Alloy sends everything the retained files hold, up to a week of workload output.

Per-miner validator series are labelled with the miner hotkey. The permit, last weight update and incentive come from one Pylon neuron read a minute; Pylon does not expose the weights stored on chain or pending commit-reveal commits, so the validator exports calculated weights and the resulting incentive instead. Evaluated image digests stay in the records. The local Prometheus keeps up to 1 GB of samples. node-exporter runs in the host network namespace, so its network metrics describe the host's interfaces. It listens only on the default Docker bridge address (`docker0`, which `host.docker.internal` resolves to) on `NODE_EXPORTER_HOST_PORT` (default 9100), not on public interfaces; it refuses to start without a `docker0` IPv4 address.

Trace export and remote-write remain disabled; only the `alloy` profile needs upstream
credentials. See [validator operations](../validator/README.md), the
[file protocol](../spec/file-protocol.md), and [localnet monitoring](../localnet/README.md#monitoring).
Keep unresolved requests, stops, ledgers, containers and results for diagnosis.
Restoring Docker access and restarting the same service resumes reconciliation;
missing expected executions are not permission to create replacements.

### Server task files

The installer creates its default `tasks/` directory as the operator without replacing its contents. Set `TASK_DIRECTORY` to an absolute operator-owned directory. The validator discovers every non-hidden regular `*.json` file directly in that directory at each new admission, sorted by filename; no `TASK_FILE` selector is needed. Filenames are descriptive operator choices, such as `todo.json` or `calculator.json`; `current.json` has no special meaning. Each file contains one strict UTF-8 JSON object (at most 1 MiB, without duplicate keys or `NaN`/`Infinity`) with `specification`, optional `requirements`, optional `weights`, optional `check_weight`, optional `wayfinding_goals` (required when `wayfinding-v1` is named in `check_weight`) and optional `app_type` (see [web application tasks](#web-application-tasks)). The directory is mounted read-only at `/tasks` and passed to the validator as `VALIDATOR_TASK_DIRECTORY`.

All discovered tasks run for every miner in every round, with separate factory and judge executions and isolated input/output directories per task. Admission freezes the complete task set before discovery and persists every execution identity before publishing work. Recovery uses that snapshot, including when source files are edited, added or removed. A miner's round score is the plain mean of its category scores, each averaged over the round's tasks by their `check_weight` ([round score across tasks](#round-score-across-tasks)). A miner must have an accepted score for every task to participate; any missing score, whether from a submission failure or unavailable judging, excludes only that miner, and the other miners are still weighted. Existing 90/10 allocation and tie handling apply to the round scores.

Rounds start back to back unless `ROUND_INTERVAL_SECONDS` (at least one round: `GENERATION_SECONDS + CONFIRMATION_SECONDS + EVALUATION_SECONDS`) starts them that far apart; the validator idles in between, and a changed value applies after the start already scheduled. A slot the validator misses until its generation window has closed is skipped, and the previous round keeps supplying weights. Every factory and judge pays for its inference, so `SCORE_REUSE_SECONDS` avoids rerunning unchanged submissions: when the previous round counted an accepted score for a miner's task and the miner's image digest, the task file (name and content, with `JUDGE_MODE` and `JUDGE_MODEL`) and the judge image are unchanged, the new round counts that score again without running the factory or judge, as long as the judge that produced it ran less than `SCORE_REUSE_SECONDS` before. Each unchanged submission is therefore evaluated again once per window; rejected submissions and unavailable evaluations always run again. Both settings are empty by default. The production and Refinery examples start a round every 6 hours and reuse scores for a day, so a new image is evaluated within 6 hours and an unchanged one once a day.

Except for [web applications](#web-application-tasks), a task is judged only through what the judge can run in its networkless application sandbox: Python, Node.js, POSIX shell and headless Chromium with Playwright, plus declared PyPI wheels and npm packages through the registry proxy. For a static website, ask for ready-to-serve files with an `index.html` in the project root (or a single shallowest directory), no build step and no resources from other hosts, which fail offline. `localnet/fixtures/behavioral/site-task.json` is a minimal interactive-website example without fixed visual/wayfinding checks.

Write updates atomically to a hidden (`.tmp`) or non-`.json` temporary file in `TASK_DIRECTORY`, then rename it to its final `.json` name. An empty configured directory, file over 1 MiB, malformed JSON, empty or oversized `specification`, or reserved validator fields (`mode`, `model`) block new admissions while existing rounds continue reconciling. Task files are operator data and are not release assets. When upgrading an installation that used `TASK_FILE`, retain `TASK_DIRECTORY` and remove the obsolete `TASK_FILE` setting. `TASK_SPECIFICATION` and `TASK_REQUIREMENTS` are likewise obsolete: move their task into a JSON file in `TASK_DIRECTORY` and remove both settings.

#### Web application tasks

With `"app_type": "full_stack_web_app"` in the task file, the factory's output is a web application with a `Dockerfile`, under the [full-stack contract](../spec/full-stack-app.md) that a facilitator's customer builds follow as well. The executor builds it, runs it next to an empty Postgres and Redis, and the judge tests it in its browser at `http://localhost/`. Factories see the same field in `/input/task.json`, and while they work they get a Postgres and a Redis of their own and PyPI and npm through the registry proxy, as a customer's build does. A task without the field, or with `"static_website"`, is judged exactly as before.

Factories see only `specification` and that field, so repeat [what the factory delivers](../spec/full-stack-app.md#what-the-factory-delivers) in every web application specification: the `Dockerfile`, HTML on port 80, `DATABASE_URL` and `REDIS_URL` at `db` and `cache`, lasting data in Postgres and the build's registries. A round adds its limits: the existing 64 MiB and 4096 files of a project, `EXECUTOR_BUILD_SECONDS` (default 300) for the build, then 90 seconds until the first answer.

Scoring is the written requirements, with the checks `check_weight` names: `visual-v1`, which then audits the page where a visitor who is not signed in ends up, with any status below 500, `security-v1`, which only web applications can have, and `code-quality-v1`, which reviews their source without running their tests. `wayfinding-v1` is refused. Who pays for a failure:

| What happened | Result |
|---|---|
| No `Dockerfile`, a build that fails twice or is too slow, an image over 3 GiB unpacked, over 20 GiB written to disk by the build or by one run of the application, or no HTML on port 80 in time | Every criterion is unmet and the task scores 0, with the end of the log as the reason and without a model call; the miner stays in the round |
| The build failed and a fixed probe build does not reach Docker Hub, PyPI and npm either, or Docker refuses to start a known image as well | `Review unavailable`, the validator's fault |
| The builder, Postgres or Redis does not start, or the judge's sandbox time ended first | `Review unavailable` |
| The factory crashed or left no output | The miner is excluded from the round, as for every task |

What the host needs:

- `COMPOSE_PROFILES` with `inference` and `EXECUTOR_REGISTRY_NETWORK`, as above, and Docker Engine 28 or newer. Without the registry network the factories of these tasks never start (`factory_not_started`, the validator's fault), which leaves every miner without a score for them in that round.
- The image builder's AppArmor profile, where the host restricts user namespaces, as Ubuntu 24.04 does (`sysctl kernel.apparmor_restrict_unprivileged_userns` prints 1). The build runs in a rootless BuildKit container, which needs them. [`factory-horde-builder.apparmor`](factory-horde-builder.apparmor) allows them to that container only, so leave the restriction itself on. `install.sh` loads the profile. The updater cannot, because it has no root access for it, so on a host installed before this release run once:

  ```sh
  sudo install -m 0644 ~/factory-horde/installer/factory-horde-builder.apparmor /etc/apparmor.d/factory-horde-builder
  sudo apparmor_parser --replace /etc/apparmor.d/factory-horde-builder
  ```

  Until then every web application evaluation ends as `Review unavailable`, with Docker's `unable to apply apparmor profile` in the executor's log; other tasks are not affected.
- Memory: one evaluation holds up to three containers of `EXECUTOR_MEMORY` (the judge, its sandbox and either the builder or the application) plus 1 GiB for Postgres and Redis. With `2g` that is 7 GiB, against 4 GiB for other tasks. A factory holds its own Postgres and Redis too, 1 GiB besides its `EXECUTOR_MEMORY`. `EXECUTOR_MAX_RUNNING_JOBS` counts either as one job.
- One more Docker network per evaluation than other tasks need, besides the short-lived one of the build. A factory uses its inference network for its services, or one of its own without `EXECUTOR_FACTORY_NETWORK`.
- Docker Hub pulls. Docker Hub limits anonymous pulls per address (100 in 6 hours when this was written), and every `FROM` of every build counts, because nothing is cached between builds. An exhausted quota shows up as `Review unavailable`. **Set a login before relying on these tasks:** without one, a single project can use up the quota in its build steps, and every later build of the round then fails. Set `EXECUTOR_DOCKER_HUB_USER` and `EXECUTOR_DOCKER_HUB_TOKEN` to an account used for nothing else, with an access token that may only read public repositories. Images named in a Dockerfile are then pulled with that account's quota, while build steps cannot see the login and only use up the anonymous one. A Dockerfile can still name very many images, so prefer a plan without a pull limit. The executor's own BuildKit, Postgres and Redis images are pinned by digest and pulled only when missing.
- Disk: up to 20 GiB for each build and for each running application, and briefly three times the image's size while it is loaded, so keep about 30 GiB free for every evaluation that may run at once. The limit counts the bytes a container has written, which needs cgroup accounting of block devices (the default on Ubuntu 24.04); the executor logs `disk_writes_not_accounted` where it is missing. It is checked every 2 seconds, so a fast disk overshoots it by a few GiB. Only a storage quota on the host limits disk use strictly.
- Sandbox time: the build and the start can use 6.5 minutes of it, and a build that fails is tried once more; `security-v1`'s probe adds up to 2.5 minutes. Raise `EVALUATION_SECONDS` when judges run out.

What to know about security:

- **Build steps, and factories while they work, can send data out.** The proxy tunnels TLS, so it cannot tell a download from an upload: a factory or a `RUN` step can publish the task text, for example as an npm package, or fetch an application that was built elsewhere. Treat a web application task as known to miners once it has been used, and replace such tasks regularly. Factories of other tasks still reach only their model, and their projects never run with a network attached.
- **Nothing a factory wrote can reach the wallet except by breaking out of its container.** Only Pylon mounts the wallet, but builds and applications run on the same kernel, as factories do. An escape through a flaw in the kernel or in Docker is what remains; only a separate machine for builds would rule it out.
- The builder runs as a user that exists nowhere on the host (UID 1879100000, with 65536 subordinate users from 1880000000), so what escapes from a build owns no file there, unlike UID 1000, which is often the operator. Its system call filter is Docker's default plus the calls for its own namespaces and mounts ([`executor/seccomp.json`](../executor/seccomp.json)), and its only capabilities are `SETUID` and `SETGID`; each build step gets BuildKit's own, stricter filter on top. Rootless BuildKit cannot work under Docker's AppArmor profile and system path masks: its own AppArmor profile only allows user namespaces and confines nothing. It is not privileged, reaches nothing but the proxy and is removed before the application starts.
- The proxy decides by the host name it is asked for and refuses addresses, whose owners could otherwise claim a registry's name in reverse DNS.
- The running application reaches only its Postgres, its Redis and the judge's sandbox: no internet, no inference proxy, no mounts. It keeps only the capabilities that common images need to leave root and to listen on port 80. Labels that its image brings cannot pass for this host's workloads or Compose services.
- Containers, data, image and networks are removed when the evaluation ends, and a factory's Postgres and Redis before its status is final. A factory's `/output` has no disk limit.

`localnet/fixtures/behavioral/webapp-task.json` is a small example. The logs of the last build and of the application stay in the job's runner channel directory as `build.log` and `app.log`.

#### Task JSON schema and validation constraints

Factories receive only `specification` as `/input/specification.md`, and `app_type` in `/input/task.json`. They never see `requirements`, `weights`, `check_weight` or `wayfinding_goals`: those fields stay hidden until the factory is confirmed stopped, when the validator writes `/input/evaluation.json` for the judge.

The validator freezes scoring fields verbatim and enforces only the outer task envelope (`specification`, a known `app_type`, no `mode` or `model`). The judge validates all scoring fields (`judge/judge.py`: `validate_task_file`, `parse_policy`, `parse_wayfinding_goals`); any scoring-field error makes every evaluation in the round fail as `Review unavailable:` (`judge_evaluation_unavailable`), excluding miners and producing no weights. Always validate every new or edited task file with `--validate-task` before deploying it.

| Field | Required | Exact constraints |
|---|---|---|
| `specification` | Always | String of `1` to `200,000` characters, non-empty after stripping whitespace. The only task text visible to factories. |
| `requirements` | Whenever `check_weight` or `weights` is set | Non-empty array of unique, trimmed, non-empty strings (`item == item.strip()`, no duplicates). Graded by the adaptive Claude agent under `task-requirements`. May be omitted only on plain whole-specification tasks that set neither `check_weight` nor `weights` (where `[specification.strip()]` becomes the single criterion). `[]` is rejected. |
| `weights` | No | Array of integers in `1..1000` (booleans rejected), with exact length equal to `requirements`. Equal weight (`1`) per requirement when omitted. |
| `check_weight` | No | Object mapping category names to integers in `1..1000` (booleans rejected). Allowed keys: `"task-requirements"`, `"code-quality-v1"`, `"security-v1"` (web applications only), `"visual-v1"`, `"wayfinding-v1"`. `"task-requirements"` is always scored and defaults to `1` when omitted from `check_weight`. A weight counts both within the task's score and in its category's mean over the round's tasks. Internal check criteria (such as `"render"`, `"layout"`, `"finish"`, `"imagery"`) cannot be weighted individually; any unknown or misspelt key fails evaluation. |
| `app_type` | No | `"full_stack_web_app"` makes this a [web application task](#web-application-tasks), which `"security-v1"` needs, and excludes `"wayfinding-v1"` from `check_weight`. `"static_website"`, which the facilitator gives static websites, changes nothing but what the factory sees. Any other value blocks new admissions. |
| `wayfinding_goals` | Required when `"wayfinding-v1"` is in `check_weight`; forbidden otherwise | Array of `1` to `20` goal objects, each with exact keys `{"id", "goal", "expected_fact", "topic_terms"}` (no extra or missing keys). |

Each entry in `wayfinding_goals` has exact schema constraints:

- `id`: unique across the task, `1` to `64` characters, matching `^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$` (lowercase words joined by single hyphens).
- `goal`: trimmed non-empty string, `1` to `500` characters (`goal == goal.strip()`). Describes what a first-time visitor is trying to find; shown to the blinded label-clarity model without `expected_fact` or URLs.
- `expected_fact`: trimmed non-empty string, `1` to `200` characters (`expected_fact == expected_fact.strip()`). Matched case-insensitively and whitespace-normalized (`re.sub(r"\s+", " ", text.lower()).strip()`) against rendered visible text to confirm reachability.
- `topic_terms`: array of `1` to `10` trimmed non-empty strings, each `1` to `100` characters (`term == term.strip()`). At least one `topic_terms` entry must match (case- and whitespace-normalized) on the **same screen** as `expected_fact` so an accidental match elsewhere does not count. In addition, the first whitespace-delimited word of `wayfinding_goals[0].topic_terms[0]` is used to probe any visible search input on the landing page.

Any unknown top-level field (and `mode` or `model`) is rejected. (`protocol_version` defaults to `1` if omitted.)

#### How the checks score projects

Categories are scored in deterministic order: `task-requirements` first, then each enabled check from `check_weight` in alphabetical order (`code-quality-v1`, `security-v1`, `visual-v1`, then `wayfinding-v1`). The task's overall score is the `math.fsum` weighted average `sum(category_weight × category_score) / sum(category_weights)`.

- **`task-requirements`**: Graded by the adaptive Playwright agent (`met=1`, `partial=0.5`, `unmet=0`), averaged with `weights` (`sum(w_i × p_i) / sum(w_i)`), or equally when `weights` is omitted.
- **`visual-v1`** (`judge/visual/visual-v1.json`, `judge/site_audit.py`): Adds four internal criteria (`render`, `layout`, `finish`, `imagery`) scored as `(render + layout + finish + imagery) / 4`.
  - Serves `index.html` (project root, else the single shallowest excluding dot-directories and `node_modules`) offline on localhost, or opens a web application's `/`, and renders at `1280x800` (top and one viewport down), `768x1024`, and `390x844`.
  - `render` checks five automated audit rules: `R1` (decisive) zero failed loading requests (missing `/favicon.ico` ignored, as are a web application's 401 answer to a script that asks whether the visitor is signed in and requests that the page cancels itself), `R2` (decisive) `scrollWidth <= innerWidth + 1` at `1280`, `768` and `390` px, `R3` no `>= 30%` painted text-line overlap at `1280` and `390` px, `R4` at most `20%` of text characters smaller than `12px` at `1280` and `390` px, and `R5` axe-core `color-contrast` failing on fewer than `3` elements or `< 5%` of text elements at `1280` and `390` px.
  - `layout`, `finish` and `imagery` take 5 model checklist samples over 4 yes/no questions each from the three fixed screenshots. Mobile overflow caps `layout` at `partial` (`C1`). `imagery` requires `P1` — at `1280` or `390` px, at least one loaded `<img>`, inline `<svg>`, `<canvas>`, `<video>`, or CSS `background-image` of at least `100×100` px and `22,500` sq px (otherwise `imagery` is `unmet`) — and broken visible images cap `imagery` at `partial` (`C2`).
- **`wayfinding-v1`** (`judge/wayfinding/wayfinding-v1.json`, `judge/wayfinding_audit.py`): Supplies one continuous numeric category score in `[0, 1]`: `reachability × site_health × (click_efficiency × on_page_efficiency × label_clarity)^(1/3)`.
  - Crawls breadth-first in headless Chromium at `1280x800` (with a `390x844` landing check for mobile overflow and above-the-fold navigation) under a `240`-second subprocess bound, stopping at **150 screens (`max_states`)** or **180 seconds (`max_seconds`)** (or `output` if compressed decision screens exceed ~16 KiB). Every page plus every click-opened menu, tab, accordion, dialog or live text change counts as a state. Reaching `states`, `seconds` or `output` stops the crawl (unfound goals count as unreachable), keeps the score, and puts an `alert` in `report.json` logged as `judge_alert` (and sent to Sentry when `SENTRY_DSN` is set).
  - Probes the first visible search input on the landing page with the first word of `wayfinding_goals[0].topic_terms[0]` (`1.5s` after typing, then `1.5s` after pressing Enter); clicks enabled links, buttons, tabs and `<summary>` elements cleanly with cleared cookies/storage per step, except controls already tried on an earlier screen of the same page that is still shown apart from the clicked control and whose words it did not both drop and add to, as a next page does (the control just clicked is pressed again when the text gained a word, numbers ignored, so "Next" works while a cart stops); after the crawl, a second pass of at most 40 presses (`max_second_pass_presses`) tries those skipped controls that could still show a missing goal or a goal in fewer clicks, without raising an alert when it runs out (`#`, `#!` and `javascript:` controls are clicked by DOM index; known-broken static URLs are skipped after failing once; replay checks `state_fingerprint`); ignores elements below `10px` font size or Euclidean RGB color distance `35`.
  - Penalizes broken links/assets, broken search (`×0.75`), mobile overflow or missing above-the-fold mobile navigation (`×0.85`), desktop landing overflow (`×0.85`), option scan load (`k/16 + (max(0, k - 12)/16)^2`), scroll distance, desktop landing pages without visible direct navigation (`visible_direct_nav == 0`, `+1.2`), and facts in unstructured prose (`>= 280` characters or no `h1`–`h3` heading, `+2.5`).
  - Evaluates `label_clarity` across 3 blinded 1-goal-1-state choice samples per shortest-path decision screen (`1.0` clear match, `0.5` ambiguous match, `0.0` miss; product along path). Zero-click landing-page goals get `clarity = 0.0` when unstructured or on a single-page site without direct navigation (`visible_direct_nav == 0` and `states_crawled <= 1`), and `1.0` when structured on a multi-page site.
  - Missing site or `240s` audit timeout scores `0.0` (`unmet`) for `wayfinding-v1` without failing `visual-v1` or `task-requirements`.

- **`code-quality-v1`** (`judge/code-quality/code-quality-v1.json`), for every kind of project: adds five internal criteria (`structure`, `readability`, `robustness`, `setup`, `tests`) scored as their plain mean, each from 3 model samples of 2 or 3 yes/no questions over the project's source (met when all hold, partial when at least half do).
  - Outside web applications the project's own tests run first, 180 seconds each: `python -m pytest` from the project root when it has `test_*.py`, `*_test.py` or `conftest.py` files, after installing its root requirement files and what its root `pyproject.toml` declares (with `dev`, `test`, `tests` and `testing` extras and groups), and `npm test` when a root `package.json` has a real `scripts.test`. No tests found makes `tests` unmet (`T3`), failing ones cap it at partial (`T4`). Installing needs `EXECUTOR_REGISTRY_NETWORK`; without it a project with dependencies makes the evaluation unavailable.
- **`security-v1`** (`judge/security/security-v1.json`, `judge/security_probe.py`), for web applications only: adds five internal criteria (`headers`, `exposure`, `injection`, `authentication`, `authorization`) scored as their plain mean.
  - A fixed probe of the running application checks the entry page's headers (`H1` `nosniff`, `H2` frame protection, `H3` a Content Security Policy, `H4` no version in `Server` or `X-Powered-By`), whether it serves its own sensitive files, `/.env` or `/.git/HEAD` (`E1`, makes `exposure` unmet) or shows stack traces (`E2`), whether markup submitted through up to 12 forms of up to 12 pages appears in a page (`I1`) or quotes cause a database error (`I2`), either of which makes `injection` unmet, and whether session cookies are `HttpOnly` (`A0`).
  - 3 model samples of 11 questions over the source and the probe's findings decide the rest; rules and questions count alike. An application the probe cannot reach leaves every security criterion unmet.

See [the judge guide](../judge/README.md#visual-criteria) for full audit and artifact details, and its [code-quality](../judge/README.md#code-quality-criteria) and [security](../judge/README.md#security-criteria) sections.

#### Authoring `specification`, `requirements` and `wayfinding_goals` together

Because factories see only `specification`, every assumption of `visual-v1`, `wayfinding-v1` and `requirements` must be explicitly stated in `specification`:

1. **Writing `specification` for `visual-v1`**:
   - Require ready-to-serve static files with `index.html` in the project root and no build step.
   - Require 100% offline execution: every stylesheet, script, font and image must be bundled locally or drawn with inline SVG/CSS; forbid external hosts and CDNs.
   - Explicitly ask for meaningful domain imagery (`>= 100×100` px and `>= 22,500` sq px) — `imagery` (`P1`) is always graded.
   - Require clean responsive layout without horizontal overflow at desktop (`1280px`), tablet (`768px`) and mobile (`390px`), legible text (`>= 12px`) and strong contrast.

2. **Writing `specification` for `wayfinding-v1`**:
   - Include **all** concrete catalog, specification, pricing, schedule and policy facts directly in `specification` so every compliant site renders each `expected_fact` alongside its `topic_terms`.
   - Ask for clear multi-page or categorized navigation visible above the fold on both desktop and mobile (not hidden behind a desktop hamburger drawer or dumped onto one unnavigated page).
   - Ask for structured presentation — headings (`h1`–`h3`), product cards, tables and bullet/definition lists (`< 280` chars per text block) — rather than prose walls.
   - Keep the implied state graph well within **150 states** and **180 seconds**. Every distinct page, tab, accordion, dropdown and dialog adds states; a cart counter or list no longer makes states without end, but each "Add to cart" still adds a few, and a dialog that covers the page after each click slows the crawl, so keep catalogs with a cart small: each product of a shop with such a dialog adds about 7 states, which reaches the 150-state limit at about 21 products.
   - If you ask for a landing-page search input, state clearly that typing or pressing Enter filters or navigates cleanly to matching items.

3. **Writing `wayfinding_goals`**:
   - Choose distinctive `expected_fact` values (exact numbers, units, prices, durations) that will not match accidentally on unrelated pages.
   - Match punctuation and hyphens identically between `specification`, `expected_fact` and `topic_terms` — matching normalizes case and whitespace only, not hyphens or symbols (`"eco-mode"` does not match `"eco mode"`).
   - Make `wayfinding_goals[0].topic_terms[0]` start with a strong single-word keyword (such as a product name) because its first word probes any visible search input on the landing page.
   - Phrase `goal` from a first-time visitor's perspective without leaking `expected_fact` or file paths/URLs, since the blinded label-clarity model sees `goal` beside the site's headings and link labels.

4. **Writing `specification` for `code-quality-v1` and `security-v1`**:
   - Ask for automated tests of the main behaviour, including invalid input, that run from the project root with `python -m pytest` or `npm test` without installing the project, and for dependencies declared in root requirement files, `pyproject.toml` or `package.json`, pinned, with a README that explains how to install, run and test the project.
   - For `security-v1`, ask for the headers `X-Content-Type-Options: nosniff`, `X-Frame-Options` or `frame-ancestors` and a Content Security Policy, no version in `Server` or `X-Powered-By`, a production server without debug pages, escaped output, parameterized queries, hashed passwords, CSRF protection and `HttpOnly` session cookies, as far as the application has such parts.

5. **Writing `requirements` and `weights` (`task-requirements`)**:
   - Focus `requirements` on **behavioral, interactive and data-integrity** checks that fixed audits do not test: form validation, calculations, interactive filters/search behavior, sorting and `localStorage` persistence across page reloads.
   - Do **not** repeat `visual-v1` styling/overflow checks or `wayfinding-v1` navigation checks; the adaptive agent is instructed not to re-grade appearance or wayfinding.
   - Write each requirement as an observable public-UI behavior and assign integer `weights` (`1..1000`) when some requirements matter more than others.

#### Examples and validation

Abridged `visual-v1` bakery snippet:

```json
{
  "specification": "Build a static website for Maple Street Bakery ... index.html in the project root ... Include imagery of the bakery's products. Bundle every asset or draw graphics as SVG or CSS; nothing may be loaded from another host.",
  "requirements": ["The home page lists the opening hours Tuesday to Sunday, 7:00 to 15:00."],
  "check_weight": {"task-requirements": 2, "visual-v1": 1}
}
```

In that bakery task, `task-requirements` carries twice the weight of `visual-v1`. If `requirements` scored `1.0` and `visual-v1` missed one `layout` question (`layout = partial = 0.5`, making `visual-v1 = (1 + 0.5 + 1 + 1) / 4 = 0.875`), the task score is `(2 × 1 + 1 × 0.875) / 3 ≈ 0.9583`.

#### Round score across tasks

The task score above is what the judge reports for one task; a miner's round score is built from the category scores instead. Each category's round score is its mean over the miner's tasks that score it, weighted by each task's `check_weight` for it (`sum(task_weight × task_category_score) / sum(task_weight)`). The round score is then the plain mean of those category scores, so every category counts equally however many tasks name it. For example, with three tasks:

| Task | `task-requirements` (weight) | `visual-v1` (weight) | `wayfinding-v1` (weight) |
|---|---|---|---|
| 1 | `0.9` (`1`) | `0.7` (`2`) | |
| 2 | `0.7` (`3`) | `0.85` (`1`) | |
| 3 | `0.6` (`1`) | | `0.5` (`5`) |

`task-requirements` is `(0.9 × 1 + 0.7 × 3 + 0.6 × 1) / 5 = 0.72`, `visual-v1` is `(0.7 × 2 + 0.85 × 1) / 3 = 0.75` and `wayfinding-v1` is `0.5`, so the round score is `(0.72 + 0.75 + 0.5) / 3 ≈ 0.6567`. The means are computed exactly, so a weight that cancels out, as every weight does in a round with one task, never changes the score. A miner with a judge result that has no category weights (fixture mode, or a round judged before this version) scores the plain mean of its task scores and has no category scores.

Complete task example combining `task-requirements`, `visual-v1` and `wayfinding-v1`:

```json
{
  "specification": "Build a multi-page static website for Ridgeway Cycle Works, served from index.html in the project root with no build step required. Bundle every stylesheet, script, font and image locally or draw graphics as inline SVG or CSS; nothing may be loaded from external hosts. Include meaningful custom SVG or bundled imagery (>= 100x100 px) on the home page and across the catalog. Design a coherent, professionally finished layout that stays legible (>= 12px body text, strong contrast) with zero horizontal overflow at desktop (1280x800), tablet (768x1024) and mobile (390x844) widths. Provide a visible navigation bar above the fold on both desktop and mobile linking to Home (index.html), Bikes (bikes.html), Lighting & Gear (gear.html), Workshop (workshop.html) and Warranty & Shipping (warranty.html). Present content in structured cards, tables and bullet or definition lists under clear headings rather than long prose paragraphs. On index.html, provide a visible site search input that filters or navigates to matching products or services as the visitor types or presses Enter. Include these exact catalog, service and policy details: on bikes.html, list the Crestline E-7 commuter e-bike ($2,150, weight 18.4 kg, eco mode pedal-assist range 95 km) and the Granite Trail 29 hardtail ($1,390, 120 mm suspension travel); on gear.html, list the Beacon 800 front headlight ($79, 800 lumens, 18 hours runtime on low beam) and the Sentinel U-Lock ($64, 1.35 kg); on workshop.html, show a service menu table with Hydraulic brake bleed ($45), Full seasonal tune-up ($110) and Wheel truing ($35), plus an interactive Frame Size & Tire Pressure Calculator (accepting rider height 140-210 cm and total weight 45-150 kg, rejecting empty or out-of-range inputs with a clear inline error) and a Saved Maintenance Reminders widget (an input labelled \"Maintenance note\", an \"Add reminder\" button that ignores empty input, per-item Delete buttons, and localStorage persistence across reloads); on warranty.html, state that the Frame warranty covers manufacturing defects on bicycle frames for 7 years and standard shipping takes 2 business days (free over $100, $12 flat rate under $100).",
  "requirements": [
    "Using the home page search box for \"Crestline\" surfaces the Crestline E-7 product details without console errors or failed local requests.",
    "The workshop Frame Size & Tire Pressure Calculator displays a recommended frame size and tire PSI for valid inputs and rejects empty or out-of-range inputs with a visible validation error.",
    "Adding a non-empty maintenance reminder on the workshop page displays it in the list while empty input adds nothing, deleting an item removes only that item, and changes persist in localStorage across page reloads."
  ],
  "weights": [1, 2, 2],
  "check_weight": {
    "task-requirements": 2,
    "visual-v1": 1,
    "wayfinding-v1": 2
  },
  "wayfinding_goals": [
    {
      "id": "commuter-ebike-range",
      "goal": "Find the eco-mode pedal-assist range for the Crestline E-7.",
      "expected_fact": "95 km",
      "topic_terms": ["Crestline E-7", "eco mode"]
    },
    {
      "id": "headlight-low-runtime",
      "goal": "Check how long the Beacon 800 headlight runs on low beam.",
      "expected_fact": "18 hours",
      "topic_terms": ["Beacon 800", "headlight"]
    },
    {
      "id": "brake-bleed-fee",
      "goal": "Find the workshop fee for a hydraulic brake bleed.",
      "expected_fact": "$45",
      "topic_terms": ["Hydraulic brake bleed", "brake bleed"]
    },
    {
      "id": "frame-warranty-coverage",
      "goal": "Find out how long manufacturing defects on bicycle frames are covered.",
      "expected_fact": "7 years",
      "topic_terms": ["Frame warranty", "warranty"]
    }
  ]
}
```

Validate any candidate task file before placing it in `TASK_DIRECTORY`:

```sh
# From a repository checkout:
uv run --project validator python judge/judge.py --validate-task /path/to/task.json

# Or on a validator server, against the installation's pinned judge image:
( . ./judge.env && docker run --rm -v /path/to/task.json:/task.json:ro "$VALIDATOR_JUDGE_IMAGE" --validate-task /task.json )
```

A valid file prints `{"event": "task_valid", ...}` with its expanded criteria count and category weights and exits `0`.
