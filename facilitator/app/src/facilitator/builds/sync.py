"""Keeping builds in step with what the runner reports about them.

Every status change is a conditional update from the status this process read, so a concurrent change
(for example by the request that started the build) is never overwritten.
"""

from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta

import structlog
from django.conf import settings
from django.db.models import F, Q, QuerySet
from django.utils import timezone

from facilitator.core.redaction import redact_secrets, redacted_repr
from facilitator.factory import providers
from facilitator.factory.errors import FactoryBuildNotFoundError, FactoryError
from facilitator.factory.values import BuildId, BuildStatusReport, ProgressEntry

from .metrics import builds_finished
from .models import ACTIVE_STATUSES, Build, BuildStatus

logger = structlog.get_logger(__name__)

NEVER_STARTED = "The build could not be started."
UNKNOWN_TO_FACTORY = "The factory has no record of this build."
FAILED_WITHOUT_REASON = "The factory did not say why the build failed."
# how long after the start request a `starting` build may still be unknown to the runner
START_GRACE = timedelta(seconds=60)

_FINISHED_STATUSES = frozenset({BuildStatus.COMPLETED, BuildStatus.FAILED, BuildStatus.CANCELLED})
# completed builds count as finished once their files are stored
_FINAL_STATUSES = frozenset({BuildStatus.FAILED, BuildStatus.CANCELLED})


@dataclass(frozen=True)
class _Observation:
    """A build's state as the runner reported it, ready to be stored."""

    status: BuildStatus
    progress: list[dict[str, str]]
    error: str
    finished_at: datetime | None
    deadline: datetime | None
    run_instructions: str | None
    paid_with: str
    last_status_ok_at: datetime


def builds_to_sync() -> QuerySet[Build]:
    """Active builds, those the sync asked about longest ago first.

    `starting` builds are left out until the request that started them has had time to settle their state.
    """
    starting_recently = Q(
        status=BuildStatus.STARTING,
        created_at__gt=timezone.now() - settings.FACTORY_START_TIMEOUT - START_GRACE,
    )
    return (
        Build.objects.filter(status__in=ACTIVE_STATUSES)
        .exclude(starting_recently)
        .order_by(F("status_checked_at").asc(nulls_first=True), "created_at")
    )


def sync_build(build: Build) -> None:
    """Store what the runner reports about the build.

    A runner that does not know the build fails it; any other `FactoryError` leaves it as it is, so its
    state turns unknown once `BUILD_STATUS_STALE_AFTER` has passed.
    """
    Build.objects.filter(pk=build.id).update(status_checked_at=timezone.now())
    try:
        report = providers.factory_contact().get_build_status(BuildId(build.id))
    except FactoryBuildNotFoundError:
        _store(build, _missing(build))
    except FactoryError as error:
        logger.warning("Build status unavailable", build_id=str(build.id), error=redacted_repr(error))
    else:
        _store(build, _observed(build, report))


def _observed(build: Build, report: BuildStatusReport) -> _Observation:
    now = timezone.now()
    status = BuildStatus(report.status.value)
    return _Observation(
        status=status,
        progress=[_progress_item(entry) for entry in report.progress],
        error=redact_secrets(report.error or FAILED_WITHOUT_REASON) if status == BuildStatus.FAILED else "",
        finished_at=(build.finished_at or now) if status in _FINISHED_STATUSES else None,
        deadline=report.deadline,
        run_instructions=redact_secrets(report.run_instructions) if report.run_instructions else None,
        paid_with=build.paid_with if report.paid_with is None else report.paid_with.value,
        last_status_ok_at=now,
    )


def _missing(build: Build) -> _Observation:
    now = timezone.now()
    return _Observation(
        status=BuildStatus.FAILED,
        progress=build.progress,
        error=NEVER_STARTED if build.status == BuildStatus.STARTING else UNKNOWN_TO_FACTORY,
        finished_at=now,
        deadline=build.deadline,
        run_instructions=None,
        paid_with=build.paid_with,
        last_status_ok_at=now,
    )


def _store(build: Build, observation: _Observation) -> None:
    updated = Build.objects.filter(pk=build.id, status=build.status).update(**asdict(observation))
    if not updated or observation.status == build.status:
        return
    logger.info("Build status changed", build_id=str(build.id), status=observation.status, previous=build.status)
    if observation.status in _FINAL_STATUSES:
        builds_finished.labels(observation.status).inc()


def _progress_item(entry: ProgressEntry) -> dict[str, str]:
    return {"time": _iso_utc(entry.time), "text": redact_secrets(entry.text)}


def _iso_utc(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")
