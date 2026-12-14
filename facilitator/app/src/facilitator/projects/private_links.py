"""The owner's private link: whoever opens it becomes the project's owner in their browser.

A project gets its token the first time its owner is shown a build of it, which is right after the first build
starts, or at the next visit for a project whose builds started before there were private links.
"""

from uuid import UUID

from facilitator.core import identifiers
from facilitator.core.identifiers import PrivateToken

from .models import Project
from .state import ProjectState


def owner_state(project_id: UUID) -> ProjectState:
    """The project's state as its owner sees it, with a private token once the project has a build."""
    project = Project.objects.get(pk=project_id)
    state = ProjectState.of(project)
    if state.latest_build is not None and project.private_token is None:
        # of two requests at once, the first one's token stays
        Project.objects.filter(pk=project_id, private_token__isnull=True).update(
            private_token=identifiers.new_private_token()
        )
        project.refresh_from_db(fields=["private_token"])
    return state


def project_of(token: PrivateToken) -> UUID | None:
    """The ID of the project whose private link has this token, or None when no project has it."""
    return Project.objects.filter(private_token=token).values_list("id", flat=True).first()
