"""The user's emoji reactions: found by scanning, and removed one at a time.

Zulip keeps no index of the reactions a user added, so discovery always
scans: a ``has:reaction`` narrow for each resolved conversation, within the
date hints, keeping the reactions whose ``user_id`` is the user's
(docs/providers/zulip/design.md). The narrow returns only messages that have
reactions, so a scan needs no date limit; each conversation sends the
``reaction_scan`` note, and the plan records the scan.

One user can hold two reactions of the same name on one message, a Unicode
emoji and a custom one, so a reaction is identified by its type and code
(``emoji_id``), and removal sends the name, code, and type together.
"""

from collections.abc import Sequence
from datetime import UTC, datetime

from scorch.providers.events import (
    DiscoveryNote,
    DiscoveryProgress,
    notify_discovery_note,
    notify_discovery_progress,
)
from scorch.providers.models import NO_HINTS, DateHints, DeleteOutcome, Reaction
from scorch.providers.zulip.boundary import call
from scorch.providers.zulip.catalog import Conversation
from scorch.providers.zulip.changes import settled
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.history import read_narrow
from scorch.providers.zulip.messages import held_in, where, within
from scorch.providers.zulip.payloads import ReactedRow
from scorch.providers.zulip.session import ZulipClient
from scorch.providers.zulip.validation import ID, AccountUser

# The kinds of emoji Zulip reacts with: Unicode, the organisation's own, and
# Zulip's extra ones.
_REACTION_TYPES = frozenset({"unicode_emoji", "realm_emoji", "zulip_extra_emoji"})


def _emoji_id(reaction_type: str, emoji_code: str) -> str:
    return f"{reaction_type}:{emoji_code}"


def _reactions(
    row: ReactedRow, conversation: Conversation, user_id: int
) -> list[Reaction]:
    """The user's reactions on ``row``, a message of ``conversation``."""
    if not held_in(row, conversation):
        raise adapter_error("invalid_response")
    sent = datetime.fromtimestamp(row.timestamp, UTC)
    found: list[Reaction] = []
    for reaction in row.reactions:
        if reaction.user_id != user_id:
            continue
        if reaction.reaction_type not in _REACTION_TYPES or not reaction.emoji_code:
            raise adapter_error("invalid_response")
        found.append(
            Reaction(
                channel_id=conversation.id,
                message_id=str(row.id),
                user_id=str(user_id),
                emoji_id=_emoji_id(reaction.reaction_type, reaction.emoji_code),
                name=reaction.emoji_name,
                created_at=sent,
                text=row.content,
            )
        )
    return found


async def list_reactions(
    client: ZulipClient,
    conversations: Sequence[Conversation],
    *,
    user_id: int,
    hints: DateHints = NO_HINTS,
) -> list[Reaction]:
    """The user's reactions on messages of ``conversations``, scanned."""
    start, stop = within(hints)
    found: list[Reaction] = []
    for done, conversation in enumerate(conversations, start=1):
        notify_discovery_note(
            DiscoveryNote(kind="reaction_scan", channel_id=conversation.id)
        )
        rows = await read_narrow(
            client,
            [{"operator": "has", "operand": "reaction"}, where(conversation, user_id)],
            ReactedRow,
            start=start,
            stop=stop,
        )
        for row in rows:
            found.extend(_reactions(row, conversation, user_id))
        notify_discovery_progress(
            DiscoveryProgress(
                step="scan", unit="channels", done=done, total=len(conversations)
            )
        )
    return found


def _emoji(reaction: Reaction) -> tuple[str, str]:
    """The reaction's type and code, or a refusal before any request."""
    reaction_type, _, emoji_code = reaction.emoji_id.partition(":")
    if reaction_type not in _REACTION_TYPES or not emoji_code:
        raise adapter_error("message_not_changeable")
    return reaction_type, emoji_code


async def delete_reaction(
    client: ZulipClient, reaction: Reaction, *, account_user: AccountUser
) -> DeleteOutcome:
    """Remove one of the user's reactions; the message is unchanged."""
    reaction_type, emoji_code = _emoji(reaction)
    if not ID.fullmatch(reaction.message_id):
        raise adapter_error("message_not_changeable")
    if reaction.user_id != await account_user():
        raise adapter_error("item_owner_mismatch")
    message_id = int(reaction.message_id)
    answer = await call(
        client,
        f"messages/{message_id}/reactions",
        method="DELETE",
        params={
            "emoji_name": reaction.name,
            "emoji_code": emoji_code,
            "reaction_type": reaction_type,
        },
        outcome="uncertain",
    )
    if answer.get("code") == "REACTION_DOES_NOT_EXIST":
        return "already_gone"
    # A message gone answers BAD_REQUEST, as for any change of it.
    gone = await settled(client, answer, message_id=message_id, fallback=None)
    return "already_gone" if gone else "deleted"
