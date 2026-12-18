"""Paying for a plan and starting its build, or for a change of the project's current version.

The build is recorded as `starting` before the runner is asked, and the runner's answer decides what
happens next: accepted → `waiting`; definitely not started → the record is removed and the user may pay
again; unknown → the record stays `starting` until the build sync learns the runner's state. A user's
key is thus never spent on a second build by accident.
"""

from uuid import UUID

import structlog
from django.db import transaction
from django.utils import timezone
from django.utils.text import slugify

from facilitator.chain.selection import factory_to_use
from facilitator.core import identifiers
from facilitator.core.errors import ConflictError, UpstreamFailureError
from facilitator.core.identifiers import ShareToken
from facilitator.core.redaction import redact_secrets, redacted_repr
from facilitator.factory import providers
from facilitator.factory.errors import (
    FactoryError,
    FactoryNoChangesError,
    FactoryRejectedError,
    FactoryUnreachableError,
)
from facilitator.factory.values import ApiKey, BuildCredentials, BuildId
from facilitator.factory.wire import replace_disallowed_characters
from facilitator.payments.methods import offered_payment_method
from facilitator.projects.brief import Brief
from facilitator.projects.interview import record_brief_change
from facilitator.projects.models import Project, Step
from facilitator.projects.state import ProjectState

from .metrics import builds_started
from .models import Build, BuildStatus

logger = structlog.get_logger(__name__)

BUILD_NOT_STARTED = "We couldn't start the build: {reason}. Nothing was started, so you can try again."
FACTORY_CANNOT_CHANGE = (
    "The factory in use right now can't change an existing project, so nothing was started. Check back later."
)
OUTDATED_PAGE = "This page is out of date, so nothing was started: reload it and ask again."
FACTORY_UNREACHABLE_REASON = "the factory could not be reached"
DEFAULT_ARCHIVE_NAME = "application"


def start_build(project_id: UUID, payment_method: str, api_key: ApiKey | None, *, staff: bool) -> None:
    """Start building the project's current plan, paid with the chosen method.

    The build goes to the factory in use when it is paid, and keeps it. Raises `ServiceBusyError`, recording
    nothing, while no factory is available, and `UpstreamFailureError` when the runner certainly did not start the
    build.
    """
    _ask_runner(*_record_build(project_id, payment_method, api_key, staff=staff))


def start_change(
    project_id: UUID, request: str, base: ShareToken, payment_method: str, api_key: ApiKey | None, *, staff: bool
) -> None:
    """Start changing the project's current version as `request` asks, paid like a build; raises as `start_build`
    does, and `ConflictError` when the project cannot be changed now or `base` is not its current version."""
    _ask_runner(*_record_change(project_id, request, base, payment_method, api_key, staff=staff))


def _ask_runner(build: Build, credentials: BuildCredentials) -> None:
    key_forms = _key_forms(credentials)
    contact = providers.factory_contact()
    try:
        if build.base_id is None:
            contact.start_build(BuildId(build.id), build.specification, credentials, build.factory, build.app_type)
        else:
            contact.start_change(
                BuildId(build.id), BuildId(build.base_id), build.change_request, credentials, build.factory
            )
    except (FactoryRejectedError, FactoryUnreachableError) as error:
        logger.warning("Factory did not start a build", build_id=str(build.id), error=redacted_repr(error, *key_forms))
        _discard(build)
        if isinstance(error, FactoryNoChangesError):
            raise UpstreamFailureError(FACTORY_CANNOT_CHANGE) from error
        raise UpstreamFailureError(BUILD_NOT_STARTED.format(reason=_reason(error, key_forms))) from error
    except FactoryError as error:
        logger.warning(
            "Build start outcome unknown; the build sync will settle it",
            build_id=str(build.id),
            error=redacted_repr(error, *key_forms),
        )
    else:
        Build.objects.filter(pk=build.id, status=BuildStatus.STARTING).update(
            status=BuildStatus.WAITING, last_status_ok_at=timezone.now()
        )
        logger.info(
            "Build started", build_id=str(build.id), payment_method=build.payment_method, image=build.image or None
        )
    builds_started.labels(build.payment_method).inc()


def _record_build(
    project_id: UUID, payment_method: str, api_key: ApiKey | None, *, staff: bool
) -> tuple[Build, BuildCredentials]:
    with transaction.atomic():
        state = ProjectState.for_update(project_id)
        plan = state.payable_plan()
        method = offered_payment_method(payment_method, staff=staff)
        credentials = method.authorize(api_key)
        factory = factory_to_use()
        # the plan already holds a brief change made after the factory closed the interview; recording
        # it as a message keeps the conversation a complete account of what was paid for
        record_brief_change(state)
        project = state.project
        build = Build.objects.create(
            id=identifiers.new_build_id(),
            share_token=identifiers.new_share_token(),
            project=project,
            project_name=project.name.strip(),
            app_type=Brief.of(project).choices().app_type,
            summary=plan.proposal.text,
            specification=plan.build_specification(),
            estimated_cost_amount=plan.proposal.estimated_cost_amount,
            estimated_cost_currency=plan.proposal.estimated_cost_currency,
            payment_method=method.code,
            miner_hotkey=factory.miner_hotkey if factory else "",
            image=factory.image if factory else "",
            archive_filename=f"{slugify(project.name) or DEFAULT_ARCHIVE_NAME}.zip",
        )
        project.step = Step.BUILD
        project.save()
    return build, credentials


def _record_change(
    project_id: UUID, request: str, base_token: ShareToken, payment_method: str, api_key: ApiKey | None, *, staff: bool
) -> tuple[Build, BuildCredentials]:
    with transaction.atomic():
        state = ProjectState.for_update(project_id)
        base = state.version_to_change()
        # the form may have been shown for another project, or for an older version of this one
        if base.share_token != base_token:
            raise ConflictError(OUTDATED_PAGE)
        method = offered_payment_method(payment_method, staff=staff)
        credentials = method.authorize(api_key)
        factory = factory_to_use()
        build = Build.objects.create(
            id=identifiers.new_build_id(),
            share_token=identifiers.new_share_token(),
            project=state.project,
            base=base,
            change_request=request,
            project_name=base.project_name,
            app_type=base.app_type,
            summary=base.summary,
            specification=base.specification,
            payment_method=method.code,
            miner_hotkey=factory.miner_hotkey if factory else "",
            image=factory.image if factory else "",
            archive_filename=base.archive_filename,
        )
    return build, credentials


def _discard(build: Build) -> None:
    with transaction.atomic():
        Build.objects.filter(pk=build.id, status=BuildStatus.STARTING).delete()
        if build.base_id is None:
            Project.objects.filter(pk=build.project_id, step=Step.BUILD).update(
                step=Step.REVIEW, updated_at=timezone.now()
            )


def _key_forms(credentials: BuildCredentials) -> tuple[str, str]:
    """The key as sent to the runner, and as a runner's message quoting it reads once its control characters are replaced."""
    secret = credentials.api_key.secret
    return secret, replace_disallowed_characters(secret)


def _reason(error: FactoryError, key_forms: tuple[str, str]) -> str:
    if isinstance(error, FactoryUnreachableError):
        return FACTORY_UNREACHABLE_REASON
    return redact_secrets(str(error), *key_forms).rstrip(".")
