from typing import Any

from django import forms
from django.conf import settings
from django.contrib import admin
from django.db import transaction
from django.http import HttpRequest

from . import tasks
from .models import ChainState


def _short_hotkey(hotkey: str) -> str:
    return f"{hotkey[:4]}…{hotkey[-3:]}"


def _factory_label(entry: dict[str, Any]) -> str:
    """A factory of the last read shortened as the web client does: `5FHn…4ty · fh-miner-pipeline@1a2b3c… · 90%`."""
    path, _, digest = entry["image"].rpartition("@")
    image = f"{path.rsplit('/', 1)[-1]}@{digest.removeprefix('sha256:')[:6]}…"
    return f"{_short_hotkey(entry['miner_hotkey'])} · {image} · {entry['incentive']:.0%}"


class ChainStateForm(forms.ModelForm):
    """The override, chosen among the factories of the last read, best first."""

    class Meta:
        model = ChainState
        fields = ("override_miner_hotkey",)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        choices = {"": "Highest incentive (no override)"}
        for entry in self.instance.factories:
            choices.setdefault(entry["miner_hotkey"], _factory_label(entry))
        # an override the last read does not list stays selected, so saving the form unchanged keeps it
        hotkey = self.instance.override_miner_hotkey
        choices.setdefault(hotkey, f"{_short_hotkey(hotkey)} · not in the last read")
        self.fields["override_miner_hotkey"] = forms.ChoiceField(
            label="Override factory",
            choices=list(choices.items()),
            required=False,
            help_text=(
                "The miner whose factory is used instead of the one with the highest incentive, chosen from the last "
                "read of the chain; it follows that miner's new commitments. Saving reads the chain again at once."
            ),
        )


@admin.register(ChainState)
class ChainStateAdmin(admin.ModelAdmin):
    """What the sync wrote, read-only, and the miner staff choose to override the factory in use."""

    form = ChainStateForm
    fieldsets = (
        (None, {"fields": ("override_miner_hotkey",)}),
        ("Factory in use", {"fields": ("miner_hotkey", "image", "factory_changes")}),
        ("Last read of the chain", {"fields": ("block", "read_at", "factory_lines")}),
    )
    readonly_fields = ("miner_hotkey", "image", "factory_changes", "block", "read_at", "factory_lines")

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    @admin.display(description="factories")
    def factory_lines(self, state: ChainState) -> str:
        """One line per factory, best first, as the web client lists them: hotkey, image, incentive and state."""
        lines = []
        for entry in state.factories:
            parts = [entry["miner_hotkey"], entry["image"], f"{entry['incentive']:.2%}"]
            if entry["state"]:
                parts.append(entry["state"].replace("_", " "))
            lines.append(", ".join(parts))
        return "\n".join(lines)

    def save_model(self, request: HttpRequest, obj: ChainState, form: Any, change: bool) -> None:
        """Write the override alone, so what a sync wrote in between stays, and read the chain again at once."""
        obj.save(update_fields=["override_miner_hotkey"])
        if settings.CHAIN:
            transaction.on_commit(tasks.sync_chain.delay)
