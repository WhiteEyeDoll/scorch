"""The user's uploads, where each is shared, and deleting one.

``GET /attachments`` lists every upload of the user's with every message
that links it, other people's included, even where the user cannot read
them. An upload's shares are the conversations of those messages, read back
by ID; a message that read leaves out is one the user cannot see, whose
conversation no plan can name. Zulip deletes the upload all the same
(docs/providers/zulip/behaviour.md), so those messages are its hidden
shares: the upload stays deletable, and the plan warns about them. An upload
no message links is orphaned.
"""

from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import UTC, datetime
from pathlib import PurePosixPath

from pydantic import ValidationError

from scorch.errors import ProviderError
from scorch.models import Record
from scorch.providers.models import DeleteOutcome, File, FileScope, ShareMessage
from scorch.providers.zulip.boundary import call, read
from scorch.providers.zulip.catalog import Conversation, direct_message
from scorch.providers.zulip.errors import adapter_error, is_authentication, refusal
from scorch.providers.zulip.history import by_ids
from scorch.providers.zulip.payloads import (
    Attachment,
    Attachments,
    MessageRow,
    Row,
)
from scorch.providers.zulip.session import ZulipClient

# Messages one read back asks for.
_BATCH = 100
# A creation time this large is in milliseconds.
_MILLISECONDS = 10**11

# The user a file must belong to: the signed-in account's.
type AccountUser = Callable[[], Awaitable[str]]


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
        batch = list(message_ids[start : start + _BATCH])
        fetched = await by_ids(client, batch)
        try:
            rows = [MessageRow.model_validate(message) for message in fetched.messages]
        except ValidationError:
            raise adapter_error("invalid_response") from None
        for row in rows:
            if row.id not in batch:
                raise adapter_error("invalid_response")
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
    user = await account_user()
    if file.owner_id != user:
        raise adapter_error("item_owner_mismatch")
    upload = await current_upload(client, file, int(user))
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
    return await _outcome(client, answer, file=file, user_id=int(user))


async def _outcome(
    client: ZulipClient, answer: dict[str, object], *, file: File, user_id: int
) -> DeleteOutcome:
    code = answer.get("code")
    if answer.get("result") == "success":
        return "deleted"
    if is_authentication(code):
        raise refusal(code)
    if code != "BAD_REQUEST":
        # No code Scorch knows is no evidence that nothing changed.
        raise refusal(code, outcome="uncertain")
    # A refusal changed nothing: the upload is gone, or still there. A read
    # that cannot tell counts it as there.
    try:
        gone = await current_upload(client, file, user_id) is None
    except ProviderError:
        gone = False
    if gone:
        return "already_gone"
    raise adapter_error("change_refused", outcome="refused")
