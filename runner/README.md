# FactoryHorde runner

The runner lets the facilitator use a factory over HTTP. It runs one factory image's two commands, one container per call, with the same Docker flags as the [executor](../executor/executor.py) and behind its own copy of the inference proxy, so a customer gets exactly the commands that rounds run. It keeps each conversation's state folder and each build's files. It runs next to the facilitator, not on the validator host. It needs Python 3.14 or newer and Docker, nothing else, and starts from the repository root:

```sh
export CLAUDE_CODE_OAUTH_TOKEN=...
RUNNER_IMAGE=ghcr.io/backend-developers-ltd/fh-miner-pipeline@sha256:... python3 -m runner
```

| Variable | Default | Meaning |
| --- | --- | --- |
| `RUNNER_IMAGE` | required | The winning factory image, set by hand for now. Pulled when it is not on the host. |
| `RUNNER_MINER_HOTKEY` | none | Shown with every build and written into its `task.json`. |
| `RUNNER_DATA` | `runner/data` | Conversations and builds. One runner per folder: a second runner on the same folder stops at start without touching anything. |
| `RUNNER_HOST`, `RUNNER_PORT` | `127.0.0.1`, `8080` | The runner has no authentication: only the facilitator's backend may reach it. |
| `RUNNER_TURN_SECONDS`, `RUNNER_BUILD_SECONDS` | `180`, `3600` | Time limits for a turn and a build. |
| `RUNNER_MAX_BUILDS` | `2` | Builds that run at once; the rest wait. |

## API

The facilitator chooses every conversation and build ID, a canonical UUID. Errors come back as `{"error": "..."}`.

- `POST /conversations/{id}/turns` takes `conversation.json` and, after one run of the interview command, answers 200 with `reply.json`, both exactly as in [the interview contract](https://github.com/backend-developers-ltd/factory-horde-demo-miners/blob/master/README.md#the-interview-contract). 400: the conversation breaks the contract. 404: the image has no interview command, so build straight from the brief. 409: another turn of this conversation is still running. 502: the turn failed (exit code, missing or broken reply, bad state folder, time limit); it left no trace, so it can simply be sent again.
- `DELETE /conversations/{id}` deletes the conversation's state folder: 204.
- `PUT /builds/{id}` with `{"specification": "..."}` starts the build command, as the validator does: 202. The same request again answers 200 without a second build; another specification under the same ID answers 409.
- `GET /builds/{id}` answers the build's status; poll it every few seconds.
- `GET /builds/{id}/artifact` answers the project as a zip once the build is `completed`, otherwise 409.
- `DELETE /builds/{id}` cancels a waiting or running build and answers its status.

```json
{
  "status": "running",
  "factory": { "miner_hotkey": "5F…", "image": "ghcr.io/…@sha256:…" },
  "deadline": "2026-12-03T11:15:00Z"
}
```

- `status` is `waiting` (every build slot is busy), `running`, `completed`, `failed` or `cancelled`. `deadline` appears once the build runs, and `error` says why a build failed.
- A build delivers when the command exits 0 and `/output` holds at least one file, and plain files and folders only.
- Nothing limits the size of a request, a reply, a state folder or a project. Only the two time limits apply.
- Restarting the runner fails the builds that were still waiting or running. Finished builds stay in `RUNNER_DATA`.
- A build whose folder exists but whose status cannot be read keeps its ID: `PUT` answers 409 and the other calls 500 until the status reads again. A build's files are never replaced.

## Docker

Every call runs in an internal Docker network of its own, created like the executor's per-job networks: the inference proxy is its only other member and its gateway gives no route out, so two customers' containers never reach each other. Docker's default address pools hold only a few dozen networks, so very many calls at once can fail until earlier ones end.

Everything the runner creates in Docker is named `fh-runner-<owner>-…` and labelled `fh-runner=<owner>`, where the owner comes from `RUNNER_DATA`. At start and stop the runner removes only its own containers and networks, so runners with different data folders can share a host.

## Code and tests

Each module of the package does one job: `sandbox` (Docker, the image and the proxy), `conversations` (turns and `/state`), `builds`, `files` (checking and zipping what a container left), `server` (the HTTP API), `settings`, and `app`, which wires them together. The offline tests live beside the code, with a fake `docker` standing in for the factory; run them from the repository root:

```sh
uv run --frozen --project validator pytest runner -q
```

## Running a factory locally

Locally a factory runs through the same runner as on the server; only `RUNNER_IMAGE` differs. It needs Docker, `curl`, `jq` and a Claude subscription token from `claude setup-token`. Build a miner's image in a [factory-horde-demo-miners](https://github.com/backend-developers-ltd/factory-horde-demo-miners) checkout, then start the runner on it from this repository's root:

```sh
docker build --provenance=false --platform linux/amd64 --tag fh-miner-pipeline:dev pipeline  # in factory-horde-demo-miners
export CLAUDE_CODE_OAUTH_TOKEN=...
RUNNER_IMAGE=fh-miner-pipeline:dev python3 -m runner
```

`--provenance=false` keeps an unchanged image's ID the same between builds, so a rebuild does not drop the conversations' state folders.

In another terminal, start a conversation. Every turn sends the whole conversation: before the next call, add the factory's reply (with `"role": "factory"`) and the customer's next message to `messages`.

```sh
conversation=$(python3 -c 'import uuid; print(uuid.uuid4())')
curl -s -X POST "localhost:8080/conversations/$conversation/turns" -d '{
  "protocol_version": 1,
  "messages": [ { "role": "customer", "text": "I want a website for my bakery" } ]
}'
```

Build an accepted proposal's `specification`, or any specification file, and fetch the project:

```sh
build=$(python3 -c 'import uuid; print(uuid.uuid4())')
jq -Rs '{specification: .}' specification.md | curl -s -X PUT "localhost:8080/builds/$build" -d @-
curl -s "localhost:8080/builds/$build"                          # until "status" is "completed"
curl -s -o project.zip "localhost:8080/builds/$build/artifact"
```

The latest turn of each conversation, every build and the factory's logs stay under `runner/data/`. The demo miners `oneshot` and `openhands` do not interview, so their turns answer 404: build straight from the brief.
