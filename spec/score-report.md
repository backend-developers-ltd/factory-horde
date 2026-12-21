# Score reports

A validator can report each completed round to a facilitator, which shows the results on its public subnet
dashboard. Reporting is voluntary: the chain never checks it, and a validator that does not report still sets
weights. A report never changes scoring or weights. The validator sends it from retained records after the round has
completed, and a failed report is only logged and retried.

The validator reports when it is configured with `SCORE_REPORT_URL` and `SCORE_REPORT_TOKEN`, as described in the
[installer README](../installer/README.md). The facilitator takes reports from one validator hotkey, with a token its
operator shares with that validator's operator, as the [facilitator README](../facilitator/README.md#subnet-dashboard)
describes.

## Request

`POST <SCORE_REPORT_URL>` with `Content-Type: application/json` and the header `Validator-Token: <token>`. The token
travels in its own header because the facilitator's proxy drops `Authorization`.

The body describes one completed round ([example](fixtures/score-report-v1/round.json), [with a ranking](fixtures/score-report-v1/round-ranked.json)):

| Field | Meaning |
| --- | --- |
| `version` | `1` |
| `validator_hotkey` | The reporting validator's hotkey; it must be the one the facilitator takes reports from. |
| `netuid`, `mechanism_id` | Where the validator sets weights. |
| `round_id`, `sequence` | The round's identity and its number on this validator. |
| `start`, `end` | The round's planned UTC start and end. |
| `completed_at` | When the validator completed the round. |
| `judge_mode` | `review` (the Claude judge) or `fixture` (random scores, local development only). |
| `winner` | The scored miner that weighing gives 90%: the highest score, ties broken by the smallest SHA-256 of the compact JSON `[round_id, hotkey]`. Weighing also leaves out miners that are no longer registered, so on rare occasions the miner it actually weights differs. `null` when no miner was scored. |
| `miners` | Every miner admitted to the round, sorted by hotkey. |

Each miner has:

| Field | Meaning |
| --- | --- |
| `hotkey`, `uid` | The miner, as admitted. |
| `image` | The factory image it committed: `ghcr.io/OWNER/PACKAGE@sha256:<hex>`. |
| `score` | Its round score, from 0 to 1: the plain mean of its `categories`, or without them the mean of its task scores. `null` unless every task was scored. |
| `categories` | Its score in each category, from 0 to 1, by category name (`task-requirements`, and each check its tasks name, such as `visual-v1`): the mean of that category over the tasks that have it, weighted by each task's `check_weight` for it. Left out for a miner that is unscored or whose judge results carry no category weights (fixture mode, rounds judged before them), and by validators before categories, so such a round is reported exactly as those validators reported it; `null` is read as left out. |
| `points` | Its head-to-head points, from 0 to 100, as the round's ranking records them: `total` and each compared part (`looks`, `function`, `speed`, `cost`) that was compared. Left out for a miner outside the ranking and for a round without one, and by validators before rankings. |
| `build_seconds` | How long its factory ran, in seconds: the mean over its tasks whose run time is known. Left out when none is known, and by validators before rankings. |
| `rank` | Its place in the round, 1 for the winner. Validators send it only once weights follow the ranking, which they do not yet. |
| `outcome` | `scored`; `submission_rejected` (its factory or project failed); `evaluation_unavailable` (judging failed on the validator's side); or `missing_result`. |

A validator sends a round only after every judge it published has a retained result, so a report never changes
afterwards.

## Responses

| Status | Meaning | The validator |
| --- | --- | --- |
| `201` | Stored. | Records the acknowledgement and never sends the round again. |
| `200` | An identical report of this round is already stored. | The same. |
| `400` | The body breaks this contract. | Logs an error and does not resend the round until it restarts. |
| `401` | Missing or unknown token, or the token belongs to another hotkey. | Retries on later attempts. |
| `409` | This validator already reported the round with different content. | As for `400`. |
| other | The facilitator is unavailable. | Retries on later attempts. |

The validator sends at most ten rounds a minute, oldest first, so the rounds it already kept are backfilled when
reporting is first enabled. Acknowledgements are kept under `control/reports/`
([file protocol](file-protocol.md)).
