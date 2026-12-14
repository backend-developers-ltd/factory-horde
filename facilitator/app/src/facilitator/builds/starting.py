"""Paying for a plan and starting its build, or for a change of the project's current version.

The build is recorded as `starting` before the runner is asked, and the runner's answer decides what
happens next: accepted → `waiting`; definitely not started → the record is removed and the user may pay
again; unknown → the record stays `starting` until the build sync learns the runner's state. A user's
key is thus never spent on a second build by accident.

A change is a build of the same project that starts from the current version's files and the customer's
request; once its files are stored it is the project's new current version.
"""

from collections.abc import Callable
from uuid import UUID

import structlog
from django.db import transaction
from django.utils import timezone
from django.utils.text import slugify

from facilitator.chain.selection import factory_to_use
from facilitator.core import identifiers
from facilitator.core.errors import UpstreamFailureError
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
CHANGE_NOT_STARTED = "We couldn't start the change: {reason}. Nothing was started, so you can try again."
FACTORY_CANNOT_CHANGE = (
    "The factory in use right now can't change an existing project, so nothing was started. Check back later."
)
FACTORY_UNREACHABLE_REASON = "the factory could not be reached"
DEFAULT_ARCHIVE_NAME = "application"


def start_build(project_id: UUID, payment_method: str, api_key: ApiKey | None, *, staff: bool) -> None:
    """Start building the project's current plan, paid with the chosen method.

    The build goes to the factory in use when it is paid, and keeps it. Raises `ServiceBusyError`, recording
    nothing, while no factory is available, and `UpstreamFailureError` when the runner certainly did not start the
    build.
    """
    build, credentials = _record_build(project_id, payment_method, api_key, staff=staff)
    _ask_runner(
        build,
        credentials,
        lambda: providers.factory_contact().start_build(
            BuildId(build.id), build.specification, credentials, build.factory
        ),
        not_started=BUILD_NOT_STARTED,
        discard=_discard,
    )


def start_change(project_id: UUID, request: str, payment_method: str, api_key: ApiKey | None, *, staff: bool) -> None:
    """Start changing the project's current version as `request` asks, paid like a build.

    The change goes to the factory in use when it is paid, and keeps it. Raises `ConflictError` when the project
    cannot be changed now, `ServiceBusyError`, recording nothing, while no factory is available, and
    `UpstreamFailureError` when the runner certainly did not start the change.
    """
    build, base, credentials = _record_change(project_id, request, payment_method, api_key, staff=staff)
    _ask_runner(
        build,
        credentials,
        lambda: providers.factory_contact().start_change(
            BuildId(build.id), BuildId(base.id), build.change_request, credentials, build.factory
        ),
        not_started=CHANGE_NOT_STARTED,
        discard=_discard_change,
    )


def _ask_runner(
    build: Build,
    credentials: BuildCredentials,
    start: Callable[[], None],
    *,
    not_started: str,
    discard: Callable[[Build], None],
) -> None:
    """Ask the runner to start the recorded build and settle the record by its answer."""
    key_forms = _key_forms(credentials)
    try:
        start()
    except FactoryNoChangesError as error:
        logger.warning("Factory cannot change projects", build_id=str(build.id), image=build.image or None)
        discard(build)
        raise UpstreamFailureError(FACTORY_CANNOT_CHANGE) from error
    except (FactoryRejectedError, FactoryUnreachableError) as error:
        logger.warning("Factory did not start a build", build_id=str(build.id), error=redacted_repr(error, *key_forms))
        discard(build)
        raise UpstreamFailureError(not_started.format(reason=_reason(error, key_forms))) from error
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
            "Build started",
            build_id=str(build.id),
            base_id=str(build.base_id) if build.base_id else None,
            payment_method=build.payment_method,
            image=build.image or None,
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
    project_id: UUID, request: str, payment_method: str, api_key: ApiKey | None, *, staff: bool
) -> tuple[Build, Build, BuildCredentials]:
    with transaction.atomic():
        state = ProjectState.for_update(project_id)
        base = state.version_to_change().build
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
    return build, base, credentials


def _discard_change(build: Build) -> None:
    Build.objects.filter(pk=build.id, status=BuildStatus.STARTING).delete()


def _discard(build: Build) -> None:
    with transaction.atomic():
        Build.objects.filter(pk=build.id, status=BuildStatus.STARTING).delete()
        Project.objects.filter(pk=build.project_id, step=Step.BUILD).update(step=Step.REVIEW, updated_at=timezone.now())


def _key_forms(credentials: BuildCredentials) -> tuple[str, str]:
    """The key as sent to the runner, and as a runner's message quoting it reads once its control characters are replaced."""
    secret = credentials.api_key.secret
    return secret, replace_disallowed_characters(secret)


def _reason(error: FactoryError, key_forms: tuple[str, str]) -> str:
    if isinstance(error, FactoryUnreachableError):
        return FACTORY_UNREACHABLE_REASON
    return redact_secrets(str(error), *key_forms).rstrip(".")
