# Deploy procedures

This document describes how the **subnet developer** ships changes to the validator, miner and facilitator
servers.

## One branch per deployable and chain

The validator and the facilitator follow their own branch on each chain. A push to the branch is the release: a
workflow publishes the images built from that commit, and the servers following the branch apply the commit once
its images exist. The miner image is published from one `deploy-miner` branch that no server follows.

| Branch | Workflow | Images published for the commit | Who follows it |
|---|---|---|---|
| `deploy-validator-<chain>` | `deploy-validator.yml` | `factory-horde-validator`, `factory-horde-judge` | the validator updater (`installer/release.py`, cron every 15 minutes) |
| `deploy-miner` | `deploy-miner.yml` | `factory-horde-miner` | nobody: miners pin a published digest (`MINER_IMAGE`, or `SUBMITTER_IMAGE` in factory-horde-demo-miners) |
| `deploy-facilitator-<chain>` | `deploy-facilitator.yml` | `factory-horde-facilitator` | `facilitator/bin/follow-release.sh` (root cron every 5 minutes) |

`<chain>` is `refinery` (Refinery, subnet 11) or `production` (mainnet subnet 12, mechanism 1). Both chains run
the same images: a release that works on Refinery goes to production as the same commit, with the same digests.

Everything a deployable uses ships with it:

- **validator**: the validator and judge images, the host executor (`executor/executor.py`), the installer and
  updater, `envs/deployed/docker-compose.yml` with its Alloy configuration, and every third-party image pinned in
  that file (Pylon, Prometheus, node-exporter, Alloy, Caddy, Squid, Python).
- **miner**: the miner image, which holds the submitter. `miner/docker-compose.yml` is fetched by hand (see
  `miner/README.md`).
- **facilitator**: the facilitator image, the files of `facilitator/` (Compose, nginx and the rest), and the
  runner (`runner/`), which the same follower moves to the same commit, on the facilitator's host or its own.

Pushing a branch publishes nothing for the others. The localnet fixtures (`build-executor-fixture.yml`,
`build-baselines.yml`: the baseline factory and the behavioral control images) are not deployments; they are
published when a change to them reaches `master`.

There is no CI gate in the deploy workflows: a branch receives only commits that were reviewed and merged to
`master`, where the QA workflows run.

## Images are pinned by digest

> **Every image a server runs is named by `@sha256:<digest>`**, the manifest digest the registry reports.
> Tags like `:sha-<commit>`, `:tree-<hash>`, `:1.4.0` or `:latest` can be moved by anyone with push rights to
> the package, so they are read once, to learn the digest, and never used again.

Third-party images are pinned by digest in the repository's Compose files. The images built from this
repository cannot be pinned in the commit they are built from, so the deploy workflows tag each one
`sha-<commit>`, and the server's updater reads that tag **once**, when it applies the commit:

- The validator updater replaces the `ghcr.io/backend-developers-ltd/factory-horde-validator:release` placeholder
  in the installed Compose file with the digest reference. The installed file therefore pins the image, and manual
  `docker compose` commands on the server use it. `applied-release.json` records the digests.
- The facilitator's follower writes the digest into `facilitator/docker-compose.override.yml`, which Compose
  reads next to `docker-compose.yml`.
- A miner copies the digest from the `deploy-miner` run's summary into its own configuration.
- Each image is built once per source tree (`<image>:tree-<git tree hash>` of its build context) and retagged
  for every commit (`.github/workflows/publish-image.yml`). A release that leaves a component's sources
  unchanged keeps its digest, so the component is not restarted, and the same commit on two branches gets the
  same bytes. A `sha-<commit>` tag, once published, is never moved by the workflow: a run that cannot tell
  whether the image is published, because the registry failed to answer, stops without building, and a later
  push or a re-run of the workflow publishes the commit. Runs for the same image and commit wait for each
  other; runs for different commits are independent, so none is dropped while another is queued.

Until every image of a commit is published, an updater changes nothing and retries on its next run. A
deployable's servers therefore never run a half-published release. The new GHCR packages
(`factory-horde-validator`, `factory-horde-miner`, `factory-horde-facilitator`) must be public: the updaters pull
anonymously. Make a package public in its GitHub package settings after its first publication.

## Releasing

1. Merge the change to `master` through a pull request. If it changes any file a release manifest lists, the
   pull request regenerates the manifest:

   ```sh
   env -u UV_EXCLUDE_NEWER uv run --project validator python installer/release.py manifest "$PWD"
   env -u UV_EXCLUDE_NEWER uv run --project validator python installer/release.py manifest "$PWD" --check
   ```

2. Push the reviewed commit to the Refinery branch of each deployable it changes, and watch its workflow
   publish the images (the run's summary names each digest). Confirm the current branch before every push:

   ```sh
   git branch --show-current
   git push origin HEAD:deploy-validator-refinery
   git push origin HEAD:deploy-facilitator-refinery
   ```

3. Check the Refinery servers once their cron has run: the validator's `applied-release.json` and `update.log`,
   and the facilitator's follower log and `https://<host>/alive/`.
4. Push the same commit to the production branches. Pushing both chains at once skips the Refinery trial.

A submitter change is released by pushing the commit to `deploy-miner` (`git push origin HEAD:deploy-miner`) and
then changing the miners' pinned digest: `SUBMITTER_IMAGE` in factory-horde-demo-miners' server `.env`, or
`MINER_IMAGE` for a miner using `miner/docker-compose.yml`.

A branch that is not pushed keeps its servers on the release they run. To return to an earlier release, push
that commit to the branch (`git push --force-with-lease origin <commit>:deploy-<validator|facilitator>-<chain>`): its images
are still published under its `sha-<commit>` tags, so the updater applies it like any other.

### Third-party images

To change a pinned third-party image (Pylon, Prometheus, Alloy, …), look up its digest without pulling it, pin
it, and release as above:

```sh
docker buildx imagetools inspect backenddevelopersltd/bittensor-pylon:2.5.1 --format '{{json .Manifest.Digest}}'
```

Edit the service's `image:` field (`image: backenddevelopersltd/bittensor-pylon@sha256:<digest>`) in each Compose
file that uses it: `envs/deployed/docker-compose.yml`, `miner/docker-compose.yml`,
`facilitator/envs/prod/docker-compose.yml` and `facilitator/envs/dev/docker-compose.yml` share the Pylon pin.
`envs/deployed/docker-compose.yml` is a release asset, so regenerate the installer manifest afterwards
(`uv run --project validator python installer/release.py manifest "$PWD"`, then `--check`). Smoke-test the stack
locally with the new digest before merging.

## The judge follows the validator release

The judge is published with the validator for the same commit, and the updater writes its digest to `judge.env`
in the installation; Compose passes it to the validator as `VALIDATOR_JUDGE_IMAGE`, and each round freezes it at
admission. The updater replaces the executor and waits for its health before it restarts Compose, so a judge
that needs a newer executor, such as for a new runner action, never runs under an older one; rounds admitted
earlier finish with their own judge.

A changed judge pauses weights briefly: they use only the newest completed round judged by the configured
judge, so none are set until the first round admitted after the update completes (up to one round interval plus a
round length); the chain keeps the previous weights meanwhile. That round evaluates every miner again, because
scores are reused only under the same judge. Localnet selects its validator and judge with `VALIDATOR_IMAGE` and
`JUDGE_IMAGE` in `.env`.

## Adding an environment

`ENVIRONMENT=production` remains in each server's `.env` for Pylon and OpenTelemetry; it no longer selects
images. Another chain needs only its own branches (`deploy-<deployable>-<chain>`) and servers that follow them.
