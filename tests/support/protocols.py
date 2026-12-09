"""Every provider protocol, and a static check of an object against them."""

from typing import Protocol

from scorch.providers.base import ChatProvider
from scorch.providers.capabilities import (
    OPTIONAL_PROTOCOLS,
    ExclusionResolver,
    FileDeleter,
    FileLister,
    FileShareRemover,
    InclusionMatcher,
    LiteralResolver,
    MessageDeleter,
    MessageLister,
    MessageRedactor,
    ParticipantNamer,
    ReactionDeleter,
    ReactionLister,
    ScheduledMessageDeleter,
    ScheduledMessageLister,
)

# The core contract, and every read's and change's protocol.
PROTOCOLS: tuple[type, ...] = (ChatProvider, *OPTIONAL_PROTOCOLS)


def typed_as_protocols(
    *,
    chat: ChatProvider,
    message_lister: MessageLister | None = None,
    deleter: MessageDeleter | None = None,
    redactor: MessageRedactor | None = None,
    scheduled_lister: ScheduledMessageLister | None = None,
    scheduled_deleter: ScheduledMessageDeleter | None = None,
    file_lister: FileLister | None = None,
    file_deleter: FileDeleter | None = None,
    share_remover: FileShareRemover | None = None,
    reaction_lister: ReactionLister | None = None,
    reaction_deleter: ReactionDeleter | None = None,
    resolver: LiteralResolver | None = None,
    exclusions: ExclusionResolver | None = None,
    participant_namer: ParticipantNamer | None = None,
    inclusion_matcher: InclusionMatcher | None = None,
) -> tuple[object, ...]:
    """The arguments given, each as the protocol its parameter names.

    ``ty check`` holds every argument to its protocol's annotated signatures,
    which ``conforms`` does not compare at runtime.
    """
    views = (
        chat,
        message_lister,
        deleter,
        redactor,
        scheduled_lister,
        scheduled_deleter,
        file_lister,
        file_deleter,
        share_remover,
        reaction_lister,
        reaction_deleter,
        resolver,
        exclusions,
        participant_namer,
        inclusion_matcher,
    )
    return tuple(view for view in views if view is not None)


class EveryProtocol(
    ChatProvider,
    ExclusionResolver,
    FileDeleter,
    FileLister,
    FileShareRemover,
    InclusionMatcher,
    LiteralResolver,
    MessageDeleter,
    MessageLister,
    MessageRedactor,
    ParticipantNamer,
    ReactionDeleter,
    ReactionLister,
    Protocol,
):
    """A provider that implements every protocol but the scheduled messages',
    as the built-in ones do; the optional ones by name, as ``PROTOCOLS``
    lists them only at runtime."""


class Scheduling(ScheduledMessageLister, ScheduledMessageDeleter, Protocol):
    """A provider that lists and deletes scheduled messages too."""


SCHEDULING: tuple[type, ...] = (ScheduledMessageLister, ScheduledMessageDeleter)


def typed_as_scheduling(provider: Scheduling) -> tuple[object, ...]:
    """``provider`` as each scheduled messages' protocol, which ``ty check``
    holds it to; one view per protocol."""
    lister: ScheduledMessageLister = provider
    deleter: ScheduledMessageDeleter = provider
    return (lister, deleter)


def typed_as_every_protocol(provider: EveryProtocol) -> tuple[object, ...]:
    """``provider`` as each protocol but the scheduled messages', so ``ty
    check`` holds it to every one's annotated signatures; one view per
    protocol."""
    return typed_as_protocols(
        chat=provider,
        message_lister=provider,
        deleter=provider,
        redactor=provider,
        file_lister=provider,
        file_deleter=provider,
        share_remover=provider,
        reaction_lister=provider,
        reaction_deleter=provider,
        resolver=provider,
        exclusions=provider,
        participant_namer=provider,
        inclusion_matcher=provider,
    )
