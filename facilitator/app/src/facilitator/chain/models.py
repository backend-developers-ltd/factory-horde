from django.db import models

from facilitator.factory.values import Factory

# the primary key of the only row
STATE_ID = 1


class ChainState(models.Model):
    """What the facilitator knows of the chain it follows, in one row: its last successful read, the factory in
    use, which outlives reads that list it no more, and the miner staff name in the admin to override it."""

    override_miner_hotkey = models.CharField(
        max_length=64,
        blank=True,
        help_text=(
            "The hotkey of a miner whose committed factory is used whatever its incentive; empty, the factory with "
            "the highest incentive is used. Applies at the next read of the chain, which saving starts."
        ),
    )
    block = models.PositiveBigIntegerField(null=True, blank=True)
    read_at = models.DateTimeField(null=True, blank=True)
    # [{"miner_hotkey": str, "image": str, "incentive": float, "state": str | None}], best first
    factories = models.JSONField(default=list, blank=True)
    # the factory in use; both empty while none was ever chosen
    miner_hotkey = models.CharField(max_length=64, blank=True)
    image = models.CharField(max_length=1024, blank=True)
    # whether the factory in use can change an existing project, as the runner said when it got its image ready;
    # null while unknown
    factory_changes = models.BooleanField("changes projects", null=True, blank=True)

    class Meta:
        verbose_name = "chain state"
        verbose_name_plural = "chain state"

    def __str__(self) -> str:
        return f"block {self.block}, factory {self.miner_hotkey or 'none'}"

    @property
    def factory_in_use(self) -> Factory | None:
        if not self.image:
            return None
        return Factory(image=self.image, miner_hotkey=self.miner_hotkey)
