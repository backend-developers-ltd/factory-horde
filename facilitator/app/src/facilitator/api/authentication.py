from typing import Any

from django.contrib.auth.models import AnonymousUser
from rest_framework.authentication import BaseAuthentication, SessionAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.views import APIView

from facilitator.scores.reports import ReportingValidator, validator_for_token

REPORT_CREDENTIAL_HEADER = "Validator-Token"
UNKNOWN_VALIDATOR = "Unknown validator token."


class CsrfEnforcingSessionAuthentication(SessionAuthentication):
    """Session authentication that checks the CSRF token of anonymous visitors too.

    DRF checks CSRF only for logged-in users, but every visitor's project lives in their session cookie,
    so any cross-site request could act on it.
    """

    def authenticate(self, request: Request) -> tuple[Any, Any] | None:
        result = super().authenticate(request)
        if result is None:
            self.enforce_csrf(request)
        return result


class ValidatorTokenAuthentication(BaseAuthentication):
    """A validator's score report, sent with the token the facilitator's settings hold for it.

    The token travels in its own header because the proxy in front of the app drops `Authorization`.
    """

    def authenticate(self, request: Request) -> tuple[AnonymousUser, ReportingValidator] | None:
        token = request.headers.get(REPORT_CREDENTIAL_HEADER)
        if not token:
            return None
        validator = validator_for_token(token)
        if validator is None:
            raise AuthenticationFailed(UNKNOWN_VALIDATOR)
        return AnonymousUser(), validator

    def authenticate_header(self, request: Request) -> str:
        return REPORT_CREDENTIAL_HEADER


class IsReportingValidator(BasePermission):
    def has_permission(self, request: Request, view: APIView) -> bool:
        return isinstance(request.auth, ReportingValidator)
