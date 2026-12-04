"""Responses that deliver a build's archive to the browser."""

from django.conf import settings
from django.http import FileResponse, HttpResponse, HttpResponseBase
from django.utils.http import content_disposition_header

from . import archive_store
from .models import Build

ARCHIVE_CONTENT_TYPE = "application/zip"


def archive_response(build: Build) -> HttpResponseBase:
    """With `BUILD_ARCHIVE_ACCEL_REDIRECT_PREFIX` set, nginx sends the file; otherwise Django streams it."""
    prefix = settings.BUILD_ARCHIVE_ACCEL_REDIRECT_PREFIX
    if not prefix:
        return FileResponse(
            archive_store.archive_path(build.id).open("rb"),
            as_attachment=True,
            filename=build.archive_filename,
            content_type=ARCHIVE_CONTENT_TYPE,
        )
    response = HttpResponse(content_type=ARCHIVE_CONTENT_TYPE)
    response["X-Accel-Redirect"] = f"{prefix}{archive_store.file_name(build.id)}"
    response["Content-Disposition"] = content_disposition_header(as_attachment=True, filename=build.archive_filename)
    # the body is empty until nginx fills it, so an ETag computed from it would be wrong
    response["Cache-Control"] = "no-store"
    return response
