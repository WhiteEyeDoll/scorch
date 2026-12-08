"""Discovery of the user's own messages: one ``sender`` narrow for each
resolved conversation, read to its end.

The narrow is a database query, not the full-text index, so the listing is
itself the authoritative read: every row must be the user's, in the
conversation asked for, or discovery stops (docs/providers/zulip/design.md).
"""

from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta

from scorch.providers.events import DiscoveryProgress, notify_discovery_progress
from scorch.providers.models import NO_HINTS, DateHints, Message
from scorch.providers.zulip.catalog import Conversation
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.history import Term, read_narrow
from scorch.providers.zulip.payloads import MessageRow, Row
from scorch.providers.zulip.session import ZulipClient
from scorch.providers.zulip.settings import Permissions


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time(), tzinfo=UTC)


def where(conversation: Conversation, user_id: int) -> Term:
    """The narrow term for ``conversation``, as ``user_id`` sees it."""
    if not conversation.participants:
        return {"operator": "channel", "operand": int(conversation.id)}
    others = [person for person in conversation.participants if person != user_id]
    return {"operator": "dm", "operand": others or [user_id]}


def within(hints: DateHints) -> tuple[datetime | None, datetime | None]:
    """Where a narrow read starts and stops for ``hints``; each hint
    excludes its own day, and reading more is fine, the engine filters."""
    start = None if hints.after is None else _midnight(hints.after) + timedelta(days=1)
    stop = None if hints.before is None else _midnight(hints.before)
    return start, stop


def held_in(row: Row, conversation: Conversation) -> bool:
    """Whether ``row`` is a message of ``conversation``."""
    if isinstance(row.display_recipient, str):
        return (
            not conversation.participants
            and row.type == "stream"
            and str(row.stream_id) == conversation.id
        )
    participants = tuple(sorted({person.id for person in row.display_recipient}))
    return row.type == "private" and participants == conversation.participants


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
    start, stop = within(hints)
    now = datetime.now(UTC)
    found: list[Message] = []
    for done, conversation in enumerate(conversations, start=1):
        rows = await read_narrow(
            client,
            [{"operator": "sender", "operand": user_id}, where(conversation, user_id)],
            MessageRow,
            start=start,
            stop=stop,
        )
        for row in rows:
            if row.sender_id != user_id or not held_in(row, conversation):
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
