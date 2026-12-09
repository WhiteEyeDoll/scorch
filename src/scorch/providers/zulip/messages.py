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
from scorch.providers.resolution import OwnerCheck
from scorch.providers.values import REDACTION_TEXT
from scorch.providers.zulip.boundary import call, settle
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.history import message_gone
from scorch.providers.zulip.session import ZulipClient
from scorch.providers.zulip.validation import require_conversation, require_id

RESTORABLE = Limitation(
    code="deleted_messages_restorable",
    message="Server admins can restore deleted messages for 30 days",
    subjects=frozenset({"messages"}),
    condition="deletes",
)
EDIT_HISTORY = Limitation(
    code="edit_history_kept",
    message="Edit history keeps redacted text, visible to members",
    subjects=frozenset({"messages"}),
    condition="redacts",
)
# Deleting the last message that links an upload deletes the upload too
# (docs/providers/zulip/behaviour.md). Which link is the last is not known
# from the message, so any message that links an upload is marked.
UPLOADS_FOLLOW = Limitation(
    code="uploads_follow_messages",
    message="Deleting a message also deletes uploads only it links",
    subjects=frozenset({"messages"}),
    condition="deletes_marked",
)
_UPLOADS_PATH = "/user_uploads/"


def marks(content: str) -> frozenset[str]:
    """The limitation codes deleting a message with ``content`` meets: the
    one for uploads when it links one. Any mention of an upload's address
    counts, so a mark is never missed for a link's form."""
    return frozenset({UPLOADS_FOLLOW.code}) if _UPLOADS_PATH in content else frozenset()


async def _check(message: Message, check_owner: OwnerCheck, *, edit: bool) -> int:
    """The message's ID, once it passes every check made before a request:
    one the listing found the user may delete, or with ``edit``, edit.

    The engine checks the plan before the first change and stays
    authoritative; this keeps a direct call, or an engine regression, from
    changing a message the listing did not offer, or another user's.
    """
    require_conversation(message.channel_id)
    message_id = require_id(message.id, "invalid_message_id")
    allowed = message.can_edit if edit else message.deletable
    if allowed is not True:
        raise adapter_error("message_not_changeable")
    await check_owner(message.author_id)
    return message_id


async def delete_message(
    client: ZulipClient, message: Message, *, check_owner: OwnerCheck
) -> DeleteOutcome:
    message_id = await _check(message, check_owner, edit=False)
    answer = await call(
        client, f"messages/{message_id}", method="DELETE", outcome="uncertain"
    )
    applied = await settle(
        answer, "message_delete", gone=lambda: message_gone(client, message_id)
    )
    return "already_gone" if applied == "gone" else "deleted"


async def redact_message(
    client: ZulipClient, message: Message, *, check_owner: OwnerCheck
) -> RedactionOutcome:
    message_id = await _check(message, check_owner, edit=True)
    expected = hashlib.sha256(message.text.encode()).hexdigest()
    answer = await call(
        client,
        f"messages/{message_id}",
        method="PATCH",
        params={"content": REDACTION_TEXT, "prev_content_sha256": expected},
        outcome="uncertain",
    )
    applied = await settle(
        answer, "message_redact", gone=lambda: message_gone(client, message_id)
    )
    return "already_gone" if applied == "gone" else "redacted"
