"""The owner's private link `/p/<token>`, outside the API: it makes this browser's session the project's owner.

The session then holds the project exactly as the wizard's own session does, and whatever project it held before
is no longer attached to it. The link is a secret, so no answer of it may be kept by a cache.
"""

from django.http import HttpRequest, HttpResponse, HttpResponseNotFound, HttpResponseRedirect
from django.views.decorators.http import require_safe

from facilitator.core.identifiers import PrivateToken
from facilitator.core.pages import notice_page
from facilitator.projects import private_links

from .sessions import attach_project

WIZARD_PATH = "/try"
NO_STORE = "no-store"
UNKNOWN_LINK_PAGE = notice_page(
    "This link is not known",
    "No project has this private link. Check that you copied the whole link from your build page.",
)


@require_safe
def private_link(request: HttpRequest, token: str) -> HttpResponse:
    project_id = private_links.project_of(PrivateToken(token))
    response: HttpResponse
    if project_id is None:
        response = HttpResponseNotFound(UNKNOWN_LINK_PAGE)
    else:
        attach_project(request, project_id)
        response = HttpResponseRedirect(WIZARD_PATH)
    response["Cache-Control"] = NO_STORE
    return response
