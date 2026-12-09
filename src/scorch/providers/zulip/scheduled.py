"""The messages the user scheduled and has not sent yet: those to be sent in
the selected conversations, and deleting one.

``GET /scheduled_messages`` lists every one of the user's own, and nobody
else's, in one answer; one it no longer lists was sent or deleted
(docs/providers/zulip/behaviour.md). A scheduled message has an ID of its
own, which may equal a sent message's. Zulip lets the user change where one
is to be sent, so the list is read again right before a deletion, and one
now to be sent to another conversation is refused, as that may be one the
plan left out or excluded. Zulip refuses deleting one that does not exist
with ``BAD_REQUEST``, as it refuses other requests, so a refusal is read
back the same way.
"""

from collections.abc import Iterable
from datetime import UTC, datetime

from scorch.providers.models import DeleteOutcome, Message, TimeBounds
from scorch.providers.resolution import OwnerCheck
from scorch.providers.zulip.boundary import Seen, call, read, settle
from scorch.providers.zulip.catalog import Conversation, channel_id, direct_message
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.payloads import ScheduledMessages, ScheduledRow
from scorch.providers.zulip.session import ZulipClient
from scorch.providers.zulip.validation import require_conversation, require_id


async def scheduled_rows(client: ZulipClient) -> tuple[ScheduledRow, ...]:
    """Every message the user scheduled and has not sent yet."""
    listed = await read(client, "scheduled_messages", ScheduledMessages)
    rows = listed.scheduled_messages
    if len({row.scheduled_message_id for row in rows}) != len(rows):
        raise adapter_error("repeated_message")
    return rows


def _target(row: ScheduledRow, user_id: int) -> str:
    """The ID of the conversation ``row`` is to be sent to."""
    if row.type == "stream" and isinstance(row.to, int):
        return channel_id(row.to)
    if row.type == "private" and isinstance(row.to, tuple) and row.to:
        return direct_message({*row.to, user_id}).id
    raise adapter_error("invalid_response")


def _message(row: ScheduledRow, user_id: int) -> Message:
    return Message(
        id=str(row.scheduled_message_id),
        channel_id=_target(row, user_id),
        author_id=str(user_id),
        created_at=datetime.fromtimestamp(row.scheduled_delivery_timestamp, UTC),
        deletable=True,
        text=row.content,
        scheduled=True,
    )


async def list_scheduled_messages(
    client: ZulipClient,
    conversations: Iterable[Conversation],
    *,
    user_id: int,
    bounds: TimeBounds,
) -> list[Message]:
    """The user's scheduled messages to be sent in ``conversations`` within
    ``bounds``."""
    selected = {conversation.id for conversation in conversations}
    found = (_message(row, user_id) for row in await scheduled_rows(client))
    return [
        message
        for message in found
        if message.channel_id in selected and bounds.contains(message.created_at)
    ]


async def _seen(client: ZulipClient, scheduled_id: int) -> Seen:
    # The user's own scheduled messages are listed whatever they are, so
    # one the list leaves out is gone.
    rows = await scheduled_rows(client)
    listed = {row.scheduled_message_id for row in rows}
    return "there" if scheduled_id in listed else "gone"


async def delete_scheduled_message(
    client: ZulipClient, message: Message, *, check_owner: OwnerCheck
) -> DeleteOutcome:
    """Delete one scheduled message, after reading the user's scheduled
    messages again right before."""
    require_conversation(message.channel_id)
    scheduled_id = require_id(message.id, "invalid_message_id")
    if not (message.scheduled and message.deletable):
        raise adapter_error("message_not_changeable")
    await check_owner(message.author_id)
    current = next(
        (
            row
            for row in await scheduled_rows(client)
            if row.scheduled_message_id == scheduled_id
        ),
        None,
    )
    if current is None:
        return "already_gone"
    if _target(current, int(message.author_id)) != message.channel_id:
        raise adapter_error("message_moved", outcome="refused")
    answer = await call(
        client,
        f"scheduled_messages/{scheduled_id}",
        method="DELETE",
        outcome="uncertain",
    )
    applied = await settle(
        answer,
        "scheduled_message_delete",
        read_back=lambda: _seen(client, scheduled_id),
    )
    return "already_gone" if applied == "gone" else "deleted"
