"""A project together with its messages, latest build and versions, and the rules derived from them."""

from dataclasses import dataclass
from functools import cached_property
from uuid import UUID

from facilitator.builds.models import ACTIVE_STATUSES, LOCKING_STATUSES, Build, BuildStatus
from facilitator.chain.selection import factory_in_use_changes
from facilitator.core.errors import ConflictError

from .brief import Brief
from .conversation import options_without_pictures
from .models import Author, InterviewStatus, Message, MessageKind, Project, Step

ADDITIONAL_DETAILS_HEADING = "## Additional details from the customer"
NO_PLAN = "The factory has not proposed a plan yet."
INCOMPLETE_BRIEF = "Give your application a name and a description before you review the plan."
# why a change cannot start
NO_VERSION = "There is no finished version to change yet."
BUILD_UNDER_WAY = "The build is still running."
CHANGE_UNDER_WAY = "A change is already being made."
FILES_NOT_STORED = "The build's files are not stored yet."
FACTORY_CANNOT_CHANGE = "The factory in use right now can't change an existing project. Check back later."


@dataclass(frozen=True)
class Plan:
    """The design the user reviews and pays for: the latest proposal plus details added after the factory closed."""

    proposal: Message
    later_changes: tuple[str, ...]

    def build_specification(self) -> str:
        """The specification the factory builds."""
        if not self.later_changes:
            return self.proposal.specification
        details = "\n\n".join(self.later_changes)
        return f"{self.proposal.specification.rstrip()}\n\n{ADDITIONAL_DETAILS_HEADING}\n\n{details}\n"


@dataclass(frozen=True)
class ChatMessage:
    message: Message
    # the proposal the user would pay for now; earlier proposals are superseded
    is_current_proposal: bool


@dataclass(frozen=True)
class Version:
    """A completed build whose files are stored, numbered from 1 in the order the project's versions were built."""

    number: int
    build: Build
    # the newest version, the one a change starts from
    current: bool


@dataclass(frozen=True)
class ProjectState:
    """Read once: messages recorded later are not in `messages`, and `plan` and what decides a change keep their
    first values."""

    project: Project
    messages: tuple[Message, ...]
    latest_build: Build | None
    # oldest first
    versions: tuple[Version, ...]

    @classmethod
    def of(cls, project: Project) -> ProjectState:
        version_builds = list(
            project.builds.filter(status=BuildStatus.COMPLETED, archive_size__isnull=False).order_by("created_at")
        )
        return cls(
            project=project,
            # only the current proposal's specification is ever read, and superseded ones can be large
            messages=tuple(project.messages.defer("specification").prefetch_related(options_without_pictures())),
            latest_build=project.builds.order_by("-created_at").first(),
            versions=tuple(
                Version(number=index, build=build, current=index == len(version_builds))
                for index, build in enumerate(version_builds, start=1)
            ),
        )

    @classmethod
    def for_update(cls, project_id: UUID) -> ProjectState:
        """Lock the project row until the surrounding transaction ends."""
        return cls.of(Project.objects.select_for_update().get(pk=project_id))

    @property
    def locked(self) -> bool:
        """Whether the project has a version or a build under way, so that its design can no longer change.

        A failed or cancelled change leaves the project locked: its earlier versions are still there.
        """
        if self.versions:
            return True
        return self.latest_build is not None and self.latest_build.status in LOCKING_STATUSES

    @property
    def versions_newest_first(self) -> tuple[Version, ...]:
        return self.versions[::-1]

    @property
    def current_version(self) -> Version | None:
        return self.versions[-1] if self.versions else None

    def version_number(self, build_id: UUID) -> int | None:
        """The number of the version the build is, or None when it is no version."""
        return next((version.number for version in self.versions if version.build.id == build_id), None)

    @property
    def change_blocker(self) -> str | None:
        """Why a change of the current version cannot start now, or None when it can."""
        change = self._change
        return change if isinstance(change, str) else None

    @property
    def can_change(self) -> bool:
        return self.change_blocker is None

    def version_to_change(self) -> Version:
        """The version a change starts from now, the current one; raises `ConflictError` saying why there is none."""
        change = self._change
        if isinstance(change, str):
            raise ConflictError(change)
        return change

    @cached_property
    def _change(self) -> Version | str:
        """The version a change may start from now, or why none may start."""
        latest = self.latest_build
        if latest is not None and latest.status in ACTIVE_STATUSES:
            return BUILD_UNDER_WAY if latest.base_id is None else CHANGE_UNDER_WAY
        if latest is not None and latest.status == BuildStatus.COMPLETED and not latest.has_archive:
            return FILES_NOT_STORED
        version = self.current_version
        if version is None:
            return NO_VERSION
        if factory_in_use_changes() is False:
            return FACTORY_CANNOT_CHANGE
        return version

    @property
    def step(self) -> Step:
        return Step.BUILD if self.locked else Step(self.project.step)

    @property
    def status(self) -> InterviewStatus:
        return InterviewStatus(self.project.interview_status)

    @property
    def chat(self) -> tuple[ChatMessage, ...]:
        """The conversation as the user sees it, without the opening brief message."""
        current_proposal = self.plan.proposal if self.plan else None
        return tuple(
            ChatMessage(message=message, is_current_proposal=message == current_proposal)
            for message in self.messages
            if message.kind != MessageKind.BRIEF
        )

    @property
    def factory_reply_count(self) -> int:
        return sum(1 for message in self.messages if message.author == Author.FACTORY)

    def brief_change(self) -> str | None:
        """A customer message describing how the brief differs from what the factory last received.

        None when it does not differ or the interview has not started.
        """
        sent = self.project.sent_brief
        if sent is None:
            return None
        return Brief.of(self.project).changes_since(Brief.from_snapshot(sent))

    @property
    def brief_changed(self) -> bool:
        return self.brief_change() is not None

    @cached_property
    def plan(self) -> Plan | None:
        proposals = [message for message in self.messages if message.kind == MessageKind.PROPOSAL]
        if not proposals:
            return None
        return Plan(proposal=proposals[-1], later_changes=self._changes_after_closing())

    @property
    def can_send(self) -> bool:
        return not self.locked and self.status in {InterviewStatus.QUESTION, InterviewStatus.PROPOSAL}

    @property
    def can_finish(self) -> bool:
        return not self.locked and self.status == InterviewStatus.QUESTION

    @property
    def can_retry(self) -> bool:
        return not self.locked and self.status == InterviewStatus.FAILED

    @property
    def review_blocker(self) -> str | None:
        """Why the plan cannot be reviewed and paid for now, or None when it can."""
        review = self._review()
        return review if isinstance(review, str) else None

    @property
    def can_review(self) -> bool:
        return self.review_blocker is None

    def payable_plan(self) -> Plan:
        """The plan the user may pay for now; raises `ConflictError` saying why there is none."""
        review = self._review()
        if isinstance(review, str):
            raise ConflictError(review)
        return review

    def _review(self) -> Plan | str:
        """The plan the user may review and pay for now, or why there is none."""
        plan = self.plan
        if self.locked:
            return "The build has already started."
        if self.status == InterviewStatus.AWAITING_REPLY:
            return "Wait for the factory's reply first."
        if plan is None:
            return NO_PLAN
        if self.status == InterviewStatus.CLOSED:
            # a brief edited after the factory closed the interview reaches the plan without the interview's checks
            return INCOMPLETE_BRIEF if Brief.of(self.project).missing_fields() else plan
        if self.brief_changed:
            return "You changed your brief. Go back to the interview so the factory can update the plan."
        if self.status != InterviewStatus.PROPOSAL:
            return "The factory's latest plan does not cover your latest message yet. Continue the interview first."
        return plan

    def _changes_after_closing(self) -> tuple[str, ...]:
        """Brief changes made since the factory closed the interview, including one not recorded yet."""
        if self.status != InterviewStatus.CLOSED:
            return ()
        refusal = next(message for message in reversed(self.messages) if message.kind == MessageKind.REFUSAL)
        recorded = tuple(
            message.text
            for message in self.messages
            if message.kind == MessageKind.BRIEF_CHANGE and message.sequence > refusal.sequence
        )
        pending = self.brief_change()
        return recorded if pending is None else (*recorded, pending)
