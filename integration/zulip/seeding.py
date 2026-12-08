"""Zulip's part of seeding disposable test data: its shapes, and the requests
that create each item.

``integration.create_test_data`` opens a ``ZulipSeeder`` through ``SEEDING``;
``integration.seeding`` keeps the manifest and the order of the items.

Zulip has topics rather than threads. Numbered messages, shapes, and uploads
go to the topic ``TOPIC``; a reply goes to a topic of its own, named after the
message it answers, so a cleanup has to read every topic of a channel to find
it. An upload is shared the only way Zulip shares one, by a message that
links it, and that message is part of the upload's item.
"""

import asyncio
import io
import json
import re
from collections.abc import Mapping, Sequence
from typing import Annotated, Any, Literal

from pydantic import Field, StrictBool, ValidationError

from integration.seeding import (
    ChannelCount,
    Posted,
    ProviderSeeding,
    SeededChannel,
    SeedError,
    Uploaded,
)
from integration.zulip.target import connect
from scorch.errors import RefusedInputError
from scorch.models import Array
from scorch.providers.events import RATE_LIMITS, wait_out
from scorch.providers.models import Identity
from scorch.providers.zulip.boundary import RATE_LIMITED, read
from scorch.providers.zulip.catalog import channel_id
from scorch.providers.zulip.channel_resolution import resolve_literals
from scorch.providers.zulip.errors import adapter_error, refusal
from scorch.providers.zulip.identity import AccountReader
from scorch.providers.zulip.payloads import (
    Attachments,
    OwnUser,
    Reply,
    ZulipPayload,
)
from scorch.providers.zulip.selectors import parse_references, parse_selector
from scorch.providers.zulip.session import ZulipClient
from scorch.providers.zulip.validation import ZulipId, require_id
from scorch.values import Choice

# Where numbered messages, shapes, and uploads go.
TOPIC = "scorch test data"
# Every shape, in the order a channel receives them.
type Shape = Literal[
    "nonlatin",
    "markdown",
    "code_block",
    "long",
    "emoji",
    "mentions",
    "link",
    "spoiler",
    "poll",
    "edited",
    "starred",
    "me_message",
]
SHAPES = Choice[Shape](Shape).values
# A second request on a created shape.
type FollowUp = Literal["edit", "star"]
_FOLLOW_UPS: Mapping[str, FollowUp] = {"edited": "edit", "starred": "star"}
# Shapes that only add Zulip markup to the message.
_TEXT_SHAPES: Mapping[str, str] = {
    "nonlatin": " 非ラテン文字 ääkkösiä Кириллица",
    "markdown": " **bold** *italic* ~~strike~~ `code`\n> quote\n* bullet",
    "code_block": '\n```python\nprint("scorch")\n```',
    "long": " " + "lorem ipsum " * 290,
    "emoji": " :fire: :wave: 🔥🧯",
    "link": " https://example.com/scorch",
    "spoiler": "\n```spoiler Scorch spoiler\nhidden test text\n```",
}
# Zulip's emoji names: its own, and custom ones, in lower case.
_EMOJI_NAME = re.compile(r"[0-9a-z_+\-]{1,60}")
# Where the server keeps uploads; a link to one starts so.
_UPLOADS = "/user_uploads/"


def channel_reference(reference: str) -> str | None:
    """A channel's name, without its optional ``#``, or ``id:`` and its ID,
    as Zulip's channel syntax reads them; None for a direct message, a set,
    a pattern, or anything else."""
    try:
        selector = parse_selector(reference)
    except RefusedInputError:
        return None
    if selector.kind == "name":
        return selector.value
    if selector.kind == "id":
        return channel_id(selector.ids[0])
    return None


def valid_emoji_name(name: str) -> bool:
    return _EMOJI_NAME.fullmatch(name) is not None


def _stream_id(channel: str) -> int:
    """The Zulip ID of the channel Scorch names ``channel``, as in ``id:42``."""
    _, _, number = channel.partition(":")
    stream_id = require_id(number, "invalid_channel_id")
    if channel_id(stream_id) != channel:
        raise adapter_error("invalid_channel_id")
    return stream_id


def _reply_topic(message_id: str) -> str:
    return f"scorch replies to {message_id}"


# --- Zulip's answers ------------------------------------------------------------


class _Sent(ZulipPayload):
    """A message the server created."""

    id: ZulipId


class _Subscription(ZulipPayload):
    stream_id: ZulipId
    # An absent flag is not proof, so it fails the preflight.
    is_archived: StrictBool | None = None


class _Subscriptions(ZulipPayload):
    subscriptions: Array[_Subscription]


class _Flagged(ZulipPayload):
    """The messages a flag was added to."""

    messages: Array[ZulipId]


class _Upload(ZulipPayload):
    """An upload's answer: where the server keeps the file."""

    result: Literal["success"]
    url: Annotated[str, Field(pattern=rf"^{_UPLOADS}.+")]


class ZulipSeeder:
    """Zulip's creation requests, over a caller-owned client."""

    shapes: Sequence[str] = SHAPES
    follow_ups: Mapping[str, str] = _FOLLOW_UPS

    def __init__(
        self, client: ZulipClient, identity: Identity, *, full_name: str
    ) -> None:
        self.client = client
        self.identity = identity
        # Mentions name the user by their full name and ID.
        self.full_name = full_name

    @classmethod
    async def open(cls, client: ZulipClient) -> ZulipSeeder:
        """A seeder posting as the account ``client`` signs in as."""
        account = await AccountReader(client).read()
        own = await read(client, "users/me", OwnUser)
        if str(own.user_id) != account.identity.user_id:
            raise SeedError("Zulip named two accounts for one sign-in.")
        return cls(client, account.identity, full_name=own.full_name)

    async def resolve(self, requested: Sequence[ChannelCount]) -> list[SeededChannel]:
        """Each reference's channel, which must be unarchived and one the
        user is subscribed to."""
        channels = await resolve_literals(
            self.client,
            parse_references([entry.channel for entry in requested]),
            user_id=int(self.identity.user_id),
        )
        if len({channel.id for channel in channels if channel}) != len(requested):
            raise SeedError(
                "Two channel references resolve to the same channel; use one pair "
                "per channel."
            )
        listed = await read(self.client, "users/me/subscriptions", _Subscriptions)
        archived = {item.stream_id: item.is_archived for item in listed.subscriptions}
        seeded = []
        for entry, channel in zip(requested, channels, strict=True):
            if channel is None or archived.get(_stream_id(channel.id)) is not False:
                raise SeedError(
                    "Every target must be an unarchived channel you are subscribed to."
                )
            seeded.append(
                SeededChannel(
                    channel_id=channel.id, name=channel.name, count=entry.count
                )
            )
        return seeded

    async def post_message(
        self, channel_id: str, text: str, *, reply_to: str | None = None
    ) -> Posted:
        """A message, or a reply in the topic of the message ``reply_to``."""
        topic = TOPIC if reply_to is None else _reply_topic(reply_to)
        return await self._send(channel_id, text, topic=topic)

    async def _send(
        self, channel_id: str, content: str, *, topic: str = TOPIC
    ) -> Posted:
        sent = await read(
            self.client,
            "messages",
            _Sent,
            method="POST",
            params={
                "type": "stream",
                "to": _stream_id(channel_id),
                "topic": topic,
                "content": content,
            },
        )
        # Zulip's answer names no author; the client's account sent it.
        return Posted(message_id=str(sent.id), user_id=self.identity.user_id)

    async def post_shape(self, channel: SeededChannel, shape: str, text: str) -> Posted:
        return await self._send(channel.channel_id, self._shaped(channel, shape, text))

    def _shaped(self, channel: SeededChannel, shape: str, text: str) -> str:
        match shape:
            case "mentions":
                # A silent mention, which notifies no one.
                user = f"@_**{self.full_name}|{self.identity.user_id}**"
                return f"{text} {user} #**{channel.name}**"
            case "poll":
                return f"/poll {text}\nyes\nno"
            case "me_message":
                return f"/me {text}"
        return text + _TEXT_SHAPES.get(shape, "")

    async def finish_shape(
        self, channel_id: str, step: str, message_id: str, *, text: str
    ) -> None:
        del channel_id
        message = require_id(message_id, "invalid_message_id")
        if step == "edit":
            await read(
                self.client,
                f"messages/{message}",
                Reply,
                method="PATCH",
                params={"content": f"{text} (edited)"},
            )
            return
        flagged = await read(
            self.client,
            "messages/flags",
            _Flagged,
            method="POST",
            params={
                "messages": json.dumps([message]),
                "op": "add",
                "flag": "starred",
            },
        )
        if message not in flagged.messages:
            raise SeedError("Invalid star response; outcome is ambiguous.")

    async def upload_file(
        self, channel_id: str, filename: str, content: str, *, comment: str
    ) -> Uploaded:
        """One upload, shared in the channel by a message that links it, with
        ``comment``: an upload, a message, and a listing that confirms the
        message links the upload."""
        uploaded = await self._upload(filename, content)
        posted = await self._send(channel_id, f"{comment} [{filename}]({uploaded})")
        message = int(posted.message_id)
        listed = await read(self.client, "attachments", Attachments)
        found = [
            item.id
            for item in listed.attachments
            if f"{_UPLOADS}{item.path_id}" == uploaded and message in item.message_ids
        ]
        if len(found) != 1:
            raise SeedError("Invalid upload listing; outcome is ambiguous.")
        return Uploaded(file_id=str(found[0]), message_id=posted.message_id)

    async def _upload(self, filename: str, content: str) -> str:
        """The address of a new upload of ``content`` named ``filename``.

        A rate-limited upload is waited out and sent again, within the
        shared ``RATE_LIMITS``, as every other request is: the server refuses
        it before storing anything, so sending it again cannot add a second
        upload.
        """
        waited = 0
        while True:
            answer = await self._sent_upload(filename, content)
            try:
                reply = Reply.model_validate(answer)
            except ValidationError:
                raise SeedError(
                    "Invalid upload response; outcome is ambiguous."
                ) from None
            if reply.code != RATE_LIMITED:
                break
            delay = RATE_LIMITS.seconds(reply.retry_after)
            if delay is None or waited == RATE_LIMITS.waits:
                raise adapter_error("ratelimited")
            await wait_out(delay, self.client.wait)
            waited += 1
        if reply.result != "success":
            raise refusal(reply.code)
        try:
            return _Upload.model_validate(answer).url
        except ValidationError:
            raise SeedError("Invalid upload response; outcome is ambiguous.") from None

    async def _sent_upload(self, filename: str, content: str) -> dict[str, Any]:
        """The server's answer to one upload of ``content`` named ``filename``."""
        data = io.BytesIO(content.encode())
        data.name = filename
        try:
            return await asyncio.to_thread(self.client.upload_file, data)
        except Exception:  # noqa: BLE001 - Sanitization boundary: requests' errors carry the address and the request.
            raise SeedError("The upload got no answer; outcome is ambiguous.") from None

    async def add_reaction(self, channel_id: str, message_id: str, name: str) -> None:
        del channel_id
        message = require_id(message_id, "invalid_message_id")
        await read(
            self.client,
            f"messages/{message}/reactions",
            Reply,
            method="POST",
            params={"emoji_name": name},
        )


# What the test-data command needs of Zulip (integration/create_test_data.py).
SEEDING = ProviderSeeding[ZulipClient](
    connect=connect,
    seeder=ZulipSeeder.open,
    channel=channel_reference,
    emoji=valid_emoji_name,
)
