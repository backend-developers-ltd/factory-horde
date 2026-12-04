from datetime import timedelta
from uuid import UUID

import structlog
from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from facilitator.celery import app

from . import archive_store, archives, sync

logger = structlog.get_logger(__name__)

# A sync over the soft limit is interrupted and still releases its lock, which in any case expires by the
# hard limit, so that a killed sync blocks the next ones no longer than it ran.
SYNC_TIME_LIMIT = timedelta(minutes=5)
SYNC_SOFT_TIME_LIMIT = timedelta(minutes=4)
SYNC_LOCK = "builds:sync-active-builds"
SYNC_LOCK_TIMEOUT = SYNC_TIME_LIMIT
# An interrupted fetch still deletes its partial file and releases its lock before the hard limit.
ARCHIVE_FETCH_SOFT_TIME_LIMIT = archives.ATTEMPT_TIME_LIMIT - timedelta(minutes=5)
# held from queueing a fetch until it ends; expires on its own after a fetch that was killed
ARCHIVE_LOCK_TIMEOUT = archives.ATTEMPT_TIME_LIMIT + timedelta(minutes=5)


def _archive_lock(build_id: str) -> str:
    return f"builds:fetch-archive:{build_id}"


@app.task(soft_time_limit=SYNC_SOFT_TIME_LIMIT.total_seconds(), time_limit=SYNC_TIME_LIMIT.total_seconds())
def sync_active_builds() -> None:
    """Sync active builds, then look after the archives of completed ones; runs never overlap."""
    if not cache.add(SYNC_LOCK, True, timeout=SYNC_LOCK_TIMEOUT.total_seconds()):
        return
    try:
        try:
            _sync_statuses()
        finally:
            # builds that completed earlier must get their files even when the status sync fails
            _look_after_archives()
    finally:
        cache.delete(SYNC_LOCK)


@app.task(
    soft_time_limit=ARCHIVE_FETCH_SOFT_TIME_LIMIT.total_seconds(),
    time_limit=archives.ATTEMPT_TIME_LIMIT.total_seconds(),
)
def fetch_build_archive(build_id: str) -> None:
    try:
        archives.fetch_archive(UUID(build_id))
    finally:
        cache.delete(_archive_lock(build_id))


def _sync_statuses() -> None:
    """Read build states one after another until the run has taken twice the sync interval.

    The next run continues with the builds this one did not reach, so a slow runner does not hold up
    the archive work or the next run for long.
    """
    stop_at = timezone.now() + 2 * settings.BUILD_SYNC_INTERVAL
    for build in sync.builds_to_sync():
        try:
            sync.sync_build(build)
        except SoftTimeLimitExceeded:
            raise
        except Exception:
            # one build whose state cannot be stored must not stop the others
            logger.exception("Build sync failed", build_id=str(build.id))
        if timezone.now() >= stop_at:
            return


def _look_after_archives() -> None:
    archives.fail_exhausted_fetches()
    archive_store.remove_abandoned_downloads(older_than=archives.ATTEMPT_TIME_LIMIT)
    for build_id in map(str, archives.fetches_due()):
        if cache.add(_archive_lock(build_id), True, timeout=ARCHIVE_LOCK_TIMEOUT.total_seconds()):
            fetch_build_archive.delay(build_id)
