"""The web client's API; every view delegates to a domain service and returns the resulting state."""

import io
from uuid import UUID

from csp.constants import NONE
from csp.decorators import csp
from django.http import (
    FileResponse,
    HttpRequest,
    HttpResponseBase,
    HttpResponseNotFound,
    HttpResponseRedirect,
    JsonResponse,
)
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_safe
from rest_framework import status
from rest_framework.exceptions import AuthenticationFailed, NotAuthenticated, NotFound
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import BaseThrottle
from rest_framework.views import APIView

from facilitator.builds import sites, starting
from facilitator.builds.downloads import archive_response
from facilitator.builds.models import Build
from facilitator.chain.selection import chain_overview
from facilitator.core import identifiers
from facilitator.core.identifiers import ShareToken
from facilitator.core.pages import notice_page
from facilitator.projects import conversation, editing, interview, lifecycle
from facilitator.projects.models import Project
from facilitator.projects.state import ProjectState
from facilitator.scores import reports
from facilitator.scores.dashboard import latest_scores
from facilitator.scores.reports import ReportingValidator

from .authentication import CsrfEnforcingSessionAuthentication, IsReportingValidator, ValidatorTokenAuthentication
from .catalog import visitor_catalog
from .serializers import (
    BuildRequestSerializer,
    BuildSerializer,
    CatalogSerializer,
    ChainSerializer,
    ChangeRequestSerializer,
    MessageInputSerializer,
    ProjectEditSerializer,
    ProjectSerializer,
    RoundReportSerializer,
    ScoresSerializer,
)
from .sessions import attach_project, detach_project, require_session_project_id, session_project_id
from .throttles import BriefEditThrottle, BuildStartThrottle, FactoryTurnThrottle, ProjectCreationThrottle

ARCHIVE_NOT_AVAILABLE = "The application files are not available."
UNKNOWN_SHARE_LINK = "No build has this link."
NO_CHAIN = "This facilitator follows no chain."
OTHER_VALIDATOR = "This token belongs to another validator."
NO_SUCH_PICTURE = "Your conversation has no such picture."
NO_SUCH_SITE = "Your project has no such site."
UNKNOWN_PRIVATE_LINK_PAGE = notice_page(
    "This link is not known", "No project has this private link. Check that you copied the whole link."
)
# An option's picture is untrusted bytes from a miner's image: it may be shown only as the picture it claims to be.
# Its policy lets it load nothing and run nothing even when opened on its own, and it never changes, so the
# visitor's browser may keep it.
OPTION_IMAGE_POLICY = {"default-src": [NONE], "frame-ancestors": [NONE], "sandbox": True}
OPTION_IMAGE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "private, max-age=31536000, immutable",
}


class PublicView(APIView):
    """A view open to anonymous visitors; unsafe methods need the CSRF token."""

    authentication_classes = [CsrfEnforcingSessionAuthentication]
    permission_classes = [AllowAny]
    throttle_classes: list[type[BaseThrottle]] = []


def project_response(request: Request, project_id: UUID, status_code: int = status.HTTP_200_OK) -> Response:
    project = Project.objects.get(pk=project_id)
    state = ProjectState.of(project)
    if state.latest_build is not None and project.private_token is None:
        # of two first requests at once only one may set it; the other reads it back
        Project.objects.filter(pk=project_id, private_token__isnull=True).update(
            private_token=identifiers.new_private_token()
        )
        project.refresh_from_db(fields=["private_token"])
    return Response(ProjectSerializer(state, context={"request": request, "state": state}).data, status=status_code)


@method_decorator(ensure_csrf_cookie, name="get")
class CatalogView(PublicView):
    def get(self, request: Request, version: str) -> Response:
        return Response(CatalogSerializer(visitor_catalog(staff=request.user.is_staff)).data)


class ChainView(PublicView):
    """The chain the facilitator follows and its factories, for anyone; not found when it follows none."""

    def get(self, request: Request, version: str) -> Response:
        overview = chain_overview()
        if overview is None:
            raise NotFound(NO_CHAIN)
        return Response(ChainSerializer(overview).data)


class ProjectView(PublicView):
    def get_throttles(self) -> list[BaseThrottle]:
        match self.request.method:
            case "PATCH":
                return [ProjectCreationThrottle(), BriefEditThrottle()]
            case "DELETE":
                return [BriefEditThrottle()]
            case _:
                return []

    def get(self, request: Request, version: str) -> HttpResponseBase:
        project_id = session_project_id(request)
        if project_id is None:
            # DRF renders no data as an empty body, while the web client reads the JSON value `null`
            return JsonResponse(None, safe=False)
        return project_response(request, project_id)

    def patch(self, request: Request, version: str) -> Response:
        serializer = ProjectEditSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        project_id = session_project_id(request)
        if project_id is None:
            project_id = editing.create_project(serializer.edit())
            attach_project(request, project_id)
        else:
            editing.edit_project(project_id, serializer.edit())
        return project_response(request, project_id)

    def delete(self, request: Request, version: str) -> Response:
        """Start over: forget the session's project, deleting it unless it has builds."""
        project_id = session_project_id(request)
        if project_id is not None:
            lifecycle.discard_project(project_id)
        detach_project(request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class InterviewView(PublicView):
    def get_throttles(self) -> list[BaseThrottle]:
        """Only a request that asks the factory for a reply counts; reopening the interview step does not."""
        project_id = session_project_id(self.request)
        if project_id is not None and interview.requests_turn(project_id):
            return [FactoryTurnThrottle()]
        return []

    def post(self, request: Request, version: str) -> Response:
        project_id = require_session_project_id(request)
        interview.submit_brief(project_id)
        return project_response(request, project_id)


class InterviewMessagesView(PublicView):
    throttle_classes = [FactoryTurnThrottle]

    def post(self, request: Request, version: str) -> Response:
        project_id = require_session_project_id(request)
        serializer = MessageInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        interview.send_answer(project_id, serializer.validated_data["text"])
        return project_response(request, project_id)


class InterviewFinishView(PublicView):
    throttle_classes = [FactoryTurnThrottle]

    def post(self, request: Request, version: str) -> Response:
        project_id = require_session_project_id(request)
        interview.finish(project_id)
        return project_response(request, project_id)


class InterviewRetryView(PublicView):
    throttle_classes = [FactoryTurnThrottle]

    def post(self, request: Request, version: str) -> Response:
        project_id = require_session_project_id(request)
        interview.retry(project_id)
        return project_response(request, project_id)


class InterviewOptionImageView(PublicView):
    """The picture of an option in the session's own conversation, with exactly its stored media type."""

    @method_decorator(csp(OPTION_IMAGE_POLICY))
    def get(self, request: Request, version: str, option_id: int) -> HttpResponseBase:
        picture = conversation.option_picture(require_session_project_id(request), option_id)
        if picture is None:
            raise NotFound(NO_SUCH_PICTURE)
        # Streamed, so that ConditionalGetMiddleware gives it no ETag: it would answer a revalidation with a new 304
        # response, which loses the policy set here and gets the site-wide one, and browsers keep the headers of a
        # 304 for the cached picture.
        response = FileResponse(io.BytesIO(picture.data), content_type=picture.media_type)
        for header, value in OPTION_IMAGE_HEADERS.items():
            response[header] = value
        return response


class ProjectBuildView(PublicView):
    throttle_classes = [BuildStartThrottle]

    def post(self, request: Request, version: str) -> Response:
        project_id = require_session_project_id(request)
        serializer = BuildRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        starting.start_build(
            project_id,
            serializer.validated_data["payment_method"],
            serializer.api_key_value(),
            staff=request.user.is_staff,
        )
        return project_response(request, project_id, status.HTTP_201_CREATED)


class ProjectChangesView(PublicView):
    """The owner asks the factory to change the project's current version, which makes a new version."""

    throttle_classes = [BuildStartThrottle]

    def post(self, request: Request, version: str) -> Response:
        project_id = require_session_project_id(request)
        serializer = ChangeRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        starting.start_change(
            project_id,
            serializer.validated_data["text"],
            ShareToken(serializer.validated_data["base"]),
            serializer.validated_data["payment_method"],
            serializer.api_key_value(),
            staff=request.user.is_staff,
        )
        return project_response(request, project_id, status.HTTP_201_CREATED)


class ProjectBuildSiteView(PublicView):
    """Sends the owner of a build with a site to a new temporary address of it."""

    def get(self, request: Request, version: str, build_id: UUID) -> HttpResponseBase:
        address = sites.owner_site_address(require_session_project_id(request), build_id)
        if address is None:
            raise NotFound(NO_SUCH_SITE)
        return HttpResponseRedirect(address)


def shared_build(share_token: ShareToken) -> Build:
    build = Build.objects.filter(share_token=share_token).first()
    if build is None:
        raise NotFound(UNKNOWN_SHARE_LINK)
    return build


class SharedBuildView(PublicView):
    """A build's page for anyone holding its share link; it never shows the interview."""

    def get(self, request: Request, version: str, share_token: str) -> Response:
        return Response(BuildSerializer(shared_build(ShareToken(share_token)), context={"request": request}).data)


class SharedBuildArchiveView(PublicView):
    def get(self, request: Request, version: str, share_token: str) -> HttpResponseBase:
        build = shared_build(ShareToken(share_token))
        if not build.has_archive:
            raise NotFound(ARCHIVE_NOT_AVAILABLE)
        return archive_response(build)


class ScoresView(PublicView):
    """The subnet dashboard: the configured validator's latest round and the scores of earlier ones."""

    def get(self, request: Request, version: str) -> Response:
        return Response(ScoresSerializer(latest_scores()).data)


class ScoreReportView(APIView):
    """A validator reports one completed round (`spec/score-report.md`)."""

    authentication_classes = [ValidatorTokenAuthentication]
    permission_classes = [IsReportingValidator]
    throttle_classes: list[type[BaseThrottle]] = []

    def post(self, request: Request, version: str) -> Response:
        validator = request.auth
        if not isinstance(validator, ReportingValidator):
            raise NotAuthenticated()
        serializer = RoundReportSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        report = serializer.report()
        if report.validator_hotkey != validator.hotkey:
            raise AuthenticationFailed(OTHER_VALIDATOR)
        created = reports.record_report(report)
        return Response(status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


@require_safe
def private_link(request: HttpRequest, token: str) -> HttpResponseBase:
    """`/p/<token>`: makes this browser's session the owner of the project with this private link."""
    project_id = Project.objects.filter(private_token=token).values_list("id", flat=True).first()
    response: HttpResponseBase = HttpResponseNotFound(UNKNOWN_PRIVATE_LINK_PAGE)
    if project_id is not None:
        attach_project(request, project_id)
        response = HttpResponseRedirect("/try")
    response["Cache-Control"] = "no-store"
    return response
