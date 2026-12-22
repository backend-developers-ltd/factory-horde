# FactoryHorde

FactoryHorde is a localnet orchestration prototype for software factories submitted
as immutable public GHCR images. A short-lived miner tool publishes a digest through
its Pylon identity. A containerized Nexus validator freezes submissions into rounds,
and a host systemd executor runs factories and separate judges through Docker.
Versioned shared files preserve requests, permanent stops, execution evidence and
accepted scores across restarts and executor updates.

The baseline remains an offline orchestration fixture. The adaptive judge uses Claude to inspect the submitted project, choose tests, run them in an executor-owned networkless application container and evaluate the results against frozen criteria. Trusted packaged guides cover Python libraries, CLIs, local HTTP services, static websites and [web applications](installer/README.md#web-application-tasks), which the judge drives in headless Chromium with Playwright and inspects through screenshots; a web application is delivered with a `Dockerfile`, which the executor builds and runs next to a Postgres and a Redis on an isolated network; the judge can write its own harnesses and choose follow-up checks without an action-count cap. It retains decisions, observations and reasons, and computes weighted category scores from met/partial/unmet verdicts and configured website checks (`visual-v1`, `wayfinding-v1`). A miner whose judging is unavailable for any task is excluded from that round; the other miners are still weighted. Every discovered task JSON runs for every miner in each round, and a miner's round score is the plain mean of its category scores, each averaged over the round's tasks by their `check_weight`. Task files can change future admissions without rebuilding images. The winner receives 90% of requested weight and the other eligible miners share 10%, with deterministic round-based ties. Explicit fixture mode still supplies random orchestration scores.

## Deployment branches

Merging to `master` deploys nothing. A release is a push of a reviewed `master` commit to a deployment branch;
its workflow publishes the images built from that commit, tagged `sha-<commit>`, and the servers that follow the
branch apply the commit once those images exist, running them by digest.

| Branch | Publishes | Followed by |
|---|---|---|
| `deploy-validator-refinery`, `deploy-validator-production` | validator and judge images | each chain's validator updater (`installer/`, cron every 15 minutes), which also ships the executor and the validator's Compose stack |
| `deploy-facilitator-refinery`, `deploy-facilitator-production` | facilitator image | `facilitator/bin/follow-release.sh` (root cron every 5 minutes) on the facilitator's host and on the runner's, which moves the runner to the same commit |
| `deploy-miner` | miner image (the submitter) | nobody: miners pin a published digest, such as `SUBMITTER_IMAGE` in factory-horde-demo-miners |

Release to Refinery first and then the same commit to production:

```sh
git fetch origin
git push origin origin/master:deploy-validator-refinery    # or deploy-facilitator-refinery, deploy-miner
git push origin origin/deploy-validator-refinery:deploy-validator-production
```

[The deploy procedures](knowledge/validator.deploy.md) cover checking a release, rolling back and the
third-party image pins.

## Run the accepted prototype

Follow the [packaged localnet acceptance procedure](localnet/README.md#packaged-candidate-acceptance-on-this-vm)
for installation, isolated bootstrap, five miner submissions, staged rounds,
independent chain readback, failure checks and evidence collection. The
[immutable candidate](envs/candidate/README.md) pins all application images and
installer assets. The [handoff](docs/implementation-handoff.md) records the selected
revisions, evidence and operating limits.

Acceptance passed on the existing user-selected Linux VM, using a separate local
chain, wallets and data root. It includes concurrent factories, separate judging,
validator/executor recovery, updates during detached work, actual mechanism-1 chain
weights and mechanism-0 non-interference. This is an application installation proof
on that host; it makes no clean-OS provisioning claim. See
[task-17 evidence](spec/evidence/task17-acceptance.json) and the
[completed sequential tasks](spec/FactoryHorde-v2-sequential-implementation-tasks.md).

Dispatch and weight writes are independently disabled by default. The selected
schedule is 60 minutes of generation, 5 minutes of stop confirmation and 55 minutes
of evaluation. Acceptance uses shortened stages with the same gates. Unresolved
execution holds new rounds; recovery never deletes evidence to force a rerun or
redraws an accepted score.

Current source also reconciles definitive Docker startup rejections, persists
malformed-report failures, enforces the judge's actual round-end finish cutoff,
and retries pending executor and application activation. Completed executor jobs leave
the worker polling loop after durable publication and reconcile once on restart.
These corrections have focused regression
coverage; the immutable candidate above predates them.

## Repository and operation

- [Validator](validator/README.md): Nexus tasks, round/weight settings, readiness and metrics.
- [Miner](miner/README.md): one-shot submission and exact commitment readback.
- [Baseline factory](miner/factory/README.md) and [judge](judge/README.md): separate published fixture images.
- [Installer](installer/README.md): the standalone host executor, common Compose stack, coherent updates and [server task files](installer/README.md#server-task-files) (authoring and validating tasks with the `visual-v1`, `wayfinding-v1`, `code-quality-v1` and `security-v1` checks).
- [Runner](runner/README.md): the facilitator's HTTP access to one factory image's interview and build commands.
- [Localnet](localnet/README.md): isolated chain, source-build development and real-container acceptance tools.
- [Refinery](refinery/README.md): settings and development funding for the shared Refinery development chain.
- [File protocol](spec/file-protocol.md) and [design](subnet_design.md): ownership, durable records and execution policy.
- [Facilitator](facilitator/README.md): the customer web app that interviews a customer, takes payment and delivers the application the winning factory builds, through the [factory runner](runner/README.md) ([how the facilitator uses it](facilitator/docs/factory-protocol.md)).

There are three independent uv projects, `validator/`, `miner/` and `facilitator/`, with Python 3.14
or newer. There is no root Python project or uv workspace. Run `uv sync` in the
relevant project and preserve its dependency-age restriction. The host executor is
one standard-library Python file, the facilitator's runner one standard-library package;
the validator has no Docker socket or wallet mount.

FactoryHorde runs on Refinery and as mechanism 1 of mainnet subnet 12 ([production](production/README.md)); emission
splits are left to the subnet owner. Quality calibration,
stronger isolation, private/encrypted submissions, automatic rollback, scale/storage
systems and TEE remain future work.

Origin: the Copier-rendered Nexus subnet template.
