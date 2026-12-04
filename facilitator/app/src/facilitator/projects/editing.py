"""Changes to the brief and moves between wizard steps."""

from dataclasses import dataclass
from uuid import UUID

from django.db import transaction

from facilitator.core import identifiers
from facilitator.core.errors import ConflictError

from .interview import PROJECT_LOCKED
from .models import InterviewStatus, Project, Step
from .state import ProjectState

CLOSED_INTERVIEW_FIXES_CHOICES = (
    "The factory has closed the interview, so the experience level and application type can no longer change. "
    "You can still change the name and the description."
)
NO_BUILD_YET = "No build has been started yet."


@dataclass(frozen=True)
class ProjectEdit:
    """Requested changes; None leaves a value as it is."""

    experience_level: str | None = None
    app_type: str | None = None
    name: str | None = None
    description: str | None = None
    step: Step | None = None

    @property
    def changes_brief(self) -> bool:
        return any(value is not None for value in (self.experience_level, self.app_type, self.name, self.description))


def create_project(edit: ProjectEdit) -> UUID:
    with transaction.atomic():
        project = Project.objects.create(id=identifiers.new_project_id())
        _apply(ProjectState.of(project), edit)
    return project.id


def edit_project(project_id: UUID, edit: ProjectEdit) -> None:
    with transaction.atomic():
        _apply(ProjectState.for_update(project_id), edit)


def _apply(state: ProjectState, edit: ProjectEdit) -> None:
    project = state.project
    if state.locked and (edit.changes_brief or edit.step not in (None, Step.BUILD)):
        raise ConflictError(PROJECT_LOCKED)
    if state.status == InterviewStatus.CLOSED and _changes_choices(project, edit):
        raise ConflictError(CLOSED_INTERVIEW_FIXES_CHOICES)
    project.experience_level = edit.experience_level or project.experience_level
    project.app_type = edit.app_type or project.app_type
    project.name = project.name if edit.name is None else edit.name
    project.description = project.description if edit.description is None else edit.description
    if edit.step is not None:
        _check_step(state, edit.step)
        project.step = edit.step
    project.save()


def _changes_choices(project: Project, edit: ProjectEdit) -> bool:
    return edit.experience_level not in (None, project.experience_level) or edit.app_type not in (
        None,
        project.app_type,
    )


def _check_step(state: ProjectState, step: Step) -> None:
    if step == Step.REVIEW and (blocker := state.review_blocker) is not None:
        raise ConflictError(blocker)
    if step == Step.BUILD and state.latest_build is None:
        raise ConflictError(NO_BUILD_YET)
