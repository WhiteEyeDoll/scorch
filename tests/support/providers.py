"""Provider-neutral fakes, plan builders, and cleanup progress assertions.

``FakeProvider`` is the one in-memory ``ChatProvider`` of the engine tests. It
only reads; each optional operation is a mixin, and the classes below compose
them, so a fake implements exactly the capability protocols it declares and the
engine's protocol checks see the same shape as with a real provider.
"""

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import UTC, datetime
from typing import Literal, NoReturn, cast

from pydantic import BaseModel

from scorch.cleanup import CleanupProgress, MessageAction, MessagePlan, TimeBounds
from scorch.errors import ProviderError
from scorch.models import Record
from scorch.providers.events import (
    DiscoveryNote,
    DiscoveryNoteKind,
    notify_discovery_note,
)
from scorch.providers.models import (
    ALL_DATES,
    Channel,
    ChannelReference,
    DeleteOutcome,
    File,
    FileScope,
    FileShare,
    Identity,
    Limitation,
    Message,
    OpaqueId,
    Reaction,
    RedactionOutcome,
    ReferenceKind,
    RemovalOutcome,
)
from tests.support import items
from tests.support.fake import FAKE

type ListOperation = Literal[
    "list_messages", "list_scheduled_messages", "list_files", "list_reactions"
]
type ChangeOperation = Literal[
    "delete_message",
    "redact_message",
    "delete_scheduled_message",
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
RESOLVE_CHANNELS = Call(operation="resolve_channels")


def listed(channel_id: str, operation: ListOperation = "list_messages") -> Call:
    return Call(operation=operation, target=channel_id)


def deletion(message_id: str) -> Call:
    return Call(operation="delete_message", target=message_id)


def redaction(message_id: str) -> Call:
    return Call(operation="redact_message", target=message_id)


def scheduled_deletion(message_id: str) -> Call:
    return Call(operation="delete_scheduled_message", target=message_id)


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
    """The arguments of one listing call: its channels, time bounds, and flags."""

    operation: ListOperation
    channel_ids: tuple[str, ...]
    bounds: TimeBounds = ALL_DATES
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


class CoreProvider:
    """An in-memory, read-only ``ChatProvider`` that logs every call in order,
    and lists nothing: what a provider must implement, and no more.

    Unless told otherwise it signs in as items.py's ``ME`` and holds GENERAL.
    ``resolve_channels`` keeps the channels an inclusion ``selects``, by ID
    or name, and subtracts those an exclusion selects. A listing returns the stored
    items of the listed channels, every stored item when ``overshare`` is set
    (the engine owns the final scope), and with ``honour_bounds`` only items
    inside the time bounds it received. ``notes`` are sent as discovery notes
    whenever their channel is listed. What it lists and changes is what its
    class implements, through the mixins below. ``limitations`` start as
    none; a fake class or a test may declare some.
    """

    limitations: tuple[Limitation, ...] = ()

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
        self.honour_bounds = False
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
        # The latest resolution's channels, each with the position of the
        # first inclusion that selected it (``InclusionMatching``).
        self.first_inclusions_found: dict[str, int] = {}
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
        found: dict[str, int] = {}
        for channel in self.channels:
            positions = [
                position
                for position, reference in enumerate(include)
                if self.selects(channel, reference)
            ]
            if positions and not any(
                self.selects(channel, reference) for reference in exclude
            ):
                found[channel.id] = positions[0]
        self.first_inclusions_found = found
        return [
            channel
            for channel in self.channels
            if channel.id in self.first_inclusions_found
        ]

    def selects(self, channel: Channel, reference: ChannelReference) -> bool:
        """Whether ``reference`` selects ``channel``: by its ID or name."""
        return reference in {channel.id, channel.name}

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
        names = {channel.id: channel.name for channel in self.channels}
        for channel_id in listing.channel_ids:
            for kind in self.notes.get(channel_id, ()):
                notify_discovery_note(
                    DiscoveryNote(
                        kind=kind,
                        channel_id=channel_id,
                        channel_name=names.get(channel_id),
                    )
                )
        if self.listing_error is not None:
            raise self.listing_error

    def _returns(self, in_scope: bool, created_at: datetime, listing: Listing) -> bool:
        return (in_scope or self.overshare) and (
            not self.honour_bounds or listing.bounds.contains(created_at)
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


class FakeProvider(CoreProvider):
    """``CoreProvider`` that lists its messages, the usual shared fake."""

    async def list_messages(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        bounds: TimeBounds = ALL_DATES,
    ) -> list[Message]:
        """Lists channel by channel, logging one listing for each; scheduled
        messages are left to ``ScheduledListing``."""
        found: list[Message] = []
        for channel in channels:
            listing = Listing(
                operation="list_messages", channel_ids=(channel.id,), bounds=bounds
            )
            self._listed(listing)
            found.extend(
                message
                for message in self.messages
                if not message.scheduled
                and self._returns(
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


class ScheduledListing(CoreProvider):
    async def list_scheduled_messages(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        bounds: TimeBounds = ALL_DATES,
    ) -> list[Message]:
        """The scheduled ones of its messages, in one listing of every
        channel."""
        listing = Listing(
            operation="list_scheduled_messages",
            channel_ids=tuple(channel.id for channel in channels),
            bounds=bounds,
        )
        self._listed(listing)
        return [
            message
            for message in self.messages
            if message.scheduled
            and self._returns(
                message.channel_id in listing.channel_ids, message.created_at, listing
            )
        ]


class ScheduledDeleting(CoreProvider):
    async def delete_scheduled_message(self, message: Message) -> DeleteOutcome:
        reply = await self._change(scheduled_deletion(message.id), message, "deleted")
        return cast("DeleteOutcome", reply)


class FileListing(CoreProvider):
    async def list_files(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        files_scope: FileScope,
        bounds: TimeBounds = ALL_DATES,
    ) -> list[File]:
        """Lists channel by channel, logging one listing for each; the orphans
        of ``files_scope`` are logged as one listing more, with no channels."""
        found: list[File] = []
        if files_scope != "channels":
            listing = Listing(
                operation="list_files",
                channel_ids=(),
                bounds=bounds,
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
                bounds=bounds,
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


class InclusionMatching(CoreProvider):
    """Says which inclusion of its latest resolution selected each channel."""

    async def first_inclusions(
        self, channels: Sequence[Channel]
    ) -> dict[OpaqueId, int]:
        found = self.first_inclusions_found
        return {
            channel.id: found[channel.id] for channel in channels if channel.id in found
        }


class ReactionListing(CoreProvider):
    async def list_reactions(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        bounds: TimeBounds = ALL_DATES,
        scan: bool = False,
    ) -> list[Reaction]:
        listing = Listing(
            operation="list_reactions",
            channel_ids=tuple(channel.id for channel in channels),
            bounds=bounds,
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

    async def reference_kinds(
        self, references: Sequence[ChannelReference]
    ) -> list[ReferenceKind]:
        """A reference ``resolution`` answers with None is a set when it
        starts ``set:`` and a pattern otherwise, and one it answers with the
        channel of that ID is an ID; any other is a name."""
        return [self._reference_kind(reference) for reference in references]

    def _reference_kind(self, reference: ChannelReference) -> ReferenceKind:
        if reference not in self.resolution:
            return "name"
        channel = self.resolution[reference]
        if channel is None:
            return "set" if reference.startswith("set:") else "pattern"
        return "id" if channel.id == reference else "name"


class DeleteOnlyProvider(MessageDeleting):
    """Deletes messages and cannot redact them."""


class DeletingRedactingProvider(MessageDeleting, MessageRedacting):
    """Deletes and redacts messages."""


def in_general(*messages: Message) -> DeletingRedactingProvider:
    """A provider that deletes and redacts, holding my ``messages`` in
    #general."""
    return DeletingRedactingProvider(
        identity=items.ME, channels=[items.GENERAL], messages=list(messages)
    )


class SchedulingProvider(
    MessageDeleting, MessageRedacting, ScheduledListing, ScheduledDeleting
):
    """Deletes and redacts messages, and lists and deletes scheduled ones."""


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
    removed: int = 0
    already_gone: int = 0
    failed: int = 0


def progress_counts(progress: CleanupProgress) -> ProgressCounts:
    return ProgressCounts(
        processed=progress.processed,
        deleted=progress.deleted,
        redacted=progress.redacted,
        removed=progress.removed,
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
            event.deleted
            + event.redacted
            + event.removed
            + event.already_gone
            + event.failed
        )
        assert 0 <= event.processed <= event.eligible
        assert all(
            type(value) is int
            for value in (
                event.eligible,
                event.processed,
                event.deleted,
                event.redacted,
                event.removed,
                event.already_gone,
                event.failed,
            )
        )


async def other_parameters(item: object, reason: str) -> NoReturn:
    """A provider method written against another version of its protocol."""
    raise AssertionError("A method with other parameters must never be called")
