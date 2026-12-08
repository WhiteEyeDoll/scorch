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

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from pathlib import PurePosixPath

from scorch.models import Record
from scorch.providers.models import DeleteOutcome, File, FileScope, ShareMessage
from scorch.providers.zulip.boundary import call, read, settle
from scorch.providers.zulip.catalog import Conversation, direct_message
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
from scorch.providers.zulip.validation import AccountUser, check_owner

# Messages one read back asks for.
_BATCH = 100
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
        return str(row.stream_id)
    if row.type != "private":
        raise adapter_error("invalid_response")
    return direct_message({person.id for person in row.display_recipient}).id


class Shares(Record):
    """Where the messages that link an upload are: those the user can see,
    and how many they cannot."""

    messages: tuple[ShareMessage, ...]
    hidden: int

    @property
    def conversations(self) -> frozenset[str]:
        return frozenset(message.channel_id for message in self.messages)


async def _shares(client: ZulipClient, message_ids: Sequence[int]) -> Shares:
    shares: list[ShareMessage] = []
    seen: set[int] = set()
    for start in range(0, len(message_ids), _BATCH):
        for row in await by_ids(
            client, message_ids[start : start + _BATCH], Fetched[MessageRow]
        ):
            seen.add(row.id)
            shares.append(
                ShareMessage(
                    channel_id=_conversation_of(row),
                    message_id=str(row.id),
                    author_id=str(row.sender_id),
                )
            )
    return Shares(messages=tuple(shares), hidden=len(set(message_ids) - seen))


async def _file(client: ZulipClient, attachment: Attachment, user_id: int) -> File:
    shares = await _shares(client, attachment.message_ids)
    suffix = PurePosixPath(attachment.name).suffix.lstrip(".").lower()
    return File(
        id=str(attachment.id),
        owner_id=str(user_id),
        created_at=_created(attachment),
        channel_ids=tuple(sorted(shares.conversations)),
        share_messages=shares.messages,
        hidden_shares=shares.hidden,
        deletable=True,
        file_type=suffix or None,
        size=attachment.size,
        name=attachment.name,
    )


async def _attachments(client: ZulipClient) -> list[Attachment]:
    listed = await read(client, "attachments", Attachments)
    if len({attachment.id for attachment in listed.attachments}) != len(
        listed.attachments
    ):
        raise adapter_error("repeated_file")
    return list(listed.attachments)


def _wanted(file: File, scope: FileScope, channels: frozenset[str]) -> bool:
    if not file.channel_ids:
        return scope != "channels"
    return scope != "orphaned" and bool(channels.intersection(file.channel_ids))


async def list_files(
    client: ZulipClient,
    conversations: Iterable[Conversation],
    *,
    user_id: int,
    files_scope: FileScope,
) -> list[File]:
    """The user's uploads that ``files_scope`` covers, each with every share."""
    channels = frozenset(conversation.id for conversation in conversations)
    found = []
    for attachment in await _attachments(client):
        file = await _file(client, attachment, user_id)
        if _wanted(file, files_scope, channels):
            found.append(file)
    return found


class Upload(Record):
    """An upload as the server lists it now: its listing, and the file."""

    attachment: Attachment
    file: File


async def current_upload(
    client: ZulipClient, planned: File, user_id: int
) -> Upload | None:
    """The upload as the server lists it now, or None when it is gone."""
    for attachment in await _attachments(client):
        if str(attachment.id) == planned.id:
            current = await _file(client, attachment, user_id)
            if current.created_at != planned.created_at:
                # Not the upload the plan found: nothing can be judged.
                raise adapter_error("invalid_response")
            return Upload(attachment=attachment, file=current)
    return None


def check_file(file: File) -> None:
    """Refuse, before any request, an upload the listing could not have offered."""
    if file.deletable is not True or not file.id.isdecimal() or file.id.startswith("0"):
        raise adapter_error("file_not_deletable")


async def delete_file(
    client: ZulipClient, file: File, *, account_user: AccountUser
) -> DeleteOutcome:
    """Delete one upload, after reading it again right before."""
    check_file(file)
    await check_owner(file.owner_id, account_user)
    user_id = int(file.owner_id)
    upload = await current_upload(client, file, user_id)
    if upload is None:
        return "already_gone"
    current = upload.file
    # A share the plan did not show, or more hidden ones than it warned about.
    if not set(current.channel_ids) <= set(file.channel_ids) or (
        current.hidden_shares or 0
    ) > (file.hidden_shares or 0):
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
