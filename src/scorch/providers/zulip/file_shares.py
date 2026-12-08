"""Taking one of the user's uploads out of one conversation.

A Zulip upload is shared in a conversation by the messages that link it, and
the members of a conversation lose access to it once no message there links
it (docs/providers/zulip/behaviour.md). Taking it out edits the user's own
message to drop every link to it and keep the rest of its text, sending the
hash of the content just read, so a message edited meanwhile is refused
rather than overwritten. A message that holds nothing but the link is
deleted. Zulip deletes an upload with its last linking message, which never
happens here: the upload is also shared elsewhere.
"""

import hashlib
import re
from collections.abc import Sequence
from datetime import UTC, datetime

from scorch.providers.models import File, FileShare, Limitation, RemovalOutcome
from scorch.providers.resolution import OwnerCheck
from scorch.providers.zulip.boundary import call, settle
from scorch.providers.zulip.catalog import Conversation
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.files import Upload, check_file, current_upload
from scorch.providers.zulip.history import message_gone
from scorch.providers.zulip.payloads import MessageRow
from scorch.providers.zulip.session import ZulipClient
from scorch.providers.zulip.settings import Permissions
from scorch.providers.zulip.validation import require_conversation, require_id

# Once an upload was linked in a public channel, Zulip keeps it open to every
# member, even after the link is edited out or its message deleted
# (docs/providers/zulip/behaviour.md); only deleting the upload ends that.
PUBLIC_UPLOADS_STAY_OPEN = Limitation(
    code="public_uploads_stay_open",
    message=(
        "Zulip keeps an upload open to every member once it was linked in a "
        "public channel; taking it out of a channel removes the link, not that "
        "access"
    ),
    subjects=frozenset({"files"}),
    at_confirmation=True,
    condition="taken_out",
)

# A link to an upload, as Zulip writes one: in Markdown, an image or not,
# with the server's address or without; or a bare address, which Zulip links
# only with its scheme, and never in code.
_LINK = r"!?\[[^\]\n]*\]\(\s*(?:https?://[^\s)]*)?/user_uploads/{path}\s*\)"
_BARE = r"(?<!`)https?://[^\s)`]*/user_uploads/{path}"


def without_links(content: str, path_id: str) -> str | None:
    """``content`` with every link to the upload at ``path_id`` taken out,
    or None when there is none to take out, or the upload's address is still
    in it some other way."""
    path = re.escape(path_id)
    kept, links = re.subn(_LINK.format(path=path), "", content)
    kept, bare = re.subn(_BARE.format(path=path), "", kept)
    if not links + bare or f"/user_uploads/{path_id}" in kept:
        return None
    return kept.strip()


def _removable(
    row: MessageRow,
    conversation: Conversation,
    path_id: str,
    *,
    permissions: Permissions,
    now: datetime,
) -> bool:
    """Whether Zulip lets the user take the upload at ``path_id`` out of
    ``row``, their message in ``conversation``, as ``remove_file_share``
    would: edit its links out, or delete it when they are all it holds,
    which neither an archived channel nor a passed time limit allows."""
    content = without_links(row.content, path_id)
    if content is None:
        return False
    sent = datetime.fromtimestamp(row.timestamp, UTC)
    if content:
        return permissions.edit_refusal(conversation, sent=sent, now=now) is None
    return permissions.deletion(conversation, sent=sent, now=now) is None


def mark_removable(
    uploads: Sequence[Upload],
    *,
    conversations: Sequence[Conversation],
    permissions: Permissions,
) -> list[File]:
    """The uploads' files, each of the user's messages in ``conversations``
    that links an upload also linked beyond them marked with whether Scorch
    can take the upload out with it, judged now from the messages the
    listing read: a share Zulip would refuse to take out is left out of the
    plan rather than refused when the run gets to it. Taking a share out
    checks again."""
    selected = {conversation.id: conversation for conversation in conversations}
    user_id = str(permissions.user_id)
    now = datetime.now(UTC)
    marked: list[File] = []
    for upload in uploads:
        file = upload.file
        if set(file.channel_ids) <= selected.keys():
            marked.append(file)
            continue
        rows = {str(row.id): row for row in upload.linking}
        messages = tuple(
            message.model_copy(
                update={
                    "removable": _removable(
                        rows[message.message_id],
                        selected[message.channel_id],
                        upload.attachment.path_id,
                        permissions=permissions,
                        now=now,
                    )
                }
            )
            if message.channel_id in selected and message.author_id == user_id
            else message
            for message in file.share_messages
        )
        marked.append(file.model_copy(update={"share_messages": messages}))
    return marked


async def remove_file_share(
    client: ZulipClient, share: FileShare, *, check_owner: OwnerCheck
) -> RemovalOutcome:
    """Take ``share``'s upload out of its conversation, after reading the
    upload and the message again right before; a share the listing found
    Scorch cannot take out is refused before any request."""
    file, held = share.file, share.message
    check_file(file)
    require_conversation(held.channel_id)
    message_id = require_id(held.message_id, "invalid_message_id")
    if held.removable is False:
        raise adapter_error("share_not_removable")
    await check_owner(file.owner_id)
    await check_owner(held.author_id)
    upload = await current_upload(client, file, int(file.owner_id))
    linked = upload is not None and any(
        (message.channel_id, message.message_id) == (held.channel_id, held.message_id)
        for message in upload.file.share_messages
    )
    if upload is None or not linked:
        # Gone, or no longer linked by that message: already out of there.
        return "already_gone"
    # Read with the upload, just now.
    message = next(row for row in upload.linking if row.id == message_id)
    await check_owner(str(message.sender_id))
    content = without_links(message.content, upload.attachment.path_id)
    if content is None:
        raise adapter_error("share_not_removable", outcome="refused")
    if content:
        answer = await call(
            client,
            f"messages/{message_id}",
            method="PATCH",
            params={
                "content": content,
                "prev_content_sha256": hashlib.sha256(
                    message.content.encode()
                ).hexdigest(),
            },
            outcome="uncertain",
        )
    else:
        # Nothing but the link: the message goes with it.
        answer = await call(
            client, f"messages/{message_id}", method="DELETE", outcome="uncertain"
        )
    applied = await settle(
        answer, "file_share_remove", gone=lambda: message_gone(client, message_id)
    )
    return "already_gone" if applied == "gone" else "removed"
