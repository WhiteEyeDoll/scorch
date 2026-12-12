"""Discovery of the user's own messages: one ``sender`` narrow for each
resolved conversation, read to its end.

The narrow is a database query, not the full-text index, so the listing is
itself the authoritative read: every row must be the user's, in the
conversation asked for, or discovery stops (docs/providers/zulip/design.md).
"""

from collections.abc import Sequence
from datetime import UTC, datetime

from scorch.providers.events import per_channel
from scorch.providers.models import ALL_DATES, Message, TimeBounds
from scorch.providers.zulip.catalog import Conversation
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.history import Term, read_narrow
from scorch.providers.zulip.messages import marks
from scorch.providers.zulip.payloads import MessageRow, Page
from scorch.providers.zulip.session import ZulipClient
from scorch.providers.zulip.settings import Permissions


async def list_messages(
    client: ZulipClient,
    conversations: Sequence[Conversation],
    *,
    permissions: Permissions,
    bounds: TimeBounds = ALL_DATES,
) -> list[Message]:
    """The user's messages in ``conversations``, each with whether it may be
    deleted and edited, judged now."""
    user_id = permissions.user_id
    now = datetime.now(UTC)

    async def read(conversation: Conversation) -> list[Message]:
        rows = await read_narrow(
            client,
            [
                Term(operator="sender", operand=user_id),
                conversation.where(user_id),
            ],
            Page[MessageRow],
            channel_id=conversation.id,
            bounds=bounds,
        )
        found: list[Message] = []
        for row in rows:
            if row.sender_id != user_id or not conversation.holds(row):
                raise adapter_error("invalid_message")
            sent = datetime.fromtimestamp(row.timestamp, UTC)
            reason = permissions.deletion(conversation, sent=sent, now=now)
            refused = permissions.edit_refusal(conversation, sent=sent, now=now)
            found.append(
                Message(
                    id=str(row.id),
                    channel_id=conversation.id,
                    author_id=str(user_id),
                    created_at=sent,
                    text=row.content,
                    deletable=reason is None,
                    ineligible_reason=reason,
                    editable=refused is None,
                    not_editable_reason=refused,
                    marks=marks(row.content),
                )
            )
        return found

    return await per_channel(conversations, read, step="read")
