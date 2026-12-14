"""The facilitator's boundary to the factory.

Application code depends on `FactoryContact`, obtained from `providers.factory_contact()`; only the
implementations know the runner protocol. Every method raises a `FactoryError` subclass on failure.
"""

from abc import ABC, abstractmethod
from typing import IO

from .values import (
    BuildCredentials,
    BuildId,
    BuildStatusReport,
    ConversationId,
    Factory,
    FactoryReadiness,
    FactoryReply,
    InterviewTurn,
)


class FactoryContact(ABC):
    @abstractmethod
    def next_interview_reply(self, conversation_id: ConversationId, turn: InterviewTurn) -> FactoryReply:
        """Run one interview turn and return the factory's question, proposal or refusal."""

    @abstractmethod
    def forget_conversation(self, conversation_id: ConversationId) -> None:
        """Let the factory drop the state it keeps for a conversation; an unknown conversation is not an error."""

    @abstractmethod
    def start_build(
        self, build_id: BuildId, specification: str, credentials: BuildCredentials, factory: Factory | None
    ) -> None:
        """Start building the specification on `factory`, or on the runner's default factory with None; repeating
        the call for the same build ID starts nothing new."""

    @abstractmethod
    def start_change(
        self,
        build_id: BuildId,
        base_id: BuildId,
        request: str,
        credentials: BuildCredentials,
        factory: Factory | None,
    ) -> None:
        """Start changing the project of the completed build `base_id` as the customer's request asks, as a new build
        on `factory`, or on the runner's default factory with None; repeating the call for the same build ID starts
        nothing new.

        Raises `FactoryNoChangesError` when the runner knows the factory cannot change projects.
        """

    @abstractmethod
    def prepare_factory(self, image: str) -> FactoryReadiness:
        """Ask the runner to get the factory image ready, and say where that stands."""

    @abstractmethod
    def get_build_status(self, build_id: BuildId) -> BuildStatusReport:
        """Raises `FactoryBuildNotFoundError` when the runner does not know the build."""

    @abstractmethod
    def download_build_archive(self, build_id: BuildId, destination: IO[bytes], max_bytes: int) -> None:
        """Write the zip archive of a completed build to `destination`.

        Raises `FactoryArchiveTooLargeError` when the archive is larger than `max_bytes`, and
        `FactoryOutcomeUnknownError` when the download takes longer than the contact allows; `destination`
        then holds a partial download.
        """
