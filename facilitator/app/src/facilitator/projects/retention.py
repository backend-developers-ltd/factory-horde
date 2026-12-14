"""How long unpaid drafts are kept, and their removal once nobody can return to them."""

from datetime import timedelta
from uuid import UUID

import structlog
from django.conf import settings
from django.utils import timezone

from .models import InterviewStatus, Project

logger = structlog.get_logger(__name__)


def mark_active(project_id: UUID) -> None:
    """Record that the visitor used the project now, so that it is kept as long as after an edit."""
    Project.objects.filter(pk=project_id).update(updated_at=timezone.now())


def delete_abandoned_drafts() -> list[UUID]:
    """Delete unpaid projects untouched for longer than a session lives; returns the IDs of deleted interviews.

    Projects with builds stay, because their private links and share links keep working.
    """
    cutoff = timezone.now() - timedelta(seconds=settings.SESSION_COOKIE_AGE)
    drafts = Project.objects.filter(builds__isnull=True, updated_at__lt=cutoff)
    interviewed = list(drafts.exclude(interview_status=InterviewStatus.NOT_STARTED).values_list("id", flat=True))
    deleted = drafts.delete()[1].get(Project._meta.label, 0)
    if deleted:
        logger.info("Abandoned drafts deleted", count=deleted)
    return interviewed
