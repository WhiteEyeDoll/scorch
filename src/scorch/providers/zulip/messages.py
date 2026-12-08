"""Deleting and redacting the user's own messages, one request each.

Zulip answers most refusals with ``BAD_REQUEST``, whether the message is gone,
the user may not change it, or its channel is archived, and tells them apart
only in its translated words, which Scorch never reads. A refusal changed
nothing, so the message is read back by ID: absent, it was already gone;
present, the change was refused (docs/providers/zulip/behaviour.md).

A redaction sends the hash of the content discovery read, so a message
edited since the plan is refused rather than overwritten, and the server's
success answer is the confirmation: reading the message back after a change
could wait out a rate limit, which observers must never hear of after a
request that changed something.
"""

import hashlib

from scorch.providers.models import (
    DeleteOutcome,
    Limitation,
    Message,
    RedactionOutcome,
)
from scorch.providers.values import REDACTION_TEXT
from scorch.providers.zulip.boundary import call, settle
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.history import message_gone
from scorch.providers.zulip.session import ZulipClient
from scorch.providers.zulip.validation import (
    CONVERSATION_ID,
    ID,
    AccountUser,
    check_owner,
)

RESTORABLE = Limitation(
    code="deleted_messages_restorable",
    message="Zulip server administrators can restore deleted messages for 30 days",
    subjects=frozenset({"messages"}),
)
EDIT_HISTORY = Limitation(
    code="edit_history_kept",
    message=(
        "Redacting keeps the original text in Zulip's edit history, which other "
        "members can read"
    ),
    subjects=frozenset({"messages"}),
)
UPLOADS_FOLLOW = Limitation(
    code="uploads_follow_messages",
    message=(
        "Deleting the last message that links to an upload deletes the upload too"
    ),
    subjects=frozenset({"messages"}),
)


async def _check(message: Message, account_user: AccountUser, *, edit: bool) -> int:
    """The message's ID, once it passes every check made before a request:
    one the listing found the user may delete, or with ``edit``, edit.

    The engine checks the plan before the first change and stays
    authoritative; this keeps a direct call, or an engine regression, from
    changing a message the listing did not offer, or another user's.
    """
    allowed = message.can_edit if edit else message.deletable
    if (
        allowed is not True
        or not ID.fullmatch(message.id)
        or not CONVERSATION_ID.fullmatch(message.channel_id)
    ):
        raise adapter_error("message_not_changeable")
    await check_owner(message.author_id, account_user)
    return int(message.id)


async def delete_message(
    client: ZulipClient, message: Message, *, account_user: AccountUser
) -> DeleteOutcome:
    message_id = await _check(message, account_user, edit=False)
    answer = await call(
        client, f"messages/{message_id}", method="DELETE", outcome="uncertain"
    )
    applied = await settle(
        answer, "delete", gone=lambda: message_gone(client, message_id)
    )
    return "already_gone" if applied == "gone" else "deleted"


async def redact_message(
    client: ZulipClient, message: Message, *, account_user: AccountUser
) -> RedactionOutcome:
    message_id = await _check(message, account_user, edit=True)
    expected = hashlib.sha256(message.text.encode()).hexdigest()
    answer = await call(
        client,
        f"messages/{message_id}",
        method="PATCH",
        params={"content": REDACTION_TEXT, "prev_content_sha256": expected},
        outcome="uncertain",
    )
    applied = await settle(
        answer, "edit", gone=lambda: message_gone(client, message_id)
    )
    return "already_gone" if applied == "gone" else "redacted"
