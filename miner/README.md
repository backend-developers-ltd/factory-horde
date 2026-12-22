# FactoryHorde submitter

The `miner` command publishes a public GHCR manifest reference as this miner's FactoryHorde commitment envelope through its configured Pylon identity and exits after read-back. It runs no HTTP server, inference, factory job or wallet registration. Pylon owns signing credentials.

```sh
localnet/build-submitter.sh
# Configure PYLON_IDENTITY_TOKEN in your shell without placing it in command history.
docker run --rm --read-only --tmpfs /tmp --cap-drop ALL \
  --security-opt no-new-privileges --network factory-horde-localnet_default \
  --env PYLON_IDENTITY_TOKEN \
  --env PYLON_ADDRESS=http://pylon:8000 --env PYLON_IDENTITY=miner1 --env NETUID=2 \
  "$(cat localnet/state/submitter-image.id)" \
  'ghcr.io/backend-developers-ltd/factory-horde-factory@sha256:8e38b2081f7628ca9dab545fb00ee756e23c1ed5d4d292db0e41c1012acbc8a3'
```

Run this example from the repository root after localnet startup, using miner1's
configured token. The submitter needs network access to Pylon, but no mounted wallet,
Docker socket, callback endpoint or registry credential. See
[localnet's automated five-identity check](../localnet/README.md#public-image-submissions-and-discovery)
for a complete token/configuration fixture. Python development uses `uv sync` inside
`miner/`; `uv run miner --help` describes configuration.

## Submitting from a server

[`docker-compose.yml`](docker-compose.yml) runs a Pylon with one `miner` identity on
loopback and offers the published miner image, which holds the submitter, as a one-shot
service. It reads `.env` beside it (never committed):

| Setting | Meaning |
| --- | --- |
| `ENVIRONMENT`, `BITTENSOR_NETWORK`, `NETUID`, `BLOCK_DURATION_SECONDS` | Chain and subnet |
| `BITTENSOR_ARCHIVE_NETWORK` | Optional node for historical reads, default `BITTENSOR_NETWORK`; `archive` on mainnet |
| `BITTENSOR_WALLET_NAME`, `BITTENSOR_WALLET_HOTKEY_NAME`, `HOST_WALLET_DIR` | Registered miner wallet, mounted read-only into Pylon |
| `MINER_PYLON_TOKEN`, `PYLON_OPEN_ACCESS_TOKEN`, `PYLON_METRICS_TOKEN` | Three distinct secrets, e.g. `openssl rand -hex 24` |
| `MINER_IMAGE` | The submitter to run: a published `ghcr.io/backend-developers-ltd/factory-horde-miner@sha256:…` reference (see below) |
| `FACTORY_IMAGE` | Default image to commit: any public `ghcr.io/OWNER/PACKAGE@sha256:…` reference |
| `COMMITMENT_MAX_BYTES` | Optional cap on the whole commitment, at most the chain's 512 bytes (default); use 200 on a hotkey shared with ComputeHorde |
| `PYLON_HOST_PORT` | Optional override (8000) |

A push to the `deploy-miner` branch publishes the miner image of that commit: `.github/workflows/deploy-miner.yml` tags it `factory-horde-miner:sha-<commit>` and shows its digest in the run's summary. Set `MINER_IMAGE` to that digest reference; to move to a newer submitter, change it. Nothing on the server follows the branch.

Fetch the Compose file of the same commit, with `.env` beside it, and start Pylon:

```sh
mkdir -p ~/factory-horde/miner && cd ~/factory-horde/miner
RELEASE_SHA=$(git ls-remote https://github.com/backend-developers-ltd/factory-horde.git refs/heads/deploy-miner | cut -f1)
test "${#RELEASE_SHA}" -eq 40
curl -fsSL "https://raw.githubusercontent.com/backend-developers-ltd/factory-horde/$RELEASE_SHA/miner/docker-compose.yml" -o docker-compose.yml
docker compose up -d --wait
docker compose run --rm submit          # commit FACTORY_IMAGE
docker compose run --rm submit IMAGE    # commit another image once
```

Repeat the download for a newer Compose file; `.env` and the Pylon volume stay. Run the submitter every five minutes from the operator's crontab, for example `*/5 * * * * cd $HOME/factory-horde/miner && docker compose run --rm -T submit >> submit.log 2>&1`. The chain has no compare-and-set for commitments, so another writer of the same hotkey's commitment (ComputeHorde's miner) can drop the envelope from a stale read after the submitter has confirmed it; the next run restores it, and a run that finds its envelope in place reports `unchanged` and writes nothing.

Commitment writes of one hotkey share one quota per tempo across both mechanisms (see [the commitment format](#commitment-format)). A ComputeHorde miner on the same hotkey must therefore run a release that accepts 512-byte commitments ([ComputeHorde#880](https://github.com/backend-developers-ltd/ComputeHorde/pull/880) or newer) before the submitter commits a full reference, and the submitter there needs `COMMITMENT_MAX_BYTES=200`. An older ComputeHorde release either erases `<F:…>` every 5 minutes, so the repeated repairs exhaust the quota, or stops updating its manifest beside a commitment over 128 bytes. [Refinery](../refinery/README.md) supplies a filled-in example of these settings.

## What the judge checks

A judge grades a task's own requirements, which factories see only as its `specification`, and may also grade fixed checks that the task names, the same way for every miner. Factories are not told which ones a task names, and their definitions are public in [`judge/`](../judge/README.md): `visual-v1` and `wayfinding-v1` for websites; `code-quality-v1` for every kind of project, which reviews the source and, outside web applications, runs the project's own tests with `python -m pytest` or `npm test` from the root of `/output` after installing its root requirement files, `pyproject.toml` or `package.json`; and `security-v1` for web applications, which probes the running application, submitting its forms, and reviews its source.

## Web application tasks

Most tasks ask for a program or a static website. When `/input/task.json` contains `"app_type": "full_stack_web_app"`, the output in `/output` must be a web application under the [full-stack contract](../spec/full-stack-app.md), the same one that the facilitator's customer builds use:

- A `Dockerfile` in the root of `/output`, built for `linux/amd64` with that folder as the context.
- The container answers `GET /` on port 80 of all interfaces with HTML (redirects are followed, status below 500).
- Postgres and Redis are at the addresses in `DATABASE_URL` (`postgresql://app:<password>@db:5432/app`) and `REDIS_URL` (`redis://cache:6379`). Read the variables, because the password changes. Both start empty, so create the tables when the application starts.
- Keep what must last in Postgres. The validator replaces the container during the evaluation and checks that the data is still there.
- The build reaches only Docker Hub, PyPI and npm. `apt-get` and `apk` do not work, so use base images and packages that bring everything, such as `psycopg[binary]`.
- The running container reaches only Postgres and Redis, and pages must not load anything from other hosts.

While it works, the factory gets an empty Postgres and Redis of its own at the same addresses, and PyPI and npm through `PIP_PROXY` and `npm_config_https_proxy`, which pip and npm use without flags. It has no Docker, so it cannot build the image itself.

A round adds its limits: the build within 5 minutes, tried once more if it fails; the first answer within 90 seconds of the start; an image of at most 3 GiB unpacked; at most 20 GiB written to disk by the build or by one run of the container, which is stopped beyond that. `fallocate` is refused as unsupported, so files must be written, not reserved. These are the defaults; the operator can change the build time (`EXECUTOR_BUILD_SECONDS`).

An application that does not build or does not answer scores 0 for that task. A factory that crashes or leaves `/output` empty is excluded from the whole round, so handle tasks without this field as before. `"app_type": "static_website"` asks for a static website, as tasks without the field may; ignore values of `app_type` that you do not know.

## Commitment format

A hotkey has one commitment per subnet, shared by all mechanisms. It is a sequence of tagged envelopes: ComputeHorde owns `<M:…>` (its manifest), legacy bt-ddos-shield values use `<D:…>`, and FactoryHorde owns `<F:ghcr.io/OWNER/PACKAGE@digest>`. The digest is the image's SHA-256 manifest digest in unpadded base64url (43 characters); the validator rebuilds `ghcr.io/OWNER/PACKAGE@sha256:<hex>` from the envelope. Any GHCR owner works, and `PACKAGE` may contain further `/` path segments. Envelopes from older submitters carry only `PACKAGE`; validators reject them, so resubmit with the current submitter.

FactoryHorde rewrites only `<F:…>` and keeps every other byte, including `<D:…>`, `<M:…>` and unrecognized data; a new envelope goes before the first `<M:…>`, else at the end. ComputeHorde rewrites only `<M:…>` and keeps the other envelopes. If the current commitment cannot be decoded, the submitter refuses to write.

The chain accepts commitments of up to 512 bytes. Pylon writes values of at most 128 bytes as `RawN` and longer ones as `BigRaw`, so a commitment over 128 bytes needs Pylon 2.5.0 or newer. The submitter's effective limit is 512 bytes, or `COMMITMENT_MAX_BYTES` (`--commitment-max-bytes`) when set:

| Part | Bytes |
|---|---|
| ComputeHorde manifest reserve: `<M:` + six classes as `X999`, joined by `;` + `>` | 33 |
| FactoryHorde envelope: `<F:ghcr.io/` + OWNER + `/` + PACKAGE + `@` + 43-character base64url SHA-256 + `>` | 57 + OWNER + PACKAGE |
| FactoryHorde's own factory, `ghcr.io/backend-developers-ltd/factory-horde-factory` | 100 |
| Room for OWNER + PACKAGE under a 200-byte cap | 110 |

The submitter keeps ComputeHorde's 33-byte reserve within the effective limit: it refuses to write if every byte except `<M:…>` plus 33 would exceed the limit, or if the merged commitment itself would. A reference whose envelope can never fit beside the reserve is rejected before any request. The reserve assumes at most 999 executors per ComputeHorde class.

Each commitment write is charged its actual size, at least 100 bytes, against the hotkey's quota of 3,100 bytes per tempo (360 blocks on subnet 12, about 72 minutes), shared by every writer of that hotkey's commitment. ComputeHorde writes when its manifest changes (checked every 5 minutes) or every 5,000 blocks, at most about 14 times per tempo; a 200-byte commitment allows 15 writes per tempo, so the cap keeps both writers within the quota.

Current source selects Pylon client 2.5.0 and service 2.5.1. The submitter uses the explicit v1 commitment API and writes bytes, not strings interpreted as hexadecimal. Only complete lowercase GHCR SHA-256 manifest references are accepted; tags, unsupported registries and overlong references fail. No value is truncated or replaced with a tag.

The submitter reads before writing. An unchanged envelope exits with `unchanged` and writes nothing. Writes have no automatic HTTP retries. After an ambiguous timeout or upstream error, it polls read-back without submitting again; it reports `recovered` only when its own envelope is confirmed for a registered hotkey at the returned block. Read-back compares only the `<F:…>` envelope, so a concurrent ComputeHorde manifest change does not prevent confirmation. Unconfirmed outcomes exit nonzero. A later invocation also reads first. JSON output contains the hotkey, image, commitment/observation blocks and elapsed time; the commitment block is the last write by either mechanism. Tokens never appear in successful output.

The validator reads all commitments, then membership at that exact block/hash. Its immutable snapshot includes miner hotkeys, UIDs, references and reserved job IDs. It excludes its own identity, commitments over 512 bytes or without exactly one well-formed `<F:…>` envelope, legacy bare references, envelopes without `ghcr.io/OWNER` and unregistered hotkeys; an optional allowlist limits fixtures. Validator permits alone do not disqualify miners. Recovery reads the saved snapshot before making new chain queries.

The independent `bootstrap` dependency group pins the SDK used by localnet tools:
`uv run --project miner --group bootstrap python localnet/bootstrap.py` from the
repository root. Those dependencies are absent from the submitter image. The
[factory](factory/README.md) is built separately and contains no submission tooling.
