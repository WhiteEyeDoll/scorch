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
import json
import re
from collections.abc import Awaitable, Callable
from typing import Any

from scorch.errors import ChangeKind, ProviderError
from scorch.providers.models import DeleteOutcome, Message, RedactionOutcome
from scorch.providers.values import REDACTION_TEXT
from scorch.providers.zulip.boundary import call, read
from scorch.providers.zulip.errors import adapter_error, is_authentication, refusal
from scorch.providers.zulip.payloads import Fetched
from scorch.providers.zulip.session import ZulipClient

_MESSAGE_ID = re.compile(r"[1-9][0-9]{0,18}")
_CHANNEL_ID = re.compile(r"[1-9][0-9]{0,18}|dm:[1-9][0-9]{0,18}(,[1-9][0-9]{0,18})*")

# The user a change's target must belong to: the signed-in account's.
type AccountUser = Callable[[], Awaitable[str]]


async def _check(message: Message, account_user: AccountUser) -> int:
    """The message's ID, once it passes every check made before a request.

    The engine checks the plan before the first change and stays
    authoritative; this keeps a direct call, or an engine regression, from
    changing a message the listing did not offer, or another user's.
    """
    if (
        message.deletable is not True
        or not _MESSAGE_ID.fullmatch(message.id)
        or not _CHANNEL_ID.fullmatch(message.channel_id)
    ):
        raise adapter_error("message_not_changeable")
    if message.author_id != await account_user():
        raise adapter_error("item_owner_mismatch")
    return int(message.id)


async def _present(client: ZulipClient, message_id: int) -> bool:
    """Whether the message is still there. A read that fails cannot tell, and
    counts as present: the refusal it follows changed nothing either way."""
    try:
        fetched = await read(
            client,
            "messages",
            Fetched,
            params={"message_ids": json.dumps([message_id]), "apply_markdown": "false"},
        )
    except ProviderError:
        return True
    return any(row.get("id") == message_id for row in fetched.messages)


async def _gone(
    client: ZulipClient,
    answer: dict[str, Any],
    *,
    message_id: int,
    fallback: ChangeKind,
) -> bool:
    """False for a change the server made, True for a message already gone;
    every other answer raises how it counts."""
    code = answer.get("code")
    if answer.get("result") == "success":
        return False
    if is_authentication(code):
        # The credentials were refused before anything was attempted.
        raise refusal(code)
    if code == "EXPECTATION_MISMATCH":
        raise adapter_error("message_changed", outcome="refused")
    if code == "BAD_REQUEST":
        if not await _present(client, message_id):
            return True
        raise adapter_error("change_refused", outcome="refused", fallback=fallback)
    # No code Scorch knows is no evidence that nothing changed.
    raise refusal(code, outcome="uncertain")


async def delete_message(
    client: ZulipClient, message: Message, *, account_user: AccountUser
) -> DeleteOutcome:
    message_id = await _check(message, account_user)
    answer = await call(
        client, f"messages/{message_id}", method="DELETE", outcome="uncertain"
    )
    gone = await _gone(client, answer, message_id=message_id, fallback="redact")
    return "already_gone" if gone else "deleted"


async def redact_message(
    client: ZulipClient, message: Message, *, account_user: AccountUser
) -> RedactionOutcome:
    message_id = await _check(message, account_user)
    expected = hashlib.sha256(message.text.encode()).hexdigest()
    answer = await call(
        client,
        f"messages/{message_id}",
        method="PATCH",
        params={"content": REDACTION_TEXT, "prev_content_sha256": expected},
        outcome="uncertain",
    )
    gone = await _gone(client, answer, message_id=message_id, fallback="delete")
    return "already_gone" if gone else "redacted"
