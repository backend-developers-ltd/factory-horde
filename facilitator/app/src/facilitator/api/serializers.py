import re
from typing import Any

from django.urls import reverse
from django.utils import timezone
from rest_framework import serializers

from facilitator.builds import sites
from facilitator.builds.models import Build
from facilitator.factory.values import ApiKey
from facilitator.projects.catalog import APP_TYPE_CODES, EXPERIENCE_LEVEL_CODES
from facilitator.projects.editing import ProjectEdit
from facilitator.projects.models import (
    DESCRIPTION_MAX_LENGTH,
    MESSAGE_MAX_LENGTH,
    NAME_MAX_LENGTH,
    MessageOption,
    Step,
)
from facilitator.projects.state import ProjectState, Version
from facilitator.scores.models import IMAGE_MAX_LENGTH, JudgeMode, MinerOutcome
from facilitator.scores.reports import MinerReport, RoundReport

EDITABLE_STEPS = (Step.EXPERIENCE, Step.APP_TYPE, Step.IDEA, Step.REVIEW, Step.BUILD)
PAYMENT_METHOD_MAX_LENGTH = 32
# far longer than any provider's keys; a longer value is never sent on to the runner
API_KEY_MAX_LENGTH = 1_000


# DRF moves declared fields off the class, so a field named `label` does not replace `Field.label`;
# only the type stubs see a clash.


class ExperienceLevelSerializer(serializers.Serializer):
    code = serializers.CharField()
    label = serializers.CharField()  # type: ignore[assignment]
    tagline = serializers.CharField()
    audience = serializers.CharField()
    example_questions = serializers.ListField(child=serializers.CharField())


class AppTypeSerializer(serializers.Serializer):
    code = serializers.CharField()
    label = serializers.CharField()  # type: ignore[assignment]
    description = serializers.CharField()


class PaymentMethodSerializer(serializers.Serializer):
    code = serializers.CharField()
    label = serializers.CharField()  # type: ignore[assignment]
    description = serializers.CharField()
    requires_api_key = serializers.BooleanField()


class LimitsSerializer(serializers.Serializer):
    name_max_length = serializers.IntegerField()
    description_max_length = serializers.IntegerField()
    message_max_length = serializers.IntegerField()


class CatalogSerializer(serializers.Serializer):
    experience_levels = ExperienceLevelSerializer(many=True)
    app_types = AppTypeSerializer(many=True)
    payment_methods = PaymentMethodSerializer(many=True)
    limits = LimitsSerializer()


class MoneySerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    currency = serializers.CharField()


class ProgressEntrySerializer(serializers.Serializer):
    time = serializers.CharField()
    text = serializers.CharField()


class FactorySerializer(serializers.Serializer):
    miner_hotkey = serializers.CharField()
    image = serializers.CharField()


class BuildSerializer(serializers.Serializer):
    share_token = serializers.CharField()
    status = serializers.CharField(source="public_status")
    status_known = serializers.SerializerMethodField()
    error = serializers.SerializerMethodField()
    project_name = serializers.CharField()
    app_type = serializers.CharField()
    summary = serializers.CharField()
    specification = serializers.CharField()
    estimated_cost = MoneySerializer(allow_null=True)
    payment_method = serializers.CharField()
    factory = FactorySerializer(allow_null=True)
    paid_with = serializers.SerializerMethodField()
    progress = ProgressEntrySerializer(many=True)
    created_at = serializers.DateTimeField()
    finished_at = serializers.DateTimeField(allow_null=True)
    deadline = serializers.DateTimeField(allow_null=True)
    archive = serializers.SerializerMethodField()
    run_instructions = serializers.CharField(allow_null=True)
    # for the owner only: where they open the built site, the build's version and what the change asked
    site_url = serializers.SerializerMethodField()
    version = serializers.SerializerMethodField()
    change_request = serializers.SerializerMethodField()

    def get_status_known(self, build: Build) -> bool:
        return build.is_status_known(timezone.now())

    def get_error(self, build: Build) -> str | None:
        return build.error or None

    def get_paid_with(self, build: Build) -> str | None:
        return build.paid_with or None

    def get_archive(self, build: Build) -> dict[str, Any] | None:
        return _archive(build, self.context["request"].version)

    def get_site_url(self, build: Build) -> str | None:
        return None

    def get_version(self, build: Build) -> int | None:
        return None

    def get_change_request(self, build: Build) -> str | None:
        return None


class OwnedBuildSerializer(BuildSerializer):
    """A build as its owner sees it; the context holds its project's `state`."""

    def get_site_url(self, build: Build) -> str | None:
        return _owner_site_url(build, self.context["request"].version)

    def get_version(self, build: Build) -> int | None:
        state: ProjectState = self.context["state"]
        return state.version_number(build.id)

    def get_change_request(self, build: Build) -> str | None:
        return build.change_request or None


def _archive(build: Build, api_version: str) -> dict[str, Any] | None:
    if not build.has_archive:
        return None
    url_kwargs = {"version": api_version, "share_token": build.share_token}
    return {
        "filename": build.archive_filename,
        "size_bytes": build.archive_size,
        "download_url": reverse("api-build-archive", kwargs=url_kwargs),
    }


def _owner_site_url(build: Build, api_version: str) -> str | None:
    if not sites.has_site(build):
        return None
    return reverse("api-project-build-site", kwargs={"version": api_version, "build_id": build.id})


class VersionSerializer(serializers.Serializer):
    """A version of the owner's project."""

    number = serializers.IntegerField()
    share_token = serializers.CharField(source="build.share_token")
    change_request = serializers.SerializerMethodField()
    finished_at = serializers.DateTimeField(source="build.finished_at", allow_null=True)
    archive = serializers.SerializerMethodField()
    site_url = serializers.SerializerMethodField()
    current = serializers.BooleanField()

    def get_change_request(self, version: Version) -> str | None:
        return version.build.change_request or None

    def get_archive(self, version: Version) -> dict[str, Any] | None:
        return _archive(version.build, self.context["request"].version)

    def get_site_url(self, version: Version) -> str | None:
        return _owner_site_url(version.build, self.context["request"].version)


class ListedFactorySerializer(FactorySerializer):
    incentive = serializers.FloatField()
    state = serializers.CharField(allow_null=True)


class ChainSerializer(serializers.Serializer):
    chain = serializers.CharField()
    netuid = serializers.IntegerField()
    mechanism_id = serializers.IntegerField()
    block = serializers.IntegerField(allow_null=True)
    read_at = serializers.DateTimeField(allow_null=True)
    factories = ListedFactorySerializer(many=True)


class MessageOptionSerializer(serializers.Serializer):
    label = serializers.CharField()  # type: ignore[assignment]
    description = serializers.SerializerMethodField()
    image_url = serializers.SerializerMethodField()

    def get_description(self, option: MessageOption) -> str | None:
        return option.description or None

    def get_image_url(self, option: MessageOption) -> str | None:
        """The picture's own URL; the picture itself is never part of a listing."""
        if not option.has_image:
            return None
        url_kwargs = {"version": self.context["request"].version, "option_id": option.id}
        return reverse("api-interview-option-image", kwargs=url_kwargs)


class ChatMessageSerializer(serializers.Serializer):
    id = serializers.IntegerField(source="message.id")
    author = serializers.CharField(source="message.author")
    kind = serializers.CharField(source="message.kind")
    text = serializers.CharField(source="message.text")
    suggestions = serializers.ListField(source="message.suggestions", child=serializers.CharField())
    options = MessageOptionSerializer(source="message.options.all", many=True)
    is_current_proposal = serializers.BooleanField()
    created_at = serializers.DateTimeField(source="message.created_at")


class InterviewSerializer(serializers.Serializer):
    status = serializers.CharField()
    error = serializers.SerializerMethodField()
    can_send = serializers.BooleanField()
    can_finish = serializers.BooleanField()
    can_retry = serializers.BooleanField()
    messages = ChatMessageSerializer(source="chat", many=True)

    def get_error(self, state: ProjectState) -> str | None:
        return state.project.interview_error or None


class PlanSerializer(serializers.Serializer):
    message_id = serializers.IntegerField(source="proposal.id")
    summary = serializers.CharField(source="proposal.text")
    specification = serializers.CharField(source="proposal.specification")
    estimated_cost = MoneySerializer(source="proposal.estimated_cost", allow_null=True)
    later_changes = serializers.ListField(child=serializers.CharField())


class ProjectSerializer(serializers.Serializer):
    id = serializers.UUIDField(source="project.id")
    step = serializers.CharField()
    experience_level = serializers.CharField(source="project.experience_level", allow_null=True)
    app_type = serializers.CharField(source="project.app_type", allow_null=True)
    name = serializers.CharField(source="project.name")
    description = serializers.CharField(source="project.description")
    locked = serializers.BooleanField()
    interview = InterviewSerializer(source="*")
    plan = PlanSerializer(allow_null=True)
    can_review = serializers.BooleanField()
    build = OwnedBuildSerializer(source="latest_build", allow_null=True)
    versions = VersionSerializer(many=True)
    can_change = serializers.BooleanField()
    private_token = serializers.CharField(source="project.private_token", allow_null=True)


class ProjectEditSerializer(serializers.Serializer):
    experience_level = serializers.ChoiceField(
        choices=EXPERIENCE_LEVEL_CODES,
        required=False,
        error_messages={"invalid_choice": "Choose one of the listed experience levels."},
    )
    app_type = serializers.ChoiceField(
        choices=APP_TYPE_CODES,
        required=False,
        error_messages={"invalid_choice": "Choose one of the listed application types."},
    )
    name = serializers.CharField(
        max_length=NAME_MAX_LENGTH,
        required=False,
        allow_blank=True,
        trim_whitespace=False,
        error_messages={"max_length": f"The name can be at most {NAME_MAX_LENGTH} characters long."},
    )
    description = serializers.CharField(
        max_length=DESCRIPTION_MAX_LENGTH,
        required=False,
        allow_blank=True,
        trim_whitespace=False,
        error_messages={"max_length": f"The description can be at most {DESCRIPTION_MAX_LENGTH} characters long."},
    )
    step = serializers.ChoiceField(
        choices=[step.value for step in EDITABLE_STEPS],
        required=False,
        error_messages={"invalid_choice": "This step cannot be opened directly."},
    )

    def edit(self) -> ProjectEdit:
        data = dict(self.validated_data)
        step = data.pop("step", None)
        return ProjectEdit(**data, step=Step(step) if step else None)


class MessageInputSerializer(serializers.Serializer):
    text = serializers.CharField(
        max_length=MESSAGE_MAX_LENGTH,
        error_messages={
            "required": "Write a message before sending it.",
            "blank": "Write a message before sending it.",
            "max_length": f"A message can be at most {MESSAGE_MAX_LENGTH} characters long.",
        },
    )


class BuildRequestSerializer(serializers.Serializer):
    payment_method = serializers.CharField(
        max_length=PAYMENT_METHOD_MAX_LENGTH,
        error_messages={
            "required": "Choose a payment method.",
            "blank": "Choose a payment method.",
            "max_length": "This payment method is not available.",
        },
    )
    # never echoed back: it is write-only and validation messages do not quote it
    api_key = serializers.CharField(
        max_length=API_KEY_MAX_LENGTH,
        required=False,
        allow_blank=True,
        trim_whitespace=False,
        write_only=True,
        error_messages={"max_length": f"An API key can be at most {API_KEY_MAX_LENGTH} characters long."},
    )

    def api_key_value(self) -> ApiKey | None:
        secret = self.validated_data.get("api_key")
        return ApiKey(secret) if secret is not None else None


class ChangeRequestSerializer(BuildRequestSerializer):
    """What the owner asks the factory to change, and how they pay for it."""

    text = serializers.CharField(
        max_length=MESSAGE_MAX_LENGTH,
        error_messages={
            "required": "Write what should change.",
            "blank": "Write what should change.",
            "max_length": f"A change request can be at most {MESSAGE_MAX_LENGTH} characters long.",
        },
    )
    # the share token of the version the form was shown for
    base = serializers.CharField(max_length=64)


HOTKEY_PATTERN = r"^[1-9A-HJ-NP-Za-km-z]{48}\Z"
IMAGE_PATTERN = r"^ghcr\.io/[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)+@sha256:[0-9a-f]{64}\Z"
CATEGORY_PATTERN = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*\Z")
CATEGORY_MAX_LENGTH = 64
MAX_CATEGORIES = 32


class PointsSerializer(serializers.Serializer):
    """A compared miner's head-to-head points: its total and, for each part that was compared, that part's."""

    total = serializers.FloatField(min_value=0, max_value=100)
    looks = serializers.FloatField(min_value=0, max_value=100, required=False)
    function = serializers.FloatField(min_value=0, max_value=100, required=False)
    speed = serializers.FloatField(min_value=0, max_value=100, required=False)
    cost = serializers.FloatField(min_value=0, max_value=100, required=False)


class MinerReportSerializer(serializers.Serializer):
    hotkey = serializers.RegexField(HOTKEY_PATTERN)
    uid = serializers.IntegerField(min_value=0)
    image = serializers.RegexField(IMAGE_PATTERN, max_length=IMAGE_MAX_LENGTH)
    score = serializers.FloatField(min_value=0, max_value=1, allow_null=True)
    # left out by validators that do not report categories
    categories = serializers.DictField(
        child=serializers.FloatField(min_value=0, max_value=1), allow_null=True, required=False
    )
    outcome = serializers.ChoiceField(choices=MinerOutcome.choices)
    # left out by validators that do not compare factories head to head, and for miners that were not compared
    points = PointsSerializer(allow_null=True, required=False)
    build_seconds = serializers.FloatField(min_value=0, allow_null=True, required=False)
    rank = serializers.IntegerField(min_value=1, allow_null=True, required=False)

    def validate_categories(self, categories: dict[str, float] | None) -> dict[str, float] | None:
        if categories is None:
            return None
        if len(categories) > MAX_CATEGORIES:
            raise serializers.ValidationError(f"A miner can have at most {MAX_CATEGORIES} categories.")
        for name in categories:
            if len(name) > CATEGORY_MAX_LENGTH or not CATEGORY_PATTERN.match(name):
                raise serializers.ValidationError(f"{name!r} is not a valid category name.")
        return categories


def _categories_fit_score(miner: dict[str, Any]) -> bool:
    """Reported categories are null for an unscored miner and a non-empty object for a scored one."""
    if "categories" not in miner:
        return True
    if miner["score"] is None:
        return miner["categories"] is None
    return bool(miner["categories"])


class RoundReportSerializer(serializers.Serializer):
    """A validator's score report, as `spec/score-report.md` defines it."""

    version = serializers.ChoiceField(choices=[1])
    validator_hotkey = serializers.RegexField(HOTKEY_PATTERN)
    netuid = serializers.IntegerField(min_value=0)
    mechanism_id = serializers.IntegerField(min_value=0)
    round_id = serializers.UUIDField()
    sequence = serializers.IntegerField(min_value=0)
    start = serializers.DateTimeField()
    end = serializers.DateTimeField()
    completed_at = serializers.DateTimeField()
    judge_mode = serializers.ChoiceField(choices=JudgeMode.choices)
    winner = serializers.RegexField(HOTKEY_PATTERN, allow_null=True)
    miners = MinerReportSerializer(many=True)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        miners = attrs["miners"]
        if len({miner["hotkey"] for miner in miners}) != len(miners):
            raise serializers.ValidationError({"miners": "Each miner may appear only once."})
        if any((miner["score"] is None) != (miner["outcome"] != MinerOutcome.SCORED) for miner in miners):
            raise serializers.ValidationError({"miners": "Exactly the scored miners have a score."})
        if not all(_categories_fit_score(miner) for miner in miners):
            raise serializers.ValidationError({"miners": "Exactly the scored miners have categories, if any."})
        scored = {miner["hotkey"] for miner in miners if miner["score"] is not None}
        winner = attrs["winner"]
        if (winner is None and scored) or (winner is not None and winner not in scored):
            raise serializers.ValidationError({"winner": "The winner must be a scored miner, if any was scored."})
        return attrs

    def report(self) -> RoundReport:
        data = self.validated_data
        return RoundReport(
            validator_hotkey=data["validator_hotkey"],
            netuid=data["netuid"],
            mechanism_id=data["mechanism_id"],
            round_id=data["round_id"],
            sequence=data["sequence"],
            start=data["start"],
            end=data["end"],
            completed_at=data["completed_at"],
            judge_mode=JudgeMode(data["judge_mode"]),
            winner=data["winner"],
            miners=tuple(
                MinerReport(
                    hotkey=miner["hotkey"],
                    uid=miner["uid"],
                    image=miner["image"],
                    score=miner["score"],
                    outcome=MinerOutcome(miner["outcome"]),
                    categories=miner.get("categories"),
                    points=miner.get("points"),
                    build_seconds=miner.get("build_seconds"),
                    rank=miner.get("rank"),
                )
                for miner in data["miners"]
            ),
        )


class SubnetFactorySerializer(serializers.Serializer):
    image = serializers.CharField()
    name = serializers.CharField()


class SubnetMinerSerializer(serializers.Serializer):
    hotkey = serializers.CharField()
    uid = serializers.IntegerField()
    factory = SubnetFactorySerializer()
    score = serializers.FloatField(allow_null=True)
    categories = serializers.DictField(child=serializers.FloatField(), allow_null=True)
    outcome = serializers.CharField()
    new_version = serializers.BooleanField()
    points = serializers.DictField(child=serializers.FloatField(), allow_null=True)
    build_seconds = serializers.FloatField(allow_null=True)
    rank = serializers.IntegerField(allow_null=True)


class LatestRoundSerializer(serializers.Serializer):
    sequence = serializers.IntegerField()
    completed_at = serializers.DateTimeField()
    netuid = serializers.IntegerField()
    mechanism_id = serializers.IntegerField()
    judge_mode = serializers.CharField()
    winner = serializers.CharField(allow_null=True)
    miners = SubnetMinerSerializer(many=True)
    stale = serializers.BooleanField()


class ScoreSerializer(serializers.Serializer):
    hotkey = serializers.CharField()
    factory = serializers.CharField()
    score = serializers.FloatField(allow_null=True)
    categories = serializers.DictField(child=serializers.FloatField(), allow_null=True)
    new_version = serializers.BooleanField()


class PastRoundSerializer(serializers.Serializer):
    sequence = serializers.IntegerField()
    completed_at = serializers.DateTimeField()
    winner = serializers.CharField(allow_null=True)
    scores = ScoreSerializer(many=True)


class ReportingValidatorSerializer(serializers.Serializer):
    hotkey = serializers.CharField()


class ScoresSerializer(serializers.Serializer):
    validator = ReportingValidatorSerializer(allow_null=True)
    latest = LatestRoundSerializer(allow_null=True)
    history = PastRoundSerializer(many=True)
