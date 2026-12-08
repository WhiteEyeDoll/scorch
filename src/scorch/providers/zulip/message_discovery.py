"""Discovery of the user's own messages: one ``sender`` narrow for each
resolved conversation, read to its end.

The narrow is a database query, not the full-text index, so the listing is
itself the authoritative read: every row must be the user's, in the
conversation asked for, or discovery stops (docs/providers/zulip/design.md).
"""

from collections.abc import Sequence
from datetime import UTC, datetime

from scorch.providers.events import DiscoveryProgress, notify_discovery_progress
from scorch.providers.models import NO_HINTS, DateHints, Message
from scorch.providers.zulip.catalog import Conversation
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.history import read_narrow
from scorch.providers.zulip.payloads import MessageRow, Page
from scorch.providers.zulip.session import ZulipClient
from scorch.providers.zulip.settings import Permissions
from scorch.providers.zulip.times import within


async def list_messages(
    client: ZulipClient,
    conversations: Sequence[Conversation],
    *,
    permissions: Permissions,
    hints: DateHints = NO_HINTS,
) -> list[Message]:
    """The user's messages in ``conversations``, each with whether it may be
    deleted and edited, judged now."""
    user_id = permissions.user_id
    window = within(hints)
    now = datetime.now(UTC)
    found: list[Message] = []
    for done, conversation in enumerate(conversations, start=1):
        rows = await read_narrow(
            client,
            [
                {"operator": "sender", "operand": user_id},
                conversation.where(user_id),
            ],
            Page[MessageRow],
            window=window,
        )
        for row in rows:
            if row.sender_id != user_id or not conversation.holds(row):
                raise adapter_error("invalid_response")
            sent = datetime.fromtimestamp(row.timestamp, UTC)
            reason = permissions.deletion(conversation, sent=sent, now=now)
            found.append(
                Message(
                    id=str(row.id),
                    channel_id=conversation.id,
                    author_id=str(user_id),
                    created_at=sent,
                    text=row.content,
                    deletable=reason is None,
                    ineligible_reason=reason,
                    editable=permissions.editable(conversation, sent=sent, now=now),
                )
            )
        notify_discovery_progress(
            DiscoveryProgress(
                step="search", unit="channels", done=done, total=len(conversations)
            )
        )
    return found
