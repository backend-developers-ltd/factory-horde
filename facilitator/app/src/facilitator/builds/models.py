from datetime import datetime

from django.conf import settings
from django.db import models

from facilitator.core.identifiers import ShareToken
from facilitator.factory.values import Factory, Money, PaidWith
from facilitator.projects.models import NAME_MAX_LENGTH, Project


class BuildStatus(models.TextChoices):
    """A build's state as the runner last reported it.

    `starting` is the facilitator's own: it has asked the runner to start the build and does not know the
    outcome yet. A `completed` build whose files are not stored yet is shown to users as `finishing`.
    """

    STARTING = "starting"
    WAITING = "waiting"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


ACTIVE_STATUSES = frozenset({BuildStatus.STARTING, BuildStatus.WAITING, BuildStatus.RUNNING})
# a project with a latest build in one of these states can no longer change
LOCKING_STATUSES = ACTIVE_STATUSES | {BuildStatus.COMPLETED}
FINISHING = "finishing"


class Build(models.Model):
    """A paid build of a project's plan, or of a change to an earlier build; its ID is also the runner's build ID."""

    id = models.UUIDField(primary_key=True, editable=False)
    share_token: models.CharField[ShareToken, ShareToken] = models.CharField(max_length=64, unique=True, editable=False)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="builds")
    created_at = models.DateTimeField(auto_now_add=True)

    # the design as it was paid for
    project_name = models.CharField(max_length=NAME_MAX_LENGTH)
    app_type = models.CharField(max_length=32)
    summary = models.TextField()
    specification = models.TextField()
    estimated_cost_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    estimated_cost_currency = models.CharField(max_length=3, blank=True)
    payment_method = models.CharField(max_length=32)
    # a change: the build it changes, and what the customer asked to change; null and blank for an ordinary build
    base = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="changes")
    change_request = models.TextField(blank=True)
    # the factory that builds it, named when it was paid; both empty when the build named none
    miner_hotkey = models.CharField(max_length=64, blank=True)
    image = models.CharField(max_length=1024, blank=True)
    # what the runner says paid for the build's inference, as it last reported it; blank until it says
    paid_with = models.CharField(
        max_length=32, choices=[(paid_with.value, paid_with.value) for paid_with in PaidWith], blank=True
    )

    status = models.CharField(max_length=16, choices=BuildStatus.choices, default=BuildStatus.STARTING)
    error = models.TextField(blank=True)
    # [{"time": ISO 8601, "text": str}] as the runner reported them, secrets redacted
    progress = models.JSONField(default=list, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    # the runner's time limit for the running build, as it last reported it
    deadline = models.DateTimeField(null=True, blank=True)
    last_status_ok_at = models.DateTimeField(null=True, blank=True)
    # when the sync last asked the runner, successfully or not; it asks about the longest-unchecked builds first
    status_checked_at = models.DateTimeField(null=True, blank=True)
    run_instructions = models.TextField(null=True, blank=True)

    archive_filename = models.CharField(max_length=255)
    # set once the archive is stored
    archive_size = models.PositiveBigIntegerField(null=True, blank=True)
    archive_attempts = models.PositiveSmallIntegerField(default=0)
    # the earliest start of the next fetch attempt; after the last attempt, the time it has certainly ended by
    archive_next_attempt_at = models.DateTimeField(null=True, blank=True)
    # whether the stored archive holds a site (`index.html` at its root); null until decided
    has_site = models.BooleanField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["status"]),
            # every sync looks for completed builds whose files are still to be fetched
            models.Index(
                fields=["archive_next_attempt_at"],
                condition=models.Q(status=BuildStatus.COMPLETED, archive_size__isnull=True),
                name="build_awaiting_archive_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.project_name} ({self.status})"

    @property
    def estimated_cost(self) -> Money | None:
        if self.estimated_cost_amount is None:
            return None
        return Money(amount=self.estimated_cost_amount, currency=self.estimated_cost_currency)

    @property
    def factory(self) -> Factory | None:
        if not self.image:
            return None
        return Factory(image=self.image, miner_hotkey=self.miner_hotkey)

    @property
    def has_archive(self) -> bool:
        return self.archive_size is not None

    @property
    def public_status(self) -> str:
        """The status shown to users, where `finishing` is a completed build whose files are not stored yet."""
        if self.status == BuildStatus.COMPLETED and not self.has_archive:
            return FINISHING
        return self.status

    def is_status_known(self, now: datetime) -> bool:
        """Whether the runner confirmed an active build's state recently enough to show it.

        Other states are always known: they are final, or, for `finishing`, the runner has reported the
        build completed and fetching its files is up to the facilitator.
        """
        if self.status not in ACTIVE_STATUSES:
            return True
        confirmed_at = self.last_status_ok_at or self.created_at
        return now - confirmed_at <= settings.BUILD_STATUS_STALE_AFTER
