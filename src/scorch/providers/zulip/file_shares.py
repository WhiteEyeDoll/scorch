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

from scorch.providers.models import FileShare, Limitation, RemovalOutcome
from scorch.providers.zulip.boundary import call, settle
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.files import check_file, current_upload
from scorch.providers.zulip.history import by_ids, message_gone
from scorch.providers.zulip.payloads import Fetched, MessageRow
from scorch.providers.zulip.session import ZulipClient
from scorch.providers.zulip.validation import ID, AccountUser, check_owner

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


async def remove_file_share(
    client: ZulipClient, share: FileShare, *, account_user: AccountUser
) -> RemovalOutcome:
    """Take ``share``'s upload out of its conversation, after reading the
    upload and the message again right before."""
    file, held = share.file, share.message
    check_file(file)
    if not ID.fullmatch(held.message_id):
        raise adapter_error("message_not_changeable")
    await check_owner(file.owner_id, account_user)
    await check_owner(held.author_id, account_user)
    upload = await current_upload(client, file, int(file.owner_id))
    linked = upload is not None and any(
        (message.channel_id, message.message_id) == (held.channel_id, held.message_id)
        for message in upload.file.share_messages
    )
    if upload is None or not linked:
        # Gone, or no longer linked by that message: already out of there.
        return "already_gone"
    message_id = int(held.message_id)
    found = await by_ids(client, [message_id], Fetched[MessageRow])
    if not found:
        return "already_gone"
    message = found[0]
    await check_owner(str(message.sender_id), account_user)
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
        answer, "share_remove", gone=lambda: message_gone(client, message_id)
    )
    return "already_gone" if applied == "gone" else "removed"
