"""The interview conversation as stored messages and as the factory sees it."""

from collections.abc import Iterable
from uuid import UUID

from django.db.models import Max, Prefetch, QuerySet

from facilitator.factory.values import (
    ConversationEntry,
    CustomerMessage,
    Factory,
    FactoryOption,
    FactoryProposal,
    FactoryQuestion,
    FactoryRefusal,
    FactoryReply,
    InterviewTurn,
    Money,
    OptionImage,
)

from .brief import Brief
from .models import InterviewStatus, Message, MessageKind, MessageOption, Project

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
    options: Iterable[FactoryOption] = (),
) -> Message:
    """Add a message at the end of the conversation; the caller must hold the project's row lock."""
    last_sequence = project.messages.aggregate(last=Max("sequence"))["last"] or 0
    message = Message.objects.create(
        project=project,
        sequence=last_sequence + 1,
        kind=kind,
        text=text,
        suggestions=list(suggestions),
        specification=specification,
        estimated_cost_amount=estimated_cost.amount if estimated_cost else None,
        estimated_cost_currency=estimated_cost.currency if estimated_cost else "",
    )
    MessageOption.objects.bulk_create(
        MessageOption(
            message=message,
            position=position,
            label=option.label,
            description=option.description or "",
            image_media_type=option.image.media_type if option.image else "",
            image=option.image.data if option.image else None,
        )
        for position, option in enumerate(options)
    )
    return message


def append_factory_reply(project: Project, reply: FactoryReply) -> Message:
    match reply:
        case FactoryQuestion(text=text, suggestions=suggestions, options=options):
            return append_message(project, MessageKind.QUESTION, text, suggestions=suggestions, options=options)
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


def options_without_pictures() -> Prefetch[str, QuerySet[MessageOption], str]:
    """Loads each message's options without their pictures, which only `option_picture` reads."""
    return Prefetch("options", queryset=MessageOption.objects.defer("image"))


def option_picture(project_id: UUID, option_id: int) -> OptionImage | None:
    """The picture of an option of one of the project's messages; None for an option without one or of another
    project."""
    option = MessageOption.objects.filter(pk=option_id, message__project_id=project_id).first()
    return option.picture() if option else None


def conversation_entry(message: Message) -> ConversationEntry:
    """A stored message as the factory receives it: its own messages come back as the replies they were, a
    question's options without their pictures. Takes a message loaded with `options_without_pictures`."""
    match message.kind:
        case MessageKind.QUESTION:
            return FactoryQuestion(
                text=message.text,
                suggestions=tuple(message.suggestions),
                options=tuple(
                    FactoryOption(label=option.label, description=option.description or None, image=None)
                    for option in message.options.all()
                ),
            )
        case MessageKind.PROPOSAL:
            return FactoryProposal(
                summary=message.text, specification=message.specification, estimated_cost=message.estimated_cost
            )
        case MessageKind.REFUSAL:
            return FactoryRefusal(text=message.text)
        case _:
            return CustomerMessage(text=message.text)
