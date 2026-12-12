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

The listing names sent messages only. The user's own scheduled messages and,
when the server keeps them, drafts are read too, and those whose content
holds an upload's address are its unsent shares: Scorch cannot take it out
of them, so they keep it from being orphaned and share it beyond any
channels. Each names the conversation it is to be sent to, but a draft
without a recipient, so the upload's unsent shares say where they go
(``File.unsent_channel_ids``). Other people's, and drafts the server does
not keep, cannot be read: an upload only they link counts as orphaned, and
deleting any upload leaves their links pointing at nothing
(``UNLISTED_LINKS``).
"""

import time
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime
from pathlib import PurePosixPath

from pydantic import Field

from scorch.models import Record
from scorch.providers.models import (
    DeleteOutcome,
    File,
    FileScope,
    Limitation,
    OpaqueId,
    ShareMessage,
    TimeBounds,
)
from scorch.providers.resolution import OwnerCheck, require_deletable
from scorch.providers.zulip.boundary import Request, Rereads, Seen, change, read
from scorch.providers.zulip.catalog import (
    Conversation,
    addressed_to,
    conversation_of,
)
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.history import by_ids
from scorch.providers.zulip.payloads import (
    Attachment,
    Attachments,
    Draft,
    Drafts,
    Fetched,
    MessageRow,
    ScheduledRow,
)
from scorch.providers.zulip.scheduled import scheduled_rows, scheduled_to
from scorch.providers.zulip.session import ZulipClient
from scorch.providers.zulip.validation import require_id

# An upload's listing names only the sent messages that link it, never a
# scheduled message or a draft (docs/providers/zulip/behaviour.md). The
# user's own scheduled messages and synced drafts are read, but nothing tells
# an upload other people's, or drafts the server does not keep, link apart:
# every file plan states it, and so does the confirmation.
UNLISTED_LINKS = Limitation(
    code="scheduled_and_draft_links_unseen",
    message=(
        "Links in other people's scheduled messages and drafts, and in your "
        "drafts Zulip does not keep, are not reported: an upload only they link "
        "counts as orphaned, and deleting an upload breaks their links"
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


class Unsent(Record):
    """One of the user's unsent messages the server keeps: its content, and
    the conversation it is to be sent to, None for a draft without a
    recipient."""

    # The message itself, so it stays out of the record's repr.
    content: str = Field(repr=False)
    channel_id: OpaqueId | None


class Listed(Record):
    """The user's uploads as the server lists them, and the user's unsent
    messages the server keeps: their scheduled messages and synced drafts."""

    attachments: tuple[Attachment, ...]
    scheduled: tuple[ScheduledRow, ...]
    drafts: tuple[Draft, ...]

    def unsent(self, user_id: int) -> tuple[Unsent, ...]:
        """Each of ``user_id``'s unsent messages, with where it is to be sent."""
        return (
            *(
                Unsent(content=row.content, channel_id=scheduled_to(row, user_id))
                for row in self.scheduled
            ),
            *(
                Unsent(
                    content=draft.content,
                    channel_id=addressed_to(draft.type, draft.to, user_id),
                )
                for draft in self.drafts
            ),
        )


class Upload(Record):
    """An upload as the server lists it now: its listing, the file, and the
    messages linking it that the user can see, as read."""

    attachment: Attachment
    file: File
    linking: tuple[MessageRow, ...]


async def _upload(
    client: ZulipClient,
    attachment: Attachment,
    *,
    user_id: int,
    unsent: Iterable[Unsent],
) -> Upload:
    linking = await by_ids(client, attachment.message_ids, Fetched[MessageRow])
    # Any mention of the upload's address counts, so a link is never missed
    # for its form.
    address = f"/user_uploads/{attachment.path_id}"
    shares = tuple(
        ShareMessage(
            channel_id=conversation_of(row),
            message_id=str(row.id),
            author_id=str(row.sender_id),
        )
        for row in linking
    )
    seen = {row.id for row in linking}
    links = [message for message in unsent if address in message.content]
    suffix = PurePosixPath(attachment.name).suffix.lstrip(".").lower()
    file = File(
        id=str(attachment.id),
        owner_id=str(user_id),
        created_at=_created(attachment),
        channel_ids=tuple(sorted({share.channel_id for share in shares})),
        share_messages=shares,
        hidden_shares=len(set(attachment.message_ids) - seen),
        unsent_shares=len(links),
        unsent_channel_ids=tuple(
            sorted({link.channel_id for link in links if link.channel_id is not None})
        ),
        deletable=True,
        file_type=suffix or None,
        size=attachment.size,
        name=attachment.name,
    )
    return Upload(attachment=attachment, file=file, linking=linking)


async def _attachments(client: ZulipClient) -> tuple[Attachment, ...]:
    listed = await read(client, "attachments", Attachments)
    if len({attachment.id for attachment in listed.attachments}) != len(
        listed.attachments
    ):
        raise adapter_error("repeated_file")
    return listed.attachments


async def _drafts(
    client: ZulipClient, drafts_synced: Callable[[], Awaitable[bool]]
) -> tuple[Draft, ...]:
    """The user's drafts when the server keeps them; it refuses to list
    drafts it does not."""
    if not await drafts_synced():
        return ()
    return (await read(client, "drafts", Drafts)).drafts


async def list_uploads(
    uploads: Uploads,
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
    listed = await uploads.listing()
    unsent = listed.unsent(user_id)
    found = []
    for attachment in listed.attachments:
        if not bounds.contains(_created(attachment)):
            continue
        upload = await _upload(
            uploads.client, attachment, user_id=user_id, unsent=unsent
        )
        if upload.file.in_listing(files_scope, channels):
            found.append(upload)
    return found


async def current_upload(
    client: ZulipClient, planned: File, listed: Listed
) -> Upload | None:
    """The upload as ``listed`` names it, with its linking messages read
    now, or None when the listing does not have it."""
    for attachment in listed.attachments:
        if str(attachment.id) == planned.id:
            user_id = int(planned.owner_id)
            current = await _upload(
                client,
                attachment,
                user_id=user_id,
                unsent=listed.unsent(user_id),
            )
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
    can no longer see as a hidden share. Each listing reads the user's
    unsent messages too. Taking an upload out of a message, judging an
    upload again before its deletion is sent again after a rate-limit wait,
    and telling a refused change from one already gone, list it afresh.

    Mutable, because it keeps the latest listing; ``drafts_synced`` says
    whether the server keeps the user's drafts, and ``clock`` gives the
    seconds a listing's age is measured in.
    """

    def __init__(
        self,
        client: ZulipClient,
        *,
        drafts_synced: Callable[[], Awaitable[bool]],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.client = client
        self._drafts_synced = drafts_synced
        self._clock = clock
        self._listed = Listed(attachments=(), scheduled=(), drafts=())
        self._listed_at: float | None = None

    async def listing(self) -> Listed:
        """The uploads, and the unsent messages, as the server lists them
        now, without keeping the listing for the deletions."""
        return Listed(
            attachments=await _attachments(self.client),
            scheduled=await scheduled_rows(self.client),
            drafts=await _drafts(self.client, self._drafts_synced),
        )

    async def fresh(self) -> Listed:
        """The listing as the server gives it now, kept for the deletions."""
        # Its age counts from before the requests, the safe side.
        started = self._clock()
        self._listed = await self.listing()
        self._listed_at = started
        return self._listed

    async def recent(self) -> Listed:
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


async def _judged(uploads: Uploads, planned: File, listed: Listed) -> Seen:
    """The upload the plan found, as ``listed`` names it now: ``gone`` once
    the listing no longer has it, ``there`` while it is as the plan judged
    it; one with a share, more hidden or unsent shares, an unsent one to
    be sent where the plan did not show, or a verdict the plan did not show
    is refused (``File.changed_since``)."""
    upload = await current_upload(uploads.client, planned, listed)
    if upload is None:
        return "gone"
    if upload.file.changed_since(planned):
        raise adapter_error("file_changed", outcome="refused")
    return "there"


async def delete_file(
    uploads: Uploads, file: File, *, check_owner: OwnerCheck
) -> DeleteOutcome:
    """Delete one upload, after judging it again right before (``Uploads``),
    and from a fresh listing before the deletion is sent again after a
    rate-limit wait."""
    check_file(file)
    await check_owner(file.owner_id)
    if await _judged(uploads, file, await uploads.recent()) == "gone":
        return "already_gone"

    async def judged_afresh() -> Seen:
        return await _judged(uploads, file, await uploads.fresh())

    applied = await change(
        uploads.client,
        Request(endpoint=f"attachments/{file.id}", method="DELETE"),
        "file_delete",
        rereads=Rereads(
            recheck=judged_afresh, read_back=lambda: _upload_seen(uploads, file)
        ),
    )
    return "already_gone" if applied == "gone" else "deleted"


async def _upload_seen(uploads: Uploads, file: File) -> Seen:
    # The user's own uploads are listed whatever they link, so one the
    # listing leaves out is gone.
    listed = await uploads.fresh()
    current = await current_upload(uploads.client, file, listed)
    return "gone" if current is None else "there"
