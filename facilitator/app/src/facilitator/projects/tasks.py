from datetime import timedelta
from uuid import UUID

import structlog
from celery import Task
from django.conf import settings
from django.core.management import call_command

from facilitator.celery import app
from facilitator.factory import providers
from facilitator.factory.errors import FactoryConversationBusyError, FactoryError
from facilitator.factory.values import ConversationId

from . import retention, turns

logger = structlog.get_logger(__name__)


# A turn waits up to FACTORY_TURN_TIMEOUT for the factory, and at most a few seconds more for the runner's last
# answer, so its task gets a minute beyond that before it is interrupted, and half a minute more before it is cut;
# both end before the stalled-turn sweep would fail the turn (turns.STALL_MARGIN).
TURN_SOFT_TIME_LIMIT = settings.FACTORY_TURN_TIMEOUT + timedelta(minutes=1)
TURN_TIME_LIMIT = TURN_SOFT_TIME_LIMIT + timedelta(seconds=30)


@app.task(soft_time_limit=TURN_SOFT_TIME_LIMIT.total_seconds(), time_limit=TURN_TIME_LIMIT.total_seconds())
def request_factory_reply(project_id: str, turn_number: int) -> None:
    turns.run_turn(UUID(project_id), turn_number)


@app.task
def fail_stalled_turns() -> None:
    turns.fail_stalled_turns()


# a turn still running when a conversation is discarded ends within FACTORY_TURN_TIMEOUT, so a few retries suffice
FORGET_BUSY_RETRIES = 3


@app.task(bind=True, max_retries=FORGET_BUSY_RETRIES)
def forget_factory_conversation(self: Task, project_id: str) -> None:
    """Let the factory drop a discarded conversation; failures are only logged since nothing depends on it.

    The runner refuses while a turn of the conversation runs, so that refusal is retried once the turn has had
    time to end.
    """
    try:
        providers.factory_contact().forget_conversation(ConversationId(UUID(project_id)))
    except FactoryConversationBusyError as error:
        if self.request.retries < FORGET_BUSY_RETRIES:
            raise self.retry(exc=error, countdown=settings.FACTORY_TURN_TIMEOUT.total_seconds()) from error
        logger.warning("Factory did not forget a discarded conversation", project_id=project_id, error=repr(error))
    except FactoryError as error:
        logger.warning("Factory did not forget a discarded conversation", project_id=project_id, error=repr(error))


@app.task
def delete_abandoned_drafts() -> None:
    for conversation_id in retention.delete_abandoned_drafts():
        forget_factory_conversation.delay(str(conversation_id))
    call_command("clearsessions")
