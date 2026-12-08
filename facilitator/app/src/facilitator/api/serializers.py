from typing import Any

from django.urls import reverse
from django.utils import timezone
from rest_framework import serializers

from facilitator.builds.models import Build
from facilitator.factory.values import ApiKey
from facilitator.projects.catalog import APP_TYPE_CODES, EXPERIENCE_LEVEL_CODES
from facilitator.projects.editing import ProjectEdit
from facilitator.projects.models import DESCRIPTION_MAX_LENGTH, MESSAGE_MAX_LENGTH, NAME_MAX_LENGTH, Step
from facilitator.projects.state import ProjectState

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

    def get_status_known(self, build: Build) -> bool:
        return build.is_status_known(timezone.now())

    def get_error(self, build: Build) -> str | None:
        return build.error or None

    def get_paid_with(self, build: Build) -> str | None:
        return build.paid_with or None

    def get_archive(self, build: Build) -> dict[str, Any] | None:
        if not build.has_archive:
            return None
        url_kwargs = {"version": self.context["request"].version, "share_token": build.share_token}
        return {
            "filename": build.archive_filename,
            "size_bytes": build.archive_size,
            "download_url": reverse("api-build-archive", kwargs=url_kwargs),
        }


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


class ChatMessageSerializer(serializers.Serializer):
    id = serializers.IntegerField(source="message.id")
    author = serializers.CharField(source="message.author")
    kind = serializers.CharField(source="message.kind")
    text = serializers.CharField(source="message.text")
    suggestions = serializers.ListField(source="message.suggestions", child=serializers.CharField())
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
    build = BuildSerializer(source="latest_build", allow_null=True)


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
