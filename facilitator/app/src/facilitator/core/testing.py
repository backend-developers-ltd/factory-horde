"""Test support shared by the test suites of all apps."""

from typing import Any

from django.test import TestCase
from rest_framework.test import APIClient


class SessionApiClient(APIClient):
    """A browser-like API client.

    It enforces CSRF, sends the CSRF token it was given and runs the `transaction.on_commit` callbacks of
    each request, as a committed request does in production.
    """

    def __init__(self, **defaults: Any) -> None:
        super().__init__(enforce_csrf_checks=True, **defaults)

    def fetch_csrf_token(self) -> None:
        self.get("/api/v0/catalog/")
        self.credentials(HTTP_X_CSRFTOKEN=self.cookies["csrftoken"].value)

    def request(self, **kwargs: Any) -> Any:
        with TestCase.captureOnCommitCallbacks(execute=True):
            return super().request(**kwargs)
