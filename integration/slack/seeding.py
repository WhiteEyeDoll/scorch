"""Disposable test data: messages, shapes, thread replies, uploads, and reactions.

Slack's live tests seed their channels with this, and ``create_test_data.py``
is a command over it. Every item is one creation, sent once and in order. A
manifest on disk records each request before it is sent and what it created
once Slack answers: a run that stops shows what may exist, and nothing is ever
sent twice. Nothing here edits or deletes data it did not create in the same
run.
"""

import json
import os
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from functools import partial
from pathlib import Path
from typing import Annotated, Literal

from pydantic import (
    MISSING,
    AfterValidator,
    Field,
    JsonValue,
    StrictBool,
    ValidationError,
)
from slack_sdk.web.async_client import AsyncWebClient
from slack_sdk.web.async_slack_response import AsyncSlackResponse

from scorch.cli.config import write_private_atomically
from scorch.errors import ChatError
from scorch.models import Record
from scorch.providers.models import Identity
from scorch.providers.slack.boundary import ok_response
from scorch.providers.slack.channel_resolution import resolve_channels
from scorch.providers.slack.payloads import (
    Array,
    ChannelId,
    Count,
    FileId,
    SlackPayload,
    SlackTimestamp,
    UserId,
)
from scorch.providers.slack.registration import validate_credentials
from scorch.providers.slack.selectors import parse_selection
from scorch.providers.slack.session import open_client
from scorch.providers.slack.validation import CHANNEL_ID, valid_emoji_name
from scorch.values import Choice

# Opens an SDK client for a sign-in's credentials, with a request timeout.
type Connect = Callable[
    [Mapping[str, str], float], AbstractAsyncContextManager[AsyncWebClient]
]


@asynccontextmanager
async def connect(
    credentials: Mapping[str, str], timeout: float
) -> AsyncGenerator[AsyncWebClient]:
    """The SDK client for saved credentials, opened as Scorch opens its own."""
    checked = validate_credentials(credentials)
    async with open_client(
        checked.token, cookie=checked.cookie, timeout=timeout
    ) as client:
        yield client


class SeedError(ChatError):
    """Seeding refused or stopped; the message is safe to show."""


type ItemKind = Literal["message", "reply", "shape", "file", "reaction"]
# Every shape, in the order a channel receives them.
type Shape = Literal[
    "nonlatin",
    "mrkdwn",
    "long",
    "emoji",
    "mentions",
    "link",
    "blocks",
    "attachments",
    "edited",
    "pinned",
    "me_message",
]
SHAPES = Choice[Shape](Shape).values
# A second request on a created shape.
type FollowUp = Literal["edit", "pin"]
_FOLLOW_UPS: Mapping[Shape, FollowUp] = {"edited": "edit", "pinned": "pin"}
# Shapes that only add text to the message.
_TEXT_SHAPES: Mapping[Shape, str] = {
    "nonlatin": "非ラテン文字 ääkkösiä Кириллица",
    "mrkdwn": "*bold* _italic_ ~strike~ `code`\n> quote\n• bullet",
    "long": "lorem ipsum " * 290,
    "emoji": ":fire: :wave: 🔥🧯",
}

type Positive = Annotated[int, Field(gt=0)]


def _emoji(name: str) -> str:
    if not valid_emoji_name(name):
        raise ValueError("Not an emoji name.")
    return name


type EmojiName = Annotated[str, AfterValidator(_emoji)]


class ChannelCount(Record):
    """How many numbered messages one channel reference receives."""

    channel: str
    count: Positive


class SeededChannel(Record):
    """A resolved channel and how many numbered messages it receives."""

    channel_id: ChannelId
    name: str
    count: Positive


class SeedPlan(Record):
    """What each channel receives besides its numbered messages."""

    shapes: bool = False
    # Replies under the channel's first numbered message.
    threads: Count = 0
    files: Count = 0
    # Reactions added to every numbered message.
    reactions: tuple[EmojiName, ...] = ()

    def total(self, channels: Sequence[SeededChannel]) -> int:
        """How many items this plan creates in ``channels``."""
        return sum(
            channel.count * (1 + len(self.reactions))
            + (len(SHAPES) if self.shapes else 0)
            + self.threads
            + self.files
            for channel in channels
        )


class Posted(Record):
    """A created message: its exact Slack timestamp and its author."""

    timestamp: SlackTimestamp
    user_id: UserId


class SeedItem(Record):
    """One creation; unset fields are left out of the manifest.

    A pending item is what is about to be sent; its confirmed copy adds what
    Slack answered (the author and timestamp, or the file ID).
    """

    kind: ItemKind
    channel_id: ChannelId
    number: int
    text: str
    # A reply's thread.
    thread: SlackTimestamp | None = None
    shape: Shape | None = None
    filename: str | None = None
    # A created message's timestamp; for a reaction, its message's.
    timestamp: SlackTimestamp | None = None
    user_id: UserId | None = None
    file_id: FileId | None = None
    # A second request on the created shape. While it is pending, the record
    # repeats the created message, so it is never taken for an unconfirmed one.
    follow_up: FollowUp | None = None

    def posted(self, answer: Posted) -> SeedItem:
        return self.model_copy(
            update={"timestamp": answer.timestamp, "user_id": answer.user_id}
        )

    def uploaded(self, file_id: str) -> SeedItem:
        return self.model_copy(update={"file_id": file_id})


class ManifestData(Record):
    """What one run was asked to create, and how far it got."""

    batch: str
    workspace: str
    team_id: str
    user_id: str
    channels: tuple[SeededChannel, ...]
    plan: SeedPlan
    requested: int
    confirmed: tuple[SeedItem, ...] = ()
    pending: SeedItem | None = None
    status: Literal["posting", "complete", "stopped"] = "posting"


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

        ``confirmed`` completes the item from Slack's answer; without it, the
        pending item is recorded as it is.
        """
        self._update(pending=pending)
        answer = await request()
        item = pending if confirmed is None else confirmed(answer)
        self._update(confirmed=(*self.data.confirmed, item), pending=None)
        return answer

    async def follow_up(
        self, step: FollowUp, request: Callable[[], Awaitable[None]]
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


# --- Slack's answers ------------------------------------------------------------


class _ChannelDetails(SlackPayload):
    id: ChannelId
    # Absent flags are not proof, so they fail the preflight.
    is_archived: StrictBool | None = None
    is_member: StrictBool | None = None


class _ChannelInfo(SlackPayload):
    channel: _ChannelDetails


class _PostedMessage(SlackPayload):
    user: UserId
    type: Literal["message"] = "message"
    # Compared with the answer's own, when present.
    ts: JsonValue | MISSING = MISSING
    channel: JsonValue | MISSING = MISSING


class _Created(SlackPayload):
    channel: ChannelId
    ts: SlackTimestamp


class _PostAnswer(_Created):
    message: _PostedMessage

    def confirms(self, channel_id: str) -> bool:
        return (
            self.channel == channel_id
            and self.message.ts in (MISSING, self.ts)
            and self.message.channel in (MISSING, channel_id)
        )


class Upload(SlackPayload):
    """A file as an upload's answer and ``files.list`` name it: only its ID."""

    id: FileId


class _UploadAnswer(SlackPayload):
    files: Annotated[Array[Upload], Field(min_length=1, max_length=1)]


async def _answer[Payload: SlackPayload](
    request: Awaitable[AsyncSlackResponse], model: type[Payload], what: str
) -> Payload:
    """Slack's definitive answer as ``model``; anything else leaves it ambiguous."""
    response = await ok_response(request)
    try:
        return model.model_validate(response.data)
    except ValidationError:
        raise SeedError(f"Invalid {what} response; outcome is ambiguous.") from None


class _Message(Record):
    """What one ``chat.postMessage`` sends."""

    text: str
    # Rich content besides the text, built from it.
    extra: Literal["blocks", "attachments"] | None = None
    unfurl: bool = False
    link_names: bool = False


def _blocks(text: str) -> list[dict[str, object]]:
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": f"{text} *section*"}},
        {"type": "divider"},
    ]


def _attachments(text: str) -> list[dict[str, object]]:
    return [{"color": "#ed822e", "title": "attached", "text": f"{text} attachment"}]


class SlackSeeder:
    """Slack's creation requests, over a caller-owned SDK client."""

    def __init__(self, client: AsyncWebClient, identity: Identity) -> None:
        self.client = client
        self.identity = identity

    async def resolve(self, requested: Sequence[ChannelCount]) -> list[SeededChannel]:
        """Each reference's channel, which must be joined and unarchived."""
        channels = await resolve_channels(
            self.client,
            parse_selection([entry.channel for entry in requested]),
            team_id=self.identity.workspace_id,
        )
        if len({channel.id for channel in channels}) != len(requested):
            raise SeedError(
                "Two channel references resolve to the same channel; use one pair "
                "per channel."
            )
        seeded = []
        for entry in requested:
            matches = [
                channel
                for channel in channels
                if entry.channel
                == (channel.id if CHANNEL_ID.matches(entry.channel) else channel.name)
            ]
            if len(matches) != 1:
                raise SeedError(
                    "Slack returned inconsistent channel resolution; nothing was "
                    "posted."
                )
            channel = matches[0]
            await self._require_joined(channel.id)
            seeded.append(
                SeededChannel(
                    channel_id=channel.id, name=channel.name, count=entry.count
                )
            )
        return seeded

    async def _require_joined(self, channel_id: str) -> None:
        info = await _answer(
            self.client.conversations_info(channel=channel_id),
            _ChannelInfo,
            "channel details",
        )
        details = info.channel
        if details.id != channel_id:
            raise SeedError("Slack returned another channel's details.")
        if details.is_archived is not False or details.is_member is not True:
            raise SeedError(
                "Every target must be an accessible, unarchived channel you have "
                "joined."
            )

    async def post_message(
        self, channel_id: str, text: str, *, thread: str | None = None
    ) -> Posted:
        return await self._post(channel_id, _Message(text=text), thread=thread)

    async def _post(
        self, channel_id: str, message: _Message, *, thread: str | None = None
    ) -> Posted:
        answer = await _answer(
            self.client.chat_postMessage(
                channel=channel_id,
                text=message.text,
                blocks=_blocks(message.text) if message.extra == "blocks" else None,
                attachments=(
                    _attachments(message.text)
                    if message.extra == "attachments"
                    else None
                ),
                unfurl_links=message.unfurl,
                unfurl_media=message.unfurl,
                link_names=message.link_names,
                thread_ts=thread,
            ),
            _PostAnswer,
            "posted message",
        )
        if not answer.confirms(channel_id):
            raise SeedError("Invalid posted message response; outcome is ambiguous.")
        return Posted(timestamp=answer.ts, user_id=answer.message.user)

    async def post_shape(self, channel_id: str, shape: Shape, text: str) -> Posted:
        if shape == "me_message":
            answer = await _answer(
                self.client.chat_meMessage(channel=channel_id, text=text),
                _Created,
                "me-message",
            )
            if answer.channel != channel_id:
                raise SeedError("Invalid me-message response; outcome is ambiguous.")
            # Slack's answer names no author; the client's account posted it.
            return Posted(timestamp=answer.ts, user_id=self.identity.user_id)
        return await self._post(channel_id, self._shaped(channel_id, shape, text))

    def _shaped(self, channel_id: str, shape: Shape, text: str) -> _Message:
        match shape:
            case "mentions":
                return _Message(
                    text=f"{text} <@{self.identity.user_id}> <#{channel_id}>",
                    link_names=True,
                )
            case "link":
                return _Message(text=f"{text} https://example.com/scorch", unfurl=True)
            case "blocks" | "attachments":
                return _Message(text=text, extra=shape)
        extra = _TEXT_SHAPES.get(shape)
        return _Message(text=text if extra is None else f"{text} {extra}")

    async def finish_shape(
        self, channel_id: str, step: FollowUp, timestamp: str, *, text: str
    ) -> None:
        if step == "pin":
            await ok_response(
                self.client.pins_add(channel=channel_id, timestamp=timestamp)
            )
            return
        edited = await _answer(
            self.client.chat_update(
                channel=channel_id, ts=timestamp, text=f"{text} (edited)"
            ),
            _Created,
            "edit",
        )
        if (edited.channel, edited.ts) != (channel_id, timestamp):
            raise SeedError("Invalid edit response; outcome is ambiguous.")

    async def upload_file(
        self, channel_id: str, filename: str, content: str, *, comment: str
    ) -> str:
        answer = await _answer(
            self.client.files_upload_v2(
                channel=channel_id,
                content=content,
                filename=filename,
                title=filename,
                initial_comment=comment,
            ),
            _UploadAnswer,
            "file upload",
        )
        return answer.files[0].id

    async def add_reaction(self, channel_id: str, timestamp: str, name: str) -> None:
        await ok_response(
            self.client.reactions_add(
                channel=channel_id, timestamp=timestamp, name=name
            )
        )


# --- Creation ------------------------------------------------------------------


class _Poster:
    """Creates one manifest's items through a seeder, recording each request."""

    def __init__(
        self,
        seeder: SlackSeeder,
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
        """Create one message; its timestamp, once its author is the expected one."""
        posted = await self.manifest.send(pending, request, pending.posted)
        if posted.user_id != self.manifest.data.user_id:
            raise SeedError(
                "A posted message had an unexpected author; stopped after recording it."
            )
        self.progress()
        return posted.timestamp

    async def messages(self, channel: SeededChannel) -> str:
        """The numbered messages and their reactions; the first one's timestamp."""
        channel_id = channel.channel_id
        timestamps = []
        for number in range(1, channel.count + 1):
            text = (
                f"Scorch cleanup test {number:03d}/{channel.count} | "
                f"{self.batch} | disposable test message"
            )
            pending = SeedItem(
                kind="message", channel_id=channel_id, number=number, text=text
            )
            timestamp = await self.post(
                pending, partial(self.seeder.post_message, channel_id, text)
            )
            timestamps.append(timestamp)
            for name in self.plan.reactions:
                reaction = SeedItem(
                    kind="reaction",
                    channel_id=channel_id,
                    number=number,
                    text=name,
                    timestamp=timestamp,
                )
                await self.manifest.send(
                    reaction,
                    partial(self.seeder.add_reaction, channel_id, timestamp, name),
                )
                self.progress()
        return timestamps[0]

    async def shapes(self, channel: SeededChannel) -> None:
        channel_id = channel.channel_id
        for number, shape in enumerate(SHAPES, start=1):
            text = f"Scorch shape {shape} | {self.batch} | disposable test message"
            pending = SeedItem(
                kind="shape",
                channel_id=channel_id,
                number=number,
                text=text,
                shape=shape,
            )
            timestamp = await self.post(
                pending, partial(self.seeder.post_shape, channel_id, shape, text)
            )
            step = _FOLLOW_UPS.get(shape)
            if step is not None:
                await self.manifest.follow_up(
                    step,
                    partial(
                        self.seeder.finish_shape, channel_id, step, timestamp, text=text
                    ),
                )

    async def replies(self, channel: SeededChannel, *, thread: str) -> None:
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
                thread=thread,
            )
            await self.post(
                pending,
                partial(self.seeder.post_message, channel_id, text, thread=thread),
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
    seeder: SlackSeeder,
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
            await poster.replies(channel, thread=first)
            await poster.files(channel)
    except BaseException:
        # Uncertain-outcome boundary: the pending request may already have
        # created its item. It stays recorded, and nothing after it is sent.
        with suppress(OSError):
            manifest.finish("stopped")
        raise
    manifest.finish("complete")
