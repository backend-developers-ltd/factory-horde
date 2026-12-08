import json
import logging
import os
import subprocess
import sys
from collections.abc import Generator
from importlib import import_module
from pathlib import Path
from textwrap import dedent

import pytest
import sentry_sdk
import structlog
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.types import Event

from ...settings import _drop_structlog_duplicates


@pytest.fixture
def sentry_events(settings) -> Generator[list[Event]]:
    events: list[Event] = []
    client = sentry_sdk.Client(
        dsn="https://public@sentry.invalid/0",
        transport=events.append,
        default_integrations=False,
        integrations=[LoggingIntegration(level=logging.INFO, event_level=logging.ERROR)],
        before_send=_drop_structlog_duplicates,
        before_breadcrumb=_drop_structlog_duplicates,
    )
    processor = settings.LOGGING_SENTRY_PROCESSOR
    was_active = processor.active
    processor.active = True
    try:
        with sentry_sdk.isolation_scope() as scope:
            scope.set_client(client)
            yield events
    finally:
        processor.active = was_active


def test__settings__debug_toolbar_is_disabled(settings):
    assert not settings.DEBUG_TOOLBAR
    assert "debug_toolbar" not in settings.INSTALLED_APPS
    assert "debug_toolbar.middleware.DebugToolbarMiddleware" not in settings.MIDDLEWARE


@pytest.mark.parametrize(
    ("environment", "log_level", "expected_debug", "expected_info"),
    [
        ("backend-prod", None, False, True),
        ("backend-dev", None, True, True),
        ("backend-prod", " debug ", True, True),
        ("backend-prod", "WARNING", False, False),
    ],
)
def test_log_level_controls_application_output(environment, log_level, expected_debug, expected_info):
    script = dedent("""
        import logging

        import django

        django.setup()
        logging.getLogger("urllib3.connectionpool").debug("test HTTP debug message")
        logging.getLogger("celery.task").info("test worker info message")
        logging.getLogger("urllib3.connectionpool").warning("test HTTP warning message")
        """)
    env = {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "facilitator.settings",
        "ENV": environment,
        "DEBUG": "0",
    }
    env.pop("LOG_LEVEL", None)
    if log_level is not None:
        env["LOG_LEVEL"] = log_level
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[3],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )

    assert ("test HTTP debug message" in result.stderr) is expected_debug
    assert ("test worker info message" in result.stderr) is expected_info
    assert "test HTTP warning message" in result.stderr


@pytest.mark.parametrize(
    ("environment", "overrides"),
    [
        ("dev", {}),
        ("prod", {}),
        (
            "dev",
            {
                "CSP_REQUIRE_TRUSTED_TYPES_FOR": "'script'",
                "CSP_TRUSTED_TYPES": "default",
                "CSP_REPORT_ONLY_CONNECT_SRC": "'none'",
                "CSP_REPORT_ONLY_REPORT_URI": "/csp-report/",
            },
        ),
    ],
)
def test_csp_headers_from_env_template(environment, overrides):
    script = dedent("""
        import json
        import sys

        import django
        from django.test import Client
        from environ import Env

        Env.read_env(sys.argv[1])
        django.setup()
        response = Client().get("/alive/", secure=True)
        assert response.status_code == 200
        print(json.dumps([
            response["Content-Security-Policy"],
            response.get("Content-Security-Policy-Report-Only"),
        ]))
        """)
    env = {key: value for key, value in os.environ.items() if not key.startswith("CSP_")}
    env.update(overrides)
    env["DJANGO_SETTINGS_MODULE"] = "facilitator.core.tests.settings"
    result = subprocess.run(
        [sys.executable, "-c", script, f"../../envs/{environment}/.env.template"],
        cwd=Path(__file__).resolve().parents[3],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    enforced, report_only = json.loads(result.stdout)
    enforced_directives = dict(directive.split(" ", 1) for directive in enforced.split("; ") if " " in directive)
    assert enforced_directives["default-src"] == "'none'"
    assert enforced_directives["script-src"] == "'self'"
    assert enforced_directives["style-src"] == "'self'"
    assert enforced_directives["style-src-attr"] == "'none'"
    assert enforced_directives["img-src"] == "'self' data:"
    assert set(enforced_directives).isdisjoint(
        {"sandbox", "script-src-elem", "style-src-elem", "report-to", "report-uri"}
    )
    assert {directive for directive in enforced.split("; ") if " " not in directive} == (
        {"upgrade-insecure-requests"} if environment == "prod" else set()
    )

    if overrides:
        assert enforced_directives["require-trusted-types-for"] == "'script'"
        assert enforced_directives["trusted-types"] == "default"
        assert set(report_only.split("; ")) == {"connect-src 'none'", "report-uri /csp-report/"}
    else:
        assert {"require-trusted-types-for", "trusted-types"}.isdisjoint(enforced_directives)
        assert report_only is None


def django_setup(**environment: str) -> subprocess.CompletedProcess[str]:
    """Set Django up in a new process with the given environment variables added."""
    return subprocess.run(
        [sys.executable, "-c", "import django; django.setup()"],
        cwd=Path(__file__).resolve().parents[3],
        env={**os.environ, "DJANGO_SETTINGS_MODULE": "facilitator.settings", **environment},
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_the_interview_turn_poll_interval_may_be_a_fraction_of_a_second():
    assert django_setup(FACTORY_TURN_POLL_INTERVAL="0.1").returncode == 0


@pytest.mark.parametrize("poll_interval", ["0", "-2"])
def test_an_interview_turn_poll_interval_that_is_not_positive_is_refused(poll_interval):
    result = django_setup(FACTORY_TURN_POLL_INTERVAL=poll_interval)

    refusal = f"FACTORY_TURN_POLL_INTERVAL must be greater than 0 seconds; got {poll_interval}"
    assert (result.returncode != 0, refusal in result.stderr) == (True, True)


def test__settings__celery_beat_schedule(settings):
    """Ensure that CELERY_BEAT_SCHEDULE points to existing tasks"""

    if not hasattr(settings, "CELERY_BEAT_SCHEDULE"):
        pytest.skip("CELERY_BEAT_SCHEDULE is not defined")

    paths = {task["task"] for task in settings.CELERY_BEAT_SCHEDULE.values()}
    for path in paths:
        module_path, task_name = path.rsplit(".", maxsplit=1)
        try:
            module = import_module(module_path)
        except ImportError:
            pytest.fail(f"The module '{module_path}' does not exist")

        if not hasattr(module, task_name):
            pytest.fail(f"The task '{task_name}' does not exist in {module_path}")


def test__settings__structlog_exceptions_reach_sentry_with_stacktrace(sentry_events):
    logger = structlog.get_logger("test")

    try:
        raise ValueError("boom")
    except ValueError:
        logger.exception("task failed")

    assert [
        (value["type"], value["value"], bool(value["stacktrace"]["frames"]))
        for event in sentry_events
        for value in event["exception"]["values"]
    ] == [("ValueError", "boom", True)]


CHAIN_SETTINGS = {
    "CHAIN": "refinery",
    "CHAIN_NETUID": "11",
    "CHAIN_PYLON_URL": "http://pylon:8000",
    "CHAIN_PYLON_TOKEN": "test-open-access-token",
}


def test_a_chain_without_its_pylon_token_stops_the_application():
    result = django_setup(**{**CHAIN_SETTINGS, "CHAIN_PYLON_TOKEN": ""})

    refusal = "CHAIN=refinery needs CHAIN_PYLON_TOKEN to be set"
    assert (result.returncode != 0, refusal in result.stderr) == (True, True)


@pytest.mark.parametrize(
    "environment",
    [
        {"SCORE_REPORT_VALIDATOR_HOTKEY": "5HGjWAeFDfFCWPsjFQdVV2Msvz2XtMktvgocEZcCj68kUMaw"},
        {"SCORE_REPORT_TOKEN": "validator-token"},
    ],
)
def test_a_reporting_validator_without_its_hotkey_or_token_stops_the_application(environment):
    result = django_setup(**environment)

    refusal = "SCORE_REPORT_VALIDATOR_HOTKEY and SCORE_REPORT_TOKEN must be set together"
    assert (result.returncode != 0, refusal in result.stderr) == (True, True)


def beat_schedule(**environment: str) -> dict:
    """The Celery beat schedule of an application started with the given environment variables added."""
    script = "import json, django; django.setup(); from django.conf import settings; " + (
        "print(json.dumps({name: [entry['task'], str(entry['schedule']), entry.get('options')] "
        "for name, entry in settings.CELERY_BEAT_SCHEDULE.items() if name == 'sync_chain'}))"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[3],
        env={**os.environ, "DJANGO_SETTINGS_MODULE": "facilitator.settings", **environment},
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_the_chain_is_read_every_sync_interval_when_the_facilitator_follows_one():
    assert beat_schedule(**CHAIN_SETTINGS, CHAIN_SYNC_INTERVAL="90") == {
        "sync_chain": ["facilitator.chain.tasks.sync_chain", "0:01:30", {"expires": 90.0}]
    }


def test_without_a_chain_nothing_reads_it():
    assert beat_schedule(CHAIN="") == {}
