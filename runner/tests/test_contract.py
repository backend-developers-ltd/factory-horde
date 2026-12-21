"""The full-stack contract of spec/full-stack-app.md: what a customer runs is what a validator's round judges."""

from typing import get_args
from urllib.parse import urlsplit

import yaml

from executor.executor import APP_TYPES as EXECUTOR_APP_TYPES
from executor.executor import FACTORY_PROXY_ENVIRONMENT, WEB_APP, service_environment
from judge.judge import APP_TYPES as JUDGE_APP_TYPES
from judge.judge import WEB_APP_URL
from validator.records import AppType

from ..apps import APP_TYPES, FOLDER, FULL_STACK
from ..sandbox import SERVICE_ADDRESSES

COMPOSE = yaml.safe_load((FOLDER / "compose.yaml").read_text(encoding="utf-8"))


def test_every_part_knows_the_same_app_types() -> None:
    assert FULL_STACK == WEB_APP
    assert APP_TYPES == EXECUTOR_APP_TYPES == JUDGE_APP_TYPES == get_args(AppType.__value__)


def test_the_customer_runs_the_app_on_the_port_and_services_that_rounds_judge() -> None:
    assert set(COMPOSE["services"]) == {"app", "db", "cache"}
    app = COMPOSE["services"]["app"]
    assert [port.rpartition(":")[2] for port in app["ports"]] == [str(urlsplit(WEB_APP_URL).port or 80)]
    # The customer's password is fixed and a round's is new each time, which is why projects must read the variables.
    assert [f"{name}={value}" for name, value in app["environment"].items()] == list(service_environment("app"))
    for variable in service_environment("app"):
        assert urlsplit(variable.partition("=")[2]).hostname in COMPOSE["services"]
    database = COMPOSE["services"]["db"]["environment"]
    assert service_environment("app")[0] == (
        f"DATABASE_URL=postgresql://{database['POSTGRES_USER']}:{database['POSTGRES_PASSWORD']}@db:5432/"
        f"{database['POSTGRES_DB']}"
    )


def test_a_factory_gets_the_same_services_and_registries_from_the_runner_and_in_rounds() -> None:
    assert SERVICE_ADDRESSES == (*service_environment("app"), *FACTORY_PROXY_ENVIRONMENT)
