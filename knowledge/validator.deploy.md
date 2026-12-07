# Validator deploy procedures

This document describes how the **subnet developer** ships changes to operators.

The deploy is split into **three independent procedures**:

1. **Build a new validator image** — pure CI action, produces an artifact in
   the registry. Nothing changes for the operator. Can be run many times
   without ever promoting.
2. **Promote a validator build** — pins a specific built image into
   `envs/deployed/docker-compose.yml` and ships it to operators. Comes after
   procedure 1.
3. **Promote a non-validator service** (e.g. pylon) — pins a new version of
   another service in `envs/deployed/docker-compose.yml` and ships it. Fully
   independent of procedures 1 and 2; can be triggered by an upstream hotfix
   or required by procedure 2 (when the new validator uses features from a
   newer pylon).

In a typical release that introduces a validator-side feature requiring a new
pylon you run procedure 1, then procedure 3 (to land the pylon bump), then
procedure 2 (to land the validator bump with smoke test on the new pylon). In
the most common case — a plain validator bump — you run procedure 1 followed
by procedure 2 only. A pure pylon hotfix is procedure 3 alone.

## The pinning rule (read this first)

> **All image references — in `envs/deployed/docker-compose.yml`, in `docker
> pull` commands, in smoke tests, anywhere — must use `@sha256:<digest>`, the
> Docker manifest digest reported by the registry.**
>
> Tags like `:v0-latest`, `:sha-<commit>`, `:1.4.0`, `:latest` are **mutable
> from the registry's perspective** — anyone with push rights to that
> repository can later re-point the tag at different bytes. They are used
> **once**, to look up the corresponding digest, and then thrown away. Once
> you have a digest, the registry is contractually obliged to serve those
> exact bytes forever.

This rule applies to the validator image we build ourselves **and** to every
third-party image in the stack (pylon, anything else). There is no "but this
tag is semver, so it's safe" exception — the registry doesn't care about
semver.

The one image not pinned in the repository is the review judge (see
[the judge](#the-judge-follows-the-release)): each server reads its
`sha-<release commit>` tag once, when it applies that release, and from then on
uses only the digest it got.

## V2 topology and release assets

The prototype currently uses pinned official Prometheus and node-exporter images,
authenticated Pylon scraping and the validator's actor-owned metrics/readiness
endpoint. Tracing and remote-write are disabled.

Grafana Alloy is the opt-in `alloy` Compose profile of the same file (`COMPOSE_PROFILES=alloy`,
`METRICS_UPSTREAM_USER`/`METRICS_UPSTREAM_PASSWORD` in `.env`), pinned by digest like every other service.
It scrapes the same targets as Prometheus and pushes OTLP to the company monitoring stack, whose central
Grafana holds the dashboards. Its `envs/deployed/alloy/config.alloy` is a release asset.

The maintained installer consumes `installer/release-manifest.json`, the standalone
executor/checksum, common Compose and installer assets from one resolved Git
revision. A moving `deploy-config-*` branch resolves once before downloading any
asset. Operator updates serialize, verify every checksum and protocol compatibility,
atomically replace the executor on its destination filesystem and restart its exact
system unit. The operator's cron has only that restart sudo grant. A changed system
unit requires installation privileges; unhealthy replacement requires ordinary
repair and is not rolled back automatically. See [installer instructions](../installer/README.md).

Refinery is a production deployment on another chain: it runs the `production` images and sets only its chain, subnet and mechanism differently in `.env`, but follows its own configuration branch, `deploy-config-refinery`, so a release can reach it before mainnet. Its servers consume published assets without a source checkout, using the same installer, configuration and promotion flow as production; see [the Refinery guide](../refinery/README.md).

[Task 16's candidate](../envs/candidate/README.md) uses this build/promotion structure. Production
configuration promotion, subnet-12 deployment and emissions changes remain outside
the prototype. The promotion commands below describe a separate, later authorized
operator release; they are not part of localnet acceptance.

## Branches and what they do

Two independent branches drive the deploy. They are **not** the same thing —
different consumers, different roles:

- `deploy-build-<env>` — triggers the `build-validator.yml` GitHub Actions
  workflow, which builds validator and submitter images and pushes them to the configured
  registry as `<image_registry>/<github_org>/<image_basename>-<env>:v0-latest`
  and `...:sha-<commit>`. Nothing else reads this branch — it exists to fire CI.
  Used by procedure 1. Both builds use pinned base/uv images and frozen project
  locks, then smoke-test each published digest and upload its source/digest metadata.
- `deploy-config-<env>` — the source of truth for what the **operator** pulls.
  Their cron-driven `update_compose.sh` resolves this branch to one SHA, verifies
  the release manifest and applies compatible application/executor assets. The first-time
  `installer/install.sh` is also fetched from here. Used by procedures 2 and 3. A push
  to any `deploy-config-*` branch also runs `publish-judge.yml`, which publishes the
  judge for that commit.

## The judge follows the release

The review judge is built from the release commit itself; nothing pins it and no
procedure promotes it. When a commit reaches a `deploy-config-*` branch,
`.github/workflows/publish-judge.yml` builds `judge/` (once per `judge/` tree, tagged
`factory-horde-judge:tree-<tree hash>`) and tags that image
`factory-horde-judge:sha-<commit>`. A release that leaves `judge/` unchanged therefore
keeps the same judge digest.

When a server's updater applies a release, it looks up `sha-<release commit>` in the
registry, pulls that digest and writes it to `judge.env` in the installation; Compose
passes it to the validator as `VALIDATOR_JUDGE_IMAGE`, and each round freezes it at
admission. If the tag is not published yet, the updater changes nothing and applies
the whole release at its next run. It replaces the executor and waits for its health
before it restarts Compose, so a judge that needs a newer executor, such as for a new
runner action, never runs under an older one; rounds admitted earlier finish with
their own judge. `applied-release.json` records the applied `judge_image`.

A changed judge pauses weights briefly: they use only the newest completed round
judged by the configured judge, so none are set until the first round admitted after
the update completes (up to two round lengths), and the chain keeps the previous
weights meanwhile. A release pinned to a commit that never reached a `deploy-config-*`
branch has no judge until `publish-judge.yml` is run for it (`workflow_dispatch` on a
branch at that commit). Localnet selects its judge with `JUDGE_IMAGE` in `.env`.

## Procedure 1 — Build a new validator image

Trigger: the developer wants CI to produce a fresh validator image from
`master` (or any working branch). This is just CI — nothing is decided about
operators here.

The default environment is `production` (the branch suffix and the validator's
OTel `deployment.environment.name` attribute share this single value); for other
environments substitute `<env>` consistently.

1. Confirm the source branch is green locally (QA gates), `validator/Dockerfile`
   builds, and the container starts.
2. Fast-forward push the source branch to `deploy-build-<env>`:

   ```sh
   git branch --show-current
   git push origin HEAD:deploy-build-production
   ```

   The `build-validator.yml` workflow (triggered on `deploy-build-*`) builds
   the image and pushes it to the registry as `:v0-latest` and `:sha-<commit>`.
3. Verify in GitHub Actions that the job succeeded and the image landed in the
   registry under `:sha-<commit>`.

Procedure ends here. The artifact exists in the registry; the operator sees
nothing new.

## Procedure 2 — Promote a validator build

Trigger: the developer wants operators to start running a specific image that
was already built in procedure 1.

**Prerequisite:** if this validator release relies on a feature only present
in a newer pylon (or any other service), run **procedure 3 first** for that
service. Otherwise the smoke test in step 2 below would test against the wrong
stack.

1. **Look up the Docker digest of the image built in procedure 1** — without
   pulling it:

   ```sh
   docker buildx imagetools inspect \
     <image_registry>/<github_org>/<image_basename>-production:sha-<commit> \
     --format '{{json .Manifest.Digest}}'
   ```

   Save the resulting `sha256:<digest>`. From this point on, the tag
   `:sha-<commit>` is **never used again** — every subsequent command refers
   to the image by its digest.

2. Smoke test under `envs/deployed/docker-compose.yml` with a real `.env`.
   Pull and run **by digest only**:

   ```sh
   docker pull <image_registry>/<github_org>/<image_basename>-production@sha256:<digest>
   ```

   Bring up the full stack and confirm validator and pylon are healthy. This
   is where you decide whether this particular image is promotable.

3. On a feature branch, edit `envs/deployed/docker-compose.yml`, the `validator`
   service's `image:` field:

   ```yaml
   image: <image_registry>/<github_org>/<image_basename>-${ENVIRONMENT:?}@sha256:<digest>
   ```

   This line is the only place the validator image is selected. Operator `.env` files carry no image setting, so promoting the pin is all it takes for every server to move to the new image.

   For a submitter release, pin the published submitter digest in `miner/docker-compose.yml` as part of the same configuration release. Miner operators download and verify that file from the selected revision, then run the new submitter on demand; see [miner installation](../miner/README.md#submitting-from-a-server).

4. Regenerate/check release metadata after changing any listed asset:

   ```sh
   env -u UV_EXCLUDE_NEWER uv run --project validator python installer/release.py manifest "$PWD"
   env -u UV_EXCLUDE_NEWER uv run --project validator python installer/release.py manifest "$PWD" --check
   ```

   Commit (e.g. `chore(deploy): pin production validator to <digest-prefix>`), open a PR against `master`, and promote the reviewed release commit. Usually it goes to Refinery first and, once it works there, the same commit goes to mainnet; pushing both branches at once skips the Refinery trial. Confirm the current branch before every push; never push directly to `master`:

   ```sh
   git branch --show-current
   git push origin HEAD:deploy-config-refinery    # Refinery
   git push origin HEAD:deploy-config-production  # mainnet, once Refinery runs it
   ```

   A branch that is not pushed keeps its servers on the release they run.

   From this point, the cron-driven `update_compose.sh` on operator hosts will
   pick up the new `docker-compose.yml` and — because the `image:` digest
   changed — restart the stack onto the pinned image.

5. Smoke test on a clean Linux host using the explicit environment/revision
   procedure in `installer/README.md`. Confirm validator and Pylon readiness,
   the operator-owned command in `/etc/cron.d/<executor-service>`, executor health
   and the exact selected validator image digest. The initial prototype performs
   this on isolated localnet only.

## Procedure 3 — Promote a non-validator service (e.g. pylon)

Trigger is one of:

- Procedure 2 needs a newer pylon (or other service) — validator started using
  a feature available from, say, `pylon 1.4.0`.
- The developer explicitly wants to bump a service (e.g. upstream CVE hotfix
  for pylon), independently of any validator build.

This procedure does not depend on procedures 1 or 2 and can be run on its own.

Note: `envs/deployed/docker-compose.yml` ships from this template with a real
pylon digest already pinned (not a placeholder). At template bootstrap time
this procedure is therefore optional — only run it if the freshly built
validator needs a newer pylon than the one the template ships with.

1. Pick the target upstream tag (e.g. `backenddevelopersltd/bittensor-pylon:1.4.0`).
2. **Look up the Docker digest for that tag** — without pulling it:

   ```sh
   docker buildx imagetools inspect \
     backenddevelopersltd/bittensor-pylon:1.4.0 \
     --format '{{json .Manifest.Digest}}'
   ```

   Save the resulting `sha256:<digest>`. From here on, the tag `:1.4.0` is
   **never used again**.

3. Smoke test the full stack under `envs/deployed/docker-compose.yml` with a
   real `.env`, pulling the new service **by digest only**:

   ```sh
   docker pull backenddevelopersltd/bittensor-pylon@sha256:<digest>
   ```

   Use the currently pinned validator and any other currently pinned services.
   For pylon, confirm basic health endpoints respond and that the validator
   can talk to it under the operator's open-access token.

4. On a feature branch, edit `envs/deployed/docker-compose.yml`, the relevant service's
   `image:` field:

   ```yaml
   image: backenddevelopersltd/bittensor-pylon@sha256:<digest>
   ```

5. Regenerate/check the release manifest as in Procedure 2, step 4.
   Commit (e.g. `chore(deploy): pin production pylon to <digest-prefix>`), open a PR against `master`, then promote the reviewed release commit as in Procedure 2, step 4:

   ```sh
   git branch --show-current
   git push origin HEAD:deploy-config-refinery    # Refinery
   git push origin HEAD:deploy-config-production  # mainnet, once Refinery runs it
   ```

If procedure 2 needs an accompanying service bump, run procedure 3 first
(landing the service digest commit on `master`), then procedure 2 (the smoke
test runs against the already-pinned new service). If you prefer, both digest
edits can sit in a single commit; the requirement is that the smoke test in
procedure 2 step 2 happens against the stack the operator will end up running.

## Other environments

`production` is the only environment: mainnet and Refinery both run the `-production` images, differing only in the chain, subnet and mechanism settings of their `.env`. They follow separate configuration branches, `deploy-config-production` and `deploy-config-refinery`, so that a release can be tried on Refinery first; both branches only ever receive release commits from `master`.

The branch and image names keep the template's `<env>` suffix so that another environment can be added later with its own `deploy-build-<env>`, `deploy-config-<env>` and `ENVIRONMENT=<env>`. The Compose files hold a single pin, and each environment's images are separate packages with their own digests, so adding one also requires a way to pin each environment separately.

## After done

The template-bootstrap workflow is complete. Day-to-day releases are
independent runs of procedures 1, 2, and 3 — not always in a fixed pair. Pick
the procedures the change actually requires:

- New validator code only → 1 then 2.
- New validator code that depends on a newer pylon → 1, 3, 2.
- Pylon hotfix only → 3.
- Test build, not yet promoting → 1.

Further changes to the subnet itself fall outside this document.
