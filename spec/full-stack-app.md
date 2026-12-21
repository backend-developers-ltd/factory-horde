# Full-stack web applications

A factory builds a full-stack web application in two places: in a validator's round, where the judge scores it, and
for a facilitator customer, who runs it with `docker compose up`. Both use this one contract, so that what a round
scores is what a customer gets. [`runner/tests/test_contract.py`](../runner/tests/test_contract.py) checks that the
validator's code and the facilitator's runner agree with each other. A container test in
[`executor/test_web_application.py`](../executor/test_web_application.py) checks that both run the same major versions
of Postgres and Redis. Change both sides together.

## App types

`/input/task.json` may carry `app_type`. The facilitator's runner and a validator's task files use the same values:

| `app_type` | The factory builds |
|---|---|
| `full_stack_web_app` | A web application that follows this contract |
| `static_website` | A static website, judged as a task without the field |
| none | Whatever the specification asks for: a program, a library or a static website |

A factory must handle a missing field and ignore values it does not know. A validator refuses task files with any
other value.

## What the factory delivers

- A `Dockerfile` in the root of `/output`, built for `linux/amd64` with `/output` as its context.
- The container answers `GET /` on port 80 of all interfaces with HTML. Redirects are followed, and any status below
  500 counts.
- It finds its services in two variables and must read them, because the password differs:

  | Variable | Value | Service |
  |---|---|---|
  | `DATABASE_URL` | `postgresql://app:<password>@db:5432/app` | Postgres 18 |
  | `REDIS_URL` | `redis://cache:6379` | Redis 8 |

  Both services start empty, so the application creates its tables when it starts.
- What must last belongs in Postgres. The container may be replaced at any time; a round's judge replaces it to check
  this, and a customer's new version replaces it too.
- The build reaches only Docker Hub, PyPI and npm. `apt-get` and `apk` do not work, so use base images and packages
  that bring everything, such as `psycopg[binary]`.
- At run time the application reaches only Postgres and Redis, so pages must not load anything from other hosts.

## What the factory gets while it works

In a round and in a customer's build alike, a full-stack factory works beside an empty Postgres at `db` and Redis at
`cache` of its own, and gets these variables:

| Variable | Value |
|---|---|
| `DATABASE_URL` | `postgresql://app:<password>@db:5432/app` |
| `REDIS_URL` | `redis://cache:6379` |
| `PIP_PROXY` | `http://registry-proxy:3128` |
| `npm_config_https_proxy` | `http://registry-proxy:3128` |

pip and npm reach PyPI and npm through the proxy without flags. The factory reaches nothing else, apart from its model
through the inference proxy. It has no Docker, so it cannot build the image itself. Turns of the facilitator's
interview get none of this.

## How the application runs

| | In a round | For a customer |
|---|---|---|
| Who runs it | The validator's executor builds the `Dockerfile` in a rootless BuildKit container and runs the image beside its own Postgres and Redis. The judge tests it at `http://localhost/`; a task that names `security-v1` also has it probed there, forms submitted included, before the judge's agent starts | The customer unpacks the delivered zip, which holds `compose.yaml` and the project in `app/`, runs `docker compose up` and opens `http://localhost:8000/` |
| Password | New for every evaluation | `app` |
| Data | Removed when the evaluation ends | Kept in the `db` volume, also for later versions of the app |
| Limits | The build in `EXECUTOR_BUILD_SECONDS` (300 by default), tried twice; 90 seconds until the first answer; 3 GiB unpacked image; 20 GiB written to disk by the build or by one run of the application | None |

A round's own rules, such as who is at fault when an application does not run, are in the
[installer README](../installer/README.md#web-application-tasks). The customer's delivery is in the
[runner README](../runner/README.md).

## Where it lives

- Validator: `executor/executor.py` (`APP_TYPES`, `service_environment`, `FACTORY_PROXY_ENVIRONMENT`,
  `FactoryServices` for the factory and `WebApplication` for the judge), `judge/judge.py` (`APP_TYPES`,
  `WEB_APP_URL`) and `AppType` in `validator/src/validator/records.py`.
- Facilitator: `runner/apps.py` (`APP_TYPES`), `runner/full_stack/compose.yaml` (the customer's), `runner/full_stack/services.yaml`
  and `SERVICE_ADDRESSES` in `runner/sandbox.py` (the factory's).
