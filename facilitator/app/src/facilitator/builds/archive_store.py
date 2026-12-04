"""Private storage of build archives in `BUILD_ARCHIVE_ROOT`.

The directory is outside `MEDIA_ROOT` because nginx serves media publicly; archives are reachable only
through the download view. Each archive is stored as `<build ID>.zip`; a download in progress is written
to a temporary `*.part` file first. Stored archives are readable by every user: in production nginx sends
them, and it runs as another user than the app.
"""

import contextlib
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import IO
from uuid import UUID

import structlog
from django.conf import settings
from django.utils import timezone

logger = structlog.get_logger(__name__)

PARTIAL_SUFFIX = ".part"
ARCHIVE_MODE = 0o644


def file_name(build_id: UUID) -> str:
    return f"{build_id}.zip"


def archive_path(build_id: UUID) -> Path:
    return settings.BUILD_ARCHIVE_ROOT / file_name(build_id)


@contextmanager
def incoming_archive(build_id: UUID) -> Iterator[IO[bytes]]:
    """A temporary file that becomes the build's archive when the block finishes without an error."""
    settings.BUILD_ARCHIVE_ROOT.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=settings.BUILD_ARCHIVE_ROOT, suffix=PARTIAL_SUFFIX, delete=False) as handle:
        try:
            yield handle
        except BaseException:
            handle.close()
            os.unlink(handle.name)
            raise
    os.chmod(handle.name, ARCHIVE_MODE)
    os.replace(handle.name, archive_path(build_id))


def remove_abandoned_downloads(older_than: timedelta) -> None:
    """Delete the temporary files of downloads killed before they could clean up after themselves.

    `older_than` must exceed the longest a download may run, so that no running download loses its file.
    """
    cutoff = (timezone.now() - older_than).timestamp()
    for path in settings.BUILD_ARCHIVE_ROOT.glob(f"*{PARTIAL_SUFFIX}"):
        # a download that finishes meanwhile renames its file away
        with contextlib.suppress(FileNotFoundError):
            if path.stat().st_mtime < cutoff:
                path.unlink()
                logger.info("Abandoned partial build archive deleted", file=path.name)
