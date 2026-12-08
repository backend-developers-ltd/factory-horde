"""What the user does in the interview: starting it, answering, stopping the questions and retrying."""

from uuid import UUID

import structlog
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from facilitator.chain.selection import factory_to_use
from facilitator.core.errors import ConflictError, InvalidInputError, ServiceBusyError

from . import tasks
from .brief import Brief
from .conversation import append_message
from .models import InterviewStatus, MessageKind, Project, Step
from .state import ProjectState

logger = structlog.get_logger(__name__)

FINISH_TEXT = "That's enough, show me the plan."
MAX_FACTORY_REPLIES = 100

PROJECT_LOCKED = "The build has started, so the design can no longer change."
WAIT_FOR_REPLY = "Wait for the factory's reply before continuing."
FACTORY_BUSY = "The factory is busy right now. Try again in a minute."
REPLY_LIMIT_REACHED = (
    f"The interview has reached its limit of {MAX_FACTORY_REPLIES} factory replies. "
    "Review the latest plan or start over."
)
CANNOT_SEND = {
    InterviewStatus.NOT_STARTED: "The interview has not started yet.",
    InterviewStatus.AWAITING_REPLY: "Wait for the factory's reply before sending another message.",
    InterviewStatus.CLOSED: (
        "The factory accepts no more messages. Add further details to the description of your application instead."
    ),
    InterviewStatus.FAILED: "The factory's last reply failed. Try again before sending another message.",
}
CANNOT_FINISH = "The factory can only be told to stop while it is asking a question."
NOTHING_TO_RETRY = "There is no failed factory reply to retry."


def submit_brief(project_id: UUID) -> None:
    """Enter the interview: start it, or let the factory know what changed in the brief since it last saw it."""
    with transaction.atomic():
        state = _unlocked_state(project_id)
        project = state.project
        brief = Brief.of(project)
        if missing := brief.missing_fields():
            raise InvalidInputError(missing)
        asks_factory = _submission_requests_turn(state)
        if state.status == InterviewStatus.NOT_STARTED:
            append_message(project, MessageKind.BRIEF, brief.opening_message())
            project.sent_brief = brief.snapshot()
        elif state.brief_changed:
            if state.status == InterviewStatus.AWAITING_REPLY:
                raise ConflictError(WAIT_FOR_REPLY)
            record_brief_change(state)
        if asks_factory:
            _request_turn(state, finish=False)
        project.step = Step.INTERVIEW
        project.save()


def requests_turn(project_id: UUID) -> bool:
    """Whether `submit_brief` would now ask the factory for a reply, rather than only reopen the interview."""
    return _submission_requests_turn(ProjectState.of(Project.objects.get(pk=project_id)))


def send_answer(project_id: UUID, text: str) -> None:
    with transaction.atomic():
        state = _unlocked_state(project_id)
        if not state.can_send:
            raise ConflictError(CANNOT_SEND[state.status])
        record_brief_change(state)
        append_message(state.project, MessageKind.ANSWER, text)
        _request_turn(state, finish=False)
        state.project.save()


def finish(project_id: UUID) -> None:
    """Tell the factory to stop asking and return its proposal."""
    with transaction.atomic():
        state = _unlocked_state(project_id)
        if not state.can_finish:
            raise ConflictError(CANNOT_FINISH)
        record_brief_change(state)
        append_message(state.project, MessageKind.FINISH, FINISH_TEXT)
        _request_turn(state, finish=True)
        state.project.save()


def retry(project_id: UUID) -> None:
    """Request the failed turn again; the user's messages are already stored."""
    with transaction.atomic():
        state = _unlocked_state(project_id)
        if not state.can_retry:
            raise ConflictError(NOTHING_TO_RETRY)
        _request_turn(state, finish=state.project.pending_turn_finish)
        state.project.save()


def record_brief_change(state: ProjectState) -> None:
    """Add a message telling the factory how the brief changed since it last received it, if it did.

    The caller must hold the project's row lock (`ProjectState.for_update`) and save the project afterwards.
    """
    change = state.brief_change()
    if change is not None:
        append_message(state.project, MessageKind.BRIEF_CHANGE, change)
        state.project.sent_brief = Brief.of(state.project).snapshot()


def _unlocked_state(project_id: UUID) -> ProjectState:
    state = ProjectState.for_update(project_id)
    if state.locked:
        raise ConflictError(PROJECT_LOCKED)
    return state


def _submission_requests_turn(state: ProjectState) -> bool:
    if state.status == InterviewStatus.NOT_STARTED:
        return True
    return state.brief_changed and state.status not in {InterviewStatus.AWAITING_REPLY, InterviewStatus.CLOSED}


def _request_turn(state: ProjectState, *, finish: bool) -> None:
    """Mark a new factory turn as pending and queue it once the caller's transaction commits.

    Raises `ServiceBusyError` while no factory is available, so the caller's transaction records nothing.
    """
    factory_to_use()
    if state.factory_reply_count >= MAX_FACTORY_REPLIES:
        raise ConflictError(REPLY_LIMIT_REACHED)
    if _pending_turn_count() >= settings.FACTORY_MAX_PENDING_TURNS:
        logger.warning("Interview turn refused at the pending turn limit", project_id=str(state.project.id))
        raise ServiceBusyError(FACTORY_BUSY)
    project = state.project
    project.pending_turn += 1
    project.pending_turn_finish = finish
    project.interview_status = InterviewStatus.AWAITING_REPLY
    project.interview_error = ""
    project.awaiting_since = timezone.now()
    project.turn_started_at = None
    project_id, turn_number = str(project.id), project.pending_turn
    transaction.on_commit(lambda: tasks.request_factory_reply.delay(project_id, turn_number))
    logger.info("Interview turn requested", project_id=project_id, turn=turn_number, finish=finish)


def _pending_turn_count() -> int:
    """Turns of all projects that wait for a factory reply."""
    return Project.objects.filter(interview_status=InterviewStatus.AWAITING_REPLY).count()
