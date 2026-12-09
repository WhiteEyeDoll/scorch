"""The user's emoji reactions: found by scanning, and removed one at a time.

Zulip keeps no index of the reactions a user added, so discovery always
scans: a ``has:reaction`` narrow for each resolved conversation, within the
time bounds, keeping the reactions whose ``user_id`` is the user's
(docs/providers/zulip/design.md). The narrow returns only messages that have
reactions, so a scan needs no date limit; each conversation sends the
``reaction_scan`` note, and the plan records the scan.

One user can hold two reactions of the same name on one message, a Unicode
emoji and a custom one, so a reaction is identified by its type and code
(``emoji_id``), and removal sends the name, code, and type together. Zulip
refuses to remove a reaction in an archived channel, so such a reaction is
listed as not deletable. Removal names only the message's ID, so the message
is read right before, and a reaction on one moved to another conversation
since the plan is refused, as a message change is (``messages.require_in_place``).
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Literal

from scorch.providers.events import DiscoveryNote, notify_discovery_note, per_channel
from scorch.providers.models import ALL_DATES, DeleteOutcome, Reaction, TimeBounds
from scorch.providers.resolution import OwnerCheck
from scorch.providers.zulip.boundary import call, settle
from scorch.providers.zulip.catalog import Conversation
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.history import Term, message_seen, read_narrow
from scorch.providers.zulip.messages import require_in_place
from scorch.providers.zulip.payloads import Page, ReactedRow
from scorch.providers.zulip.session import ZulipClient
from scorch.providers.zulip.settings import read_only
from scorch.providers.zulip.validation import require_conversation, require_id
from scorch.values import Choice

# The kinds of emoji Zulip reacts with: Unicode, the organisation's own, and
# Zulip's extra ones.
type ReactionType = Literal["unicode_emoji", "realm_emoji", "zulip_extra_emoji"]
_REACTION_TYPES = Choice[ReactionType](ReactionType)


def _emoji_id(reaction_type: ReactionType, emoji_code: str) -> str:
    return f"{reaction_type}:{emoji_code}"


def _reactions(
    row: ReactedRow, conversation: Conversation, user_id: int
) -> list[Reaction]:
    """The user's reactions on ``row``, a message of ``conversation``."""
    if not conversation.holds(row):
        raise adapter_error("invalid_message")
    sent = datetime.fromtimestamp(row.timestamp, UTC)
    refused = read_only(conversation)
    found: list[Reaction] = []
    for reaction in row.reactions:
        if reaction.user_id != user_id:
            continue
        reaction_type = _REACTION_TYPES.find(reaction.reaction_type)
        if reaction_type is None or not reaction.emoji_code:
            raise adapter_error("invalid_response")
        found.append(
            Reaction(
                channel_id=conversation.id,
                message_id=str(row.id),
                user_id=str(user_id),
                emoji_id=_emoji_id(reaction_type, reaction.emoji_code),
                name=reaction.emoji_name,
                created_at=sent,
                deletable=refused is None,
                ineligible_reason=refused,
                text=row.content,
            )
        )
    return found


async def list_reactions(
    client: ZulipClient,
    conversations: Sequence[Conversation],
    *,
    user_id: int,
    bounds: TimeBounds = ALL_DATES,
) -> list[Reaction]:
    """The user's reactions on messages of ``conversations``, scanned."""

    async def scan(conversation: Conversation) -> list[Reaction]:
        notify_discovery_note(
            DiscoveryNote(kind="reaction_scan", channel_id=conversation.id)
        )
        rows = await read_narrow(
            client,
            [
                Term(operator="has", operand="reaction"),
                conversation.where(user_id),
            ],
            Page[ReactedRow],
            channel_id=conversation.id,
            bounds=bounds,
        )
        return [
            reaction
            for row in rows
            for reaction in _reactions(row, conversation, user_id)
        ]

    return await per_channel(conversations, scan, step="scan")


def _emoji(reaction: Reaction) -> tuple[ReactionType, str]:
    """The reaction's type and code, or a refusal before any request."""
    written, _, emoji_code = reaction.emoji_id.partition(":")
    reaction_type = _REACTION_TYPES.find(written)
    if reaction_type is None or not emoji_code:
        raise adapter_error("invalid_emoji_id")
    return reaction_type, emoji_code


async def delete_reaction(
    client: ZulipClient, reaction: Reaction, *, check_owner: OwnerCheck
) -> DeleteOutcome:
    """Remove one of the user's reactions; the message is unchanged."""
    reaction_type, emoji_code = _emoji(reaction)
    require_conversation(reaction.channel_id)
    message_id = require_id(reaction.message_id, "invalid_message_id")
    if reaction.deletable is not True:
        raise adapter_error("reaction_not_removable")
    await check_owner(reaction.user_id)
    await require_in_place(client, message_id, reaction.channel_id)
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
    applied = await settle(
        answer, "reaction_delete", read_back=lambda: message_seen(client, message_id)
    )
    return "already_gone" if applied == "gone" else "deleted"
