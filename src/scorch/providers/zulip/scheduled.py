"""The messages the user scheduled and has not sent yet: those to be sent in
the selected conversations, and deleting one.

``GET /scheduled_messages`` lists every one of the user's own, and nobody
else's, in one answer; one it no longer lists was sent or deleted, which the
list cannot tell apart (docs/providers/zulip/behaviour.md). A scheduled
message has an ID of its own, which may equal a sent message's. Zulip lets
the user change where and when one is to be sent, so the list is read again
right before a deletion, and again before a deletion is sent again after a
rate-limit wait: one now to be sent to another conversation is refused, as
that may be one the plan left out or excluded, and so is one now to be sent
at another time, which may be outside the plan's date limits. Zulip refuses
deleting one that does not exist with ``BAD_REQUEST``, as it refuses other
requests, so a refusal is read back the same way. One the list no longer
holds may have been sent, which no deletion can undo, so it is never counted
as already gone: its deletion is refused as unverifiable.
"""

from collections.abc import Awaitable, Iterable
from datetime import UTC, datetime
from typing import Literal

from scorch.providers.models import DeleteOutcome, Message, TimeBounds
from scorch.providers.resolution import OwnerCheck
from scorch.providers.zulip.boundary import Request, Rereads, Seen, change, read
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
    # The user's own scheduled messages are listed whatever they are, so one
    # the list leaves out was sent or deleted, which it cannot tell apart.
    rows = await scheduled_rows(client)
    listed = {row.scheduled_message_id for row in rows}
    return "there" if scheduled_id in listed else "unseen"


async def _as_planned(
    client: ZulipClient, planned: Message, scheduled_id: int
) -> Literal["there"]:
    """Refuse deleting the scheduled message ``planned`` unless the user's
    scheduled messages, read now, still hold it, to be sent to the
    conversation and at the time the plan found."""
    current = next(
        (
            row
            for row in await scheduled_rows(client)
            if row.scheduled_message_id == scheduled_id
        ),
        None,
    )
    if current is None:
        raise adapter_error("item_unverifiable", outcome="refused")
    now = _message(current, int(planned.author_id))
    if now.channel_id != planned.channel_id:
        raise adapter_error("message_moved", outcome="refused")
    if now.created_at != planned.created_at:
        raise adapter_error("message_changed", outcome="refused")
    return "there"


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

    def as_planned() -> Awaitable[Literal["there"]]:
        return _as_planned(client, message, scheduled_id)

    await as_planned()
    applied = await change(
        client,
        Request(endpoint=f"scheduled_messages/{scheduled_id}", method="DELETE"),
        "scheduled_message_delete",
        rereads=Rereads(
            recheck=as_planned, read_back=lambda: _seen(client, scheduled_id)
        ),
    )
    return "already_gone" if applied == "gone" else "deleted"
