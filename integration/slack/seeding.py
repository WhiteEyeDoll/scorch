"""Slack's part of seeding disposable test data: its shapes, and the requests
that create each item.

Slack's live tests seed their channels with ``SlackSeeder``, and
``integration.create_test_data`` opens one through ``SEEDING``;
``integration.seeding`` keeps the manifest and the order of the items.
"""

from collections.abc import Awaitable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from typing import Annotated, Literal

from pydantic import MISSING, Field, JsonValue, StrictBool, ValidationError
from slack_sdk.web.async_client import AsyncWebClient
from slack_sdk.web.async_slack_response import AsyncSlackResponse

from integration.seeding import (
    ChannelCount,
    Posted,
    ProviderSeeding,
    SeededChannel,
    SeedError,
    Uploaded,
)
from scorch.models import Array, Record
from scorch.providers.models import Identity
from scorch.providers.slack.boundary import ok_response
from scorch.providers.slack.channel_resolution import resolve_channels
from scorch.providers.slack.identity import get_identity
from scorch.providers.slack.payloads import (
    ChannelId,
    FileId,
    SlackPayload,
    SlackTimestamp,
    UserId,
)
from scorch.providers.slack.registration import validate_credentials
from scorch.providers.slack.selectors import parse_selection
from scorch.providers.slack.session import open_client
from scorch.providers.slack.validation import (
    CHANNEL_ID,
    valid_channel_name,
    valid_emoji_name,
)
from scorch.values import Choice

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
_FOLLOW_UPS: Mapping[str, FollowUp] = {"edited": "edit", "pinned": "pin"}
# Shapes that only add text to the message.
_TEXT_SHAPES: Mapping[str, str] = {
    "nonlatin": "非ラテン文字 ääkkösiä Кириллица",
    "mrkdwn": "*bold* _italic_ ~strike~ `code`\n> quote\n• bullet",
    "long": "lorem ipsum " * 290,
    "emoji": ":fire: :wave: 🔥🧯",
}


def connect(
    credentials: Mapping[str, str], timeout: float
) -> AbstractAsyncContextManager[AsyncWebClient]:
    """The SDK client for saved credentials, opened as Scorch opens its own."""
    return open_client(validate_credentials(credentials), timeout=timeout)


def channel_reference(reference: str) -> str | None:
    """A channel's name, without its optional ``#``, or its ID; None for a
    set, a pattern, or anything else."""
    name = reference.strip().removeprefix("#")
    return name if valid_channel_name(name) else None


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

    shapes: Sequence[str] = SHAPES
    follow_ups: Mapping[str, str] = _FOLLOW_UPS

    def __init__(self, client: AsyncWebClient, identity: Identity) -> None:
        self.client = client
        self.identity = identity

    @classmethod
    async def open(cls, client: AsyncWebClient) -> SlackSeeder:
        """A seeder posting as the account ``client`` signs in as."""
        return cls(client, await get_identity(client))

    async def resolve(self, requested: Sequence[ChannelCount]) -> list[SeededChannel]:
        """Each reference's channel, which must be joined and unarchived."""
        selected = await resolve_channels(
            self.client,
            parse_selection([entry.channel for entry in requested]),
            team_id=self.identity.workspace_id,
        )
        channels = selected.items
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
        self, channel_id: str, text: str, *, reply_to: str | None = None
    ) -> Posted:
        """A message, or a reply in the thread of the message ``reply_to``."""
        return await self._post(channel_id, _Message(text=text), thread=reply_to)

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
        return Posted(message_id=answer.ts, user_id=answer.message.user)

    async def post_shape(self, channel: SeededChannel, shape: str, text: str) -> Posted:
        channel_id = channel.channel_id
        if shape == "me_message":
            answer = await _answer(
                self.client.chat_meMessage(channel=channel_id, text=text),
                _Created,
                "me-message",
            )
            if answer.channel != channel_id:
                raise SeedError("Invalid me-message response; outcome is ambiguous.")
            # Slack's answer names no author; the client's account posted it.
            return Posted(message_id=answer.ts, user_id=self.identity.user_id)
        return await self._post(channel_id, self._shaped(channel_id, shape, text))

    def _shaped(self, channel_id: str, shape: str, text: str) -> _Message:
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
        self, channel_id: str, step: str, message_id: str, *, text: str
    ) -> None:
        if step == "pin":
            await ok_response(
                self.client.pins_add(channel=channel_id, timestamp=message_id)
            )
            return
        edited = await _answer(
            self.client.chat_update(
                channel=channel_id, ts=message_id, text=f"{text} (edited)"
            ),
            _Created,
            "edit",
        )
        if (edited.channel, edited.ts) != (channel_id, message_id):
            raise SeedError("Invalid edit response; outcome is ambiguous.")

    async def upload_file(
        self, channel_id: str, filename: str, content: str, *, comment: str
    ) -> Uploaded:
        """One upload shared in the channel with ``comment``; the SDK's helper
        makes several requests for it."""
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
        return Uploaded(file_id=answer.files[0].id)

    async def add_reaction(self, channel_id: str, message_id: str, name: str) -> None:
        await ok_response(
            self.client.reactions_add(
                channel=channel_id, timestamp=message_id, name=name
            )
        )


# What the test-data command needs of Slack (integration/create_test_data.py).
SEEDING = ProviderSeeding[AsyncWebClient](
    connect=connect,
    seeder=SlackSeeder.open,
    channel=channel_reference,
    emoji=valid_emoji_name,
)
