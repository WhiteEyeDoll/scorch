"""Every provider protocol, and a static check of an object against them."""

from typing import Protocol

from scorch.providers.base import ChatProvider
from scorch.providers.capabilities import (
    CHANGE_PROTOCOLS,
    READ_PROTOCOLS,
    ChannelLabeler,
    ExclusionResolver,
    FileDeleter,
    FileLister,
    FileShareRemover,
    LiteralResolver,
    MessageDeleter,
    MessageLister,
    MessageRedactor,
    ReactionDeleter,
    ReactionLister,
)

# The core contract, every change's protocol, and every read's.
PROTOCOLS: tuple[type, ...] = (
    ChatProvider,
    *CHANGE_PROTOCOLS.values(),
    *READ_PROTOCOLS,
)


def typed_as_protocols(
    *,
    chat: ChatProvider,
    message_lister: MessageLister | None = None,
    deleter: MessageDeleter | None = None,
    redactor: MessageRedactor | None = None,
    file_lister: FileLister | None = None,
    file_deleter: FileDeleter | None = None,
    share_remover: FileShareRemover | None = None,
    reaction_lister: ReactionLister | None = None,
    reaction_deleter: ReactionDeleter | None = None,
    resolver: LiteralResolver | None = None,
    exclusions: ExclusionResolver | None = None,
    labeler: ChannelLabeler | None = None,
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
        file_lister,
        file_deleter,
        share_remover,
        reaction_lister,
        reaction_deleter,
        resolver,
        exclusions,
        labeler,
    )
    return tuple(view for view in views if view is not None)


class EveryProtocol(
    ChatProvider,
    MessageLister,
    MessageDeleter,
    MessageRedactor,
    FileLister,
    FileDeleter,
    FileShareRemover,
    ReactionLister,
    ReactionDeleter,
    LiteralResolver,
    ExclusionResolver,
    ChannelLabeler,
    Protocol,
):
    """A provider that implements every protocol, as the built-in ones do."""


def typed_as_every_protocol(provider: EveryProtocol) -> tuple[object, ...]:
    """``provider`` as each protocol, so ``ty check`` holds it to every one's
    annotated signatures; one view per protocol."""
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
        labeler=provider,
    )
