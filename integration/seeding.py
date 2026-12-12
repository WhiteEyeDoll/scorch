"""Disposable test data: messages, shapes, replies, uploads, and reactions.

The provider-neutral part of seeding: what a run creates, the manifest that
records it, and the order items are created in. Each provider's seeder, such
as ``integration.slack.seeding``'s, sends the requests, and its ``SEEDING``
tells ``integration.create_test_data`` how to open one. Every item is one
creation, sent once and in order. A manifest on disk records each request
before it is sent and what it created once the service answers: a run that
stops shows what may exist, and nothing is ever sent twice. Nothing here
edits or deletes data it did not create in the same run.
"""

import json
import os
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from functools import partial
from pathlib import Path
from typing import Annotated, Literal, Protocol

from pydantic import Field

from integration.target import Connect
from scorch.application.config import WorkspaceSelection, write_private_atomically
from scorch.errors import ChatError
from scorch.models import Record
from scorch.providers.events import Conversation
from scorch.providers.models import Identity, OpaqueId


class SeedError(ChatError):
    """Seeding refused or stopped; the message is safe to show."""


type ItemKind = Literal["message", "reply", "shape", "file", "reaction"]
# The shapes every provider's seeder posts after its own, in this order: a
# long message, emoji, mentions of the user, and a link.
type CommonShape = Literal["long", "emoji", "mentions", "link"]
type Positive = Annotated[int, Field(gt=0)]
type Count = Annotated[int, Field(ge=0)]


class ChannelCount(Record):
    """How many numbered messages one channel reference receives."""

    channel: Annotated[str, Field(min_length=1)]
    count: Positive


class SeededChannel(Record):
    """A resolved channel and how many numbered messages it receives."""

    channel_id: OpaqueId
    name: str
    count: Positive

    @classmethod
    def of(cls, channel: Conversation, entry: ChannelCount) -> SeededChannel:
        """``channel``, resolved from ``entry``'s reference, with its count."""
        return cls(channel_id=channel.id, name=channel.name, count=entry.count)


def require_distinct(requested: Sequence[ChannelCount], ids: Iterable[str]) -> None:
    """Refuse two of the ``requested`` references that resolved to one of
    ``ids``, the channels they resolved to."""
    if len(set(ids)) != len(requested):
        raise SeedError(
            "Two channel references resolve to the same channel; use one pair "
            "per channel."
        )


class SeedPlan(Record):
    """What each channel receives besides its numbered messages."""

    shapes: bool = False
    # Replies to the channel's first numbered message.
    threads: Count = 0
    files: Count = 0
    # Emoji names added to every numbered message; the provider checks them.
    reactions: tuple[str, ...] = ()

    def total(self, channels: Sequence[SeededChannel], *, shapes: Sequence[str]) -> int:
        """How many items this plan creates in ``channels``, one message of
        each of ``shapes``, the provider's, with ``shapes`` set."""
        return sum(
            channel.count * (1 + len(self.reactions))
            + (len(shapes) if self.shapes else 0)
            + self.threads
            + self.files
            for channel in channels
        )


class Posted(Record):
    """A created message: its ID, as Scorch names it, and its author."""

    message_id: OpaqueId
    user_id: OpaqueId


class Uploaded(Record):
    """A created upload, and the message that shares it where the provider
    shares an upload through a message of its own."""

    file_id: OpaqueId
    message_id: OpaqueId | None = None


class SeedItem(Record):
    """One creation; unset fields are left out of the manifest.

    A pending item is what is about to be sent; its confirmed copy adds what
    the service answered (the message and its author, or the upload).
    """

    kind: ItemKind
    channel_id: OpaqueId
    number: int
    text: str
    # The message a reply answers.
    reply_to: OpaqueId | None = None
    # One of the provider's shapes.
    shape: str | None = None
    filename: str | None = None
    # A created message's ID; for a reaction, its message's; for an upload,
    # the message that shares it, if the provider sent one.
    message_id: OpaqueId | None = None
    user_id: OpaqueId | None = None
    file_id: OpaqueId | None = None
    # A second request on the created shape, one of the provider's. While it
    # is pending, the record repeats the created message, so it is never
    # taken for an unconfirmed one.
    follow_up: str | None = None

    def posted(self, answer: Posted) -> SeedItem:
        return self.model_copy(
            update={"message_id": answer.message_id, "user_id": answer.user_id}
        )

    def uploaded(self, answer: Uploaded) -> SeedItem:
        return self.model_copy(
            update={"file_id": answer.file_id, "message_id": answer.message_id}
        )


class ManifestData(Record):
    """What one run was asked to create, and how far it got."""

    batch: str
    provider: str
    workspace: str
    workspace_id: OpaqueId
    user_id: OpaqueId
    channels: tuple[SeededChannel, ...]
    plan: SeedPlan
    requested: int
    confirmed: tuple[SeedItem, ...] = ()
    pending: SeedItem | None = None
    status: Literal["posting", "complete", "stopped"] = "posting"


def planned(
    seeder: Seeder,
    channels: Sequence[SeededChannel],
    plan: SeedPlan,
    *,
    batch: str,
    selection: WorkspaceSelection,
) -> ManifestData:
    """What a run of ``plan`` in ``channels`` creates as ``seeder``'s account
    in the workspace ``selection`` names, before anything is created."""
    identity = seeder.identity
    return ManifestData(
        batch=batch,
        provider=selection.provider,
        workspace=selection.workspace,
        workspace_id=identity.workspace_id,
        user_id=identity.user_id,
        channels=tuple(channels),
        plan=plan,
        requested=plan.total(channels, shapes=seeder.shapes),
    )


class Manifest:
    """The run's manifest file, rewritten before each request and after its answer.

    Each write is a private atomic replacement. ``data`` changes only once its
    write succeeded, so an answer not yet on disk is never counted as
    confirmed, and the pending request stays recorded instead.
    """

    def __init__(self, path: Path, data: ManifestData) -> None:
        """Create the manifest; an existing file, or a link, is never replaced."""
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        except FileExistsError:
            raise SeedError(
                "Manifest already exists; choose a new path. It was not overwritten."
            ) from None
        self.path = path
        self.data = data
        self._write(data)

    def _write(self, data: ManifestData) -> None:
        text = json.dumps(
            data.model_dump(mode="json", exclude_none=True),
            indent=2,
            ensure_ascii=False,
        )
        write_private_atomically(self.path, f"{text}\n", prefix=".scorch-seed-")
        self.data = data

    def _update(self, **changes: object) -> None:
        # Every value is an already validated item or tuple of them.
        self._write(self.data.model_copy(update=changes))

    async def send[Answer](
        self,
        pending: SeedItem,
        request: Callable[[], Awaitable[Answer]],
        confirmed: Callable[[Answer], SeedItem] | None = None,
    ) -> Answer:
        """Record ``pending``, send ``request`` once, then record what it created.

        ``confirmed`` completes the item from the service's answer; without
        it, the pending item is recorded as it is.
        """
        self._update(pending=pending)
        answer = await request()
        item = pending if confirmed is None else confirmed(answer)
        self._update(confirmed=(*self.data.confirmed, item), pending=None)
        return answer

    async def follow_up(
        self, step: str, request: Callable[[], Awaitable[None]]
    ) -> None:
        """Record ``step`` on the last created item, send it once, record it done."""
        created = self.data.confirmed[-1]
        self._update(
            pending=created.model_copy(update={"user_id": None, "follow_up": step})
        )
        await request()
        self._update(
            confirmed=(
                *self.data.confirmed[:-1],
                created.model_copy(update={"follow_up": step}),
            ),
            pending=None,
        )

    def finish(self, status: Literal["complete", "stopped"]) -> None:
        self._update(status=status)


class OwnSeeder[Client]:
    """What every provider's seeder holds: the client it sends its requests
    with, and the account they create items as."""

    def __init__(self, client: Client, identity: Identity) -> None:
        self.client = client
        self.identity = identity


class Seeder(Protocol):
    """One provider's creation requests, as the account ``identity``.

    Each method sends what it creates once; an answer that does not confirm
    the creation raises, leaving its item pending.
    """

    @property
    def identity(self) -> Identity:
        """The account the seeder posts as."""
        ...

    @property
    def shapes(self) -> Sequence[str]:
        """Every shape, in the order a channel receives them."""
        ...

    @property
    def follow_ups(self) -> Mapping[str, str]:
        """The second request each shape that needs one takes, by shape."""
        ...

    async def resolve(self, requested: Sequence[ChannelCount]) -> list[SeededChannel]:
        """Each reference's channel, in order, once it is one to post in."""
        ...

    async def post_message(
        self, channel_id: str, text: str, *, reply_to: str | None = None
    ) -> Posted:
        """A plain message, or a reply to the message ``reply_to``."""
        ...

    async def post_shape(self, channel: SeededChannel, shape: str, text: str) -> Posted:
        """A message of ``shape``."""
        ...

    async def finish_shape(
        self, channel_id: str, step: str, message_id: str, *, text: str
    ) -> None:
        """The follow-up ``step`` on the shape just created, ``message_id``."""
        ...

    async def upload_file(
        self, channel_id: str, filename: str, content: str, *, comment: str
    ) -> Uploaded:
        """A small upload shared in the channel, with ``comment``."""
        ...

    async def add_reaction(self, channel_id: str, message_id: str, name: str) -> None:
        """The emoji ``name`` on the message ``message_id``."""
        ...


class ProviderSeeding[Client](Record):
    """What the test-data command needs of one provider's seeding: each
    provider's seeding module names its own as ``SEEDING``."""

    # Opens the provider's client for saved credentials.
    connect: Connect[Client]
    # The seeder for an open client, once it read the client's account.
    seeder: Callable[[Client], Awaitable[Seeder]]
    # A reference in the provider's syntax as the one form that names a
    # channel by its name or ID; None for any other reference.
    channel: Callable[[str], str | None]
    # Whether a name is one the provider's emoji could have.
    emoji: Callable[[str], bool]


# --- Creation ------------------------------------------------------------------


class _Poster:
    """Creates one manifest's items through a seeder, recording each request."""

    def __init__(
        self,
        seeder: Seeder,
        manifest: Manifest,
        progress: Callable[[int, int], None] | None,
    ) -> None:
        self.seeder = seeder
        self.manifest = manifest
        self.batch = manifest.data.batch
        self.plan = manifest.data.plan
        self._progress = progress

    def progress(self) -> None:
        if self._progress is not None:
            data = self.manifest.data
            self._progress(len(data.confirmed), data.requested)

    async def post(
        self, pending: SeedItem, request: Callable[[], Awaitable[Posted]]
    ) -> str:
        """Create one message; its ID, once its author is the expected one."""
        posted = await self.manifest.send(pending, request, pending.posted)
        if posted.user_id != self.manifest.data.user_id:
            raise SeedError(
                "A posted message had an unexpected author; stopped after recording it."
            )
        self.progress()
        return posted.message_id

    async def messages(self, channel: SeededChannel) -> str:
        """The numbered messages and their reactions; the first one's ID."""
        channel_id = channel.channel_id
        created = []
        for number in range(1, channel.count + 1):
            text = (
                f"Scorch cleanup test {number:03d}/{channel.count} | "
                f"{self.batch} | disposable test message"
            )
            pending = SeedItem(
                kind="message", channel_id=channel_id, number=number, text=text
            )
            message_id = await self.post(
                pending, partial(self.seeder.post_message, channel_id, text)
            )
            created.append(message_id)
            for name in self.plan.reactions:
                reaction = SeedItem(
                    kind="reaction",
                    channel_id=channel_id,
                    number=number,
                    text=name,
                    message_id=message_id,
                )
                await self.manifest.send(
                    reaction,
                    partial(self.seeder.add_reaction, channel_id, message_id, name),
                )
                self.progress()
        return created[0]

    async def shapes(self, channel: SeededChannel) -> None:
        channel_id = channel.channel_id
        for number, shape in enumerate(self.seeder.shapes, start=1):
            text = f"Scorch shape {shape} | {self.batch} | disposable test message"
            pending = SeedItem(
                kind="shape",
                channel_id=channel_id,
                number=number,
                text=text,
                shape=shape,
            )
            message_id = await self.post(
                pending, partial(self.seeder.post_shape, channel, shape, text)
            )
            step = self.seeder.follow_ups.get(shape)
            if step is not None:
                await self.manifest.follow_up(
                    step,
                    partial(
                        self.seeder.finish_shape,
                        channel_id,
                        step,
                        message_id,
                        text=text,
                    ),
                )

    async def replies(self, channel: SeededChannel, *, reply_to: str) -> None:
        channel_id = channel.channel_id
        count = self.plan.threads
        for number in range(1, count + 1):
            text = (
                f"Scorch thread reply {number:03d}/{count} | {self.batch} | "
                "disposable test message"
            )
            pending = SeedItem(
                kind="reply",
                channel_id=channel_id,
                number=number,
                text=text,
                reply_to=reply_to,
            )
            await self.post(
                pending,
                partial(self.seeder.post_message, channel_id, text, reply_to=reply_to),
            )

    async def files(self, channel: SeededChannel) -> None:
        channel_id = channel.channel_id
        count = self.plan.files
        for number in range(1, count + 1):
            filename = f"{self.batch}-{number:03d}.txt"
            text = f"Scorch test file {number:03d}/{count} | {self.batch}"
            pending = SeedItem(
                kind="file",
                channel_id=channel_id,
                number=number,
                text=text,
                filename=filename,
            )
            await self.manifest.send(
                pending,
                partial(
                    self.seeder.upload_file,
                    channel_id,
                    filename,
                    f"{text}\n",
                    comment=text,
                ),
                pending.uploaded,
            )
            self.progress()


async def post_items(
    seeder: Seeder,
    manifest: Manifest,
    *,
    progress: Callable[[int, int], None] | None = None,
) -> None:
    """Create every planned item in order, one recorded request at a time.

    ``progress`` receives the confirmed and requested counts after each item.
    """
    poster = _Poster(seeder, manifest, progress)
    try:
        for channel in manifest.data.channels:
            first = await poster.messages(channel)
            if poster.plan.shapes:
                await poster.shapes(channel)
            await poster.replies(channel, reply_to=first)
            await poster.files(channel)
    except BaseException:
        # Uncertain-outcome boundary: the pending request may already have
        # created its item. It stays recorded, and nothing after it is sent.
        with suppress(OSError):
            manifest.finish("stopped")
        raise
    manifest.finish("complete")
