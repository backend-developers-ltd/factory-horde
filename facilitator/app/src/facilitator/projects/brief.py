"""The user's brief: what they told the wizard before and during the interview."""

from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import TypedDict

from facilitator.core.errors import InvalidInputError

from .catalog import app_type_label, experience_level_label
from .models import Project

MISSING_FIELD_MESSAGES = {
    "experience_level": "Choose how technical you are.",
    "app_type": "Choose the type of application.",
    "name": "Give your application a name.",
    "description": "Describe what you want to build.",
}


class BriefSnapshot(TypedDict):
    """A brief as stored in `Project.sent_brief`."""

    experience_level: str | None
    app_type: str | None
    name: str
    description: str


@dataclass(frozen=True)
class BriefChoices:
    """The experience level and application type; once chosen, neither can be unset."""

    experience_level: str
    app_type: str


@dataclass(frozen=True)
class Brief:
    """The brief as the user has filled it in so far; the choices are None until made."""

    experience_level: str | None
    app_type: str | None
    name: str
    description: str

    @classmethod
    def of(cls, project: Project) -> Brief:
        return cls(
            experience_level=project.experience_level,
            app_type=project.app_type,
            name=project.name.strip(),
            description=project.description.strip(),
        )

    @classmethod
    def from_snapshot(cls, snapshot: BriefSnapshot) -> Brief:
        return cls(**snapshot)

    def snapshot(self) -> BriefSnapshot:
        return BriefSnapshot(
            experience_level=self.experience_level, app_type=self.app_type, name=self.name, description=self.description
        )

    def choices(self) -> BriefChoices:
        """Raises `InvalidInputError` while the experience level or the application type is not chosen."""
        experience_level, app_type = self.experience_level, self.app_type
        if experience_level and app_type:
            return BriefChoices(experience_level=experience_level, app_type=app_type)
        raise InvalidInputError(self.missing_fields())

    def missing_fields(self) -> dict[str, str]:
        """Messages for the fields the user still has to fill in before the interview can start."""
        values = asdict(self)
        return {field: message for field, message in MISSING_FIELD_MESSAGES.items() if not values[field]}

    def opening_message(self) -> str:
        """The first customer message, which carries what the protocol has no field for."""
        return f"Application name: {self.name}\n\n{self.description}"

    def changes_since(self, previous: Brief) -> str | None:
        """A customer message describing how this brief differs from `previous`, or None when it does not."""
        lines = []
        if self.experience_level and self.experience_level != previous.experience_level:
            lines.append(
                _change("Experience level", experience_level_label, self.experience_level, previous.experience_level)
            )
        if self.app_type and self.app_type != previous.app_type:
            lines.append(_change("Application type", app_type_label, self.app_type, previous.app_type))
        if self.name != previous.name:
            lines.append(f"Application name: {self.name} (was: {previous.name})")
        if self.description != previous.description:
            lines.append(f"Description:\n{self.description}")
        return "\n".join(["I changed my brief.", *lines]) if lines else None


def _change(title: str, label: Callable[[str], str], current: str, previous: str | None) -> str:
    was = f" (was: {label(previous)})" if previous else ""
    return f"{title}: {label(current)}{was}"
