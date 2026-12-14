"""The built website at its temporary address `/site/<ticket>/<path>`, outside the API.

The site is a miner's code running on the facilitator's domain. Every response from here carries a policy that
sandboxes the page without `allow-same-origin`, so its scripts cannot reach the visitor's session, the API or the
admin, and lets it load only from itself. The policy is set here rather than by the CSP middleware, which
replaces nothing it finds already set, so it is on every response: a file, a redirect, a 404 or a 405.
"""

import io
from collections.abc import Callable
from functools import wraps
from pathlib import PurePosixPath

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.http import (
    FileResponse,
    HttpRequest,
    HttpResponse,
    HttpResponseBase,
    HttpResponseNotAllowed,
    HttpResponseNotFound,
    HttpResponseRedirect,
)
from django.views.decorators.csrf import csrf_exempt

from facilitator.core.pages import notice_page

from . import sites
from .models import Build

SITE_POLICY = (
    "sandbox allow-scripts allow-forms allow-popups; default-src 'self' data: blob: 'unsafe-inline'; "
    "form-action 'none'; base-uri 'self'; frame-ancestors 'none'"
)
SITE_HEADERS = {
    "Content-Security-Policy": SITE_POLICY,
    "X-Content-Type-Options": "nosniff",
    # a sandboxed page has an origin of its own, so its fonts, modules and `fetch` are cross-origin requests
    # without credentials
    "Access-Control-Allow-Origin": "*",
}
# the files of one address never change; documents and our own pages are fetched again every time
FILE_CACHE = "private, max-age=3600, immutable"
NO_STORE = "no-store"
OCTET_STREAM = "application/octet-stream"
_TEXT = "; charset=utf-8"
MEDIA_TYPES = {
    "html": f"text/html{_TEXT}",
    "css": f"text/css{_TEXT}",
    "js": f"text/javascript{_TEXT}",
    "mjs": f"text/javascript{_TEXT}",
    "json": f"application/json{_TEXT}",
    "map": f"application/json{_TEXT}",
    "webmanifest": f"application/manifest+json{_TEXT}",
    "svg": f"image/svg+xml{_TEXT}",
    "txt": f"text/plain{_TEXT}",
    "xml": f"application/xml{_TEXT}",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "avif": "image/avif",
    "ico": "image/x-icon",
    "woff": "font/woff",
    "woff2": "font/woff2",
    "ttf": "font/ttf",
    "otf": "font/otf",
    "mp4": "video/mp4",
    "webm": "video/webm",
    "pdf": "application/pdf",
}
RAN_OUT_PAGE = notice_page(
    "This address has run out",
    "Addresses of built sites work for an hour. Open the site again from your build page.",
)
NOT_FOUND = "This site has no such file.\n"

type _SiteView = Callable[[HttpRequest, Build, str], HttpResponseBase]


def _site_view(view: _SiteView) -> Callable[[HttpRequest, str, str], HttpResponseBase]:
    """A view of the site at the ticket's address, answering GET and HEAD with the site's headers."""

    @csrf_exempt
    @wraps(view)
    def wrapped(request: HttpRequest, ticket: str, path: str = "") -> HttpResponseBase:
        _keep_session_out(request)
        response: HttpResponseBase
        if request.method not in ("GET", "HEAD"):
            response = HttpResponseNotAllowed(["GET", "HEAD"])
        else:
            try:
                build = sites.site_build(ticket)
            except sites.SiteAddressExpiredError:
                response = HttpResponse(RAN_OUT_PAGE, status=410)
            except sites.UnknownSiteAddressError:
                response = HttpResponseNotFound(RAN_OUT_PAGE)
            else:
                response = view(request, build, path)
        for header, value in SITE_HEADERS.items():
            response[header] = value
        response.setdefault("Cache-Control", NO_STORE)
        return response

    return wrapped


@_site_view
def site_root(request: HttpRequest, build: Build, path: str) -> HttpResponseBase:
    """`/site/<ticket>`: relative links of the site need the trailing slash."""
    return HttpResponseRedirect(f"{request.path}/")


@_site_view
def site_file(request: HttpRequest, build: Build, path: str) -> HttpResponseBase:
    file = sites.site_file(build, path)
    if file is None:
        return HttpResponseNotFound(NOT_FOUND, content_type=f"text/plain{_TEXT}")
    media_type = MEDIA_TYPES.get(PurePosixPath(file.name).suffix.removeprefix(".").lower(), OCTET_STREAM)
    # Streamed, so that ConditionalGetMiddleware gives it no ETag: it would answer a revalidation with a new 304
    # response, which loses the site's policy and gets the site-wide one.
    response = FileResponse(io.BytesIO(file.data), content_type=media_type)
    response["Cache-Control"] = NO_STORE if media_type.startswith("text/html") else FILE_CACHE
    return response


def _keep_session_out(request: HttpRequest) -> None:
    """Make sure that nothing reads the session for this request, so that no middleware saves or deletes it.

    The site never needs the visitor; leaving their session cookie out also keeps a stale one from being deleted.
    """
    request.COOKIES.pop(settings.SESSION_COOKIE_NAME, None)
    request.user = AnonymousUser()
