# FactoryHorde runner

The runner lets the facilitator use factories over HTTP. It runs a factory image's commands (interview, build and change), one container per call, on the image each call names or else on its default `RUNNER_IMAGE`, with the same Docker flags as the [executor](../executor/executor.py) and behind its own copy of the inference proxy, so a customer gets exactly the commands that rounds run. Interview turns, and builds that bring no key, run on the runner's own OpenRouter API key, `OPENROUTER_API_KEY`; a build that brings a customer's OpenRouter API key or Claude Console API key runs on that key. It keeps each conversation's state folder and each build's files. It runs next to the facilitator, not on the validator host. It needs Python 3.14 or newer and Docker with its Compose plugin (`docker compose`, for full-stack apps), nothing else, and starts from the repository root:

```sh
export OPENROUTER_API_KEY=sk-or-...
RUNNER_IMAGE=ghcr.io/backend-developers-ltd/fh-miner-pipeline@sha256:... python3 -m runner
```

| Variable | Default | Meaning |
| --- | --- | --- |
| `RUNNER_IMAGE` | none | The default factory image, for calls that name no factory. Any reference, local tags included; got ready at start, and the runner does not start when Docker cannot pull it or look inside it. Without it, every call must name its factory. |
| `RUNNER_MINER_HOTKEY` | none | The default factory's miner: shown with the builds that run the default and written into their `task.json`. |
| `RUNNER_DATA` | `runner/data` | Conversations and builds. One runner per folder: a second runner on the same folder stops at start without touching anything. |
| `RUNNER_HOST`, `RUNNER_PORT` | `127.0.0.1`, `8080` | The runner has no authentication: only the facilitator's backend may reach it (see below). |
| `RUNNER_TURN_SECONDS`, `RUNNER_BUILD_SECONDS` | `420`, `3600` | Time limits for a turn and a build. |
| `RUNNER_MAX_BUILDS` | `2` | Builds that run at once; the rest wait. |
| `STOCK_<PROVIDER>_API_KEY` | none | The runner's own key for a stock photo site, one per file `stocks/<provider>.Caddyfile` (the provider upper-cased, `-` as `_`), such as `STOCK_PIXABAY_API_KEY`. Unset or blank, the runner has no such stock. With at least one, every build gets a proxy of its own with the routes of all the runner's stocks (see [Docker](#docker)); the `runner_started` log line names them (`"stocks": ["pixabay"]`), never their keys. |

Every host that can reach the runner's address can run turns and builds on its OpenRouter key, and read or delete conversations and projects. A private address alone does not stop the other hosts on that network. When the facilitator's backend runs on another machine, also allow the port only from the backend's address with a firewall rule or security group, or reach the runner through an authenticated tunnel such as SSH or WireGuard.

## Running on a server

On a server, run the runner as a systemd service of an unprivileged user in the `docker` group; the factories' containers run as that user. Give Docker a dedicated address pool for the per-call networks, as the [validator's installer](../installer/README.md) describes, and install Python 3.14 where that user can read it, for example with `uv`:

```sh
useradd --system --create-home --home-dir /var/lib/factory-horde-runner --shell /usr/sbin/nologin --user-group fh-runner
usermod -aG docker fh-runner
export UV_PYTHON_INSTALL_DIR=/opt/factory-horde-runner/python
uv python install 3.14
uv venv --python 3.14 /opt/factory-horde-runner/venv
git clone --branch deploy-facilitator-production https://github.com/backend-developers-ltd/factory-horde /opt/factory-horde-runner/src
```

Run these as root: the checkout must belong to root and be writable only by root, so that the runner, and a factory
that broke out into it, cannot change the code that root's release follower later moves and the service runs.

Keep the settings, `OPENROUTER_API_KEY` and any `STOCK_<PROVIDER>_API_KEY` in `/etc/factory-horde-runner/runner.env`, readable by root only, with `RUNNER_DATA=/var/lib/factory-horde-runner/data`, and start the service from `/etc/systemd/system/factory-horde-runner.service`:

```ini
[Unit]
Description=FactoryHorde runner
Requires=docker.service
After=docker.service network-online.target
Wants=network-online.target

[Service]
User=fh-runner
Group=fh-runner
SupplementaryGroups=docker
EnvironmentFile=/etc/factory-horde-runner/runner.env
Environment=PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WorkingDirectory=/opt/factory-horde-runner/src
ExecStart=/opt/factory-horde-runner/venv/bin/python -m runner
Restart=always
RestartSec=10
TimeoutStopSec=120
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=/var/lib/factory-horde-runner

[Install]
WantedBy=multi-user.target
```

The runner ships with the facilitator: [the facilitator's release follower](../facilitator/README.md#2-follow-the-release-branch) (`--runner /opt/factory-horde-runner/src`) moves the checkout to each commit of `deploy-facilitator-<chain>` and restarts `factory-horde-runner` when `runner/` changed, on the facilitator's host or, run with `--runner` alone, on the runner's own. It refuses a checkout that anything but root owns or can write. The factory needs no restart: each call names its own, which the facilitator picks. Changing `RUNNER_IMAGE` (and its restart) only switches the default for calls that name none. The runner logs to the journal (`journalctl -u factory-horde-runner`). When the facilitator runs on another machine, it reaches the runner over a private network or WireGuard, as the facilitator's README describes in [Reaching the factory runner](../facilitator/README.md#reaching-the-factory-runner).

## API

The facilitator chooses every conversation and build ID, a canonical UUID. Errors come back as `{"error": "..."}`.

A turn or a build may name its factory with `"factory": {"image": "ghcr.io/…@sha256:…", "miner_hotkey": "5F…"}`. `image` must be a `ghcr.io` reference pinned by its `sha256` digest, exactly as a miner commits it; `miner_hotkey` is optional and may be `null`. Without `factory` the call runs `RUNNER_IMAGE`; without either, it answers 400 `no factory named and the runner has no default`. An image the runner has not got ready since it started is got ready first, inside the call's time limit: pulled when it is not on the host, then looked into for the interview command.

- `POST /factories` with `{"image": "ghcr.io/…@sha256:…"}` gets an image ready before customers reach it and answers where that stands: 202 `{"image": "…", "status": "preparing"}` while it pulls and looks inside, 200 `{"image": "…", "status": "ready", "interviews": true}` (or `false`) once ready, or 200 `{"image": "…", "status": "failed", "error": "…"}` when the last attempt failed, which also starts a new attempt; the next POST answers that one. The same POST again only answers; one attempt per image runs at a time, however many calls ask, and what is ready is kept in memory until the runner stops. 400: `image` is not a `ghcr.io` reference pinned by digest. 503: the runner is stopping.
- `POST /conversations/{id}/turns` takes `conversation.json`, exactly as in [the interview contract](https://github.com/backend-developers-ltd/factory-horde-demo-miners/blob/master/README.md#the-interview-contract), plus the optional `factory`, starts one run of the interview command and answers 202 with the turn's status. The runner takes `factory` out first: the factory gets `conversation.json` without it, and it plays no part in the kept history. 400: `factory` is malformed, no factory is named and there is no default, or the conversation breaks the contract, checked in that order. 404, checked next: the image is already known to have no interview command, so build straight from the brief; when that only shows while the turn gets the image ready, the turn fails with that message instead. 409: another turn of this conversation is still running; once `turns/latest` shows it `completed` or `failed`, the next turn is accepted. 503: the runner is stopping, so nothing starts.
- `GET /conversations/{id}/turns/latest` answers the status of the conversation's latest turn; poll it every second or two. 404: the conversation has no turn.
- `DELETE /conversations/{id}` deletes the conversation's state folder and its latest turn: 204, or 409 while a turn runs. After the 204, `turns/latest` answers 404.
- `PUT /builds/{id}` with `{"specification": "...", "api_key": "...", "factory": {...}}` starts the build command, as the validator does: 202. `factory` is optional; the build runs it, `GET` shows it and its `task.json` gets its `miner_hotkey` (the placeholder for a factory named without one). `api_key` is optional: the customer's key, which pays for the build's inference. It may be an OpenRouter API key (`sk-or-…`), which the build's proxy sends as `Authorization: Bearer` to OpenRouter's Anthropic-compatible endpoint, or a Claude Console API key (any other key, such as `sk-ant-api03-…`), which it sends to Anthropic as `x-api-key`. A Claude subscription token from `claude setup-token` (`sk-ant-oat…`) is refused. Without a key, or when it is `null` or blank, the runner's `OPENROUTER_API_KEY` pays. Only a build paid with an OpenRouter key can generate images (`POST /v1/images`, see [Docker](#docker)), and that key pays for them; the runner has no image key of its own, so every other build and every turn gets 404 there. The runner keeps the key only in memory until the build ends (see [Docker](#docker)); the `build_started` log line only says `paid_by` `customer` or `runner`. `app_type` is optional, `static_website` or `full_stack_web_app`, and goes into the build's `task.json` as `app_type`; without it `task.json` has none. 400: `api_key` is not a string or is a Claude subscription token, `app_type` is another value, `factory` is malformed, or a new build names no factory and the runner has no default. The same request again answers 200 without a second build, whatever its key, factory or `app_type`; another specification under the same ID answers 409. 500: the runner could not start the build: when its worker cannot start, it is saved as `failed` with that error and without its key; when its folder cannot be written, nothing is kept and the ID stays free. 503: the runner is stopping, so no new build starts.
- `PUT /builds/{id}` with `{"change": "Make the header navy", "base": "<build id>", "api_key": "...", "factory": {...}}` starts a change of a completed build: one run of the image's optional `/usr/local/bin/factory-horde-change` on a copy of the base's project, otherwise like a build. A change takes its base's `app_type`; a full-stack app keeps its name. 400: the body carries both `specification` and `change`, an empty `change` or a `base` that is not a canonical UUID. A repeated change answers 200; another one under the same ID 409. 404 `this factory does not change projects`: the image is known to have no change command (when that only shows while getting the image ready, the change fails with that message). 409 `the base build is not available`: `base` is not a completed build of this runner, or its files cannot be read or copied.
- `GET /builds/{id}` answers the build's status; poll it every few seconds.
- `GET /builds/{id}/artifact` answers the project as a zip once the build is `completed`, otherwise 409.
- `DELETE /builds/{id}` cancels a waiting or running build and answers its status.

A turn's status:

```json
{ "status": "running", "deadline": "2026-12-03T11:15:00Z" }
```

- `status` is `running`, `completed` or `failed`. `completed` adds `reply`, the factory's `reply.json` exactly as in the interview contract, with only the contract's fields. `failed` adds `error`: the image that could not be got ready (`the factory image could not be prepared: …`) or turned out not to interview, the exit code, a missing or broken reply, a bad state folder, the time limit, the runner stopping, or a status that could not be saved. A failed turn, whatever the reason, leaves the kept state as it was, so it can simply be sent again.
- A question may carry `suggestions`, a list of strings, and `options`, answers with a picture that the customer can pick as cards:

  ```json
  "options": [
    { "label": "Warm and handmade", "description": "Calm and homely.", "image": { "media_type": "image/jpeg", "data": "<base64>" } }
  ]
  ```

  At most 6 options. `label` is required: not blank, at most 80 characters, and unique within the reply, since picking a card sends its label back as the customer's message. `description` is optional, at most 300 characters. `image` is optional: `media_type` is `image/jpeg`, `image/png` or `image/webp`, and `data` is standard base64, padded and without line breaks, of 1 byte to 512 KiB that start with that format's signature. Anything else inside an option or its image is dropped, and so are an empty `options` and `options` on a proposal. A broken option fails the turn with `reply.json breaks the contract: ` and the rule it broke; the error never repeats the factory's text.
- `deadline` is fixed when the POST is accepted, and it is the one enforced: getting the image ready, copying the kept state and setting up the container's network count against it. If it passes before the container starts, the turn fails with the usual time-limit error and no container runs.

A build's status:

```json
{
  "status": "running",
  "factory": { "miner_hotkey": "5F…", "image": "ghcr.io/…@sha256:…" },
  "paid_with": "openrouter_key",
  "deadline": "2026-12-03T11:15:00Z",
  "progress": [
    { "time": "2026-12-03T10:15:00Z", "text": "Planning the project" },
    { "time": "2026-12-03T10:21:30Z", "text": "Writing the code" }
  ]
}
```

- `base` is there only for a change: the build it changes.
- `factory` is the factory the build started with and runs on: the one its first `PUT` named, or `RUNNER_IMAGE` with `RUNNER_MINER_HOTKEY`.
- `status` is `waiting` (every build slot is busy), `running`, `completed`, `failed` or `cancelled`. `deadline` appears once the build runs, and the time limit counts from then, getting the image ready, starting the build's own proxy and setting up the network included. `error` says why a build failed, including an image that could not be got ready (`the factory image could not be prepared: …`) and a status that could not be saved.
- `paid_with` says what pays for the build's inference, decided from the `PUT` request's `api_key` when the build is created: `runner` without a key (the runner's `OPENROUTER_API_KEY`), `openrouter_key` for a key starting with `sk-or-` and `api_key` for any other key. A build saved by an earlier runner may also say `subscription_token`. A repeated `PUT` never changes it, and it never holds the key itself. It is missing for a build whose saved `status.json` does not hold it.
- `progress` is what the factory reported while it ran, in the order it printed it, and `[]` when it reported nothing. A factory reports progress by printing a line that is exactly one JSON object, `{"event": "progress", "text": "Planning the project"}`, on stdout or stderr; any other line only goes to `factory.log`, and so does a line longer than 64 KiB. `text` is stripped of surrounding whitespace and cut to 500 characters, and must not be empty; `time` is when the runner saw the line, in UTC like `deadline`. A build keeps at most 500 entries and ignores later progress lines. The runner reads the log about twice a second and saves new entries in `status.json` before a `GET` shows them, so they stay with the finished build and after a restart. Only builds have progress; turns do not.
- A build delivers when the command exits 0 and `/output` holds at least one file, and plain files and folders only.
- A full-stack app (`app_type` `full_stack_web_app`) follows the [full-stack contract](../spec/full-stack-app.md) that validators' rounds judge: it must also have a `Dockerfile` at the root of `/output`, or fails with `the project cannot be delivered: it has no Dockerfile`; nothing else of it is checked. The runner does not build the image: a `Dockerfile` is first built where the zip is unpacked. Its zip holds `compose.yaml` (`full_stack/compose.yaml` under `name: app-<the first 8 characters of the app's first build's id>`, the same for every change, so a new version finds the customer's data), a copy of the project's `README.md`, and the project in `app/`. The app answers on port 80 of its container, which `compose.yaml` publishes as `http://localhost:8000/`.
- A turn's `reply.json` may be at most 8 MiB, room for six pictures in base64; a larger one fails the turn before the runner reads it. Nothing limits the size of a request, a state folder or a project. Besides the two time limits, only the limits on `progress` and on a reply's `options` apply.
- Restarting or stopping the runner fails the turns and builds that were still waiting or running. Finished ones stay in `RUNNER_DATA`, so a turn's reply can still be fetched.
- A build whose folder exists but whose status cannot be read keeps its ID: `PUT` answers 409 and the other calls 500 until the status reads again. A build's files are never replaced.

## What stays on disk

Customer data stays in `RUNNER_DATA` until someone removes it, so count it in storage and backups:

- `conversations/<id>/` for each conversation. `DELETE /conversations/{id}` removes the whole folder.
  - `turn/` is the latest turn only; each new turn replaces it. It holds `input/conversation.json` (the whole conversation as last sent), `output/` (`reply.json` and anything else the factory wrote there), `status.json` (the turn's status, the reply included) and `factory.log` (the interview command's output). After a failed turn it also holds that turn's copy of `state/`.
  - `state/` is whatever the factory kept, which may include the conversation or an agent session. `state.json` names the image (its ID) of the turn that kept it and the history (who said what) that state belongs to; a turn on another image starts from an empty folder and, when it completes, keeps its own.
- `builds/<id>/` for each build: `input/specification.md`, `input/task.json`, `output/` (the project), `artifact.zip`, `factory.log` (the build command's output) and `status.json`, which for a full-stack app also keeps its name (`app_name`), so a change still finds it when older builds are gone. The runner never deletes a build: `DELETE /builds/{id}` only cancels it. Removing old builds is the operator's job, and a removed build can no longer be changed.
  - A change's `input/` also holds `project/`, a copy of its base's `output/`, and `change.json`, `{"version": 1, "request": "...", "earlier_requests": [...]}`, the requests of the changes before it, oldest first. Its `specification.md` is its base's.

## Docker

Every call runs in an internal Docker network of its own, created like the executor's per-job networks: an inference proxy is its only other member and its gateway gives no route out, so two customers' containers never reach each other. The factory container never gets a real credential, only a placeholder `CLAUDE_CODE_OAUTH_TOKEN` and the proxy's address. Every proxy answers `/healthz`, forwards `/v1/messages*` upstream, to OpenRouter or Anthropic, and answers 404 to anything else, except that a build's OpenRouter proxy also forwards images and a build's own proxy has the runner's stocks. A factory treats 404 on `POST /v1/images` as no image generation, as it gets from the validator's proxy:

- Turns, and builds without an `api_key` while the runner has no stock key, share the runner's proxy, `fh-runner-<owner>-proxy` (`Caddyfile`), which forwards to OpenRouter's Anthropic-compatible endpoint (`https://openrouter.ai/api/v1/messages`), drops the factory's `x-api-key` header, sends the runner's key as `Authorization: Bearer` and removes any `oauth-…` entry from `anthropic-beta`, which Claude Code may ask for because it runs on a placeholder subscription token.
- A build with an `api_key`, and every build while the runner has a stock key, gets a proxy of its own, `fh-runner-<owner>-build-<id>-proxy`, the only other member of that build's network. For an OpenRouter API key (`sk-or-…`) it runs `openrouter.Caddyfile`, which forwards messages as the shared proxy does, with the customer's key. It is the only proxy with an image route: exactly `POST /v1/images` goes to OpenRouter's Image API (`https://openrouter.ai/api/v1/images`) as it is, with the factory's `x-api-key` dropped and the customer's key as `Authorization: Bearer` in place of the factory's own, so the customer pays for the build's images; anything else under `/v1/images`, such as `GET /v1/images/models`, answers 404. For any other key, a Console API key, it runs `api-key.Caddyfile`, which drops the factory's `Authorization` header, sends the key as `x-api-key` and removes any `oauth-…` entry from `anthropic-beta`, which the API may refuse on a request with an API key. A build without an `api_key` whose proxy is its own because of the stocks runs `Caddyfile` with the runner's key, as the shared proxy does. Starting the proxy counts against the build's time limit, and cancelling the build stops it; once a build is cancelled no factory container starts, even when its proxy became ready at the same moment. When the build ends, the runner removes the proxy and asks Docker whether it is gone, a few times at most and only while the build's time lasts, so removing it never keeps the build running or its slot taken past the time limit. Until Docker confirms the proxy gone, the runner keeps trying in the background every few seconds, straight away after a cancellation or when the time ran out, and logs `proxy_not_removed` for each failed attempt.

Stock photos come through a build's own proxy, on the runner's keys. Each stock is one file, `stocks/<provider>.Caddyfile` (the provider in lowercase letters, digits and `-`), with `handle` blocks for `/stock/<provider>/…` that read the key from `{env.STOCK_<PROVIDER>_API_KEY}`, and nothing else in the runner names a stock: adding one is adding its file and setting its variable. Every proxy's Caddyfile imports `/etc/caddy/stocks/*.Caddyfile` before its final 404. The runner reads the stock keys at start, and mounts the file of each stock it has a key for there, read-only, into every build's own proxy, which gets those keys too; the shared proxy gets none, so turns, which anyone can start without paying, never reach a stock. With nothing mounted the import matches nothing and Caddy only logs a warning; a factory treats 404 under `/stock/<provider>/` as no such stock. The one stock now is Pixabay, `stocks/pixabay.Caddyfile`, which mirrors Pixabay's API: exactly `GET /stock/pixabay/api/` goes to `https://pixabay.com/api/` with the factory's query, except that the proxy sets `key` to the runner's key in place of any `key` the factory sent, and `GET /stock/pixabay/get/…`, the path of a hit's `webformatURL` or `largeImageURL`, goes to `https://pixabay.com/get/…` without a key; anything else under `/stock/pixabay/`, another method included, answers 404. Both send `Host: pixabay.com` and a fixed `User-Agent: FactoryHorde runner (stock photos for a website build)`, because Pixabay's Cloudflare refuses some clients' own (Python's urllib gets 403), and drop the factory's `x-api-key` and `Authorization`; Pixabay's answers, its 400 and 429 included, come back as they are.

The proxies reach OpenRouter, Anthropic and the stocks through the runner's egress network, `fh-runner-<owner>-egress`, a bridge created at start with traffic between its containers turned off (`com.docker.network.bridge.enable_icc=false`): no proxy is on Docker's default network, and the proxies cannot reach each other. A proxy is first created with `docker create`, then started by an attached `docker start`, which gives it its secret on stdin, so the secret only ever reaches a container Docker has finished creating; the container's shell reads it into Caddy's environment. A proxy with stocks gets one more secret per stock, one per line: the inference key first, then each stock key into its `STOCK_<PROVIDER>_API_KEY`; only the first line of each secret is sent. So the keys stay in memory, in the runner and in the proxy processes: they are in no command line, file, status or log, nor in Docker's container configuration (`docker inspect`), and the runner removes `OPENROUTER_API_KEY` and every `STOCK_…_API_KEY` from the environment of every Docker command it runs. Whoever has access to Docker on the host can still read a running proxy's process environment. Docker's default address pools hold only a few dozen networks, so very many calls at once can fail until earlier ones end.

Everything the runner creates in Docker is named `fh-runner-<owner>-…` and labelled `fh-runner=<owner>`, where the owner comes from `RUNNER_DATA`. At start and stop the runner removes only its own containers and networks, so runners with different data folders can share a host.

A full-stack build or change also gets three services, started with `docker compose --project-name <the build's container name> … up --detach --wait db cache registry-proxy` on the build's own network, over `full_stack/services.yaml`, all with the runner's label: `db` (Postgres) and `cache` (Redis) of `full_stack/compose.yaml`, with limits like the factory's and data only in memory, and `registry-proxy`, a copy of the validator's Squid that is also on the egress network and tunnels only to PyPI (`pypi.org`, `files.pythonhosted.org`) and npm (`registry.npmjs.org`), so the factory chooses and tries its own packages. Starting them counts against the build's time limit, and the factory gets `DATABASE_URL=postgresql://app:app@db:5432/app`, `REDIS_URL=redis://cache:6379`, `PIP_PROXY=http://registry-proxy:3128` and `npm_config_https_proxy=http://registry-proxy:3128`: pip and npm use the proxy without flags, and nothing else of the factory reaches out. A validator's round gives a full-stack factory the same, with a password of its own; `tests/test_contract.py` checks that these, the customer's `compose.yaml` and the validator's agree. However the build ends, `docker compose … down --volumes` removes them before its network goes; after a crash the runner's cleanup does. Turns never get them.

## Code and tests

Each module of the package does one job: `sandbox` (Docker: getting an image ready, the containers and the proxies, configured by `Caddyfile` for the shared proxy, `api-key.Caddyfile` for a build's own with a Console API key and `openrouter.Caddyfile` for one with an OpenRouter API key, plus the files of the runner's stocks from `stocks/`), `factories` (which image a call runs, and the images got ready since start, one attempt per image in the background), `conversations` (turns and `/state`), `builds`, `apps` (the app types and a full-stack app's `compose.yaml`), `files` (checking and zipping what a container left), `server` (the HTTP API), `settings`, and `app`, which wires them together. The offline tests live in `runner/tests/`, with a fake `docker` standing in for the factories and their images. `runner/conftest.py` keeps pytest and IDEs from collecting anything under `runner/data/`, where factories write code that must never be imported on the host. CI runs these tests together with ruff and basedpyright on the package. Run the tests from the repository root:

```sh
uv run --frozen --project validator pytest runner/tests -q
```

The facilitator's backend tests also start this package on the fake `docker` of `tests/harness.py` to check the facilitator's HTTP client against the API (`facilitator/app/src/facilitator/factory/tests/test_runner_contract.py`), so a change here also runs the facilitator's CI.

## Running a factory locally

Locally a factory runs through the same runner as on the server, as the default `RUNNER_IMAGE`: a local tag works there, while a call can only name a `ghcr.io` image pinned by digest. It needs Docker, `curl`, `jq` and an OpenRouter API key. Build a miner's image in a [factory-horde-demo-miners](https://github.com/backend-developers-ltd/factory-horde-demo-miners) checkout, then start the runner on it from this repository's root:

```sh
docker build --provenance=false --platform linux/amd64 --tag fh-miner-pipeline:dev pipeline  # in factory-horde-demo-miners
export OPENROUTER_API_KEY=sk-or-...
RUNNER_IMAGE=fh-miner-pipeline:dev python3 -m runner
```

`--provenance=false` keeps an unchanged image's ID the same between builds, so a rebuild does not drop the conversations' state folders.

In another terminal, start a conversation and fetch the factory's reply once the turn is `completed`. Every turn sends the whole conversation: before the next call, add the factory's reply (with `"role": "factory"`) and the customer's next message to `messages`.

```sh
conversation=$(python3 -c 'import uuid; print(uuid.uuid4())')
curl -s -X POST "localhost:8080/conversations/$conversation/turns" -d '{
  "protocol_version": 1,
  "messages": [ { "role": "customer", "text": "I want a website for my bakery" } ]
}'
curl -s "localhost:8080/conversations/$conversation/turns/latest"  # until "status" is "completed"
```

Build an accepted proposal's `specification`, or any specification file, and fetch the project:

```sh
build=$(python3 -c 'import uuid; print(uuid.uuid4())')
jq -Rs '{specification: .}' specification.md | curl -s -X PUT "localhost:8080/builds/$build" -d @-
curl -s "localhost:8080/builds/$build"                          # until "status" is "completed"
curl -s -o project.zip "localhost:8080/builds/$build/artifact"
```

The latest turn of each conversation, every build and the factory's logs stay under `runner/data/`. The demo miners `oneshot` and `openhands` do not interview, so their turns answer 404: build straight from the brief.
