"""Fetching the files of completed builds and the instructions for running them.

A completed build gets up to `MAX_ARCHIVE_ATTEMPTS` fetch attempts, spread out by `RETRY_DELAYS` so that
they outlast a runner outage of an hour. When none of them stores the archive, the build fails. An archive
over `FACTORY_ARCHIVE_MAX_BYTES` or one that is not a zip archive fails the build at once: the archive of
a completed build does not change, so another attempt would get the same one.
"""

import errno
import lzma
import stat
import zipfile
import zlib
from compression.zstd import ZstdError
from dataclasses import dataclass
from datetime import timedelta
from typing import IO
from uuid import UUID

import structlog
from django.conf import settings
from django.db.models import F, Q, QuerySet
from django.utils import timezone

from facilitator.core.redaction import redact_secrets, redacted_repr
from facilitator.factory import providers
from facilitator.factory.errors import FactoryArchiveTooLargeError, FactoryError
from facilitator.factory.values import BuildId
from facilitator.factory.wire import replace_disallowed_characters

from . import archive_store
from .metrics import builds_finished
from .models import Build, BuildStatus

logger = structlog.get_logger(__name__)

# the shortest time between the starts of two successive attempts
RETRY_DELAYS = (timedelta(seconds=30), timedelta(minutes=2), timedelta(minutes=10), timedelta(minutes=60))
MAX_ARCHIVE_ATTEMPTS = len(RETRY_DELAYS) + 1
# the longest an attempt may run; the fetch task is stopped by then
ATTEMPT_TIME_LIMIT = timedelta(minutes=25)
RUN_INSTRUCTIONS_MAX_BYTES = 65_536
README_NAME = "readme.md"
# a build has a site when its archive holds this regular file at its root
SITE_INDEX = "index.html"
FILES_UNAVAILABLE = "The build finished, but its files could not be retrieved."

# raised by zipfile for a member it cannot read, e.g. an encrypted one, an unsupported compression method or a
# damaged compressed stream
UNREADABLE_MEMBER_ERRORS = (
    RuntimeError,
    NotImplementedError,
    zlib.error,
    lzma.LZMAError,
    ZstdError,
    EOFError,
    ValueError,
)
# The bzip2 decompressor reports a damaged stream as an OSError without an errno, and a member placed past any
# possible file position fails its seek with EINVAL; other OSErrors are disk failures, which may not recur.
_UNREADABLE_MEMBER_ERRNOS = (None, errno.EINVAL)
_PERMANENT_ARCHIVE_ERRORS = (FactoryArchiveTooLargeError, zipfile.BadZipFile)


def fetches_due() -> list[UUID]:
    """Completed builds whose files are still to be fetched and whose next attempt may start now."""
    return list(
        _awaiting_archive()
        .filter(archive_attempts__lt=MAX_ARCHIVE_ATTEMPTS)
        .filter(Q(archive_next_attempt_at__isnull=True) | Q(archive_next_attempt_at__lte=timezone.now()))
        .values_list("id", flat=True)
    )


def fail_exhausted_fetches() -> None:
    """Fail the builds whose last attempt has ended without storing the files, also when it never reported back."""
    exhausted = _awaiting_archive().filter(
        archive_attempts__gte=MAX_ARCHIVE_ATTEMPTS, archive_next_attempt_at__lte=timezone.now()
    )
    for build_id in exhausted.values_list("id", flat=True):
        _give_up(build_id)


def fetch_archive(build_id: UUID) -> None:
    """Download and store a completed build's archive.

    The build fails after the last failed attempt, or at once when the archive is too large or not a zip archive.
    """
    build = _awaiting_archive().filter(pk=build_id).first()
    if build is None:
        return
    attempt = build.archive_attempts + 1
    Build.objects.filter(pk=build_id).update(
        archive_attempts=F("archive_attempts") + 1, archive_next_attempt_at=timezone.now() + _time_to_next(attempt)
    )
    try:
        with archive_store.incoming_archive(build_id) as archive:
            providers.factory_contact().download_build_archive(
                BuildId(build_id), archive, settings.FACTORY_ARCHIVE_MAX_BYTES
            )
            contents = _contents(archive)
    except (FactoryError, zipfile.BadZipFile) as error:
        logger.warning(
            "Build archive fetch failed", build_id=str(build_id), attempt=attempt, error=redacted_repr(error)
        )
        if attempt >= MAX_ARCHIVE_ATTEMPTS or isinstance(error, _PERMANENT_ARCHIVE_ERRORS):
            _give_up(build_id)
        return
    Build.objects.filter(pk=build_id, status=BuildStatus.COMPLETED).update(
        archive_size=archive_store.archive_path(build_id).stat().st_size,
        run_instructions=build.run_instructions or contents.readme,
        has_site=contents.has_site,
    )
    builds_finished.labels(BuildStatus.COMPLETED).inc()
    logger.info("Build archive stored", build_id=str(build_id))


def _awaiting_archive() -> QuerySet[Build]:
    return Build.objects.filter(status=BuildStatus.COMPLETED, archive_size__isnull=True)


def _time_to_next(attempt: int) -> timedelta:
    """How long after its start the attempt numbered `attempt` (from 1) is followed by the next one."""
    if attempt < MAX_ARCHIVE_ATTEMPTS:
        return RETRY_DELAYS[attempt - 1]
    return ATTEMPT_TIME_LIMIT


def _give_up(build_id: UUID) -> None:
    failed = _awaiting_archive().filter(pk=build_id).update(status=BuildStatus.FAILED, error=FILES_UNAVAILABLE)
    if failed:
        builds_finished.labels(BuildStatus.FAILED).inc()
        logger.warning("Build failed because its archive could not be fetched", build_id=str(build_id))


@dataclass(frozen=True)
class _Contents:
    # the run instructions found in the archive, if any
    readme: str | None
    has_site: bool


def _contents(archive: IO[bytes]) -> _Contents:
    """What the facilitator reads from a downloaded archive before storing it.

    The run instructions are the archive's README.md, at its root or in its only top-level directory; None when
    there is none or it cannot be read, and the archive is still delivered then. Raises `BadZipFile` when the
    archive itself is invalid.
    """
    archive.flush()
    archive.seek(0)
    try:
        files = zipfile.ZipFile(archive)
    except (ValueError, EOFError, NotImplementedError) as error:
        # zipfile raises these for some malformed archives, e.g. an entry name flagged as UTF-8 that is not,
        # or a zip version it does not support
        raise zipfile.BadZipFile(f"The archive cannot be opened: {error}") from error
    with files:
        # an inconsistent central directory can place entries before the archive; reading them would fail
        # with an OSError that looks like a disk failure
        if any(entry.header_offset < 0 for entry in files.infolist()):
            raise zipfile.BadZipFile("An entry of the archive starts before the archive")
        return _Contents(readme=_run_instructions(files), has_site=has_site_index(files))


def has_site_index(files: zipfile.ZipFile) -> bool:
    return regular_member(files, SITE_INDEX) is not None


def regular_member(files: zipfile.ZipFile, name: str) -> zipfile.ZipInfo | None:
    """The archive's member of exactly this name when it is a regular file, not a directory or a link."""
    try:
        entry = files.getinfo(name)
    except KeyError:
        return None
    # the Unix file type, when the tool that made the archive recorded one
    file_type = stat.S_IFMT(entry.external_attr >> 16)
    if entry.is_dir() or (file_type and file_type != stat.S_IFREG):
        return None
    return entry


def _run_instructions(files: zipfile.ZipFile) -> str | None:
    readme = _find_readme(files.infolist())
    if readme is None:
        return None
    try:
        with files.open(readme) as content:
            text = content.read(RUN_INSTRUCTIONS_MAX_BYTES).decode("utf-8", errors="replace")
    except UNREADABLE_MEMBER_ERRORS:
        return None
    except OSError as error:
        if error.errno not in _UNREADABLE_MEMBER_ERRNOS:
            raise
        return None
    return redact_secrets(replace_disallowed_characters(text))


def _find_readme(entries: list[zipfile.ZipInfo]) -> zipfile.ZipInfo | None:
    files = [entry for entry in entries if not entry.is_dir()]
    top_level = {entry.filename.split("/", 1)[0] for entry in files}
    roots = [""]
    if len(top_level) == 1 and all("/" in entry.filename for entry in files):
        roots.append(f"{top_level.pop().lower()}/")
    candidates = {f"{root}{README_NAME}" for root in roots}
    return next((entry for entry in files if entry.filename.lower() in candidates), None)
