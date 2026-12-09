"""A project together with its messages and latest build, and the rules derived from them."""

from dataclasses import dataclass
from functools import cached_property
from uuid import UUID

from facilitator.builds.models import LOCKING_STATUSES, Build
from facilitator.core.errors import ConflictError

from .brief import Brief
from .conversation import options_without_pictures
from .models import Author, InterviewStatus, Message, MessageKind, Project, Step

ADDITIONAL_DETAILS_HEADING = "## Additional details from the customer"
NO_PLAN = "The factory has not proposed a plan yet."
INCOMPLETE_BRIEF = "Give your application a name and a description before you review the plan."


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
class ProjectState:
    """Read once: messages recorded later are not in `messages`, and `plan` keeps its first value."""

    project: Project
    messages: tuple[Message, ...]
    latest_build: Build | None

    @classmethod
    def of(cls, project: Project) -> ProjectState:
        return cls(
            project=project,
            # only the current proposal's specification is ever read, and superseded ones can be large
            messages=tuple(project.messages.defer("specification").prefetch_related(options_without_pictures())),
            latest_build=project.builds.order_by("-created_at").first(),
        )

    @classmethod
    def for_update(cls, project_id: UUID) -> ProjectState:
        """Lock the project row until the surrounding transaction ends."""
        return cls.of(Project.objects.select_for_update().get(pk=project_id))

    @property
    def locked(self) -> bool:
        """Whether a build of the project is under way or done, so that its design can no longer change."""
        return self.latest_build is not None and self.latest_build.status in LOCKING_STATUSES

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
