from typing import Any

from django.contrib import admin
from django.http import HttpRequest

from .models import MinerResult, Round


class MinerResultInline(admin.TabularInline):
    model = MinerResult
    fields = ("hotkey", "uid", "image", "score", "categories", "outcome")
    readonly_fields = fields
    extra = 0
    can_delete = False

    def has_add_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


@admin.register(Round)
class RoundAdmin(admin.ModelAdmin):
    """Reported rounds, read-only: a report never changes once stored."""

    list_display = ("sequence", "validator_hotkey", "completed_at", "winner", "judge_mode")
    list_filter = ("validator_hotkey",)
    inlines = (MinerResultInline,)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False
