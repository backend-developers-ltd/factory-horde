"""Starting over: discarding the user's current project."""

from uuid import UUID

import structlog
from django.db import transaction

from . import tasks
from .models import InterviewStatus, Project

logger = structlog.get_logger(__name__)


def discard_project(project_id: UUID) -> None:
    """Delete an unpaid project and let the factory forget its conversation.

    A project with builds is kept, because its private link and its builds' share links keep working.
    """
    with transaction.atomic():
        project = Project.objects.select_for_update().filter(pk=project_id).first()
        if project is None or project.builds.exists():
            return
        if project.interview_status != InterviewStatus.NOT_STARTED:
            transaction.on_commit(lambda: tasks.forget_factory_conversation.delay(str(project_id)))
        project.delete()
    logger.info("Project discarded", project_id=str(project_id))
