"""The changes a provider may support, and the protocol of each optional
operation; ``scorch.providers.conformance`` checks a provider against them."""

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Literal, Protocol, runtime_checkable

from scorch.models import Record
from scorch.providers.models import (
    ALL_DATES,
    Channel,
    ChannelReference,
    DeleteOutcome,
    File,
    FileScope,
    FileShare,
    Identity,
    Message,
    OpaqueId,
    Reaction,
    RedactionOutcome,
    ReferenceKind,
    RemovalOutcome,
    SubjectName,
    TimeBounds,
)

# A change a provider supports by implementing its protocol, which the engine
# checks is callable the way Scorch calls it before the first change. Reads,
# which change nothing, are named by their protocol alone.
type ProviderCapability = Literal[
    "message_delete",
    "message_redact",
    "reaction_delete",
    "file_delete",
    "file_share_remove",
    "scheduled_message_delete",
]


@runtime_checkable
class MessageLister(Protocol):
    """Optional discovery of the user's own messages in the resolved channels."""

    async def list_messages(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        bounds: TimeBounds = ALL_DATES,
    ) -> list[Message]:
        """Return the messages in ``channels``, each confirmed by an
        authoritative read, no narrower than ``bounds``.

        One call covers one discovery: it receives every resolved channel, so a
        provider can search them all at once when that takes fewer requests.
        """
        ...


@runtime_checkable
class MessageDeleter(Protocol):
    """Optional message deletion with explicit outcomes and sanitized failures.

    A deletion returns ``"already_gone"`` for an item the service says is
    missing. An item a read no longer returns without the service's word
    that it is gone, such as one that may be hidden from the user, left out
    of an answer the service says is incomplete, or, not sent yet when
    planned, sent since, is refused with
    ProviderError("item_unverifiable", outcome="refused") instead. A change
    that was sent but neither confirmed nor refused raises
    ProviderError(outcome="uncertain"); any other fatal error raises
    ProviderError(outcome="stopped"). Only a definitive refusal of this one
    item may use outcome="refused", and only it may name a fallback. Never
    send an uncertain change again.

    Before any request, a message the plan did not mark ``deletable``, and a
    scheduled one, which only ``ScheduledMessageDeleter`` changes, is refused
    with ``message_not_changeable``, so a provider never changes a message
    its own listing did not offer.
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
class ScheduledMessageLister(Protocol):
    """Optional discovery of the messages the user scheduled to be sent in
    the resolved channels and has not sent yet, each ``Message.scheduled``.

    Each names the conversation it is to be sent to as its channel and the
    time it is to be sent as ``created_at``, which the date limits apply
    to; it returns those in ``channels``, no narrower than ``bounds``. The
    listing is read-only, complete or failing, and returns only the
    identity's own scheduled messages; drafts are never listed.
    """

    async def list_scheduled_messages(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        bounds: TimeBounds = ALL_DATES,
    ) -> list[Message]: ...


@runtime_checkable
class ScheduledMessageDeleter(Protocol):
    """Optional deletion of one scheduled message before it is sent; it has
    no fallback.

    Before any request, a message that is not scheduled, or that the plan
    did not mark ``deletable``, is refused with ``message_not_changeable``.
    Right before the change, the provider reads the user's scheduled
    messages again: one no longer among them is ``"already_gone"``, and one
    now to be sent to another conversation is refused, as it may be one the
    plan left out or excluded. The same sanitized error and no-replay rules
    as message deletion apply.
    """

    async def delete_scheduled_message(self, message: Message) -> DeleteOutcome: ...


@runtime_checkable
class LiteralResolver(Protocol):
    """Optional resolution of literal channel references to stable conversations.

    Return one entry per reference, in order: the single conversation a literal
    name or ID denotes, or None for a dynamic reference (set or pattern)
    that must remain a selector. A missing or ambiguous literal raises a
    sanitized ProviderError. Resolution only reads; it never changes anything.

    ``reference_kinds`` says, for each reference, in order, how it selects:
    ``name`` only for a plain channel name, which resolution looks up as
    written and a pin could hold, and ``id`` for any other reference that
    names one conversation. It sends no request; a reference the provider's
    syntax refuses raises as resolution would.
    """

    async def resolve_literals(
        self, references: Sequence[ChannelReference]
    ) -> list[Channel | None]: ...

    async def reference_kinds(
        self, references: Sequence[ChannelReference]
    ) -> list[ReferenceKind]: ...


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
class ParticipantNamer(Protocol):
    """Optional names of the people a direct message is with, which its own
    name does not say.

    ``name_participants`` receives channels this provider resolved and
    returns, by channel ID, the names of the other participants of each
    direct or group direct message among them it can name, or the user's
    own for a message to themselves; it leaves out any it cannot, and never
    fails for want of a name. An application words a label from them and
    the channel's kind, the same for every provider. The names are display
    only: the engine never sees them, and nothing matches, saves, or reports
    them.
    """

    async def name_participants(
        self, channels: Sequence[Channel]
    ) -> dict[OpaqueId, tuple[str, ...]]: ...


@runtime_checkable
class InclusionMatcher(Protocol):
    """Optional account of which inclusion selected each channel.

    ``first_inclusions`` receives channels this provider resolved and
    returns, by channel ID, the position in the inclusions its latest
    ``resolve_channels`` received of the first one that matched each, in
    list order when several did; it leaves out any channel that resolution
    did not return, and sends no request. It is display only: the engine
    never sees it, and an application keeps the inclusions it stands for
    out of every report a script may save.
    """

    async def first_inclusions(
        self, channels: Sequence[Channel]
    ) -> dict[OpaqueId, int]: ...


@runtime_checkable
class FileLister(Protocol):
    """Optional discovery of the user's own uploaded files.

    ``list_files`` receives one discovery's ``files_scope`` and every resolved
    channel, so a provider can serve the whole discovery from one listing. It
    returns, each carrying every channel it is shared in: for ``channels``,
    files shared in any of ``channels``; for ``orphaned``, own files with no
    share the service places, hidden shares or not, and ``channels`` is
    empty; for ``channels_and_orphaned``, both. ``File.in_listing`` says
    which files that is. A file may be listed once per channel it is found
    in. The listing is read-only, paginates completely or fails, and returns
    only files owned by the identity.
    """

    async def list_files(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        files_scope: FileScope,
        bounds: TimeBounds = ALL_DATES,
    ) -> list[File]: ...


@runtime_checkable
class FileDeleter(Protocol):
    """Optional file deletion; a deleted file disappears from every share.

    Before any request, a file the plan did not mark ``deletable`` is refused
    with ``file_not_deletable``. Right before each deletion, the provider then
    reads the file again and refuses it with
    ProviderError("file_changed", outcome="refused") when it changed since
    the plan as ``File.changed_since`` says: it now has a share the plan did
    not show, more hidden or unsent shares than the plan counted, an unsent
    one to be sent where the plan did not show, or is no longer deletable,
    as a file whose share list the provider cannot read in full is. A
    re-read that disagrees on the file itself, or fails, stops the run.
    Returns ``"already_gone"`` for a missing file and follows the same
    sanitized error and no-replay rules as message deletion.
    """

    async def delete_file(self, file: File) -> DeleteOutcome: ...


@runtime_checkable
class FileShareRemover(Protocol):
    """Optional removal of one of the user's shares of their file: the file
    leaves the share's conversation and stays wherever else it is shared.

    The provider changes only the share's message, and only the user's own;
    it never deletes the file. Before any request, a share whose message the
    listing marked not ``removable`` is refused with ``share_not_removable``,
    as a file not marked ``deletable`` is with ``file_not_deletable``. Right
    before the change, it reads the file again, as a deletion does, and the
    message: a file or share the service shows gone returns
    ``"already_gone"``, one the reads leave out without showing it gone is
    refused with ``item_unverifiable``, and a file whose re-read disagrees on
    the file itself stops the run. The same sanitized error and no-replay
    rules as message deletion apply. A file listed with a share message is
    one the provider can remove this way, so a provider that implements this
    protocol lists them (``File.share_messages``).
    """

    async def remove_file_share(self, share: FileShare) -> RemovalOutcome: ...


@runtime_checkable
class ReactionLister(Protocol):
    """Optional discovery of the user's own emoji reactions in the resolved channels.

    One call covers one discovery: it receives every selected channel, so a
    provider with a workspace-wide reaction index reads that index once and
    never keeps it for a later discovery. When the credentials cannot use an index,
    providers may scan channel history within the supplied time bounds and
    report that through the ``reaction_scan`` discovery note, once per channel;
    ``scan=True`` forces the scan. Both paths are read-only and return only
    reactions by the identity.
    """

    async def list_reactions(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        bounds: TimeBounds = ALL_DATES,
        scan: bool = False,
    ) -> list[Reaction]: ...


@runtime_checkable
class ReactionDeleter(Protocol):
    """Optional removal of one own reaction; the message itself is unchanged.

    Returns ``"already_gone"`` when the service says the reaction or message
    no longer exists, and follows the same ``item_unverifiable``, sanitized
    error, and no-replay rules as message deletion. Before
    any request, a reaction the plan did not mark ``deletable`` is refused
    with ``reaction_not_removable``.
    """

    async def delete_reaction(self, reaction: Reaction) -> DeleteOutcome: ...


class Change(Record):
    """One change a provider may support: the protocol that implements it,
    and the subject whose items it changes."""

    protocol: type
    subject: SubjectName


# Every capability's change.
CHANGES: Mapping[ProviderCapability, Change] = MappingProxyType(
    {
        "message_delete": Change(protocol=MessageDeleter, subject="messages"),
        "message_redact": Change(protocol=MessageRedactor, subject="messages"),
        "scheduled_message_delete": Change(
            protocol=ScheduledMessageDeleter, subject="messages"
        ),
        "file_delete": Change(protocol=FileDeleter, subject="files"),
        "file_share_remove": Change(protocol=FileShareRemover, subject="files"),
        "reaction_delete": Change(protocol=ReactionDeleter, subject="reactions"),
    }
)

# The read that finds each subject's items, which a cleanup of it needs.
SUBJECT_LISTERS: Mapping[SubjectName, type] = MappingProxyType(
    {"messages": MessageLister, "files": FileLister, "reactions": ReactionLister}
)

# The optional reads, which need only their protocol: each subject's listing,
# and the reads that serve the application around a cleanup.
READ_PROTOCOLS: tuple[type, ...] = (
    *SUBJECT_LISTERS.values(),
    ScheduledMessageLister,
    LiteralResolver,
    ExclusionResolver,
    ParticipantNamer,
    InclusionMatcher,
)

# Every optional protocol a provider may implement, reads and changes.
OPTIONAL_PROTOCOLS: tuple[type, ...] = (
    *READ_PROTOCOLS,
    *(change.protocol for change in CHANGES.values()),
)
