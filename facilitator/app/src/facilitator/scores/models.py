from django.db import models

HOTKEY_LENGTH = 48
IMAGE_MAX_LENGTH = 1024


class MinerOutcome(models.TextChoices):
    """How a miner fared in a round, as the validator reported it."""

    SCORED = "scored"
    SUBMISSION_REJECTED = "submission_rejected"
    EVALUATION_UNAVAILABLE = "evaluation_unavailable"
    MISSING_RESULT = "missing_result"


class JudgeMode(models.TextChoices):
    REVIEW = "review"
    FIXTURE = "fixture"


class Round(models.Model):
    """A completed round as a validator reported it; a report never changes once stored. Rounds are kept per
    validator, so those of a validator the facilitator no longer takes reports from stay apart."""

    validator_hotkey = models.CharField(max_length=HOTKEY_LENGTH)
    round_id = models.UUIDField()
    sequence = models.PositiveIntegerField()
    netuid = models.PositiveIntegerField()
    mechanism_id = models.PositiveIntegerField()
    start = models.DateTimeField()
    end = models.DateTimeField()
    completed_at = models.DateTimeField()
    judge_mode = models.CharField(max_length=16, choices=JudgeMode.choices)
    winner = models.CharField(max_length=HOTKEY_LENGTH, null=True, blank=True)
    # tells an identical repeated report from a different one about the same round
    payload_sha256 = models.CharField(max_length=64)
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["validator_hotkey", "round_id"], name="unique_validator_round"),
        ]
        indexes = [models.Index(fields=["validator_hotkey", "-completed_at"])]

    def __str__(self) -> str:
        return f"Round {self.sequence} ({self.validator_hotkey})"


class MinerResult(models.Model):
    """One miner's result in a reported round; `score` is set only for a scored miner, and `categories`, its score
    by category name, only for a scored miner of a validator that reports them."""

    round = models.ForeignKey(Round, on_delete=models.CASCADE, related_name="miners")
    hotkey = models.CharField(max_length=HOTKEY_LENGTH)
    uid = models.PositiveIntegerField()
    image = models.CharField(max_length=IMAGE_MAX_LENGTH)
    score = models.FloatField(null=True, blank=True)
    categories = models.JSONField(null=True, blank=True)
    outcome = models.CharField(max_length=32, choices=MinerOutcome.choices)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["round", "hotkey"], name="unique_round_miner"),
        ]

    def __str__(self) -> str:
        return f"{self.hotkey} in {self.round}"
