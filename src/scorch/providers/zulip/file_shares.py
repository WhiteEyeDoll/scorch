"""Taking one of the user's uploads out of one conversation.

A Zulip upload is shared in a conversation by the messages that link it, and
the members of a conversation lose access to it once no message there links
it (docs/providers/zulip/behaviour.md). Taking it out edits the user's own
message to drop every link to it and keep the rest of its text, sending the
hash of the content just read, so a message edited meanwhile is refused
rather than overwritten. A message that holds nothing but the link is
deleted. Zulip deletes an upload with its last linking message, so such a
message is deleted only while another message still links the upload, and
the listing never plans one that is the last. Which text links the upload,
and how it is taken out, is ``links``'s.
"""

import hashlib
from collections.abc import Sequence
from datetime import UTC, datetime

from scorch.models import Record
from scorch.providers import shares
from scorch.providers.models import (
    File,
    FileShare,
    Limitation,
    RemovalOutcome,
    ShareMessage,
)
from scorch.providers.resolution import OwnerCheck
from scorch.providers.zulip.boundary import Request, Rereads, Seen, change
from scorch.providers.zulip.catalog import Conversation
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.files import Upload, Uploads, check_file, current_upload
from scorch.providers.zulip.links import without_links
from scorch.providers.zulip.payloads import Attachment, MessageRow
from scorch.providers.zulip.settings import Permissions
from scorch.providers.zulip.validation import require_conversation, require_id

# Once an upload was linked in a public channel, Zulip keeps it open to every
# member, even after the link is edited out or its message deleted
# (docs/providers/zulip/behaviour.md); only deleting the upload ends that.
PUBLIC_UPLOADS_STAY_OPEN = Limitation(
    code="public_uploads_stay_open",
    message=(
        "An upload once linked in a public channel stays open to every member; "
        "taking it out removes only the link"
    ),
    subjects=frozenset({"files"}),
    at_confirmation=True,
    condition="taken_out",
)


def _last_link(attachment: Attachment, message_id: int) -> bool:
    """Whether message ``message_id`` is the only one that links the upload
    ``attachment`` lists, seen or not: deleting it would delete the upload,
    which a plan that takes the upload out of a conversation keeps."""
    return set(attachment.message_ids) <= {message_id}


def _removable(
    row: MessageRow,
    conversation: Conversation,
    attachment: Attachment,
    *,
    permissions: Permissions,
    now: datetime,
) -> bool:
    """Whether Zulip lets the user take the upload ``attachment`` lists out
    of ``row``, their message in ``conversation``, as ``remove_file_share``
    would: edit its links out, or delete it when they are all it holds,
    which neither an archived channel nor a passed time limit allows, nor
    its being the upload's last link."""
    content = without_links(row.content, attachment.path_id)
    if content is None:
        return False
    sent = datetime.fromtimestamp(row.timestamp, UTC)
    if content:
        return permissions.edit_refusal(conversation, sent=sent, now=now) is None
    if _last_link(attachment, row.id):
        return False
    return permissions.deletion(conversation, sent=sent, now=now) is None


async def mark_removable(
    uploads: Sequence[Upload],
    *,
    conversations: Sequence[Conversation],
    permissions: Permissions,
) -> list[File]:
    """The uploads' files, the user's messages that ``shares.mark_removable``
    asks about each judged by ``_removable``, now, from the messages the
    listing read. Taking a share out checks again."""
    by_file = {upload.file.id: upload for upload in uploads}
    now = datetime.now(UTC)

    async def judge(
        file: File, message: ShareMessage, conversation: Conversation
    ) -> bool:
        upload = by_file[file.id]
        row = next(row for row in upload.linking if str(row.id) == message.message_id)
        return _removable(
            row, conversation, upload.attachment, permissions=permissions, now=now
        )

    return await shares.mark_removable(
        [upload.file for upload in uploads],
        conversations,
        user_id=str(permissions.user_id),
        judge=judge,
    )


def _seen(upload: Upload | None, held: ShareMessage) -> Seen:
    """Where the share ``held`` stands in ``upload`` as just listed: there
    while its message, read again, links the upload in its conversation;
    gone once the upload is, or the message no longer links it there; and
    unseen while the upload's listing still names the message but the read
    leaves it out, as it leaves out one gone and one hidden from the user
    alike."""
    if upload is None:
        return "gone"
    for message in upload.file.share_messages:
        if message.message_id == held.message_id:
            return "there" if message.channel_id == held.channel_id else "gone"
    if int(held.message_id) in upload.attachment.message_ids:
        return "unseen"
    return "gone"


async def _share_seen(uploads: Uploads, share: FileShare) -> Seen:
    upload = await current_upload(uploads.client, share.file, await uploads.fresh())
    return _seen(upload, share.message)


class _Removal(Record):
    """How a share is taken out, as the upload, listed just now, and its
    message, read with it, say: what the message holds, and what it will
    hold once every link to the upload is out, nothing when it is to be
    deleted."""

    read: str
    content: str


async def _removal(
    uploads: Uploads, share: FileShare, *, check_owner: OwnerCheck
) -> _Removal | None:
    """How to take ``share`` out, judged from a fresh listing of its upload
    and a read of its message, or None once it is gone: the upload, or the
    message's link to it in its conversation. A message the listing names
    but the read leaves out, someone else's, one whose link is in a form
    Scorch does not edit out, and one holding nothing but the upload's last
    link are refused."""
    upload = await current_upload(uploads.client, share.file, await uploads.fresh())
    seen = _seen(upload, share.message)
    if seen == "unseen":
        raise adapter_error("item_unverifiable", outcome="refused")
    if upload is None or seen == "gone":
        return None
    message_id = int(share.message.message_id)
    message = next(row for row in upload.linking if row.id == message_id)
    await check_owner(str(message.sender_id))
    content = without_links(message.content, upload.attachment.path_id)
    if content is None:
        raise adapter_error("share_not_removable", outcome="refused")
    if not content and _last_link(upload.attachment, message_id):
        raise adapter_error("file_changed", outcome="refused")
    return _Removal(read=message.content, content=content)


async def remove_file_share(
    uploads: Uploads, share: FileShare, *, check_owner: OwnerCheck
) -> RemovalOutcome:
    """Take ``share``'s upload out of its conversation, after reading the
    upload and the message again right before, and again before the change
    is sent again after a rate-limit wait; a share the listing found Scorch
    cannot take out is refused before any request."""
    file, held = share.file, share.message
    check_file(file)
    require_conversation(held.channel_id)
    message_id = require_id(held.message_id, "invalid_message_id")
    await shares.check_share(share, check_owner=check_owner, refused=adapter_error)
    removal = await _removal(uploads, share, check_owner=check_owner)
    if removal is None:
        return "already_gone"

    async def unchanged() -> Seen:
        # The change is the same request again only while the message reads
        # as it did, which an edit's hash would check too, but a deletion
        # does not send.
        again = await _removal(uploads, share, check_owner=check_owner)
        if again is None:
            return "gone"
        if again != removal:
            raise adapter_error("message_changed", outcome="refused")
        return "there"

    request = Request(endpoint=f"messages/{message_id}", method="DELETE")
    if removal.content:
        # The edit sends the hash of the content just read, so a message
        # edited meanwhile is refused rather than overwritten.
        expected = hashlib.sha256(removal.read.encode()).hexdigest()
        request = Request(
            endpoint=request.endpoint,
            method="PATCH",
            params={"content": removal.content, "prev_content_sha256": expected},
        )
    applied = await change(
        uploads.client,
        request,
        "file_share_remove",
        rereads=Rereads(
            recheck=unchanged, read_back=lambda: _share_seen(uploads, share)
        ),
    )
    return "already_gone" if applied == "gone" else "removed"
