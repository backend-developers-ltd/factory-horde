from typing import Any, cast
from uuid import UUID

import pytest
from celery import Task

from facilitator.celery import app
from facilitator.factory.errors import FactoryConversationBusyError, FactoryUnreachableError
from facilitator.factory.testing.mock_contact import ForgetConversationCall
from facilitator.factory.values import ConversationId
from facilitator.projects.tasks import FORGET_BUSY_RETRIES, forget_factory_conversation

CONVERSATION = UUID("00000000-0000-4000-8000-0000000000c1")
FORGET = ForgetConversationCall(ConversationId(CONVERSATION))
NOT_FORGOTTEN = ("WARNING", "Factory did not forget a discarded conversation")
BUSY = FactoryConversationBusyError("a turn of this conversation is still running")


def warnings(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    # structlog hands each event to the logging module as a dict
    events = [(record.levelname, cast(dict[str, Any], record.msg)) for record in caplog.records]
    return [(level, event["event"]) for level, event in events if level == "WARNING"]


@pytest.fixture
def retry_countdowns(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The countdown of every retry the task asks for; eager tasks run their retries at once."""
    # an eager task that propagates its exceptions would raise its first retry instead of running it
    monkeypatch.setitem(app.conf, "CELERY_TASK_EAGER_PROPAGATES", False)
    countdowns: list[float] = []
    retry = Task.retry

    def recording_retry(task: Task, *args: object, countdown: float, **kwargs: object) -> object:
        countdowns.append(countdown)
        return retry(task, *args, countdown=countdown, **kwargs)

    monkeypatch.setattr(Task, "retry", recording_retry)
    return countdowns


def test_a_conversation_busy_with_a_turn_is_forgotten_once_the_turn_had_time_to_end(
    factory, settings, retry_countdowns
):
    factory.forget_conversation_errors = [BUSY, BUSY]

    forget_factory_conversation.delay(str(CONVERSATION))

    assert factory.calls == [FORGET] * 3
    assert retry_countdowns == [settings.FACTORY_TURN_TIMEOUT.total_seconds()] * 2


def test_a_conversation_that_stays_busy_is_given_up_on_after_a_few_retries(factory, settings, retry_countdowns, caplog):
    factory.forget_conversation_errors = [BUSY] * (FORGET_BUSY_RETRIES + 1)

    forget_factory_conversation.delay(str(CONVERSATION))

    assert factory.calls == [FORGET] * (FORGET_BUSY_RETRIES + 1)
    assert retry_countdowns == [settings.FACTORY_TURN_TIMEOUT.total_seconds()] * FORGET_BUSY_RETRIES
    assert warnings(caplog) == [NOT_FORGOTTEN]


def test_other_failures_to_forget_are_only_logged(factory, retry_countdowns, caplog):
    factory.forget_conversation_errors = [FactoryUnreachableError("Could not connect to the factory runner")]

    forget_factory_conversation.delay(str(CONVERSATION))

    assert (factory.calls, retry_countdowns, warnings(caplog)) == ([FORGET], [], [NOT_FORGOTTEN])
