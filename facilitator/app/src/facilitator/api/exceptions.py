"""Translation of domain errors into API responses: `{"field": ["message"]}` or `{"detail": "message"}`."""

from typing import Any

from rest_framework import status
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

from facilitator.core.errors import (
    ConflictError,
    InvalidInputError,
    ServiceBusyError,
    UpstreamFailureError,
    UserFacingError,
)


class Conflict(APIException):
    status_code = status.HTTP_409_CONFLICT


class ServiceBusy(APIException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE


class BadGateway(APIException):
    status_code = status.HTTP_502_BAD_GATEWAY


_STATUS_ERRORS: dict[type[UserFacingError], type[APIException]] = {
    ConflictError: Conflict,
    ServiceBusyError: ServiceBusy,
    UpstreamFailureError: BadGateway,
}


def exception_handler(exc: Exception, context: dict[str, Any]) -> Response | None:
    """DRF's handler, extended with the domain errors of `core/errors.py`.

    `InvalidInputError` → 400 with a message per field, `ConflictError` → 409, `ServiceBusyError` → 503 and
    `UpstreamFailureError` → 502, each with `{"detail": message}`.
    """
    return drf_exception_handler(_as_api_exception(exc), context)


def _as_api_exception(exc: Exception) -> Exception:
    if isinstance(exc, InvalidInputError):
        return ValidationError({field: [message] for field, message in exc.messages.items()})
    if isinstance(exc, UserFacingError):
        return _STATUS_ERRORS[type(exc)](exc.message)
    return exc
