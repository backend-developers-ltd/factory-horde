"""The built website of a completed build, served from its stored archive at `/site/<ticket>/`.

The ticket is the build's signed ID and works for an hour, so the site's files load without a cookie. The site is
a miner's code on our domain: every answer sandboxes it without `allow-same-origin`, so its scripts cannot reach
the visitor's session, the API or the admin.
"""

import mimetypes
import zipfile
from uuid import UUID

from django.core import signing
from django.http import FileResponse, HttpRequest, HttpResponseBase, HttpResponseNotFound
from django.urls import reverse
from django.views.decorators.http import require_safe

from facilitator.core.pages import notice_page

from . import archive_store
from .models import Build, BuildStatus

ADDRESS_MAX_AGE = 3600
INDEX = "index.html"
TICKET_SALT = "facilitator.builds.sites"
SITE_HEADERS = {
    "Content-Security-Policy": (
        "sandbox allow-scripts allow-forms allow-popups; default-src 'self' data: blob: 'unsafe-inline'; "
        "form-action 'none'; base-uri 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    # a sandboxed page has an origin of its own, so its fonts, modules and `fetch` are cross-origin requests
    "Access-Control-Allow-Origin": "*",
}
FILE_CACHE = "private, max-age=3600, immutable"
NOT_FOUND_PAGE = notice_page(
    "This address has run out",
    "Addresses of built sites work for an hour. Open the site again from your build page.",
)


def has_site(build: Build) -> bool:
    if build.status != BuildStatus.COMPLETED or not build.has_archive:
        return False
    try:
        with zipfile.ZipFile(archive_store.archive_path(build.id)) as files:
            return INDEX in files.namelist()
    except OSError, zipfile.BadZipFile:
        return False


def owner_site_address(project_id: UUID, build_id: UUID) -> str | None:
    """A new address of the site of the project's build; None when it has none."""
    build = Build.objects.filter(pk=build_id, project_id=project_id).first()
    if build is None or not has_site(build):
        return None
    ticket = signing.TimestampSigner(salt=TICKET_SALT).sign(str(build.id))
    return reverse("site", kwargs={"ticket": ticket, "path": ""})


@require_safe
def site_file(request: HttpRequest, ticket: str, path: str) -> HttpResponseBase:
    response = _site_file(ticket, path + INDEX if not path or path.endswith("/") else path)
    for header, value in SITE_HEADERS.items():
        response[header] = value
    response.setdefault("Cache-Control", "no-store")
    return response


def _site_file(ticket: str, name: str) -> HttpResponseBase:
    try:
        build_id = UUID(signing.TimestampSigner(salt=TICKET_SALT).unsign(ticket, max_age=ADDRESS_MAX_AGE))
    except signing.BadSignature:
        return HttpResponseNotFound(NOT_FOUND_PAGE)
    build = Build.objects.filter(pk=build_id).first()
    if build is None or not has_site(build):
        return HttpResponseNotFound(NOT_FOUND_PAGE)
    with zipfile.ZipFile(archive_store.archive_path(build.id)) as files:
        try:
            # streamed from the archive; the member keeps the archive's file open until the response closes it
            member = files.open(name)
        except KeyError:
            return HttpResponseNotFound(NOT_FOUND_PAGE)
    media_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
    # a FileResponse streams, so it gets no ETag and no 304, which would lose the site's policy
    response = FileResponse(member, content_type=media_type)
    response["Cache-Control"] = "no-store" if media_type == "text/html" else FILE_CACHE
    return response
