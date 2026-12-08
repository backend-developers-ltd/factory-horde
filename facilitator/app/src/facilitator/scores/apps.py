from django.apps import AppConfig


class ScoresConfig(AppConfig):
    """Scores: the rounds that a validator reports, with the miners' scores in them, for the subnet dashboard.
    Refuses to start with only one of the reporting validator's hotkey and token."""

    name = "facilitator.scores"

    def ready(self) -> None:
        from .reports import validate_score_report_settings

        validate_score_report_settings()
