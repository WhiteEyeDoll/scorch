"""The changes a provider may declare, and the protocol of each optional
operation; ``scorch.providers.conformance`` checks a provider against them."""

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Literal, Protocol, runtime_checkable

from scorch.providers.models import (
    NO_HINTS,
    Channel,
    ChannelReference,
    DateHints,
    DeleteOutcome,
    File,
    FileScope,
    FileShare,
    Identity,
    Message,
    OpaqueId,
    Reaction,
    RedactionOutcome,
    RemovalOutcome,
    SubjectName,
)

# A change a provider supports: declared per provider, checked before use.
# A declaration is a deliberate opt-in to changing data, so a method that only
# happens to exist never makes a change. Reads, which change nothing, need
# only their protocol and have no capability.
type ProviderCapability = Literal[
    "message_delete",
    "message_redact",
    "reaction_delete",
    "file_delete",
    "file_share_remove",
]


@runtime_checkable
class MessageLister(Protocol):
    """Optional discovery of the user's own messages in the resolved channels."""

    async def list_messages(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        hints: DateHints = NO_HINTS,
    ) -> list[Message]:
        """Return the messages in ``channels``, each confirmed by an
        authoritative read, no narrower than ``hints``.

        One call covers one discovery: it receives every resolved channel, so a
        provider can search them all at once when that takes fewer requests.
        """
        ...


@runtime_checkable
class MessageDeleter(Protocol):
    """Optional message deletion with explicit outcomes and sanitized failures.

    A deletion returns ``"already_gone"`` for a missing item. A change that
    was sent but neither confirmed nor refused raises
    ProviderError(outcome="uncertain"); any other fatal error raises
    ProviderError(outcome="stopped"). Only a definitive refusal of this one
    item may use outcome="refused", and only it may name a fallback. Never
    send an uncertain change again.

    Before any request, a message the plan did not mark ``deletable`` is
    refused with ``message_not_changeable``, so a provider never changes a
    message its own listing did not offer.
    """

    async def delete_message(self, message: Message) -> DeleteOutcome: ...


@runtime_checkable
class MessageRedactor(Protocol):
    """Optional message-content redaction, separate from deletion.

    Replace visible message content with a redaction marker or use a native
    redaction API. This does not promise erasure of retained copies or files.
    The same sanitized error and uncertain-outcome rules as deletion apply,
    including the ``message_not_changeable`` refusal before any request.
    """

    async def redact_message(self, message: Message) -> RedactionOutcome: ...


@runtime_checkable
class LiteralResolver(Protocol):
    """Optional resolution of literal channel references to stable conversations.

    Return one entry per reference, in order: the single conversation a literal
    name or ID denotes, or None for a dynamic reference (set or pattern)
    that must remain a selector. A missing or ambiguous literal raises a
    sanitized ProviderError. Resolution only reads; it never changes anything.
    """

    async def resolve_literals(
        self, references: Sequence[ChannelReference]
    ) -> list[Channel | None]: ...


@runtime_checkable
class ExclusionResolver(Protocol):
    """Optional resolution of exclusions on their own: every channel any of
    ``exclude`` matches, which may be none.

    A file plan that reaches beyond the selected channels protects these:
    a file shared in one is never deleted whole. Unlike an inclusion, an
    exclusion that matches nothing is no mistake; invalid syntax still
    fails. Resolution only reads; it never changes anything.
    """

    async def resolve_exclusions(
        self, exclude: Sequence[ChannelReference]
    ) -> list[Channel]: ...


@runtime_checkable
class ChannelLabeler(Protocol):
    """Optional labels for a person to read in place of channel names.

    Such as a direct message's other member, which a channel's own name does
    not say. ``label_channels`` receives channels this provider resolved and
    returns a label by channel ID for those it can name; it leaves out any it
    cannot, and never fails for want of a label. Labels are display only: the
    engine never sees them, and nothing matches, saves, or reports them.
    """

    async def label_channels(
        self, channels: Sequence[Channel]
    ) -> dict[OpaqueId, str]: ...


@runtime_checkable
class FileLister(Protocol):
    """Optional discovery of the user's own uploaded files.

    ``list_files`` receives one discovery's ``files_scope`` and every resolved
    channel, so a provider can serve the whole discovery from one listing. It
    returns, each carrying every channel it is shared in: for ``channels``,
    files shared in any of ``channels``; for ``orphaned``, own files with no
    remaining shares, and ``channels`` is empty; for ``channels_and_orphaned``,
    both. A file may be listed once per channel it is found in. The listing
    is read-only, paginates completely or fails, and returns only files owned
    by the identity.
    """

    async def list_files(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        files_scope: FileScope,
        hints: DateHints = NO_HINTS,
    ) -> list[File]: ...


@runtime_checkable
class FileDeleter(Protocol):
    """Optional file deletion; a deleted file disappears from every share.

    Before any request, a file the plan did not mark ``deletable`` is refused
    with ``file_not_deletable``. Right before each deletion, the provider then
    reads the file again and refuses it with
    ProviderError("file_changed", outcome="refused") when it now has a share
    the plan did not show, a share list it cannot read in full, or is no
    longer deletable; a re-read that disagrees on the file itself, or fails,
    stops the run. Returns ``"already_gone"`` for a missing file and follows
    the same sanitized error and no-replay rules as message deletion.
    """

    async def delete_file(self, file: File) -> DeleteOutcome: ...


@runtime_checkable
class FileShareRemover(Protocol):
    """Optional removal of one of the user's shares of their file: the file
    leaves the share's conversation and stays wherever else it is shared.

    The provider changes only the share's message, and only the user's own;
    it never deletes the file. Right before the change, it reads the file
    again, as a deletion does: a file now gone, or a message that no longer
    holds it, returns ``"already_gone"``; a file whose re-read disagrees on
    the file itself stops the run. The same sanitized error and no-replay
    rules as deletion apply. A file listed with a share message is one the
    provider can remove this way, so a provider that declares this capability
    lists them (``File.share_messages``).
    """

    async def remove_file_share(self, share: FileShare) -> RemovalOutcome: ...


@runtime_checkable
class ReactionLister(Protocol):
    """Optional discovery of the user's own emoji reactions in the resolved channels.

    One call covers one discovery: it receives every selected channel, so a
    provider with a workspace-wide reaction index reads that index once and
    never keeps it for a later discovery. When the credentials cannot use an index,
    providers may scan channel history within the supplied date hints and
    report that through the ``reaction_scan`` discovery note, once per channel;
    ``scan=True`` forces the scan. Both paths are read-only and return only
    reactions by the identity.
    """

    async def list_reactions(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        hints: DateHints = NO_HINTS,
        scan: bool = False,
    ) -> list[Reaction]: ...


@runtime_checkable
class ReactionDeleter(Protocol):
    """Optional removal of one own reaction; the message itself is unchanged.

    Returns ``"already_gone"`` when the reaction or message no longer exists and
    follows the same sanitized error and no-replay rules as deletion.
    """

    async def delete_reaction(self, reaction: Reaction) -> DeleteOutcome: ...


# The protocol that implements each capability, for every capability.
CHANGE_PROTOCOLS: Mapping[ProviderCapability, type] = MappingProxyType(
    {
        "message_delete": MessageDeleter,
        "message_redact": MessageRedactor,
        "file_delete": FileDeleter,
        "file_share_remove": FileShareRemover,
        "reaction_delete": ReactionDeleter,
    }
)

# The cleanup subject each change belongs to.
CHANGE_SUBJECTS: Mapping[ProviderCapability, SubjectName] = MappingProxyType(
    {
        "message_delete": "messages",
        "message_redact": "messages",
        "file_delete": "files",
        "file_share_remove": "files",
        "reaction_delete": "reactions",
    }
)

# The read that finds each subject's items, which a cleanup of it needs.
SUBJECT_LISTERS: Mapping[SubjectName, type] = MappingProxyType(
    {"messages": MessageLister, "files": FileLister, "reactions": ReactionLister}
)

# The optional reads, which need only their protocol.
READ_PROTOCOLS: tuple[type, ...] = (
    MessageLister,
    FileLister,
    ReactionLister,
    LiteralResolver,
    ExclusionResolver,
    ChannelLabeler,
)
