"""Provider-neutral fakes, plan builders, and cleanup progress assertions.

``FakeProvider`` is the one in-memory ``ChatProvider`` of the engine tests. It
only reads; each optional operation is a mixin, and the classes below compose
them, so a fake implements exactly the capability protocols it declares and the
engine's protocol checks see the same shape as with a real provider.
"""

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import UTC, date, datetime, time
from typing import ClassVar, Literal, NoReturn, cast

from pydantic import BaseModel

from scorch.cleanup import CleanupProgress, MessageAction, MessagePlan, TimeBounds
from scorch.errors import ProviderError
from scorch.models import Record
from scorch.providers.capabilities import CHANGE_PROTOCOLS, ProviderCapability
from scorch.providers.events import (
    DiscoveryNote,
    DiscoveryNoteKind,
    notify_discovery_note,
)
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
    Limitation,
    Message,
    Reaction,
    RedactionOutcome,
    RemovalOutcome,
)
from scorch.values import Choice
from tests.support import items
from tests.support.fake import FAKE

type ListOperation = Literal["list_messages", "list_files", "list_reactions"]
type ChangeOperation = Literal[
    "delete_message",
    "redact_message",
    "delete_file",
    "remove_file_share",
    "delete_reaction",
]
type Operation = (
    Literal["get_identity", "resolve_channels", "resolve_exclusions"]
    | ListOperation
    | ChangeOperation
)
type Item = Message | File | FileShare | Reaction
type ChangeOutcome = DeleteOutcome | RedactionOutcome | RemovalOutcome
# What a change answers. An exception is raised; a coroutine function runs
# inside the provider await, so it can suspend or cancel the running task; any
# other value, including a str or None that is no outcome, is returned as is,
# so tests can check that the engine refuses it.
type Reply = (
    ChangeOutcome | BaseException | Callable[[], Awaitable[ChangeOutcome]] | str | None
)


class Call(Record):
    """One provider call, in call order.

    ``target`` is the changed item's ID (a reaction's message ID, a file
    share's file ID) or the channel ID of a one-channel listing;
    ``reaction`` is the removed emoji, and ``message`` the message a removed
    file share was held by.
    """

    operation: Operation
    target: str | None = None
    reaction: str | None = None
    message: str | None = None


GET_IDENTITY = Call(operation="get_identity")
# Every change a provider can declare.
ALL_CAPABILITIES: frozenset[ProviderCapability] = frozenset(
    Choice[ProviderCapability](ProviderCapability).values
)
RESOLVE_CHANNELS = Call(operation="resolve_channels")


def listed(channel_id: str, operation: ListOperation = "list_messages") -> Call:
    return Call(operation=operation, target=channel_id)


def deletion(message_id: str) -> Call:
    return Call(operation="delete_message", target=message_id)


def redaction(message_id: str) -> Call:
    return Call(operation="redact_message", target=message_id)


def file_deletion(file_id: str) -> Call:
    return Call(operation="delete_file", target=file_id)


def share_removal(file_id: str, message_id: str) -> Call:
    return Call(operation="remove_file_share", target=file_id, message=message_id)


def reaction_removal(message_id: str, name: str = "fire") -> Call:
    return Call(operation="delete_reaction", target=message_id, reaction=name)


class Resolution(Record):
    """The arguments of one ``resolve_channels`` call, copied when received."""

    include: tuple[str, ...]
    exclude: tuple[str, ...]


class Listing(Record):
    """The arguments of one listing call: its channels, hints, and flags."""

    operation: ListOperation
    channel_ids: tuple[str, ...]
    hints: DateHints = NO_HINTS
    scan: bool = False
    # A file listing's scope; its orphaned part is logged with no channels.
    files_scope: FileScope | None = None


class _Change(Record):
    call: Call
    item: Item


def refusal() -> ProviderError:
    """A definitive, safe deletion refusal that allows the redaction fallback."""
    return ProviderError("delete_denied", outcome="refused", fallback="redact")


async def cancel_in_flight() -> NoReturn:
    """A reply that cancels the running task inside the provider await."""
    task = asyncio.current_task()
    assert task is not None
    task.cancel()
    await asyncio.sleep(0)
    raise AssertionError("unreachable")


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=UTC)


def _within_hints(created_at: datetime, hints: DateHints) -> bool:
    # As loose as a provider may be: the whole ``after`` day is still returned.
    return (hints.before is None or created_at < _midnight(hints.before)) and (
        hints.after is None or created_at > _midnight(hints.after)
    )


class CoreProvider:
    """An in-memory, read-only ``ChatProvider`` that logs every call in order,
    and lists nothing: what a provider must implement, and no more.

    Unless told otherwise it signs in as items.py's ``ME`` and holds GENERAL.
    ``resolve_channels`` keeps the channels whose ID or name is included and
    subtracts those whose ID or name is excluded. A listing returns the stored
    items of the listed channels, every stored item when ``overshare`` is set
    (the engine owns the final scope), and with ``honour_hints`` only items
    inside the date hints. ``notes`` are sent as discovery notes whenever
    their channel is listed. ``capabilities`` are declared on each class as
    exactly the change protocols it implements, unless the class declares
    them itself; an engine test may replace them on one instance. ``limitations``
    start as none; a fake class or a test may declare some.
    """

    limitations: tuple[Limitation, ...] = ()
    capabilities: ClassVar[frozenset[ProviderCapability]] = frozenset()

    def __init_subclass__(cls) -> None:
        super().__init_subclass__()
        if "capabilities" not in vars(cls):
            cls.capabilities = frozenset(
                capability
                for capability, protocol in CHANGE_PROTOCOLS.items()
                if issubclass(cls, protocol)
            )

    def __init__(
        self,
        *,
        identity: Identity = items.ME,
        channels: Iterable[Channel] = (items.GENERAL,),
        messages: Iterable[Message] = (),
        files: Iterable[File] = (),
        reactions: Iterable[Reaction] = (),
    ) -> None:
        self.name = FAKE
        self.identity = identity
        self.channels = list(channels)
        self.messages = list(messages)
        self.files = list(files)
        self.reactions = list(reactions)
        # Per-channel file listings returned as they are instead of ``files``,
        # so one file can be seen in different states through two channels.
        self.file_versions: dict[str, list[File]] = {}
        self.notes: dict[str, list[DiscoveryNoteKind]] = {}
        self.overshare = False
        self.honour_hints = False
        self.replies: dict[Call, Reply] = {}
        self.resolution_error: BaseException | None = None
        # Raised by every listing after it is logged.
        self.listing_error: BaseException | None = None
        # For LiteralResolving: each reference's answer, the calls received, and
        # a reply that answers instead when set; it may raise.
        self.resolution: dict[str, Channel | None] = {}
        self.pin_calls: list[tuple[str, ...]] = []
        self.pin_reply: (
            Callable[[Sequence[str]], Awaitable[list[Channel | None]]] | None
        ) = None
        # Runs inside ``get_identity`` before it answers; it may raise.
        self.on_identity: Callable[[], None] | None = None
        self.log: list[Call] = []
        self.resolutions: list[Resolution] = []
        self.listings: list[Listing] = []
        self._changes: list[_Change] = []

    @property
    def changes(self) -> list[Call]:
        """The change calls alone, in order."""
        return [change.call for change in self._changes]

    def received(self, operation: ChangeOperation) -> list[Item]:
        """The items passed to ``operation``, in order."""
        return [
            change.item
            for change in self._changes
            if change.call.operation == operation
        ]

    async def get_identity(self) -> Identity:
        self.log.append(GET_IDENTITY)
        if self.on_identity is not None:
            self.on_identity()
        return self.identity

    async def resolve_channels(
        self,
        include: Sequence[ChannelReference],
        *,
        exclude: Sequence[ChannelReference],
    ) -> list[Channel]:
        self.log.append(RESOLVE_CHANNELS)
        self.resolutions.append(
            Resolution(include=tuple(include), exclude=tuple(exclude))
        )
        if self.resolution_error is not None:
            raise self.resolution_error
        included = set(include)
        excluded = set(exclude)
        return [
            channel
            for channel in self.channels
            if {channel.id, channel.name} & included
            and not {channel.id, channel.name} & excluded
        ]

    def _listed(self, listing: Listing) -> None:
        one_channel = listing.operation in {"list_messages", "list_files"}
        self.log.append(
            Call(
                operation=listing.operation,
                target=(
                    listing.channel_ids[0]
                    if one_channel and listing.channel_ids
                    else None
                ),
            )
        )
        self.listings.append(listing)
        for channel_id in listing.channel_ids:
            for kind in self.notes.get(channel_id, ()):
                notify_discovery_note(DiscoveryNote(kind=kind, channel_id=channel_id))
        if self.listing_error is not None:
            raise self.listing_error

    def _returns(self, in_scope: bool, created_at: datetime, listing: Listing) -> bool:
        return (in_scope or self.overshare) and (
            not self.honour_hints or _within_hints(created_at, listing.hints)
        )

    async def _change(self, call: Call, item: Item, default: ChangeOutcome) -> object:
        self.log.append(call)
        self._changes.append(_Change(call=call, item=item))
        reply = self.replies.get(call, default)
        if isinstance(reply, BaseException):
            raise reply
        if reply is None or isinstance(reply, str):
            return reply
        return await reply()


def declare(
    provider: CoreProvider, capabilities: frozenset[ProviderCapability]
) -> None:
    """Make ``provider`` declare ``capabilities`` instead of its class's: an
    instance the engine still checks, as a library caller may hand it one
    that no registry opened."""
    vars(provider)["capabilities"] = capabilities


class FakeProvider(CoreProvider):
    """``CoreProvider`` that lists its messages, the usual shared fake."""

    async def list_messages(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        hints: DateHints = NO_HINTS,
    ) -> list[Message]:
        """Lists channel by channel, logging one listing for each."""
        found: list[Message] = []
        for channel in channels:
            listing = Listing(
                operation="list_messages", channel_ids=(channel.id,), hints=hints
            )
            self._listed(listing)
            found.extend(
                message
                for message in self.messages
                if self._returns(
                    message.channel_id == channel.id, message.created_at, listing
                )
            )
        return found


class MessageDeleting(FakeProvider):
    async def delete_message(self, message: Message) -> DeleteOutcome:
        reply = await self._change(deletion(message.id), message, "deleted")
        # Invalid replies pass through on purpose: the engine must refuse them.
        return cast("DeleteOutcome", reply)


class MessageRedacting(FakeProvider):
    async def redact_message(self, message: Message) -> RedactionOutcome:
        reply = await self._change(redaction(message.id), message, "redacted")
        return cast("RedactionOutcome", reply)


class FileListing(CoreProvider):
    async def list_files(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        files_scope: FileScope,
        hints: DateHints = NO_HINTS,
    ) -> list[File]:
        """Lists channel by channel, logging one listing for each; the orphans
        of ``files_scope`` are logged as one listing more, with no channels."""
        found: list[File] = []
        if files_scope != "channels":
            listing = Listing(
                operation="list_files",
                channel_ids=(),
                hints=hints,
                files_scope=files_scope,
            )
            self._listed(listing)
            found.extend(
                file
                for file in self.files
                if self._returns(not file.channel_ids, file.created_at, listing)
            )
        for channel in channels:
            listing = Listing(
                operation="list_files",
                channel_ids=(channel.id,),
                hints=hints,
                files_scope=files_scope,
            )
            self._listed(listing)
            if channel.id in self.file_versions:
                found.extend(self.file_versions[channel.id])
                continue
            found.extend(
                file
                for file in self.files
                if self._returns(
                    channel.id in file.channel_ids, file.created_at, listing
                )
            )
        return found


class FileDeleting(CoreProvider):
    async def delete_file(self, file: File) -> DeleteOutcome:
        reply = await self._change(file_deletion(file.id), file, "deleted")
        return cast("DeleteOutcome", reply)


class FileShareRemoving(CoreProvider):
    async def remove_file_share(self, share: FileShare) -> RemovalOutcome:
        reply = await self._change(
            share_removal(share.file.id, share.message.message_id), share, "removed"
        )
        return cast("RemovalOutcome", reply)


class ExclusionResolving(CoreProvider):
    """Resolves exclusions by channel ID or name, as ``resolve_channels``
    subtracts them; an exclusion may match nothing."""

    async def resolve_exclusions(
        self, exclude: Sequence[ChannelReference]
    ) -> list[Channel]:
        self.log.append(Call(operation="resolve_exclusions"))
        excluded = set(exclude)
        return [
            channel
            for channel in self.channels
            if {channel.id, channel.name} & excluded
        ]


class ReactionListing(CoreProvider):
    async def list_reactions(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        hints: DateHints = NO_HINTS,
        scan: bool = False,
    ) -> list[Reaction]:
        listing = Listing(
            operation="list_reactions",
            channel_ids=tuple(channel.id for channel in channels),
            hints=hints,
            scan=scan,
        )
        self._listed(listing)
        return [
            reaction
            for reaction in self.reactions
            if self._returns(
                reaction.channel_id in listing.channel_ids,
                reaction.created_at,
                listing,
            )
        ]


class ReactionRemoving(CoreProvider):
    async def delete_reaction(self, reaction: Reaction) -> DeleteOutcome:
        reply = await self._change(
            reaction_removal(reaction.message_id, reaction.name),
            reaction,
            "deleted",
        )
        return cast("DeleteOutcome", reply)


class LiteralResolving(CoreProvider):
    """Resolves references through ``resolution``; one without it is not found.

    ``pin_calls`` holds every call's references, copied when received.
    """

    async def resolve_literals(
        self, references: Sequence[ChannelReference]
    ) -> list[Channel | None]:
        self.pin_calls.append(tuple(references))
        if self.pin_reply is not None:
            return await self.pin_reply(references)
        if set(references) - self.resolution.keys():
            raise ProviderError("channel_not_found")
        return [self.resolution[reference] for reference in references]


class DeleteOnlyProvider(MessageDeleting):
    """Deletes messages and cannot redact them."""


class DeletingRedactingProvider(MessageDeleting, MessageRedacting):
    """Deletes and redacts messages."""


class RedactOnlyProvider(MessageRedacting):
    """Redacts messages and cannot delete them."""


class FileProvider(FileListing, FileDeleting):
    """Lists and deletes files; it has no message operations."""


class ShareRemovingFileProvider(FileProvider, FileShareRemoving, ExclusionResolving):
    """Lists and deletes files, takes them out of channels, and resolves
    exclusions; it has no message operations."""


class ReactionProvider(ReactionListing, ReactionRemoving):
    """Lists and removes reactions; it has no message operations."""


def message_plan(
    provider: FakeProvider,
    ids: Sequence[str] = "abc",
    *,
    action: MessageAction = "delete",
) -> MessagePlan:
    """A plan of ``provider``'s own messages ``ids`` in its first channel, built
    without discovery, so the provider has logged no call."""
    channel = provider.channels[0].id
    return MessagePlan(
        provider=provider.name,
        identity=provider.identity,
        channels=tuple(provider.channels),
        messages=tuple(
            items.message(
                id, channel, author=provider.identity.user_id, text="private message"
            )
            for id in ids
        ),
        bounds=TimeBounds(end=datetime(2024, 1, 15, tzinfo=UTC)),
        action=action,
    )


type Bypass = Literal["copy", "construct"]


def bypass_validation[T: BaseModel](
    model: T, updates: dict[str, object], bypass: Bypass
) -> T:
    """``model`` with ``updates``, skipping validation as a careless caller can."""
    if bypass == "copy":
        return model.model_copy(update=updates)
    return type(model).model_construct(_fields_set=None, **(dict(model) | updates))


class ProgressCounts(Record):
    """A progress event's outcome counts, compared as one value."""

    processed: int = 0
    deleted: int = 0
    redacted: int = 0
    already_gone: int = 0
    failed: int = 0


def progress_counts(progress: CleanupProgress) -> ProgressCounts:
    return ProgressCounts(
        processed=progress.processed,
        deleted=progress.deleted,
        redacted=progress.redacted,
        already_gone=progress.already_gone,
        failed=progress.failed,
    )


def assert_progress_invariants(
    events: Sequence[CleanupProgress], eligible: int
) -> None:
    for event in events:
        assert type(event) is CleanupProgress
        assert event.eligible == eligible
        assert event.processed == (
            event.deleted + event.redacted + event.already_gone + event.failed
        )
        assert 0 <= event.processed <= event.eligible
        assert all(
            type(value) is int
            for value in (
                event.eligible,
                event.processed,
                event.deleted,
                event.redacted,
                event.already_gone,
                event.failed,
            )
        )


async def other_parameters(item: object, reason: str) -> NoReturn:
    """A provider method written against another version of its protocol."""
    raise AssertionError("A method with other parameters must never be called")
