# Factory runner protocol

The facilitator reaches the winning factory through the FactoryHorde *runner*: an HTTP service that runs the
factory image's interview command once per interview turn, its build command once per build and its change command
once per change. Two documents define the protocol:

- the runner's API: [`runner/README.md`][runner] in this repository;
- the factory's side: [The interview contract][interview-contract] in
  `backend-developers-ltd/factory-horde-demo-miners`. [The factory contract][factory-contract] in the same
  README defines the progress lines a build may print.

This document describes the parts the facilitator uses, how it uses them and what users see for each runner
answer. [Extensions the runner does not provide](#extensions-the-runner-does-not-provide) lists what the facilitator
supports beyond them.

The facilitator side lives in `app/src/facilitator/factory/`:

- `contact.py`: `FactoryContact`, the interface the rest of the application uses;
- `http_contact.py`: `HttpFactoryContact`, its implementation for the runner;
- `interview_turns.py`: one interview turn, from sending the conversation to the factory's reply;
- `transport.py`: HTTP requests to the runner, with transport failures mapped to errors, and the runner's time
  read from its answers;
- `wire.py`: the JSON documents and their validation;
- `testing/fake_runner.py`: a [fake runner](#fake-runner) for development and tests.

[runner]: ../../runner/README.md
[interview-contract]: https://github.com/backend-developers-ltd/factory-horde-demo-miners/blob/master/README.md#the-interview-contract
[factory-contract]: https://github.com/backend-developers-ltd/factory-horde-demo-miners/blob/master/README.md#the-factory-contract

## Connection

- Base URL: `FACTORY_RUNNER_URL`, over plain HTTP. The runner has no authentication, so only the facilitator's
  containers may reach it; [Reaching the factory runner](../README.md#reaching-the-factory-runner) describes where
  it runs.
- The conversation ID is the project's ID and the build ID is the facilitator's build ID, both canonical UUIDs.
- Each request waits up to `FACTORY_REQUEST_TIMEOUT` (default 30 s) to connect and for each read of the answer;
  starting a build or a change waits `FACTORY_START_TIMEOUT` (default 10 s) instead. A whole interview turn is bounded as
  [Waiting for the reply](#waiting-for-the-reply) describes, and a whole archive download by
  `FACTORY_ARCHIVE_TIMEOUT` (default 900 s).
- Redirects are not followed, so a request, and the user's API key with it, never reaches another address; a 3xx
  answer is a reply outside the protocol.

### The runner's clock

A turn's `deadline`, and a build's `deadline` and progress `time` values, are times on the runner's clock, which
may differ from the facilitator's when the runner runs on another host. The facilitator moves them onto its own
clock by the difference between its time on receiving the answer and the runner's time in the answer's HTTP `Date`
header, which the runner's server sends with every answer, to the second. When that header is missing or cannot be
read, the times are used as the runner sent them. `runner_clock_offset` in `transport.py` computes the difference.

## Operations

| `FactoryContact` method | Runner requests |
|---|---|
| `next_interview_reply` | `POST /conversations/{project id}/turns`, then `GET /conversations/{project id}/turns/latest` until the turn ends |
| `forget_conversation` | `DELETE /conversations/{project id}` |
| `prepare_factory` | `POST /factories` with `{"image"}` |
| `start_build` | `PUT /builds/{build id}` with `{"specification", "api_key", "factory"}` |
| `start_change` | `PUT /builds/{build id}` with `{"change", "base", "api_key", "factory"}` |
| `get_build_status` | `GET /builds/{build id}` |
| `download_build_archive` | `GET /builds/{build id}/artifact` |

`DELETE /builds/{id}` (cancel) is not used: users cannot cancel builds. A build the runner's operator cancels is
shown as cancelled.

### Naming the factory

A turn and a build may name the factory that runs them, a `Factory` with the image a miner committed and the
miner's hotkey. The request then carries

```json
"factory": {"image": "ghcr.io/…@sha256:…", "miner_hotkey": "5F…"}
```

beside its other fields. Without a factory the request has no `factory` key, and the runner runs its default
`RUNNER_IMAGE`. The facilitator names the factory in use when it [follows a chain](#the-factory-in-use) and none
when `CHAIN` is empty. The runner answers 400 to a `factory` whose `image` is not a
`ghcr.io` reference pinned by its `sha256` digest (`factory must be an object with a ghcr.io image pinned by sha256
digest`), and to a request that names none when it has no default (`no factory named and the runner has no
default`); both are `FactoryRejectedError`.

## Preparing a factory

`prepare_factory(image)` sends `POST /factories` with `{"image": "ghcr.io/…@sha256:…"}`, which asks the runner to
get the image ready (pull it, then look for its interview and change commands) before customers reach it, and returns a
`FactoryReadiness` saying where that stands:

| Runner answer | `FactoryReadiness` |
|---|---|
| 202 `{"image": "…", "status": "preparing"}` | `PREPARING`; the runner is still getting it ready |
| 200 `{"image": "…", "status": "ready", "interviews": true, "changes": true}` (each `true` or `false`) | `READY`, with `interviews` and `changes`; `changes` is `None` (unknown) when the answer leaves it out |
| 200 `{"image": "…", "status": "failed", "error": "…"}` | `FAILED`, with the runner's `error` cut to 2_000 characters, or none when it gave none; the runner starts a new attempt, which the next call reports |

- The same call again only answers; the runner runs one attempt per image at a time and keeps what is ready in
  memory until it stops.
- `interviews` must be `true` or `false`, `changes` `true`, `false` or missing (`null` counts as missing), and any
  other `status` is a reply outside the protocol (`FactoryReplyError`). The `image` the runner echoes is not
  checked.
- 400 `image must be a ghcr.io reference pinned by sha256 digest` is `FactoryRejectedError`; the request waits up
  to `FACTORY_REQUEST_TIMEOUT`, and the other failures are those of [Errors](#errors).

### The factory in use

With `CHAIN` set, the chain sync (`app/src/facilitator/chain/sync.py`, every `CHAIN_SYNC_INTERVAL` seconds on the
`worker` queue) reads the subnet through Pylon and makes the best candidate by incentive the factory in use:

- it calls `prepare_factory` for that one only, so the runner gets its image ready before a customer's first turn
- the answer never changes the choice: a factory that is `PREPARING`, `FAILED` or `READY` without interview is in
  use all the same; a turn to a factory without interview command fails as
  [404](#factories-that-do-not-interview-404) describes
- `FAILED` is logged at info with the runner's error; the next sync asks again, which starts a new attempt
- any `FactoryError` is logged as a warning and counted as `runner_failed`; the choice is stored anyway
- it keeps whether the factory in use changes projects (`ChainState.factory_changes`, shown read-only in the admin):
  - a `READY` answer sets it to the answer's `changes`, which is unknown when the runner did not say
  - any other answer, or no answer, keeps what is known about the same factory, and leaves a newly chosen one
    unknown
  - `chain.selection.factory_in_use_changes()` answers `False` only when the factory in use is known to lack the
    change command; then no change starts (see [Starting a change](#starting-a-change)). Without `CHAIN` it is
    always unknown

Without candidates the factory in use stays as it is, also when the chain lists it no more.

With a miner's hotkey in the chain state's override, which staff choose in `/admin/` among the factories of the last
read (`chain/admin.py`; only listed factories can be chosen, so a miner without incentive cannot be unless its factory
is in use; saving queues a sync at once), that miner's committed factory is the factory in use instead of the best
candidate, whatever its incentive, and follows the miner's next commitments; the served list stays ranked by
incentive, with the factory in use appended last at incentive 0.0 when it is no candidate. When that miner has no
valid envelope, the sync logs a warning and chooses as without the override.

- An interview turn names the factory in use at the moment its Celery task sends it, so a retry after a change goes
  to the new factory with an empty `/state`; the conversation is sent whole, so it goes on.
- A build, and a change, names the factory in use when the user pays, stores it and keeps it: `start_build`,
  `start_change` and the build's API answer carry the stored one. A change may run on another factory than the
  version it changes.
- Before any factory was chosen, requests that would ask the factory for a reply and build starts are refused with
  503 "No factory is available right now. Try again later.", and a queued turn fails with that message.

## Interview turns

### The conversation sent

Every turn sends the whole stored conversation as `conversation.json`:

```json
{
  "protocol_version": 1,
  "finish": false,
  "app_type": "static_website",
  "experience_level": "layman",
  "messages": [
    {"role": "customer", "text": "Application name: Maple Street Bakery\n\nA website for my bakery."},
    {"role": "factory", "kind": "question", "text": "What should a visitor be able to do?", "suggestions": ["Check opening hours", "Order online"]},
    {"role": "customer", "text": "Check opening hours"}
  ]
}
```

- `app_type` (`static_website` or `full_stack_web_app`) and `experience_level` (`layman`, `intermediate` or
  `expert`) are the user's current choices.
- The contract has no field for the application's name, so the first customer message, the brief, carries it:
  `Application name: <name>`, a blank line and the user's description.
- When the user changes the brief after the interview started, the next turn carries a customer message starting
  with `I changed my brief.` that lists each change, for example
  `Application type: Full-stack web app (was: Static website)`; a changed description is quoted in full. Earlier
  messages never change.
- `finish: true` means the user asked to stop the questions; their message reads `That's enough, show me the plan.`
- A turn that [names its factory](#naming-the-factory) also carries `factory`. The runner takes it out before the
  factory gets `conversation.json`, and it is no part of the kept history.
- A factory message is the factory's earlier reply as the facilitator stored it, with `role` added and without the
  reply's `version`: `kind` and `text`, plus `suggestions` for a question or `specification` for a proposal. A
  proposal's `estimated_cost` is not sent back. A question that had [options](#options) carries them too, each
  with its `label` and its `description` when it had one, but never its `image`:
  `"options": [{"label": "Warm and handmade", "description": "Calm and homely."}, {"label": "Plain"}]`. A question
  without options has no `options` key.
- The runner gives the factory its state folder only while the history of who said what is unchanged. The
  facilitator stores reply texts with some characters replaced (see [Limits](#limits)), so after a reply that
  contained any, the factory's next turn starts with an empty state folder and continues from the conversation
  alone.

### Waiting for the reply

1. `POST /conversations/{id}/turns` sends the conversation. The runner answers 202 with the turn's status,
   `{"status": "running", "deadline": "…"}`; the deadline is the runner's time limit for the turn
   (`RUNNER_TURN_SECONDS`, default 420 s: the turn that makes pictures for [options](#options) takes minutes).
2. The facilitator asks `GET /conversations/{id}/turns/latest` every `FACTORY_TURN_POLL_INTERVAL` seconds
   (default 2, greater than 0) until the status is `completed`, which carries the factory's `reply`, or `failed`,
   which carries the runner's `error`.
3. The wait ends at the turn's deadline plus 15 s, or `FACTORY_TURN_TIMEOUT` seconds (default 440) after the POST,
   whichever comes first. Each request's timeout is cut to the time left, with a floor of 1 s, so a turn takes at
   most about 2 s longer than `FACTORY_TURN_TIMEOUT`.
4. The deadline is a time on the runner's clock and is moved onto the facilitator's, as [The runner's
   clock](#the-runners-clock) describes, so the time left until it does not depend on the two clocks agreeing.
5. While polling, a runner that cannot be reached, times out, breaks the connection or answers HTTP 5xx is asked
   again at the next poll until the wait ends.

`FACTORY_TURN_TIMEOUT` must be at least the runner's `RUNNER_TURN_SECONDS`; otherwise the facilitator stops waiting
for turns the runner would still finish.

The Celery task that waits, `request_factory_reply` on the `interview` queue, has a soft time limit of
`FACTORY_TURN_TIMEOUT` plus 60 s and a hard one 30 s later, instead of the 5-minute `CELERY_TASK_TIME_LIMIT` of other
tasks, so a turn that uses all of its time is never cut. Celery's thread pool, which runs that queue, does not enforce
time limits at all; they apply only if the queue runs on a process pool.

### Turn conflicts (409)

The runner runs one turn per conversation at a time and answers 409 to a POST while an earlier turn of the
conversation runs, for example one the facilitator stopped waiting for. `turns/latest` reports only the latest
turn and carries no turn ID, so the facilitator polls it until the earlier turn has ended, then sends the current
conversation again, all within the same wait. The earlier turn's reply is never used.

### Factories that do not interview (404)

The runner answers 404 to the POST when its factory image has no interview command
(`/usr/local/bin/factory-horde-interview`), and suggests building straight from the brief. The facilitator has no
such flow, so the 404 means that the runner's `RUNNER_IMAGE`, or the factory the turn names (with a chain followed,
the chain's best factory, whether it interviews or not), has no interview command, such as the demo miners
`oneshot` or `openhands`. The facilitator logs it at error level as
`Factory runner's image cannot hold interviews`, with the runner's `error` in the `runner_explanation` field, and
the user sees "The factory can't hold interviews right now. Try again later."

The runner also answers 404 to a path it does not know, so a `FACTORY_RUNNER_URL` with a wrong path, such as an
extra prefix, ends up in the same log entry; its `runner_explanation` is then `no such endpoint` instead of `this
factory does not interview, so build straight from the brief`.

A 404 from `turns/latest` after the facilitator's own POST means that the runner no longer has the turn; it
counts as an unknown outcome.

### Replies

A completed turn's `reply` is the factory's `reply.json` as the runner checked it, a question or a proposal:

```json
{"version": 1, "kind": "question", "text": "What should a visitor be able to do?", "suggestions": ["Check opening hours", "Order online"]}
{"version": 1, "kind": "proposal", "text": "A single-page site with opening hours.", "specification": "# Bakery website\n…"}
```

The facilitator reads it as follows; anything else is a reply outside the protocol:

- `version` must be the integer 1.
- `kind` is `question` or `proposal`, or the [refusal](#refusals) extension.
- `text` and `specification` must be non-empty strings within the [limits](#limits).
- `suggestions` must be a list of strings. Blank ones are dropped, only the first 10 are kept, and one longer than
  200 characters is cut to 199 characters and `…`.
- A question may carry `options`, read as [Options](#options) describes; a proposal's `options` are ignored.
- Unknown fields are ignored.
- After `finish: true` the reply must be a proposal. The runner fails a turn whose reply is a question; should one
  arrive anyway, the user sees "The factory did not return a plan. Try again."

### Options

A question's `options` are answers with a picture, which the customer can pick as cards; picking one sends its
`label` as the customer's message, exactly like a suggestion. The factory repeats the labels in `suggestions`, so a
client without cards still shows them as suggestions.

```json
"options": [
  {"label": "Warm and handmade", "description": "Calm and homely.", "image": {"media_type": "image/jpeg", "data": "<base64>"}},
  {"label": "Plain"}
]
```

- The runner checks them and fails the turn of a factory that breaks its rules (`reply.json breaks the contract: `
  and the rule). The pictures come from a miner's image, so the facilitator checks them again with the same rules,
  and any option outside them makes the reply invalid (`FactoryReplyError`): the runner would have failed that turn.
  - at most 6 options; `options` missing, `null` or `[]` means none
  - `label`: a non-blank string of at most 80 characters, unique within the reply
  - `description`: optional, a string of at most 300 characters; a blank one counts as none
  - `image`: optional; `media_type` is `image/jpeg`, `image/png` or `image/webp`, and `data` is padded standard
    base64 without line breaks of 1 byte to 512 KiB that start with that format's signature (`FF D8 FF`, the PNG
    signature, or `RIFF` with `WEBP` at byte 8)
  - other fields of an option or its image are ignored
- Labels and descriptions get the same character replacement as other reply texts (see [Limits](#limits)).
- Each option is stored with its message (`MessageOption`: position, label, description, the picture's media type
  and bytes) and deleted with it, which happens when its project is deleted. Showing the conversation never loads
  the bytes.
- In the API, each message has `options`, `[]` for one without: `{"label", "description", "image_url"}`, with
  `description` and `image_url` `null` when the option has none.
- Each picture is served at `GET /api/v0/project/interview/options/{option id}/image/`, only to the session whose
  project holds the message; any other request, and an option without a picture, gets 404. The answer carries
  exactly the stored media type, `X-Content-Type-Options: nosniff`, a `Content-Security-Policy` of its own in place
  of the site's (`default-src 'none'`, `frame-ancestors 'none'` and `sandbox`, set with django-csp's `@csp`) and
  `Cache-Control: private, max-age=31536000, immutable`, since an option's picture never changes. It has no `ETag`
  or `Last-Modified`, so a browser that revalidates gets the picture again with the same headers rather than a 304,
  which `ConditionalGetMiddleware` would build without the picture's policy. The web client
  shows it only in `<img>` elements. A shared build page shows no conversation, so it shows no pictures either.
- Pictures are never sent back to the runner: an earlier question goes back with its options' labels and
  descriptions only (see [The conversation sent](#the-conversation-sent)).

### What the user sees

Every failed turn keeps the conversation, and the user can retry without retyping.

| Runner answer | Facilitator reading (`facilitator.factory.errors`) | Shown in the chat |
|---|---|---|
| Turn `completed` | The question or proposal is added to the conversation | The question with its suggestions and options, or the plan |
| Turn `failed`: the command's exit code, a missing or broken reply, the turn's time limit, a runner restart | `FactoryTurnFailedError` | "The factory couldn't answer this time. Your conversation is saved, so you can try again." |
| POST 400: the conversation breaks the contract, the `factory` is malformed, or none is named and the runner has no default | `FactoryRejectedError` | "The factory could not process your message. Try again." |
| POST 404: the image does not interview | `FactoryNoInterviewError`, logged at error level | "The factory can't hold interviews right now. Try again later." |
| POST 409 | The earlier turn is awaited and the conversation sent again | Nothing; the wait goes on |
| POST 503 (the runner is stopping) or another 5xx, no connection, a timeout, a broken connection; no outcome before the wait ends; `turns/latest` 404 after the POST | `FactoryUnreachableError` or `FactoryOutcomeUnknownError` | "We couldn't reach the factory. Your conversation is saved, so you can try again." |
| A reply outside the protocol or its limits, a redirect | `FactoryReplyError` | "The factory sent a reply we couldn't read. Try again." |

Independently of the runner, a turn that waited in the Celery queue for longer than `FACTORY_TURN_QUEUE_TIMEOUT`,
or has run for longer than `FACTORY_TURN_TIMEOUT` plus 2 minutes, is failed with "The factory did not answer in
time. Try again."

### Forgetting a conversation

`DELETE /conversations/{id}` deletes the conversation's state folder and latest turn on the runner. A task on the
`worker` Celery queue sends it when an unpaid project whose interview had started is deleted: the user started
over, or the daily cleanup found the project abandoned. Projects with builds are never deleted, so their
conversations stay on the runner.

- 204, and 404, count as success.
- 409 means that a turn of the conversation still runs. The request is sent again `FACTORY_TURN_TIMEOUT` seconds
  later, up to 3 times.
- When those retries run out, and after any other failure, the facilitator logs a warning and the conversation
  stays in the runner's `RUNNER_DATA`.

## Builds

### Starting a build

```json
{"specification": "# Bakery website\n…", "api_key": "sk-…"}
```

A build that [names its factory](#naming-the-factory) also carries `factory`; the runner runs that factory and
reports it in the build's status.

- The specification is the accepted proposal's, followed by `## Additional details from the customer` and the
  brief changes recorded after a refusal, if any.
- `api_key` is the key that pays for the build, an OpenRouter API key, such as `sk-or-v1-…`, or an Anthropic API
  key from Claude Console (platform.claude.com), such as `sk-ant-api03-…`: the user's own (`byok`), or
  `FREE_BUILD_API_KEY` for a staff user's `free` build. The facilitator never stores it. The runner gives it to an
  inference proxy of the build's own, which sends it upstream; the factory's container never receives it. The
  runner tells the kinds apart by prefix: the proxy sends an OpenRouter key (`sk-or-…`) as the
  `Authorization: Bearer` header to OpenRouter's Anthropic-compatible endpoint, and any other key to Anthropic as
  the `x-api-key` header. The runner keeps the key only in memory, never on disk, in Docker's container
  configuration, in a status or in its log, and does not check it with its provider in advance. A build without a
  key, or with a `null` or blank one, runs on the runner operator's OpenRouter key (`OPENROUTER_API_KEY`), which
  every interview turn uses too. An `api_key` that is not a string is answered with 400
  `{"error": "api_key must be a string"}`, and a Claude subscription token from `claude setup-token`
  (`sk-ant-oat…`) with 400 and an error that asks for an OpenRouter or Claude Console API key; the user sees that
  error as the reason the build did not start.
- Each payment starts a build under a new build ID. The runner answers 202, or 200 when the same request arrives
  again, so a repeated request never starts a second build; the repeated request's key and factory are ignored.

| Runner answer | Facilitator reading | What the user sees |
|---|---|---|
| 202 or 200 | The build is accepted | The build, `waiting` until the next status sync |
| 4xx with `{"error": "<message>"}`, such as 400 or 409 | `FactoryRejectedError`: nothing was started; the build record is removed | "We couldn't start the build: \<message\>. Nothing was started, so you can try again." |
| No connection | `FactoryUnreachableError`: nothing was started; the build record is removed | "We couldn't start the build: the factory could not be reached. Nothing was started, so you can try again." |
| 503 (the runner is stopping) or another 5xx, a timeout, a broken connection | `FactoryOutcomeUnknownError` | The build stays `starting` until the status sync learns the runner's state. A runner 404 more than `FACTORY_START_TIMEOUT` + 60 s after the start fails it with "The build could not be started." |

The facilitator relies on a 4xx answer meaning that nothing was started, since the user may then pay again. In the
runner's message, the key the request carried and anything else that looks like a key are replaced by
`[redacted]`.

### Starting a change

```json
{"change": "Make the header navy and add an FAQ section", "base": "<build id>", "api_key": "sk-…"}
```

A change is a build of the same project, on the project's current version: `base` is that version's build ID, and
`change` the customer's request as they typed it, without surrounding whitespace (at most 4_000 characters, no null
characters). It [names its factory](#naming-the-factory) like a build, and `api_key` is the same as for a build;
everything after the start (status, progress, archive) is that of a build. The runner copies the base's project and
specification into the change's input and adds the requests of earlier changes itself.

- The facilitator records the change as a `starting` build before it asks, exactly as for a build: the answer
  settles it the same way, and an unknown outcome is left to the build sync.
- It asks only while the factory in use is not known to lack the change command (see [The factory in
  use](#the-factory-in-use)).

| Runner answer | Facilitator reading | What the user sees |
|---|---|---|
| 202 or 200 | The change is accepted | The change, `waiting` until the next status sync |
| 404 `this factory does not change projects` | `FactoryNoChangesError`: nothing was started; the record is removed | "The factory in use right now can't change an existing project, so nothing was started. Check back later." |
| Another 4xx, such as 409 `the base build is not available` (the base's files are gone from the runner) | `FactoryRejectedError`: nothing was started; the record is removed | "We couldn't start the change: \<message\>. Nothing was started, so you can try again." |
| No connection | `FactoryUnreachableError`: as for a build | "We couldn't start the change: the factory could not be reached. Nothing was started, so you can try again." |
| 503 or another 5xx, a timeout, a broken connection | `FactoryOutcomeUnknownError`: as for a build | The change stays `starting` until the status sync learns the runner's state |

When the runner learns only while getting the image ready that it has no change command, the change fails with
`this factory does not change projects` as its error, and the previous version stays current.

The runner also answers 404 to a path it does not know, so a `FACTORY_RUNNER_URL` with a wrong path reads as a
factory that cannot change projects too.

### Build status

The build sync, a task on the `celery` queue that runs every `BUILD_SYNC_INTERVAL` seconds, asks
`GET /builds/{id}` about unfinished builds and stores what it reads:

- `status`: `waiting`, `running`, `completed`, `failed` or `cancelled`, shown to the user as it is.
- `deadline`: the runner's time limit for the running build, moved onto the facilitator's clock (see [The runner's
  clock](#the-runners-clock)). The facilitator keeps the one last reported and returns it as the build's `deadline`
  in its API, in UTC, or `null`; the web client shows it while the build runs. A deadline without a time zone, or
  one that cannot be read, counts as none.
- `progress`: what the factory reported while it ran, as `{"time", "text"}` entries in order, `[]` when it reported
  nothing. The runner records each progress line the build command prints (`{"event": "progress", "text": "…"}`,
  see [The factory contract][factory-contract]) with the time it saw the line, strips the text and cuts it to 500
  characters, and keeps at most 500 entries. Times must carry a time zone and, in UTC, fall within the years 1 to
  9999; the facilitator moves them onto its own clock like the deadline.
- `error`: why a failed build failed, cut to 2_000 characters. Without one, the user sees "The factory did not say
  why the build failed."
- `paid_with`: what pays for the build's inference, as the runner decided it from the key it received: `runner` (no
  key, so the runner operator's OpenRouter key), `openrouter_key` or `api_key`, or `subscription_token` on a build
  that an earlier runner started with a Claude subscription token. Only the runner knows what it used; the
  facilitator only knows what it sent. A missing or unknown value counts as none and keeps the one last reported.
  The facilitator returns it as the build's `paid_with` in its API, or `null` until the runner reports it. The build
  page shows it to everyone who can open the build, and a `free` build as free of charge whatever the runner reports.
- `factory` (the miner's hotkey and image), a change's `base` and any other field are ignored.

Before storing them, the facilitator replaces anything that looks like an API key in `error` and in progress texts
with `[redacted]`.

| Runner answer | What happens |
|---|---|
| 200 | The status is stored and shown |
| 404 | The build fails with "The factory has no record of this build.", or with "The build could not be started." while it is still `starting` |
| 500 (the status cannot be read) or another 5xx, no connection, a timeout, a reply outside the protocol | Nothing changes; after `BUILD_STATUS_STALE_AFTER` seconds without a successful read, the user sees that the state is unknown |

### Build archive

Once a build is `completed`, a task on the `worker` queue downloads `GET /builds/{id}/artifact`, the zip of the
factory's `/output`, into `BUILD_ARCHIVE_ROOT`. Before the build is completed, the runner answers 409.

- A failed download is retried after 30 seconds, 2, 10 and 60 minutes. When the fifth attempt fails too, the build
  fails with "The build finished, but its files could not be retrieved."
- An archive over `FACTORY_ARCHIVE_MAX_BYTES`, or one that cannot be opened as a zip archive, fails the build at
  once.
- The run instructions shown next to the download are the build's [`run_instructions`](#run-instructions) when the
  runner sends them, otherwise a `README.md` at the root of the archive or inside its only top-level directory
  (first 64 KiB). A README the facilitator cannot read, such as an encrypted one, counts as missing; without
  either, the user sees a short generic note.

## Errors

Every failure tells the facilitator what it may assume about the runner's state. The
`facilitator_factory_requests_total` metric counts requests by `outcome`: `ok`, `unreachable`, `rejected`,
`no_interview`, `no_changes`, `conversation_busy`, `not_found`, `turn_failed`, `outcome_unknown`, `invalid_reply`
or `archive_too_large`.

| Runner behaviour | Facilitator reading (`facilitator.factory.errors`) |
|---|---|
| No connection could be established | `FactoryUnreachableError`: the request never arrived |
| HTTP 4xx with `{"error": "<message>"}` | `FactoryRejectedError`: the request took no effect; the message may be shown to users after redaction |
| HTTP 404 to a turn's POST | `FactoryNoInterviewError`: the runner's image cannot interview, or `FACTORY_RUNNER_URL` has a wrong path |
| HTTP 404 to a change's PUT | `FactoryNoChangesError`: the factory cannot change projects, or `FACTORY_RUNNER_URL` has a wrong path |
| HTTP 409 to `DELETE /conversations/{id}` | `FactoryConversationBusyError`: a turn of the conversation still runs |
| HTTP 404 on `GET /builds/{id}` or its artifact | `FactoryBuildNotFoundError`: the runner does not know the build |
| A turn that ended `failed` | `FactoryTurnFailedError`: the runner's `error`; the runner keeps the conversation's state as it was before the turn, so the turn can be sent again |
| A timeout after sending (also an archive download longer than `FACTORY_ARCHIVE_TIMEOUT`, or a turn without an outcome when its wait ends), HTTP 5xx or a broken connection | `FactoryOutcomeUnknownError`: the request may or may not have taken effect |
| A redirect (HTTP 3xx), or a reply outside the protocol or its limits | `FactoryReplyError`; an archive over `FACTORY_ARCHIVE_MAX_BYTES` is `FactoryArchiveTooLargeError` |

## Limits

The runner limits the time of turns and builds, the size of a reply (8 MiB), a question's options and the size of
build progress. The facilitator's own limits are below (`wire.py`). Control characters other than line feed, carriage return and tab, and UTF-16 surrogates
without their partner (such as a lone `\ud83d` escape), are replaced with U+FFFD in every text read from the runner
and in a `README.md` used as run instructions.

| Value | Limit |
|---|---|
| question, proposal or refusal text | 20_000 characters; a longer one makes the reply invalid |
| suggestions | the first 10 kept, each cut to 200 characters |
| options | the runner's own: 6, each with a label of up to 80 characters, a description of up to 300 and a picture of up to 512 KiB; more makes the reply invalid |
| specification | 200_000 characters; a longer one makes the reply invalid |
| progress | 500 entries, each up to 500 characters, the runner's own limits |
| build error, failed turn's error, error of a 4xx answer | cut to 2_000 characters |
| run instructions | 65_536 characters |
| archive | `FACTORY_ARCHIVE_MAX_BYTES` (default 200_000_000 bytes) |

## Extensions the runner does not provide

The facilitator supports these, but neither the runner nor the interview contract has them. Each is optional:
without it, the facilitator works as described above. They are open requests to the runner's author, and for
replies to the interview contract's author as well.

### Refusals

- **In the facilitator:** a reply `{"version": 1, "kind": "refusal", "text": "The interview budget is used up."}`
  means that the factory takes no further part in the conversation. The facilitator closes the chat; the user can
  still pay for the latest proposal, and details they add to the description afterwards are appended to its
  specification under `## Additional details from the customer`.
- **With the runner today:** a reply of any other kind than `question` or `proposal` fails the turn
  ("reply.json breaks the contract"), so a refusal reaches the user as a failed turn and the chat stays open.
- **Needed:** the kind in the interview contract and in the runner's reply check.

### Estimated cost

- **In the facilitator:** a proposal may carry `"estimated_cost": {"amount": "5.00", "currency": "USD"}`, the
  expected LLM spend of the build, shown when the user reviews the plan. `amount` is a decimal string with at most
  two decimal places, `currency` an ISO 4217 code.
- **With the runner today:** the runner keeps only the contract's fields of a reply, so users always see that the
  factory gave no estimate.
- **Needed:** the field in the interview contract and in the runner's reply check.

### Run instructions

- **In the facilitator:** a completed build's status may carry `run_instructions`, Markdown shown to the user next
  to the download.
- **With the runner today:** the status has no such field, so the facilitator shows the archive's `README.md`,
  which [the factory contract][factory-contract] requires in `/output`.
- **Needed:** the field in the runner, only if factories should give instructions apart from their README.

### Bearer token

- **In the facilitator:** when `FACTORY_RUNNER_TOKEN` is set, every request carries
  `Authorization: Bearer <FACTORY_RUNNER_TOKEN>`.
- **With the runner today:** the runner has no authentication and ignores the header, so the token protects
  nothing. Network isolation, as [Reaching the factory runner](../README.md#reaching-the-factory-runner)
  describes, is the only protection.
- **Needed:** a check of a shared token in the runner.

## Fake runner

`testing/fake_runner.py` answers like the runner and uses only the standard library, so development and the
contact tests need neither Docker nor an inference key:

- Turns run in the background and are reported by `turns/latest`. Conversations and replies are checked as the
  runner checks them, with the same 400 answers and failed turns. A second turn of a conversation, or a `DELETE`
  during a turn, is answered with 409, and a turn longer than the runner's default limit of 420 s fails.
- The scripted factory asks three generic questions with suggestions, then proposes a plan, at once after
  `finish`. Its second question, how the application should look, also carries three options, each with a
  1280 × 800 PNG of a page in its colours, and the suggestion `Show me others`.
- Builds run from the start, with a deadline, and complete after `--build-seconds`; the archive holds `README.md`
  and `index.html`, and the artifact is answered with 409 until then. A change runs the same way and delivers the
  same archive; its request is checked as the runner checks it, with the same 400 answers, 409 when its base is not a
  completed build of the fake and 404 under `--no-change`, and its status shows its `base`. Over the build, the scripted factory prints
  five progress lines, from `Writing the specification` at the start to `Finishing the project` near the end,
  which the build status reports with the runner's limits; `progress` is `[]` before the first.
- Every answer carries a `Date` header with the fake's own time, like the runner's.
- A `POST` or `PUT` without a numeric `Content-Length` is answered with 411, and one whose body is not JSON in UTF-8
  with 400, with the runner's messages; an unknown path is answered with 404 `no such endpoint`.
  `factory/tests/test_runner_contract.py` sends such requests to the fake and to the real runner and compares the
  answers.
- Like the runner, it answers 400 to a build whose `api_key` is not a string, reports each build's `paid_with` by
  the runner's rule for its key, and ignores the `Authorization` header.
- Turns and builds may name a `factory`, which it checks like the runner, with the same 400. A turn's factory is no
  part of its conversation; whichever factory is named, the scripted factory answers. A build's status reports the
  factory the build named, or the fake's default, `fake-factory:dev` without a miner's hotkey. `POST /factories`
  answers 400 to a malformed image like the runner, and `ready` at once for any other, with `interviews: true`, or
  `false` under `--no-interview`, and `changes: true`, or `false` under `--no-change`. It never stores or uses the key and never produces the extensions; tests cover
  those in `factory/tests/test_wire.py`
  and through `MockFactoryContact`.

Options: `--host` (default `127.0.0.1`), `--port` (8700), `--reply-seconds` (how long a turn takes, 2),
`--build-seconds` (30), `--no-interview`, which answers every turn with 404 like a runner whose image does not
interview, whichever factory it names, and `--no-change`, which answers every change with 404 likewise.

The development Compose file runs it as the `factory-runner` service on port 8700; without Docker, run
`uv run manage.py run_fake_factory_runner --port 8700`. `factory/tests/test_http_contact.py` starts its own
instance in a thread and shares a `ManualClock` with the contact, so turns take no real time; a test can give the
fake a clock of its own to stand for a runner on another host, leave out its `Date` header, or script other
progress lines.
