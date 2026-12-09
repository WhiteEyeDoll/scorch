"""The user's uploads, where each is shared, and deleting one.

``GET /attachments`` lists every upload of the user's with every message
that links it, other people's included, even where the user cannot read
them. An upload's shares are the conversations of those messages, read back
by ID; a message that read leaves out is one the user cannot see, whose
conversation no plan can name. Zulip deletes the upload all the same
(docs/providers/zulip/behaviour.md), so those messages are its hidden
shares: the upload stays deletable, and the plan warns about them. An upload
no message the user can see links is orphaned, hidden shares or not.

Right before a deletion, ``Uploads`` judges the upload again, from a listing
at most ``LISTING_LIFETIME`` seconds old and its linking messages read again.

The listing names sent messages only: an upload linked only from a scheduled
message or a draft has none, so it is orphaned, and deleting any upload
leaves their links pointing at nothing (``UNLISTED_LINKS``).
"""

import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import PurePosixPath

from scorch.models import Record
from scorch.providers.models import (
    DeleteOutcome,
    File,
    FileScope,
    Limitation,
    ShareMessage,
    TimeBounds,
)
from scorch.providers.resolution import OwnerCheck, require_deletable
from scorch.providers.zulip.boundary import Seen, call, read, settle
from scorch.providers.zulip.catalog import Conversation, conversation_of
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.history import by_ids
from scorch.providers.zulip.payloads import (
    Attachment,
    Attachments,
    Fetched,
    MessageRow,
)
from scorch.providers.zulip.session import ZulipClient
from scorch.providers.zulip.validation import require_id

# An upload's listing names only the sent messages that link it, never a
# scheduled message or a draft (docs/providers/zulip/behaviour.md), and
# nothing else tells an upload they link apart: every file plan states it,
# and so does the confirmation.
UNLISTED_LINKS = Limitation(
    code="scheduled_and_draft_links_unseen",
    message=(
        "Links in scheduled messages and drafts are not reported: an upload only "
        "they link counts as orphaned, and deleting an upload breaks their links"
    ),
    subjects=frozenset({"files"}),
    at_confirmation=True,
)

# A creation time this large is in milliseconds.
_MILLISECONDS = 10**11


def _created(attachment: Attachment) -> datetime:
    seconds = attachment.create_time
    if seconds >= _MILLISECONDS:
        seconds //= 1000
    return datetime.fromtimestamp(seconds, UTC)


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
            channel_id=conversation_of(row),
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
    bounds: TimeBounds,
) -> list[Upload]:
    """The user's uploads that ``files_scope`` covers and that were made
    within ``bounds``, each with every share. An upload made outside them is
    left out before its linking messages are read."""
    channels = frozenset(conversation.id for conversation in conversations)
    found = []
    for attachment in await _attachments(client):
        if not bounds.contains(_created(attachment)):
            continue
        upload = await _upload(client, attachment, user_id)
        if upload.file.in_listing(files_scope, channels):
            found.append(upload)
    return found


async def current_upload(
    client: ZulipClient, planned: File, listed: Iterable[Attachment]
) -> Upload | None:
    """The upload as ``listed`` names it, with its linking messages read
    now, or None when the listing does not have it."""
    for attachment in listed:
        if str(attachment.id) == planned.id:
            current = await _upload(client, attachment, int(planned.owner_id))
            if current.file.created_at != planned.created_at:
                # Not the upload the plan found: nothing can be judged.
                raise adapter_error("invalid_file")
            return current
    return None


# How many seconds a listing of the uploads serves the deletions after it.
LISTING_LIFETIME = 10.0


class Uploads:
    """The user's uploads, listed again for the changes that judge them.

    ``GET /attachments`` names every upload with every message that links
    it, in one answer as large as the user's uploads. Zulip's attachment
    events cannot say when an upload's shares change: a link someone else
    posts is told only to them, and a moved, edited, or deleted message to
    no one (docs/providers/zulip/behaviour.md). So a deletion judges its
    upload from a listing at most ``LISTING_LIFETIME`` seconds old, and
    reads the upload's linking messages again by ID right before, which
    places a message moved since in its new channel and counts one the user
    can no longer see as a hidden share. Taking an upload out of a message,
    and telling a refused change from one already gone, list it afresh.

    Mutable, because it keeps the latest listing; ``clock`` gives the
    seconds a listing's age is measured in.
    """

    def __init__(
        self, client: ZulipClient, *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.client = client
        self._clock = clock
        self._listed: tuple[Attachment, ...] = ()
        self._listed_at: float | None = None

    async def fresh(self) -> tuple[Attachment, ...]:
        """The uploads as the server lists them now."""
        # Its age counts from before the request, the safe side.
        started = self._clock()
        self._listed = tuple(await _attachments(self.client))
        self._listed_at = started
        return self._listed

    async def recent(self) -> tuple[Attachment, ...]:
        """The uploads as listed at most ``LISTING_LIFETIME`` seconds ago."""
        listed_at = self._listed_at
        if listed_at is None or self._clock() - listed_at >= LISTING_LIFETIME:
            return await self.fresh()
        return self._listed


def check_file(file: File) -> None:
    """Refuse, before any request, an upload the listing could not have
    offered: one with an ID no listing gives, or not marked deletable."""
    require_id(file.id, "invalid_file_id")
    require_deletable(file, adapter_error)


async def delete_file(
    uploads: Uploads, file: File, *, check_owner: OwnerCheck
) -> DeleteOutcome:
    """Delete one upload, after judging it again right before (``Uploads``)."""
    check_file(file)
    await check_owner(file.owner_id)
    client = uploads.client
    upload = await current_upload(client, file, await uploads.recent())
    if upload is None:
        return "already_gone"
    if upload.file.changed_since(file):
        raise adapter_error("file_changed", outcome="refused")
    answer = await call(
        client, f"attachments/{file.id}", method="DELETE", outcome="uncertain"
    )
    applied = await settle(
        answer, "file_delete", read_back=lambda: _upload_seen(uploads, file)
    )
    return "already_gone" if applied == "gone" else "deleted"


async def _upload_seen(uploads: Uploads, file: File) -> Seen:
    # The user's own uploads are listed whatever they link, so one the
    # listing leaves out is gone.
    listed = await uploads.fresh()
    current = await current_upload(uploads.client, file, listed)
    return "gone" if current is None else "there"
