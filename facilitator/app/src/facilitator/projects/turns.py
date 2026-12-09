"""Running requested interview turns against the factory and recording their outcome."""

from datetime import timedelta
from uuid import UUID

import structlog
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from facilitator.chain.selection import factory_to_use
from facilitator.core.errors import ServiceBusyError
from facilitator.factory import providers
from facilitator.factory.errors import (
    FactoryError,
    FactoryNoInterviewError,
    FactoryRejectedError,
    FactoryReplyError,
    FactoryTurnFailedError,
)
from facilitator.factory.values import ConversationId, Factory, FactoryQuestion, FactoryReply, InterviewTurn

from .conversation import STATUS_AFTER_REPLY, append_factory_reply, interview_turn, options_without_pictures
from .metrics import interview_replies
from .models import InterviewStatus, Project

logger = structlog.get_logger(__name__)

FACTORY_UNREACHABLE = "We couldn't reach the factory. Your conversation is saved, so you can try again."
FACTORY_REJECTED = "The factory could not process your message. Try again."
FACTORY_REPLY_UNREADABLE = "The factory sent a reply we couldn't read. Try again."
FACTORY_RETURNED_NO_PLAN = "The factory did not return a plan. Try again."
FACTORY_TIMED_OUT = "The factory did not answer in time. Try again."
FACTORY_TURN_FAILED = "The factory couldn't answer this time. Your conversation is saved, so you can try again."
FACTORY_CANNOT_INTERVIEW = "The factory can't hold interviews right now. Try again later."

# extra time for a started turn beyond FACTORY_TURN_TIMEOUT before it counts as stalled
STALL_MARGIN = timedelta(seconds=120)


def run_turn(project_id: UUID, turn_number: int) -> None:
    """Ask the factory in use for the reply to a requested turn and store it, unless the turn is no longer pending."""
    try:
        factory = factory_to_use()
    except ServiceBusyError as error:
        logger.warning("No factory available for an interview turn", project_id=str(project_id), turn=turn_number)
        _record_failure(project_id, turn_number, error.message)
        return
    turn = _start_turn(project_id, turn_number, factory)
    if turn is None:
        return
    try:
        reply = providers.factory_contact().next_interview_reply(ConversationId(project_id), turn)
    except FactoryError as error:
        _log_failure(project_id, turn_number, error)
        _record_failure(project_id, turn_number, _failure_message(error))
        return
    if turn.finish and isinstance(reply, FactoryQuestion):
        logger.warning("Factory answered a finished interview with a question", project_id=str(project_id))
        _record_failure(project_id, turn_number, FACTORY_RETURNED_NO_PLAN)
        return
    _record_reply(project_id, turn_number, reply)


def fail_stalled_turns() -> int:
    """Fail turns whose reply did not arrive in time, so that the user can retry them; returns their count."""
    now = timezone.now()
    stalled = Q(turn_started_at__lt=now - settings.FACTORY_TURN_TIMEOUT - STALL_MARGIN) | Q(
        turn_started_at__isnull=True, awaiting_since__lt=now - settings.FACTORY_TURN_QUEUE_TIMEOUT
    )
    count = Project.objects.filter(stalled, interview_status=InterviewStatus.AWAITING_REPLY).update(
        interview_status=InterviewStatus.FAILED,
        interview_error=FACTORY_TIMED_OUT,
        awaiting_since=None,
        turn_started_at=None,
        updated_at=now,
    )
    if count:
        interview_replies.labels("timed_out").inc(count)
        logger.warning("Stalled interview turns failed", count=count)
    return count


def _start_turn(project_id: UUID, turn_number: int, factory: Factory | None) -> InterviewTurn | None:
    with transaction.atomic():
        project = _pending_project(project_id, turn_number)
        if project is None:
            return None
        project.turn_started_at = timezone.now()
        project.save(update_fields=["turn_started_at", "updated_at"])
        return interview_turn(project, project.messages.prefetch_related(options_without_pictures()), factory)


def _record_reply(project_id: UUID, turn_number: int, reply: FactoryReply) -> None:
    with transaction.atomic():
        project = _pending_project(project_id, turn_number)
        if project is None:
            return
        message = append_factory_reply(project, reply)
        project.interview_status = STATUS_AFTER_REPLY[type(reply)]
        project.awaiting_since = None
        project.turn_started_at = None
        project.save()
    interview_replies.labels(message.kind).inc()
    logger.info("Factory interview reply recorded", project_id=str(project_id), turn=turn_number, kind=message.kind)


def _record_failure(project_id: UUID, turn_number: int, message: str) -> None:
    with transaction.atomic():
        project = _pending_project(project_id, turn_number)
        if project is None:
            return
        project.interview_status = InterviewStatus.FAILED
        project.interview_error = message
        project.awaiting_since = None
        project.turn_started_at = None
        project.save()
    interview_replies.labels("failed").inc()


def _pending_project(project_id: UUID, turn_number: int) -> Project | None:
    """The locked project if the turn is still the one it waits for; otherwise the turn is stale."""
    project = Project.objects.select_for_update().filter(pk=project_id).first()
    if (
        project is None
        or project.pending_turn != turn_number
        or project.interview_status != InterviewStatus.AWAITING_REPLY
    ):
        interview_replies.labels("stale").inc()
        logger.info("Stale interview turn dropped", project_id=str(project_id), turn=turn_number)
        return None
    return project


def _log_failure(project_id: UUID, turn_number: int, error: FactoryError) -> None:
    context = {"project_id": str(project_id), "turn": turn_number, "error": repr(error)}
    if isinstance(error, FactoryNoInterviewError):
        # The factory named has no interview command (with a chain followed, it can be the chain's winner), or
        # FACTORY_RUNNER_URL has a wrong path; the runner's explanation tells the two apart.
        logger.error("Factory runner's image cannot hold interviews", runner_explanation=str(error), **context)
    else:
        logger.warning("Factory interview turn failed", **context)


def _failure_message(error: FactoryError) -> str:
    match error:
        case FactoryNoInterviewError():
            return FACTORY_CANNOT_INTERVIEW
        case FactoryTurnFailedError():
            return FACTORY_TURN_FAILED
        case FactoryReplyError():
            return FACTORY_REPLY_UNREADABLE
        case FactoryRejectedError():
            return FACTORY_REJECTED
        case _:
            return FACTORY_UNREACHABLE
