from django.db import models

from facilitator.core.identifiers import PrivateToken
from facilitator.factory.values import Money, OptionImage

NAME_MAX_LENGTH = 120
DESCRIPTION_MAX_LENGTH = 10_000
MESSAGE_MAX_LENGTH = 4_000


class Step(models.TextChoices):
    """The wizard step the user is on."""

    EXPERIENCE = "experience"
    APP_TYPE = "app_type"
    IDEA = "idea"
    INTERVIEW = "interview"
    REVIEW = "review"
    BUILD = "build"


class InterviewStatus(models.TextChoices):
    NOT_STARTED = "not_started"
    AWAITING_REPLY = "awaiting_reply"
    QUESTION = "question"
    PROPOSAL = "proposal"
    # the factory refused to continue the conversation
    CLOSED = "closed"
    # the last requested factory reply failed; the same turn can be requested again
    FAILED = "failed"


class Project(models.Model):
    """One application a visitor designs with the factory; its ID is also the factory's conversation ID."""

    id = models.UUIDField(primary_key=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    step = models.CharField(max_length=16, choices=Step.choices, default=Step.EXPERIENCE)

    experience_level = models.CharField(max_length=32, null=True, blank=True)
    app_type = models.CharField(max_length=32, null=True, blank=True)
    name = models.CharField(max_length=NAME_MAX_LENGTH, blank=True)
    description = models.TextField(max_length=DESCRIPTION_MAX_LENGTH, blank=True)

    interview_status = models.CharField(
        max_length=16, choices=InterviewStatus.choices, default=InterviewStatus.NOT_STARTED
    )
    interview_error = models.TextField(blank=True)
    # Number of the latest requested factory turn; a reply to any other turn is stale and dropped.
    pending_turn = models.PositiveIntegerField(default=0)
    pending_turn_finish = models.BooleanField(default=False)
    awaiting_since = models.DateTimeField(null=True, blank=True)
    turn_started_at = models.DateTimeField(null=True, blank=True)
    # The brief as the factory last received it, to tell which later edits it has not seen.
    sent_brief = models.JSONField(null=True, blank=True)
    # The token of the owner's private link; a project gets one the first time its owner is shown a build of it.
    private_token: models.CharField[PrivateToken | None, PrivateToken | None] = models.CharField(
        max_length=64, unique=True, null=True, blank=True, editable=False
    )

    class Meta:
        indexes = [
            # the pending-turn cap and the stalled-turn sweep look only at turns awaiting a reply
            models.Index(
                fields=["awaiting_since"],
                condition=models.Q(interview_status=InterviewStatus.AWAITING_REPLY),
                name="project_awaiting_reply_idx",
            ),
            # the daily removal of abandoned drafts
            models.Index(fields=["updated_at"], name="project_updated_at_idx"),
        ]

    def __str__(self) -> str:
        return self.name or str(self.id)


class MessageKind(models.TextChoices):
    # the opening customer message carrying the application name and description; not shown in the chat
    BRIEF = "brief"
    ANSWER = "answer"
    BRIEF_CHANGE = "brief_change"
    FINISH = "finish"
    QUESTION = "question"
    PROPOSAL = "proposal"
    REFUSAL = "refusal"


class Author(models.TextChoices):
    CUSTOMER = "customer"
    FACTORY = "factory"


FACTORY_KINDS = frozenset({MessageKind.QUESTION, MessageKind.PROPOSAL, MessageKind.REFUSAL})


class Message(models.Model):
    """One message of the interview between the customer and the factory."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="messages")
    sequence = models.PositiveIntegerField()
    kind = models.CharField(max_length=16, choices=MessageKind.choices)
    text = models.TextField()
    suggestions = models.JSONField(default=list, blank=True)
    specification = models.TextField(blank=True)
    estimated_cost_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    estimated_cost_currency = models.CharField(max_length=3, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["sequence"]
        constraints = [
            models.UniqueConstraint(fields=["project", "sequence"], name="message_sequence_unique_per_project"),
        ]

    def __str__(self) -> str:
        return f"{self.kind} #{self.sequence}"

    @property
    def author(self) -> Author:
        return Author.FACTORY if self.kind in FACTORY_KINDS else Author.CUSTOMER

    @property
    def estimated_cost(self) -> Money | None:
        if self.estimated_cost_amount is None:
            return None
        return Money(amount=self.estimated_cost_amount, currency=self.estimated_cost_currency)


class MessageOption(models.Model):
    """An answer with a picture offered by a factory question; picking it sends its label as the customer's message.

    The picture comes from a miner's image: it is served only as its own media type to the project's session and
    never sent back to the factory. Load it only to serve it: listings defer `image`, and `image_media_type` tells
    whether there is one.
    """

    message = models.ForeignKey(Message, on_delete=models.CASCADE, related_name="options")
    position = models.PositiveSmallIntegerField()
    label = models.CharField(max_length=80)
    description = models.TextField(blank=True)
    # empty when the option has no picture
    image_media_type = models.CharField(max_length=16, blank=True)
    image = models.BinaryField(null=True, blank=True)

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["message", "position"], name="message_option_position_unique"),
        ]

    def __str__(self) -> str:
        return f"{self.message} option {self.position}"

    @property
    def has_image(self) -> bool:
        return bool(self.image_media_type)

    def picture(self) -> OptionImage | None:
        """The picture as stored; reads `image`, so call it only on an option loaded with it."""
        if not self.has_image or self.image is None:
            return None
        return OptionImage(media_type=self.image_media_type, data=bytes(self.image))
