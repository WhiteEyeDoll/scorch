"""Taking one of the user's uploads out of one conversation.

A Zulip upload is shared in a conversation by the messages that link it, and
the members of a conversation lose access to it once no message there links
it (docs/providers/zulip/behaviour.md). Taking it out edits the user's own
message to drop every link to it and keep the rest of its text, sending the
hash of the content just read, so a message edited meanwhile is refused
rather than overwritten. A message that holds nothing but the link is
deleted. Zulip deletes an upload with its last linking message, so such a
message is deleted only while another message still links the upload.
"""

import hashlib
import re
from collections.abc import Callable, Sequence
from datetime import UTC, datetime

from scorch.providers import shares
from scorch.providers.models import (
    File,
    FileShare,
    Limitation,
    RemovalOutcome,
    ShareMessage,
)
from scorch.providers.resolution import OwnerCheck
from scorch.providers.zulip.boundary import Seen, call, settle
from scorch.providers.zulip.catalog import Conversation
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.files import Upload, Uploads, check_file, current_upload
from scorch.providers.zulip.payloads import MessageRow, Reply
from scorch.providers.zulip.session import ZulipClient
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

# What an upload's address in code becomes: code shows the address as
# written and links nothing, so the address is replaced, and the code still
# reads as it did.
UPLOAD_REMOVED = "<upload removed>"

# An upload's address, with the server's or without, and with any query or
# fragment; not the start of a longer path, such as one ending in ".bak".
_ADDRESS = (
    r"(?:https?://[^\s<>()`\[\]]*)?/user_uploads/{path}"
    r"(?:[?#][^\s<>()`]*)?(?![\w/%~+=&@-]|[.,;:!?]\S)"
)
# A link to an upload, as Zulip writes one: in Markdown, an image or not,
# with or without a title; or a bare address, which Zulip links only with
# its scheme.
_LINK = (
    r"!?\[[^\]\n]*\]\(\s*<?{address}>?"
    r"(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^()\n]*\)))?\s*\)"
)
_BARE = r"<?(?=https?://){address}>?"
# A fenced block's opening or closing line, and its language.
_FENCE = re.compile(r"\s*(`{3,}|~{3,})[ \t]*\{?\.?([^\s`{}]*)")
# Fenced blocks whose content Zulip renders as Markdown, not as code.
_MARKDOWN_FENCES = frozenset({"quote", "spoiler"})
# Inline code, within one paragraph.
_SPAN = re.compile(r"(?<!\\)(`+)(?!`)((?:(?!\n[ \t]*\n).)+?)(?<!`)\1(?!`)", re.DOTALL)


def _closes(opening: str, line: str) -> bool:
    """Whether ``line`` closes the fenced block ``opening`` opened."""
    fence = line.strip()
    return set(fence) == {opening[0]} and len(fence) >= len(opening)


def _in_code(content: str, replace: Callable[[str], str]) -> str:
    """``content`` with ``replace`` applied to its code: fenced blocks other
    than quotes and spoilers, and inline code spans, which never cross a
    fence."""
    done: list[str] = []
    prose: list[str] = []
    # The fences of the open quotes and spoilers, innermost last, and of an
    # open code block, in which nothing else opens.
    open_fences: list[str] = []
    code: str | None = None

    def spans() -> None:
        done.append(
            _SPAN.sub(lambda span: span[1] + replace(span[2]) + span[1], "".join(prose))
        )
        prose.clear()

    for line in content.splitlines(keepends=True):
        fence = _FENCE.match(line)
        if code is not None:
            closed = _closes(code, line)
            done.append(line if closed else replace(line))
            code = None if closed else code
            continue
        if fence is None:
            prose.append(line)
            continue
        spans()
        done.append(line)
        if open_fences and _closes(open_fences[-1], line):
            open_fences.pop()
        elif fence[2].lower() in _MARKDOWN_FENCES:
            open_fences.append(fence[1])
        else:
            code = fence[1]
    spans()
    return "".join(done)


def without_links(content: str, path_id: str) -> str | None:
    """``content`` with every link to the upload at ``path_id`` taken out,
    and its address in code replaced with ``UPLOAD_REMOVED``; or None when
    there is no link to take out, or the address is still in it some other
    way, as one Zulip does not link."""
    address = _ADDRESS.format(path=re.escape(path_id))
    kept = _in_code(content, lambda code: re.sub(address, UPLOAD_REMOVED, code))
    kept, links = re.subn(_LINK.format(address=address), "", kept)
    kept, bare = re.subn(_BARE.format(address=address), "", kept)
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
            row,
            conversation,
            upload.attachment.path_id,
            permissions=permissions,
            now=now,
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


async def _send(client: ZulipClient, message: MessageRow, content: str) -> Reply:
    """Edit ``message`` to ``content``, or delete it when ``content`` is
    empty, as the message read just now, which the edit's hash names."""
    if not content:
        return await call(
            client, f"messages/{message.id}", method="DELETE", outcome="uncertain"
        )
    expected = hashlib.sha256(message.content.encode()).hexdigest()
    return await call(
        client,
        f"messages/{message.id}",
        method="PATCH",
        params={"content": content, "prev_content_sha256": expected},
        outcome="uncertain",
    )


async def remove_file_share(
    uploads: Uploads, share: FileShare, *, check_owner: OwnerCheck
) -> RemovalOutcome:
    """Take ``share``'s upload out of its conversation, after reading the
    upload and the message again right before; a share the listing found
    Scorch cannot take out is refused before any request."""
    file, held = share.file, share.message
    check_file(file)
    require_conversation(held.channel_id)
    message_id = require_id(held.message_id, "invalid_message_id")
    await shares.check_share(share, check_owner=check_owner, refused=adapter_error)
    upload = await current_upload(uploads.client, file, await uploads.fresh())
    seen = _seen(upload, held)
    if seen == "unseen":
        raise adapter_error("item_unverifiable", outcome="refused")
    if upload is None or seen == "gone":
        return "already_gone"
    # Read with the upload, just now.
    message = next(row for row in upload.linking if row.id == message_id)
    await check_owner(str(message.sender_id))
    content = without_links(message.content, upload.attachment.path_id)
    if content is None:
        raise adapter_error("share_not_removable", outcome="refused")
    if not content and set(upload.attachment.message_ids) <= {message_id}:
        # No other message links the upload, seen or not: deleting this one
        # would delete the upload, which the plan keeps.
        raise adapter_error("file_changed", outcome="refused")
    answer = await _send(uploads.client, message, content)
    applied = await settle(
        answer, "file_share_remove", read_back=lambda: _share_seen(uploads, share)
    )
    return "already_gone" if applied == "gone" else "removed"
