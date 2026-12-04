from typing import Any

from rest_framework.authentication import SessionAuthentication
from rest_framework.request import Request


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
