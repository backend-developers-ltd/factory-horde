"""The interview conversation as stored messages and as the factory sees it."""

from collections.abc import Iterable

from django.db.models import Max

from facilitator.factory.values import (
    ConversationEntry,
    CustomerMessage,
    Factory,
    FactoryProposal,
    FactoryQuestion,
    FactoryRefusal,
    FactoryReply,
    InterviewTurn,
    Money,
)

from .brief import Brief
from .models import InterviewStatus, Message, MessageKind, Project

STATUS_AFTER_REPLY = {
    FactoryQuestion: InterviewStatus.QUESTION,
    FactoryProposal: InterviewStatus.PROPOSAL,
    FactoryRefusal: InterviewStatus.CLOSED,
}


def append_message(
    project: Project,
    kind: MessageKind,
    text: str,
    *,
    suggestions: Iterable[str] = (),
    specification: str = "",
    estimated_cost: Money | None = None,
) -> Message:
    """Add a message at the end of the conversation; the caller must hold the project's row lock."""
    last_sequence = project.messages.aggregate(last=Max("sequence"))["last"] or 0
    return Message.objects.create(
        project=project,
        sequence=last_sequence + 1,
        kind=kind,
        text=text,
        suggestions=list(suggestions),
        specification=specification,
        estimated_cost_amount=estimated_cost.amount if estimated_cost else None,
        estimated_cost_currency=estimated_cost.currency if estimated_cost else "",
    )


def append_factory_reply(project: Project, reply: FactoryReply) -> Message:
    match reply:
        case FactoryQuestion(text=text, suggestions=suggestions):
            return append_message(project, MessageKind.QUESTION, text, suggestions=suggestions)
        case FactoryProposal(summary=summary, specification=specification, estimated_cost=cost):
            return append_message(
                project, MessageKind.PROPOSAL, summary, specification=specification, estimated_cost=cost
            )
        case FactoryRefusal(text=text):
            return append_message(project, MessageKind.REFUSAL, text)


def interview_turn(project: Project, messages: Iterable[Message], factory: Factory | None) -> InterviewTurn:
    """The pending turn as `factory` receives it: the current brief choices and the whole conversation."""
    choices = Brief.of(project).choices()
    return InterviewTurn(
        experience_level=choices.experience_level,
        app_type=choices.app_type,
        finish=project.pending_turn_finish,
        conversation=tuple(conversation_entry(message) for message in messages),
        factory=factory,
    )


def conversation_entry(message: Message) -> ConversationEntry:
    """A stored message as the factory receives it: its own messages come back as the replies they were."""
    match message.kind:
        case MessageKind.QUESTION:
            return FactoryQuestion(text=message.text, suggestions=tuple(message.suggestions))
        case MessageKind.PROPOSAL:
            return FactoryProposal(
                summary=message.text, specification=message.specification, estimated_cost=message.estimated_cost
            )
        case MessageKind.REFUSAL:
            return FactoryRefusal(text=message.text)
        case _:
            return CustomerMessage(text=message.text)
