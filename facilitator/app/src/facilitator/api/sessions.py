"""The visitor's current project, remembered in their session; there are no user accounts."""

from uuid import UUID

from django.http import HttpRequest
from django.utils import timezone
from rest_framework.exceptions import NotFound
from rest_framework.request import Request

from facilitator.projects import retention
from facilitator.projects.models import Project

PROJECT_SESSION_KEY = "facilitator_project_id"
# The day the visitor last used the project. Changing it makes Django save the session with a new expiry date
# and send a fresh cookie, which then happens at most once a day rather than on every poll.
ACTIVE_ON_SESSION_KEY = "facilitator_active_on"
NO_PROJECT = "You have no project yet."


def session_project_id(request: Request) -> UUID | None:
    """The ID of the session's project, or None when it has none or the project no longer exists.

    The first call of each day keeps the session and the project for another `SESSION_COOKIE_AGE`.
    """
    stored = request.session.get(PROJECT_SESSION_KEY)
    if stored is None or not Project.objects.filter(pk=stored).exists():
        return None
    project_id = UUID(stored)
    if request.session.get(ACTIVE_ON_SESSION_KEY) != (today := _today()):
        request.session[ACTIVE_ON_SESSION_KEY] = today
        retention.mark_active(project_id)
    return project_id


def require_session_project_id(request: Request) -> UUID:
    project_id = session_project_id(request)
    if project_id is None:
        raise NotFound(NO_PROJECT)
    return project_id


def attach_project(request: HttpRequest | Request, project_id: UUID) -> None:
    request.session[PROJECT_SESSION_KEY] = str(project_id)
    request.session[ACTIVE_ON_SESSION_KEY] = _today()


def detach_project(request: Request) -> None:
    request.session.pop(PROJECT_SESSION_KEY, None)
    request.session.pop(ACTIVE_ON_SESSION_KEY, None)


def _today() -> str:
    return timezone.now().date().isoformat()
