# facilitator

The FactoryHorde Facilitator is the web app through which customers use the currently winning
FactoryHorde factory. It interviews a customer about the application they need, agrees a plan with the
factory, takes payment and hands the plan to the factory to build, then delivers the built application
and the instructions for running it. The owner of a finished build can ask the factory for changes, each a new
version of the same project. There are no user accounts: a visitor's work lives in their browser
session, the owner's private link brings a project with a build into another browser, and each build is shown to
others through its share link. Its home page is a public dashboard of the
subnet's factory scores, which validators report to it; the wizard opens from there.

What users can do is described in [USER_STORIES.md](USER_STORIES.md).

- - -

# How it works

The project has two parts:

- `app/src/`: a Django backend with a JSON API under `/api/v0/` and Celery workers;
- `frontend/`: a React single-page web client. Its production build is published as static files, and
  Django serves its `index.html` for the dashboard `/`, the wizard `/try` and share links `/b/<token>`.

Django also serves, outside the API and the web client, a finished build's website under `/site/<ticket>/` and
the owner's private link `/p/<token>` (see Delivery below).

The backend's domain packages under `app/src/facilitator/`:

| Package | Role |
|---|---|
| `projects` | A visitor's project: the brief (experience level, application type, name, description), the wizard step and the interview with the factory. |
| `factory` | The only code that talks to the factory: `FactoryContact` and its HTTP implementation, a mock contact and a fake runner for tests and development. |
| `payments` | Payment methods: bring your own key (`byok`) and free of charge (`free`). |
| `builds` | Paid builds and changes: starting them, following their progress, fetching their files, serving downloads and serving a built website to its owner. |
| `chain` | The chain the facilitator follows: the only code that talks to Pylon (`ChainContact`, its Pylon implementation and a mock for tests), the sync that chooses the factory in use, and `factory_to_use()`, which every call to the runner asks for its factory. |
| `scores` | The configured validator's score reports, and what the subnet dashboard shows of them. |
| `api` | Serializers, views, CSRF-enforcing session authentication and rate limits. |

The main flows:

1. **Brief.** The web client saves the wizard's fields as the visitor types. The project belongs to the
   Django session (a database-backed cookie kept for 30 days after the visitor last used the project,
   renewed at most once a day), so refreshing or reopening the browser continues where the visitor stopped.
   A session holds one project at a time.
2. **Interview.** Each message to the factory is one *turn*: the request marks a turn as pending and a
   Celery task on the `interview` queue sends the whole conversation to the factory runner, polls the
   runner until the factory's question or proposal arrives and stores it. The web client polls the project
   until the reply arrives. A turn that fails or does not arrive in time is marked failed and can be retried
   without retyping. Changes to the brief reach the factory as a message describing them.
3. **Payment and build start.** Paying starts the build in the same request, on the factory in use, which the
   build keeps and shows. The user's key, an OpenRouter API key or an Anthropic API key from Claude Console, is sent
   to the runner and then discarded: it is never stored, logged or shown again. The runner spends it on that build;
   see [Who pays for builds](#who-pays-for-builds).
4. **Build progress.** A beat task syncs unfinished builds with the runner every `BUILD_SYNC_INTERVAL`
   seconds, storing their status, progress and time limit. When a build completes, a task on the `worker`
   queue downloads its zip archive into `BUILD_ARCHIVE_ROOT` and extracts the run instructions. A failed
   download is retried after 30 seconds, 2, 10 and 60 minutes; when the fifth attempt fails too, the build
   fails and the user may pay again. An archive over `FACTORY_ARCHIVE_MAX_BYTES` or one that cannot be opened
   as a zip archive fails the build at once.
5. **Delivery.** Each build has an unguessable share token; `/b/<token>` shows its status, plan,
   download and run instructions to anyone holding the link, but never the interview.
   A build whose archive holds a regular file `index.html` at its root has a website (decided when the archive is
   stored, or on first need for older builds). Only its owner, the session whose project it belongs to, can open
   it: `GET /api/v0/project/builds/<build ID>/site/` redirects to `/site/<ticket>/`, where the ticket is the
   build's ID signed with a timestamp and works for `SITE_ADDRESS_MAX_AGE` seconds; the share link never gets it.
   Those addresses serve the archive's files by name, never touch the session and answer with a policy that
   sandboxes the page without `allow-same-origin`, so the factory's code cannot reach the visitor's session, the
   API or the admin, and may load only from the site. An address that ran out, or was never handed out, shows a
   short page of ours.
   A project with a build also has an unguessable private token, made the first time the project's owner is
   shown a build of it (with the first build, or at the next visit for older projects) and never changed. The
   owner's project says it as `private_token`; a build's shared page never does. `GET /p/<token>` makes the
   visitor's session the project's owner, with the same session keys as the wizard, and redirects to `/try`;
   whatever project the session held before is no longer attached to it, but is not deleted. An unknown token
   answers 404 with a short page of ours. Neither answer may be cached. The share link stays read-only.
6. **Changes.** A project's *versions* are its completed builds whose files are stored, numbered from 1 in the
   order they were built; the newest is the *current version*. Once a project has a version, its brief, interview
   and plan stay locked, also after a change that failed. The owner asks for a change with
   `POST /api/v0/project/changes/` (`text`, `payment_method`, `api_key`): like paying for a plan, it starts in the
   same request, on the factory in use, paid with the same methods and counted against the same rate limit. A
   change is a build of the same project that names the current version as its base and carries the request (at
   most 4_000 characters); it copies the version's name, type, plan and file name and has no cost estimate. The
   runner runs the factory's change command on that version's files ([Starting a
   change](docs/factory-protocol.md#starting-a-change)); from then on it is synced, fetched and shared like any
   build. Its files stored, it is the current version; a failed or cancelled change leaves the previous one current.
   A change may start only while the project has a version, no build of it is under way or still has its files to
   be stored, and the factory in use is not known to lack the change command; the project's `change_blocker` says
   which one stops it. The owner's project lists its versions, newest first, each with its share link, files and
   website; a build's shared page never shows the request.
7. **Subnet dashboard.** Validators send each completed round's scores to the facilitator; the home page
   shows the rounds of one of them. See [Subnet dashboard](#subnet-dashboard).

**Following the chain.** With `CHAIN` set, a beat task on the `worker` queue reads the subnet through Pylon
every `CHAIN_SYNC_INTERVAL` seconds: the latest neurons with the incentive of `CHAIN_MECHANISM_ID`, and the
commitments. Registered miners with incentive and exactly one valid FactoryHorde envelope are the candidates,
best incentive first (ties by hotkey). The best one becomes the *factory in use*, stored in the database, and
every interview turn and build start names it to the runner; the sync asks the runner to get its image ready, but
the answer does not change the choice; it keeps whether the runner said the image can change projects, so that a
factory known to lack the change command offers no changes. Staff can choose one of the factories of the last read in `/admin/` under
**Chain › Chain state**: its miner's committed factory is used instead, whatever its incentive; saving reads the
chain again at once, and the list stays ranked by incentive.
A chain that cannot be read or no usable candidate leaves the factory in
use as it is; until one was ever chosen, the requests that need the factory answer 503. `GET /api/v0/chain/` serves the last read to the web client. With `CHAIN` empty
none of this runs and the runner's default factory answers. Details: [The factory in
use](docs/factory-protocol.md#the-factory-in-use).

[docs/factory-protocol.md](docs/factory-protocol.md) describes how the facilitator uses the factory runner's
API and the extensions it supports beyond it.

# Base requirements

- [docker](https://docs.docker.com)
- [uv](https://docs.astral.sh/uv/)
- [Node.js](https://nodejs.org) 26 with npm 11, for the web client

# Setup development environment

```sh
./setup-dev.sh
docker compose up -d
cd app/src
uv run manage.py wait_for_database --timeout 10
uv run manage.py migrate
uv run manage.py runserver
```

`docker compose up -d` starts PostgreSQL, Redis-compatible Valkey and `factory-runner`, a fake factory
runner on port 8700 that `FACTORY_RUNNER_URL` points to. It answers like the real runner, with a scripted
factory (see [Fake runner](docs/factory-protocol.md#fake-runner)). Without Docker, run it with
`uv run manage.py run_fake_factory_runner --port 8700`.

Interview turns and build syncs run in Celery, so start a worker with the beat scheduler in another
terminal:

```sh
cd app/src
uv run celery -A facilitator worker -B -s /tmp/celerybeat-schedule -Q celery,worker,interview -P threads -c 8 -l info
```

Run the web client's development server in a third terminal; it proxies `/api` to `runserver` on port
8000:

```sh
cd frontend
npm ci
npm run dev
```

To test free builds, add `free` to `PAYMENT_METHODS`, set `FREE_BUILD_API_KEY`, create a staff user with
`uv run manage.py createsuperuser` and log in at `/admin/` in the same browser.

## Using a real factory runner

The [runner](../runner/README.md) lives in `runner/` of this repository. Start it as its README describes, with
`RUNNER_IMAGE` set to an image that interviews, such as the demo miners' `pipeline`; it needs Docker, Python 3.14
and an OpenRouter API key in `OPENROUTER_API_KEY`, and listens on `127.0.0.1:8080` by default. Then set
`FACTORY_RUNNER_URL=http://localhost:8080` in `.env` and restart `runserver` and the Celery worker.

Interview turns, and builds sent without a key, then run on that key; a build sent with an OpenRouter API key or an
Anthropic API key runs on that key. An image without an interview
command fails every turn; see
[Factories that do not interview](docs/factory-protocol.md#factories-that-do-not-interview-404).

## Following a chain

To read a real chain locally, set `CHAIN`, `CHAIN_NETUID`, `CHAIN_MECHANISM_ID`, `CHAIN_PYLON_TOKEN` (any random
secret) and `BITTENSOR_NETWORK` (and `BITTENSOR_ARCHIVE_NETWORK` for mainnet) in `.env` as its comments describe,
keep `CHAIN_PYLON_URL=http://localhost:8750`, and start Pylon with `docker compose --profile chain up -d`; it reads
the chain without a wallet and listens on `127.0.0.1:8750`. Restart `runserver` and the Celery worker with beat.
Each sync asks the runner to get the factory in use's image ready, so use a
[real runner](#using-a-real-factory-runner): it pulls and runs the miners' factories. The fake runner reports
every image ready.

## Shared Django cache

Django uses the bundled Redis or Valkey service as its default cache, so cached state is shared across workers, including Django REST Framework throttles. The cache defaults to database `/2` on `REDIS_HOST:REDIS_PORT`. Set `CACHE_URL` in `.env` to use another endpoint or database.

# Configuration

The facilitator's own settings, in `envs/dev/.env.template` and `envs/prod/.env.template`:

| Variable | Default | Meaning |
|---|---|---|
| `FACTORY_RUNNER_URL` | required; development: `http://localhost:8700` | Base URL of the factory runner; see [Reaching the factory runner](#reaching-the-factory-runner). |
| `FACTORY_RUNNER_TOKEN` | empty | Bearer token sent to the runner with every request; empty sends none. The current runner has no authentication and ignores it. |
| `FACTORY_TURN_TIMEOUT` | `440` | The longest wait, in seconds, for an interview turn's reply after sending the turn. At least the runner's `RUNNER_TURN_SECONDS` (default 420). The Celery task that waits has a soft and a hard time limit 60 and 90 seconds longer than it, in place of the 5-minute default; Celery's thread pool, which runs the `interview` queue, does not enforce them. |
| `FACTORY_TURN_POLL_INTERVAL` | `2` | Seconds between the requests that ask the runner whether a running interview turn has ended; greater than 0, fractions are allowed. |
| `FACTORY_TURN_QUEUE_TIMEOUT` | `900` | Seconds an interview turn may wait in the Celery queue before it is failed. |
| `FACTORY_START_TIMEOUT` | `10` | Seconds to wait for the runner to accept a build or a change; keep it well below gunicorn's 30-second worker timeout. |
| `FACTORY_REQUEST_TIMEOUT` | `30` | Seconds to wait for any other runner request, including each request of an interview turn. |
| `FACTORY_ARCHIVE_MAX_BYTES` | `200_000_000` | Largest build archive accepted from the runner. |
| `FACTORY_ARCHIVE_TIMEOUT` | `900` | Seconds one build archive download may take; a slower download counts as a failed attempt. Keep it below 1_200 (20 minutes), when the archive fetch task is stopped. |
| `FACTORY_MAX_PENDING_TURNS` | `50` | Interview turns allowed to wait for the factory at once across all users; more are refused with HTTP 503. |
| `PAYMENT_METHODS` | `byok` | Comma-separated payment methods offered: `byok` (bring your own key) and `free`. |
| `FREE_BUILD_API_KEY` | empty | The facilitator's own OpenRouter API key or Anthropic API key from Claude Console, which the runner spends on `free` builds. Required when `PAYMENT_METHODS` includes `free`. |
| `BUILD_ARCHIVE_ROOT` | development: `build-archives`, production: `/var/build-archives` | Directory of build archives; relative paths are resolved from `app/src`. |
| `BUILD_ARCHIVE_ACCEL_REDIRECT_PREFIX` | production: `/internal-build-archives/` | nginx internal location that serves `BUILD_ARCHIVE_ROOT`; empty streams archives through Django. |
| `BUILD_SYNC_INTERVAL` | `10` | Seconds between syncs of unfinished builds with the runner. A sync asks about the builds it checked longest ago first and, after twice this time, leaves the rest to the next sync. |
| `BUILD_STATUS_STALE_AFTER` | `60` | Seconds after the last successful status read when an active build's state is shown as unknown. A completed build whose files are still being fetched is never shown as unknown. |
| `SITE_ADDRESS_MAX_AGE` | `3600` | Seconds an address of a built website, handed to the build's owner, keeps working. |
| `SITE_FILE_MAX_BYTES` | `50_000_000` | Largest file of a built website that is served, uncompressed; a larger one answers 404. |
| `CHAIN` | empty | The chain this facilitator follows: `mainnet` or `refinery`. Set, it chooses the factory it uses from that chain (see [How it works](#how-it-works)) and the web client shows the chain as a badge next to the logo, green for `mainnet` and yellow for `refinery`, with the factory in use beside it; Django names it in the `index.html` it serves, so the Vite dev server shows no badge. Empty: calls to the runner name no factory, so its default `RUNNER_IMAGE` answers, and no badge is shown. |
| `CHAIN_NETUID` | none | The subnet followed: 11 on Refinery, 12 on mainnet. |
| `CHAIN_MECHANISM_ID` | `0` | The mechanism whose incentive ranks the factories: 0 on Refinery, 1 on mainnet. |
| `CHAIN_PYLON_URL` | none; development: `http://localhost:8750`, production: `http://pylon:8000` | Address of the Pylon service that reads the chain, the `pylon` service of the `chain` Compose profile. |
| `CHAIN_PYLON_TOKEN` | none | Pylon's open-access token; the `pylon` service gets the same value. |
| `CHAIN_SYNC_INTERVAL` | `120` | Seconds between reads of the chain. |
| `SCORE_REPORT_VALIDATOR_HOTKEY`, `SCORE_REPORT_TOKEN` | empty | The one validator whose score reports the facilitator accepts and shows on its [subnet dashboard](#subnet-dashboard), and the secret it sends them with; set both or neither. |
| `BITTENSOR_NETWORK`, `BITTENSOR_ARCHIVE_NETWORK` | empty | Read only by the `pylon` service: the chain's endpoint and its archive endpoint (empty: the same). Refinery: `ws://10.0.0.10:9944`, reachable only from Refinery's private network; mainnet: `finney` and `archive`. |
| `FRONTEND_DIST_DIR` | development: `../../frontend/dist`, production: `/root/src/frontend-dist` | The web client's build; relative paths are resolved from `app/src`. |
| `API_THROTTLE_BRIEF` | `120/minute` | Per-client limit on brief edits and starting over. |
| `API_THROTTLE_PROJECT_CREATE` | `20/hour` | Per-client limit on creating projects. |
| `API_THROTTLE_FACTORY_TURNS` | `30/hour` | Per-client limit on requests that ask the factory for a reply. |
| `API_THROTTLE_BUILD_START` | `10/hour` | Per-client limit on starting builds and changes, counted together. |
| `CELERY_INTERVIEW_CONCURRENCY` | development: `8`, production: `32` | Threads of the production Celery worker that runs interview turns. |

The application refuses to start when `PAYMENT_METHODS` names an unknown method, or includes `free`
without `FREE_BUILD_API_KEY`, when `CHAIN` names an unknown chain or is set without `CHAIN_NETUID`,
`CHAIN_PYLON_URL` or `CHAIN_PYLON_TOKEN`, and when `FACTORY_TURN_POLL_INTERVAL` is not
greater than 0. `free` is offered and accepted only in sessions of staff users, who log in through `/admin/`; it is
meant for internal testing, since the user pays nothing for such a build.

Rate limits count requests per client IP address. Reading a project, the catalog, the chain or a build, and
downloading build files, are not limited, so the web client can poll.

# Operations

- **Build archives** are stored in `./build-archives` on the host, mounted into `app`, `celery-worker`
  and, read-only, `nginx`. They are kept indefinitely and are not part of the database backups; back the
  directory up separately if lost archives matter. A download in progress is written to a `*.part` file
  there; the build sync deletes those left behind by killed downloads.
- **Downloads** in production are sent by nginx: the app answers with `X-Accel-Redirect` to the internal
  location `/internal-build-archives/`, which clients cannot request directly.
- **nginx** compresses static files with gzip and brotli and lets browsers cache the web client's
  content-hashed files under `/static/assets/` for a year. Responses of the app stay uncompressed, and
  request bodies sent to `/api/` are limited to 1 MB. For built websites under `/site/` it adds the sandbox to
  the app's own policy a second time, so that the app is not the only line of defence.
- **Celery queues**: `interview` (factory turns, a thread-pool worker with
  `CELERY_INTERVIEW_CONCURRENCY` threads), `worker` (archive downloads, forgetting discarded
  conversations and chain syncs) and `celery` (build syncs and housekeeping). `celery-beat` schedules the build
  sync, the failing of stalled turns every minute, a daily cleanup and, with `CHAIN` set, the chain sync every
  `CHAIN_SYNC_INTERVAL` seconds; the first read comes one interval after `celery-beat` starts.
- **Chain**: set `COMPOSE_PROFILES=chain` in `.env` with `CHAIN` to run the `pylon` service (no wallet, no
  identities, its database in the `pylon-data` volume, no port published on the host). The factory in use and the
  last read live in the database; a failed read or runner logs a warning and changes nothing, and a change of the
  factory in use is logged as `Factory in use changed` with the old and new hotkey and image.
- **Retention**: the daily cleanup deletes unpaid projects nobody edited or opened for longer than the
  session lifetime (30 days), asks the runner to forget their conversations, and clears expired sessions.
  Projects with builds are kept so that private links and share links keep working. A conversation with a turn still running
  is asked again after `FACTORY_TURN_TIMEOUT`, up to three times. The runner keeps every build's files, and
  every conversation it has not forgotten, in its `RUNNER_DATA` until its operator removes them; a version whose
  files are gone from the runner can no longer be changed, and the runner refuses a change of it.
- **Metrics** under the `facilitator_` prefix: `factory_requests_total` and
  `factory_request_duration_seconds` per runner operation, `interview_replies_total` by outcome,
  `builds_started_total` by payment method (changes included), `builds_finished_total` by final status, `chain_syncs_total` by
  outcome (`changed`, `unchanged`, `read_failed`, `runner_failed`) and `chain_read_duration_seconds`.

## Reaching the factory runner

The [runner](../runner/README.md) runs factory images through Docker on its own host, the one each call names or
its default `RUNNER_IMAGE`, and has no authentication: whoever reaches its port can run interview turns, and builds without a key, on its OpenRouter
key and read or delete conversations and built projects. A private address alone is not enough, since
every other host on that network can reach it too.
Two containers call the runner: `app`, which starts a build or a change when a user pays, and `celery-worker`, which runs
interview turns, build syncs and archive downloads and asks the runner to forget conversations.

**On the facilitator's host:**

1. Start the runner as its README describes; with `CHAIN` set the facilitator names the factory of every call and
   `RUNNER_IMAGE` may stay unset, with `CHAIN` empty set it to the factory to use. Set `RUNNER_HOST` to the address of
   the default Docker bridge
   `docker0`, usually `172.17.0.1` (`ip -4 addr show docker0`). In `app` and `celery-worker`,
   `host.docker.internal` resolves to that address (`extra_hosts` in `envs/prod/docker-compose.yml`).
2. Set `FACTORY_RUNNER_URL=http://host.docker.internal:8080` in `.env`, with the runner's `RUNNER_PORT` (default
   8080), and deploy.
3. Allow the port only from the facilitator's Compose network. With `ufw` enabled and denying incoming traffic by
   default, find the network's subnet and allow it alone:

   ```sh
   docker network inspect facilitator_default --format '{{range .IPAM.Config}}{{.Subnet}}{{end}}'
   ufw allow proto tcp from <that subnet> to 172.17.0.1 port 8080
   ```

   The network is named after the application directory: `facilitator_default` for
   `/root/domains/facilitator/facilitator`.
   `deploy.sh` keeps it; when it is recreated, for example by `docker compose down`, check its subnet again.

**On another machine**, only the facilitator's host may reach the runner's port:

- Private network: when the two hosts share a private network, such as a Linode VLAN, that no other host is on,
  and the provider's firewall closes the runner's machine to the internet, set `RUNNER_HOST` to the runner's private
  address, allow the port on the runner's machine only from the facilitator host's private address, and set
  `FACTORY_RUNNER_URL=http://<runner private address>:8080`. The facilitator's containers reach it from the host's
  private address.
- WireGuard: set `RUNNER_HOST` to the runner's WireGuard address, allow the port on the runner's machine only from
  the facilitator host's WireGuard address, and set `FACTORY_RUNNER_URL=http://<runner WireGuard address>:8080`.

The runner does not limit how many interview turns run at the same time: each runs in its own container, limited
to 2 GB of memory, on its own Docker network. Builds wait for one of its `RUNNER_MAX_BUILDS` slots. Keep
`FACTORY_MAX_PENDING_TURNS` within what the runner's host can run at once; Docker's default address pools hold
only a few dozen networks. Set `FACTORY_TURN_TIMEOUT` to at least the runner's `RUNNER_TURN_SECONDS`.

## Who pays for builds

A build, and a change, is paid with the key sent with it, an OpenRouter API key or an Anthropic API key from Claude
Console: the user's own for `byok`, `FREE_BUILD_API_KEY` for `free`; the user pastes it again for every change. The
runner spends it on that build only. It tells the kinds
apart by prefix: it sends an OpenRouter key (`sk-or-…`) as `Authorization: Bearer` to OpenRouter's
Anthropic-compatible endpoint, and any other key to Anthropic as `x-api-key`. It refuses a Claude subscription token
from `claude setup-token` (`sk-ant-oat…`), and the user sees why the build did not start. Interview turns, which come
before payment, and builds sent without a key run on the runner operator's OpenRouter key (the runner's
`OPENROUTER_API_KEY`).
Neither the facilitator nor the runner checks the key with its provider before the build starts.

# Setup production environment

The server follows a `deploy-facilitator-<chain>` branch of the FactoryHorde repository on GitHub:
`deploy-facilitator-production`, or `deploy-facilitator-refinery` for Refinery. A push to the branch is a release.
`.github/workflows/deploy-facilitator.yml` publishes the facilitator image built from the pushed commit, and
`bin/follow-release.sh`, run every five minutes by root's cron, deploys that commit once its image exists. See
[the deploy procedures](../knowledge/validator.deploy.md) for releasing.

## Prerequisites

- An Ubuntu server with Git and `ufw` installed. `bin/prepare-os.sh` installs Docker, the Compose plugin and other host dependencies.
- A hostname and TLS certificates; see [TLS certificates](#tls-certificates) for public and internal deployments. Allow inbound TCP ports 80 and 443 through the host and provider firewalls for a public deployment.
- A monitoring certificate, key and CA certificate for this project, generated as described in [nginx/monitoring_certs/README.md](nginx/monitoring_certs/README.md). nginx does not start without them.

The paths below assume the server is administered as `root`, whose home directory is `/root`. The server's checkout
holds the whole FactoryHorde repository; the facilitator is its `facilitator/` directory,
`/root/domains/facilitator/facilitator`, called the application directory below. The repository and the facilitator
image are public, so the server needs no GitHub or registry credentials.

## 1. Check out and configure the application

On the server, logged in as `root`:

```sh
git clone --branch deploy-facilitator-production https://github.com/backend-developers-ltd/factory-horde.git /root/domains/facilitator
cd /root/domains/facilitator/facilitator
bin/prepare-os.sh
./setup-prod.sh
```

Edit `envs/prod/.env` (`.env` is a symlink to it), filling in secrets, database and backup settings and `NGINX_HOST`.
To protect the whole site with a password, also set `NGINX_BASIC_AUTH`; see [Basic authentication](#basic-authentication).
Configure any credentials required by enabled monitoring and observability services as well.
These environment files stay on the server and are not committed to Git.

Copy the monitoring certificate files to `nginx/monitoring_certs/` as `cert.crt`, `cert.key` and `ca.crt`, then
set up the certificates nginx serves:

```sh
mkdir -p letsencrypt
./letsencrypt_setup.sh  # or ./selfsign_setup.sh; see "TLS certificates" below
```

## 2. Follow the release branch

Install the follower outside the checkout it updates, and its cron entry:

```sh
install -m 0755 /root/domains/facilitator/facilitator/bin/follow-release.sh /usr/local/sbin/factory-horde-follow-release
cat > /etc/cron.d/factory-horde-follow-release <<'CRON'
*/5 * * * * root /usr/local/sbin/factory-horde-follow-release --branch deploy-facilitator-production --facilitator /root/domains/facilitator --runner /opt/factory-horde-runner/src >> /var/log/factory-horde-follow-release.log 2>&1
CRON
```

Leave out `--runner` when the [runner](../runner/README.md) runs on another host; that host then runs the same
follower with `--runner` alone. When the work tree's Git directory is elsewhere, such as a bare repository, name it
with `--git-dir`. Run the installed command once by hand to deploy immediately, and follow
`/var/log/factory-horde-follow-release.log`.

Each run fetches the branch and does nothing while its newest commit is the deployed one. For a new commit:

1. It waits, changing nothing, until `factory-horde-facilitator:sha-<commit>` is published, then pulls it.
2. It moves the runner's checkout to the commit and restarts the runner when `runner/` changed (see
   [the runner](../runner/README.md#running-on-a-server)).
3. When `facilitator/` or the image changed, it checks out the commit, pins the image's digest for `app`,
   `celery-worker` and `celery-beat` in `docker-compose.override.yml`, which Compose reads next to
   `docker-compose.yml`, and runs `./deploy.sh`. A commit that changes neither is recorded without a deployment.

The follower records each part's deployed commit in `/var/lib/factory-horde-follow-release/` and installs the
release's own `bin/follow-release.sh` over its installed copy for the next run.

## Deployment

`deploy.sh` checks that the certificate files nginx needs are in place before it changes anything. It pulls the
pinned application image and the service images, builds the backup image, backs up the database, stops the app and
Celery services for migrations, and starts the services again. Deployments include a period of downtime.
It fails if the database does not become ready, a migration fails, a service does not pass its health check within 5 minutes, or the app does not answer over HTTPS through nginx. Services stay as they were left at that step: a failed migration leaves the app stopped.

The server runs one deployment at a time: the follower and a manual `./deploy.sh` share a lock on the application
directory, and one started while another deployment runs is refused before it changes anything.

### Failed deployment

A failed deployment is not retried: the follower records the commit in
`/var/lib/factory-horde-follow-release/facilitator.failed` and leaves the server as the failure left it. Inspect the
log and the server's `docker compose ps` / `docker compose logs` output, then fix the cause. Rejection does not roll
back the checked-out files, database migrations or container changes already performed. Release a fixed commit, or
remove the `facilitator.failed` file to deploy the same commit again.

To rerun deployment of the checked-out release by hand, log in to the server as `root` and run:

```sh
cd /root/domains/facilitator/facilitator
./deploy.sh
docker compose ps
```

### Deploy an older commit

Push that commit to the branch (`git push --force-with-lease origin <commit>:deploy-facilitator-production`); its
image is still published, so the follower deploys it like any other. Database backups and migrations still run;
deploying older code does not reverse database migrations.

# Subnet dashboard

The home page shows how the subnet's factories score: a chart of each miner's score in the rounds completed in the
7 × 24 hours up to the latest round; which miners won the last 336 rounds; and the latest round's miners, where equal
scores share a rank and the round's winner, which the validator chose by its own tie rule, is marked and comes first
among them. A miner's score is marked as a new version when its factory image differs from the one in its previous
round among those 336. When no newer round has completed for three of the latest round's own lengths (six hours with
the validator's default two-hour rounds), the page warns that the validator may have stopped reporting.

With `CHAIN` set, the page also shows the factory in use, the one that builds the apps (see [following the
chain](#how-it-works)), with its miner, its share of the incentive and how the shown validator scored that image in
its latest round, and the latest round's table marks it with a star. Its introduction explains that validators'
scores decide the incentive. The chain holds no scores, so these come only from validators' reports. With `CHAIN`
empty the page shows no factory in use.

A validator sends each completed round once to `POST /api/v0/scores/reports/`,
with the token in a `Validator-Token` header; [spec/score-report.md](../spec/score-report.md) is the contract and
the validator's side is in [installer/README.md](../installer/README.md#score-reports).

The facilitator takes reports from one validator, named in its `.env`: set `SCORE_REPORT_VALIDATOR_HOTKEY` to the
validator's hotkey and `SCORE_REPORT_TOKEN` to a random secret, such as the output of `openssl rand -base64 32`, and
give the same secret to the validator's operator as its `SCORE_REPORT_TOKEN`, with
`SCORE_REPORT_URL=https://<facilitator host>/api/v0/scores/reports/`. A report is accepted only with that token and
that hotkey as its `validator_hotkey`. Reports are not signed: the validator has no wallet, as only Pylon mounts
one, so the token is the only proof of where a report comes from. Restart the facilitator after changing either.

Until the validator reports its first round, the home page says that no rounds have been reported yet. Rounds are
kept per validator, indefinitely, and are read-only in the admin under **Scores › Rounds**; after a change to
another validator the dashboard shows only the new one's rounds.

# Basic authentication

nginx can protect the whole site with HTTP basic authentication, for example while the facilitator is not open to
the public yet. Set `NGINX_BASIC_AUTH` in `.env` to the realm browsers show with the login prompt, for example
`NGINX_BASIC_AUTH="FactoryHorde Facilitator"`; `off`, the default, turns it off. The accounts go into
`nginx/basic_auth/htpasswd`, which Git ignores, one `user:hash` line each. From the application directory, add one
with the commands below; `openssl` asks for the password, so it stays out of the shell history:

```sh
mkdir -p nginx/basic_auth
printf '%s:%s\n' <user> "$(openssl passwd -6)" >> nginx/basic_auth/htpasswd
```

`deploy.sh` stops before changing anything when `NGINX_BASIC_AUTH` is on and the file is missing. nginx reads the file
on every request, so adding or removing an account needs no restart; after changing `NGINX_BASIC_AUTH`, run
`docker compose up -d nginx` or deploy. Everything nginx serves on port 443 asks for the password, share links and
`/admin/` included, except `/alive/`, which the health checks use, the validators' score reports
(`/api/v0/scores/reports/`), which authenticate with their own tokens, and built websites (`/site/`), whose
temporary address is their proof and whose sandboxed pages load fonts and `fetch` without credentials. nginx never passes the browser's
`Authorization` header to the app.

# TLS certificates

`nginx/templates/default.conf.template` reads four files, and the `nginx` service bind-mounts `./letsencrypt/etc` into `/etc/letsencrypt` to supply them:

| Path inside the container | Path on the host |
|---|---|
| `/etc/letsencrypt/dhparams/dhparam.pem` | `letsencrypt/etc/dhparams/dhparam.pem` |
| `/etc/letsencrypt/live/$NGINX_HOST/fullchain.pem` | `letsencrypt/etc/live/$NGINX_HOST/fullchain.pem` |
| `/etc/letsencrypt/live/$NGINX_HOST/privkey.pem` | `letsencrypt/etc/live/$NGINX_HOST/privkey.pem` |
| `/etc/letsencrypt/live/$NGINX_HOST/chain.pem` | `letsencrypt/etc/live/$NGINX_HOST/chain.pem` |

**Two scripts produce exactly those four files, so the choice between them changes nothing else in the deployment.** `letsencrypt/` is gitignored, and `NGINX_HOST` must be set in `.env` before either runs: it names the `live/` directory the certificate is written to, and nginx substitutes it into `server_name`.

The monitoring vhost on port `10443` is independent of both. It uses the mutually authenticated pair under `nginx/monitoring_certs/` described in that directory's README, and neither script touches it.

## Let's Encrypt (default)

`./letsencrypt_setup.sh` issues a publicly trusted certificate through certbot's standalone HTTP-01 challenge. It needs `NGINX_HOST` to resolve publicly to this host with port 80 reachable from the internet, and it binds port 80 itself — so on a deployment that is already serving, stop `nginx` for the duration of the run.

The `nginx` container renews the certificate automatically; nothing on the host does. Renewal needs port 80 to stay reachable from the internet and `letsencrypt/etc` to stay mounted writable into the container, as `docker-compose.yml` does.

## Self-signed

`./selfsign_setup.sh` issues a self-signed certificate instead, for deployments where ACME is not an option: no public DNS name, port 80 unreachable, or a host that is internal by design. It needs nothing but Docker and a `NGINX_HOST` value, and it takes the hostname from `.env` the same way, emitting an `IP:` rather than a `DNS:` subject alternative name when that value is an address literal.

```sh
mkdir -p letsencrypt
./selfsign_setup.sh
docker compose up -d --force-recreate nginx
```

Like certbot's `certonly`, it keeps a certificate that is still valid rather than reissuing one, so rerunning the deployment steps will not invalidate the certificate clients were told to trust. Reissue deliberately with `./selfsign_setup.sh --force`. The Diffie-Hellman parameter is generated once and survives a reissue.

Three consequences, none of which apply to the Let's Encrypt path:

- **Every client has to be told to trust it.** Nothing chains to a public root, so each caller needs the certificate in its trust store, `curl --cacert letsencrypt/etc/live/$NGINX_HOST/fullchain.pem`, or verification disabled. The script prints the certificate's SHA-256 fingerprint so that what a client trusts can be checked against what the server actually serves.
- **HSTS makes the switch one-way in a browser.** The main vhost sends `Strict-Transport-Security: max-age=31536000`. A browser that has already reached this hostname over a publicly trusted certificate will refuse to offer a click-through warning for a self-signed one, for up to a year and regardless of what the server now sends. Only a hostname no browser has visited over HTTPS is unaffected.
- **Nothing renews it.** The certificate is valid for ten years and no certbot timer will replace it.

Verify what is being served, from a host that can reach the deployment:

```sh
openssl s_client -connect "$NGINX_HOST:443" -servername "$NGINX_HOST" </dev/null 2>/dev/null \
    | openssl x509 -noout -subject -issuer -dates -ext subjectAltName

# succeeds only if the served certificate is the one in this file
curl --cacert "letsencrypt/etc/live/$NGINX_HOST/fullchain.pem" -sSI "https://$NGINX_HOST/"
```


# Background tasks with Celery

## Dead letter queue

<details>
There is a special queue named `dead_letter` that is used to store tasks
that failed for some reason.

A task should be annotated with `on_failure=send_to_dead_letter_queue`.
Once the reason of tasks failure is fixed, the task can be re-processed
by moving tasks from dead letter queue to the main one ("celery"):

    manage.py move_tasks "dead_letter" "celery"

If tasks fails again, it will be put back to dead letter queue.

To flush all tasks in a specific queue, use

    manage.py flush_queue "dead_letter"
</details>


# Observability (logs, metrics, traces)

Logs go to Grafana Loki, metrics to Prometheus/Mimir and OpenTelemetry traces to Grafana Tempo. Grafana Alloy runs alongside the app in `docker-compose` and ships logs to Loki plus traces to Tempo; metrics are collected by Prometheus and forwarded to Mimir. `trace_id`/`span_id` are injected into structured logs and nginx access logs so a request can be followed across all three signals.

## Loki & Tempo credentials

Generate new access credentials to Loki server.
- `<SERVER_GROUP>` should be taken from Grafana's `client_server_group` options (so that we can automatically show logs in Grafana); Example: `rt_rat`
- `<ENVIRONMENT>` is usually `prod`
```sh
uvx cadm exec prometheus -- "cd /home/ubuntu/apps/prometheus-grafana-monitoring/scripts && ./add_loki_target.sh <SERVER_GROUP> <ENVIRONMENT>"
```
Then put the output in `.env` file's `LOKI_USER` and `LOKI_PASSWORD` fields.

**Tempo uses the same credentials.** The `.htpasswd` file on the monitoring server is [shared between Loki, Mimir and Tempo](https://github.com/reef-technologies/prometheus-grafana-monitoring?tab=readme-ov-file#adding-monitored-targets-multi-tenancy-way), so set `TEMPO_USER` and `TEMPO_PASSWORD` in `.env` to the same values as `LOKI_USER` / `LOKI_PASSWORD`.

More on configuration [here](https://github.com/reef-technologies/prometheus-grafana-monitoring?tab=readme-ov-file#adding-log-aggregation-targets).

## OpenTelemetry environment variables

The following variables describe the deployed service in traces, metrics and logs. Most are set in `.env`; `GIT_SHA` is baked into the application Docker image at build time.

- `OTEL_SERVICE_NAMESPACE` — namespace of the project, defaults to the repository name. Shared by every service of one project (app, celery, celery-beat, nginx).
- `OTEL_DEPLOYMENT_ENVIRONMENT` — `development` / `staging` / `production`. Used for filtering in Grafana.
- `OTEL_SERVICE_INSTANCE_ID` — optional stable id for a worker. If left empty, every worker generates a fresh random UUID at startup, which is fine for autoscaled instances.
- `GIT_SHA` — version of the running code, exposed as `service.version`. `.github/workflows/deploy-facilitator.yml` passes the commit it builds as the Docker build arg `GIT_SHA`, and the application image stores it permanently as `GIT_SHA` and `OTEL_SERVICE_VERSION`. An image is built once per `facilitator/` tree, so a release that leaves `facilitator/` unchanged keeps the commit that first built it. For manual builds, pass `--build-arg GIT_SHA=…`; otherwise it defaults to `unknown`.

`OTEL_EXPORTER_OTLP_ENDPOINT` points at the local Alloy collector (`http://alloy:4318` in docker-compose). Do not point the app directly at `tempo.reef.pl` — Alloy handles batching, tail-sampling and auth.

## Local development

Tracing is **disabled by default in dev** via `OTEL_SDK_DISABLED=true` in `envs/dev/.env.template`. The OpenTelemetry bootstrap returns before loading auto-instrumentations or starting the SDK, so there is zero traffic to any collector. To debug traces locally either:

- set `OTEL_SDK_DISABLED=false` and run a local Alloy + Tempo (or any OTLP-compatible collector listening on `localhost:4318`), or
- temporarily point `OTEL_EXPORTER_OTLP_ENDPOINT` at a shared dev collector.

Local tracing is initialized by the gunicorn worker hooks, so it works only when the app is run through gunicorn. The default `uv run manage.py runserver` development command does not start the OpenTelemetry SDK/exporter.

## Trace ↔ log correlation in Grafana

Every structlog record and every nginx access log line carries the active `trace_id` and `span_id`. In Grafana the Loki data source is configured with a derived field on `trace_id` that links to the Tempo data source, so you can jump from a log line to the full trace in one click (and from a Tempo span back to the related logs).

# Monitoring

Running the app requires proper certificates to be put into `nginx/monitoring_certs`,
see [nginx/monitoring_certs/README.md](nginx/monitoring_certs/README.md) for more details.

## Monitoring execution time of code blocks

Somewhere, probably in `metrics.py`:

```python
some_calculation_time = prometheus_client.Histogram(
    "some_calculation_time",
    "How Long it took to calculate something",
    namespace="django",
    unit="seconds",
    labelnames=["task_type_for_example"],
    buckets=[0.5, 1, *range(2, 30, 2), *range(30, 75, 5), *range(75, 135, 15)],
)
```

Somewhere else:

```python
with some_calculation_time.labels("blabla").time():
    do_some_work()
```


# Backups

<details>
<summary>Click to for backup setup & recovery information</summary>

Backups are managed by `backups` container.

## Local volume

By default, backups will be created [periodically](backups/cron.d/backup) and stored in `backups` volume.

### Backups rotation
Set env var:
- `BACKUP_LOCAL_ROTATE_KEEP_LAST`: the number of newest local dumps to keep

### Email

Local backups may be sent to email manually. Set env vars:
- `EMAIL_HOST`
- `EMAIL_PORT`
- `EMAIL_HOST_USER`
- `EMAIL_HOST_PASSWORD`
- `DEFAULT_FROM_EMAIL`

Then run:
```sh
docker compose run --rm -e EMAIL_TARGET=youremail@domain.com backups ./backup-db.sh
```

## B2 cloud storage

> In these examples we assume that backups will be stored inside `folder`. If you want to store backups in the root folder, just use empty string instead of `folder`.

First, create a Backblaze B2 account and a bucket for backups (with [lifecycle rules](https://www.backblaze.com/docs/cloud-storage-configure-and-manage-lifecycle-rules)):

```sh
b2 bucket create --lifecycle-rule '{"daysFromHidingToDeleting": 30, "daysFromUploadingToHiding": 30, "fileNamePrefix": "folder/"}' "facilitator-backups" allPrivate
```

> If you want to add backups to already existing bucket, use `b2 bucket update` command and don't forget to list all previous lifecycle rules as well as adding the new one.

Create an application key with restricted access to a single bucket:

```sh
b2 key create --bucket "facilitator-backups" --namePrefix "folder/" "facilitator-backups-key" listBuckets,listFiles,readFiles,writeFiles
```

Fill in `.env` file:
- `BACKUP_B2_BUCKET=facilitator-backups`
- `BACKUP_B2_FOLDER=folder`
- `BACKUP_B2_APPLICATION_KEY_ID=0012345abcdefgh0000000000`
- `BACKUP_B2_APPLICATION_KEY=A001bcdefgHIJKLMNOPQRSTUxx11x22`

## List all available backups

```sh
docker compose run --rm backups ./list-backups.sh
```

## Restoring system from backup after a catastrophical failure

1. Follow the instructions above to set up a new production environment
2. Restore the database using one of
```sh
docker compose run --rm backups ./restore-db.sh /var/backups/{backup-name}.dump.zstd

docker compose run --rm backups ./restore-db.sh b2://{bucket-name}/{backup-name}.dump.zstd
docker compose run --rm backups ./restore-db.sh b2id://{ID}
```
The restore runs in a single transaction: if any step fails, the database is left unchanged.
3. See if everything works
4. Make sure everything is filled up in `.env`, error reporting integration, email accounts etc

## Monitoring

`backups` container runs a simple server which [exposes essential metrics about backups](backups/bin/serve_metrics.py).

</details>

# Tests / CI

Before running tests locally, follow [Setup development environment](#setup-development-environment) through the Docker Compose startup step.

CI runs from the repository root's `.github/workflows/facilitator-ci.yml` on pull requests that change
`facilitator/` or `runner/`, and on every push to `master`: the nox sessions below, the web client's `npm run lint`, `npm run typecheck`, `npm test` and
`npm run build`, and the `check_production` image build.

`factory/tests/test_runner_contract.py`, part of the backend tests, drives `HttpFactoryContact` against the real
runner from the repository's `runner/` on the runner's own fake `docker` (`runner/tests/harness.py`), so it needs
neither Docker nor an inference key. It also checks that the fake runner answers malformed requests like the
real one. It fails when `runner/` is missing, so run the tests from a checkout of the whole repository.

First install `nox` as tool for running tests and other checks:

```sh
# pyyaml is required for nox to read `pyproject.toml` file
uv tool install --with pyyaml nox
```

Then run desired nox session:

```sh
uvx nox -s lint
uvx nox -s type_check
uvx nox -s test
```

The web client's checks run in `frontend/`:

```sh
npm run lint
npm run typecheck
npm test
npm run build
```

# cookiecutter-rt-django

Skeleton of this project was generated using [cookiecutter-rt-django](https://github.com/reef-technologies/cookiecutter-rt-django).
Template updates are applied by hand: run `cruft update` in `facilitator/` to update the project to the latest version of the template with all current bugfixes and [features](https://github.com/reef-technologies/cookiecutter-rt-django/blob/master/features.md).
The template's `.github` directory is skipped (`skip` in `.cruft.json`): workflows only run from the repository root, where `.github/workflows/facilitator-ci.yml` and `.github/dependabot.yml` replace it.
