"""Failures of factory requests, classified by what the caller may assume about the factory's state."""


class FactoryError(Exception):
    pass


class FactoryRejectedError(FactoryError):
    """The runner refused the request (HTTP 4xx), so it took no effect.

    The message is the runner's own explanation and may be shown to the user after redaction.
    """


class FactoryNoInterviewError(FactoryRejectedError):
    """The runner's factory image has no interview command, so it cannot hold interviews at all."""


class FactoryNoChangesError(FactoryRejectedError):
    """The factory image has no change command, so it cannot change an existing project."""


class FactoryConversationBusyError(FactoryRejectedError):
    """A turn of the conversation is still running, and the runner accepts nothing else for it until it ends."""


class FactoryUnreachableError(FactoryError):
    """No connection to the runner could be established, so the request never arrived."""


class FactoryOutcomeUnknownError(FactoryError):
    """The request may or may not have taken effect: a timeout after sending, a 5xx or a broken connection."""


class FactoryTurnFailedError(FactoryError):
    """The runner ran the interview turn and it failed; the message is the runner's reason.

    The runner keeps the conversation's state as it was before the turn, so the same turn may be sent again.
    """


class FactoryReplyError(FactoryError):
    """The runner answered with something that does not follow the protocol."""


class FactoryArchiveTooLargeError(FactoryReplyError):
    """The build archive is larger than the facilitator accepts; the same archive never fits."""


class FactoryBuildNotFoundError(FactoryError):
    """The runner has no build with the requested ID."""
