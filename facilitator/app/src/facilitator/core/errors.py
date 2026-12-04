"""Domain errors whose messages are shown to the user as they are.

The API layer maps each kind to an HTTP status; domain code raises them without knowing about HTTP.
"""


class UserFacingError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class InvalidInputError(UserFacingError):
    """Values the user entered are missing or not acceptable; maps each field to its message."""

    def __init__(self, messages: dict[str, str]) -> None:
        super().__init__(" ".join(messages.values()))
        self.messages = messages


class ConflictError(UserFacingError):
    """The action is not possible in the current state of the user's project."""


class ServiceBusyError(UserFacingError):
    """The facilitator is temporarily at capacity; the same request may succeed later."""


class UpstreamFailureError(UserFacingError):
    """The factory did not accept the request; nothing changed and the user can retry."""
