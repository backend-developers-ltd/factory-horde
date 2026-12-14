"""The built website of a completed build, served from its stored archive to the build's owner only.

A build has a site when its archive holds a regular file `index.html` at its root. Its owner gets a temporary
address of it: `/site/<ticket>/`, where the ticket is the build's ID signed with the time it was handed out,
good for `SITE_ADDRESS_MAX_AGE`. The proof is in the address, so the site's files load without a cookie.
"""

import zipfile
from dataclasses import dataclass
from uuid import UUID

import structlog
from django.conf import settings
from django.core import signing
from django.urls import reverse

from facilitator.core.redaction import redacted_repr

from . import archive_store
from .archives import SITE_INDEX, UNREADABLE_MEMBER_ERRORS, has_site_index, regular_member
from .models import Build, BuildStatus

logger = structlog.get_logger(__name__)

_TICKET_SALT = "facilitator.builds.sites"
# an archive or a member that cannot be read, or a stored archive that is gone
_UNREADABLE_ARCHIVE_ERRORS = (zipfile.BadZipFile, OSError, *UNREADABLE_MEMBER_ERRORS)


class SiteAddressExpiredError(Exception):
    """The address was handed out longer than `SITE_ADDRESS_MAX_AGE` ago."""


class UnknownSiteAddressError(Exception):
    """The address was not handed out by this facilitator, or its build no longer has a site."""


@dataclass(frozen=True)
class SiteFile:
    # the member's name in the archive
    name: str
    data: bytes


def has_site(build: Build) -> bool:
    """Whether the build's stored archive holds a site; decided on first need for archives stored before."""
    if not build.has_archive:
        return False
    if build.has_site is None:
        build.has_site = _archive_has_site(build.id)
        Build.objects.filter(pk=build.id).update(has_site=build.has_site)
    return build.has_site


def owner_site_address(project_id: UUID, build_id: UUID) -> str | None:
    """A new temporary address of the site of the project's build; None when the project has no such site."""
    build = Build.objects.filter(pk=build_id, project_id=project_id, status=BuildStatus.COMPLETED).first()
    if build is None or not has_site(build):
        return None
    ticket = signing.TimestampSigner(salt=_TICKET_SALT).sign(str(build.id))
    return reverse("site", kwargs={"ticket": ticket, "path": ""})


def site_build(ticket: str) -> Build:
    """The build whose site the ticket opens.

    Raises `SiteAddressExpiredError` or `UnknownSiteAddressError` when it opens none.
    """
    signer = signing.TimestampSigner(salt=_TICKET_SALT)
    try:
        value = signer.unsign(ticket, max_age=settings.SITE_ADDRESS_MAX_AGE)
    except signing.SignatureExpired as error:
        raise SiteAddressExpiredError() from error
    except signing.BadSignature as error:
        raise UnknownSiteAddressError() from error
    build = Build.objects.filter(pk=UUID(value), status=BuildStatus.COMPLETED).first()
    if build is None or not has_site(build):
        raise UnknownSiteAddressError()
    return build


def site_file(build: Build, path: str) -> SiteFile | None:
    """The file of the build's site at `path`, relative to the site's root; None when there is none to serve.

    A path ending in `/` (or empty) means that folder's `index.html`. Paths are matched only against the names
    in the archive, and only regular files up to `SITE_FILE_MAX_BYTES` are served.
    """
    name = _member_name(path)
    if name is None:
        return None
    limit = settings.SITE_FILE_MAX_BYTES
    try:
        with zipfile.ZipFile(archive_store.archive_path(build.id)) as files:
            entry = regular_member(files, name)
            if entry is None or entry.file_size > limit:
                return None
            with files.open(entry) as content:
                # an archive may understate a member's size; never read more than the limit
                data = content.read(limit + 1)
    except _UNREADABLE_ARCHIVE_ERRORS as error:
        logger.warning("Site file cannot be read", build_id=str(build.id), file=name, error=redacted_repr(error))
        return None
    if len(data) > limit:
        return None
    return SiteFile(name=name, data=data)


def _archive_has_site(build_id: UUID) -> bool:
    try:
        with zipfile.ZipFile(archive_store.archive_path(build_id)) as files:
            return has_site_index(files)
    except _UNREADABLE_ARCHIVE_ERRORS as error:
        logger.warning("Stored build archive cannot be read", build_id=str(build_id), error=redacted_repr(error))
        return False


def _member_name(path: str) -> str | None:
    if path == "" or path.endswith("/"):
        path += SITE_INDEX
    if "\\" in path or "\x00" in path or any(segment in ("", ".", "..") for segment in path.split("/")):
        return None
    return path
