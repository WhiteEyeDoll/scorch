"""The user's uploads, where each is shared, and deleting one.

``GET /attachments`` lists every upload of the user's with every message
that links it, other people's included, even where the user cannot read
them. An upload's shares are the conversations of those messages, read back
by ID; a message that read leaves out is one the user cannot see, whose
conversation no plan can name. Zulip deletes the upload all the same
(docs/providers/zulip/behaviour.md), so those messages are its hidden
shares: the upload stays deletable, and the plan warns about them. An upload
no message the user can see links is orphaned, hidden shares or not.
"""

from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import PurePosixPath

from scorch.models import Record
from scorch.providers.models import DeleteOutcome, File, FileScope, ShareMessage
from scorch.providers.resolution import OwnerCheck
from scorch.providers.zulip.boundary import call, read, settle
from scorch.providers.zulip.catalog import Conversation, channel_id, direct_message
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.history import by_ids
from scorch.providers.zulip.payloads import (
    Attachment,
    Attachments,
    Fetched,
    MessageRow,
    Row,
)
from scorch.providers.zulip.session import ZulipClient
from scorch.providers.zulip.validation import require_id

# A creation time this large is in milliseconds.
_MILLISECONDS = 10**11


def _created(attachment: Attachment) -> datetime:
    seconds = attachment.create_time
    if seconds >= _MILLISECONDS:
        seconds //= 1000
    return datetime.fromtimestamp(seconds, UTC)


def _conversation_of(row: Row) -> str:
    if isinstance(row.display_recipient, str):
        if row.type != "stream" or row.stream_id is None:
            raise adapter_error("invalid_response")
        return channel_id(row.stream_id)
    if row.type != "private":
        raise adapter_error("invalid_response")
    return direct_message({person.id for person in row.display_recipient}).id


class Upload(Record):
    """An upload as the server lists it now: its listing, the file, and the
    messages linking it that the user can see, as read."""

    attachment: Attachment
    file: File
    linking: tuple[MessageRow, ...]


async def _upload(client: ZulipClient, attachment: Attachment, user_id: int) -> Upload:
    linking = await by_ids(client, attachment.message_ids, Fetched[MessageRow])
    shares = tuple(
        ShareMessage(
            channel_id=_conversation_of(row),
            message_id=str(row.id),
            author_id=str(row.sender_id),
        )
        for row in linking
    )
    seen = {row.id for row in linking}
    suffix = PurePosixPath(attachment.name).suffix.lstrip(".").lower()
    file = File(
        id=str(attachment.id),
        owner_id=str(user_id),
        created_at=_created(attachment),
        channel_ids=tuple(sorted({share.channel_id for share in shares})),
        share_messages=shares,
        hidden_shares=len(set(attachment.message_ids) - seen),
        deletable=True,
        file_type=suffix or None,
        size=attachment.size,
        name=attachment.name,
    )
    return Upload(attachment=attachment, file=file, linking=linking)


async def _attachments(client: ZulipClient) -> list[Attachment]:
    listed = await read(client, "attachments", Attachments)
    if len({attachment.id for attachment in listed.attachments}) != len(
        listed.attachments
    ):
        raise adapter_error("repeated_file")
    return list(listed.attachments)


async def list_uploads(
    client: ZulipClient,
    conversations: Iterable[Conversation],
    *,
    user_id: int,
    files_scope: FileScope,
) -> list[Upload]:
    """The user's uploads that ``files_scope`` covers, each with every share."""
    channels = frozenset(conversation.id for conversation in conversations)
    found = []
    for attachment in await _attachments(client):
        upload = await _upload(client, attachment, user_id)
        if upload.file.in_listing(files_scope, channels):
            found.append(upload)
    return found


async def current_upload(
    client: ZulipClient, planned: File, user_id: int
) -> Upload | None:
    """The upload as the server lists it now, or None when it is gone."""
    for attachment in await _attachments(client):
        if str(attachment.id) == planned.id:
            current = await _upload(client, attachment, user_id)
            if current.file.created_at != planned.created_at:
                # Not the upload the plan found: nothing can be judged.
                raise adapter_error("invalid_response")
            return current
    return None


def check_file(file: File) -> None:
    """Refuse, before any request, an upload the listing could not have
    offered: one with an ID no listing gives, or not marked deletable."""
    require_id(file.id, "invalid_file_id")
    if file.deletable is not True:
        raise adapter_error("file_not_deletable")


async def delete_file(
    client: ZulipClient, file: File, *, check_owner: OwnerCheck
) -> DeleteOutcome:
    """Delete one upload, after reading it again right before."""
    check_file(file)
    await check_owner(file.owner_id)
    user_id = int(file.owner_id)
    upload = await current_upload(client, file, user_id)
    if upload is None:
        return "already_gone"
    if upload.file.changed_since(file):
        raise adapter_error("file_changed", outcome="refused")
    answer = await call(
        client, f"attachments/{file.id}", method="DELETE", outcome="uncertain"
    )
    applied = await settle(
        answer,
        "file_delete",
        gone=lambda: _upload_gone(client, file, user_id),
    )
    return "already_gone" if applied == "gone" else "deleted"


async def _upload_gone(client: ZulipClient, file: File, user_id: int) -> bool:
    return await current_upload(client, file, user_id) is None
