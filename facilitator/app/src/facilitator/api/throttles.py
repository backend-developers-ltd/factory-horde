"""Per-client limits on the actions that create work or spend factory capacity.

Rates are the `DEFAULT_THROTTLE_RATES` of the scopes below; reads are not limited so that clients can poll.
"""

from rest_framework.request import Request
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.views import APIView

from .sessions import session_project_id


class _ClientThrottle(SimpleRateThrottle):
    """Counts requests per client IP address within the throttle's scope."""

    def get_cache_key(self, request: Request, view: APIView) -> str | None:
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


class BriefEditThrottle(_ClientThrottle):
    scope = "brief"


class FactoryTurnThrottle(_ClientThrottle):
    scope = "factory_turns"


class BuildStartThrottle(_ClientThrottle):
    scope = "build_start"


class ProjectCreationThrottle(_ClientThrottle):
    """Applies only to requests that create a project, i.e. those from sessions without one."""

    scope = "project_create"

    def get_cache_key(self, request: Request, view: APIView) -> str | None:
        if session_project_id(request) is not None:
            return None
        return super().get_cache_key(request, view)
