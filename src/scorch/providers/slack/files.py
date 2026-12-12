"""Slack file listing and deletion for the authenticated user's own uploads."""

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Annotated

from pydantic import MISSING, Field, JsonValue, StrictBool, StrictInt, StrictStr
from slack_sdk.web.async_client import AsyncWebClient

from scorch.errors import ProviderError
from scorch.models import Array, ReadOnlyMap, Record, empty_map
from scorch.providers.events import per_channel
from scorch.providers.models import (
    ALL_DATES,
    DeleteOutcome,
    File,
    FileScope,
    Ineligibility,
    Limitation,
    ShareMessage,
    TimeBounds,
)
from scorch.providers.resolution import OwnerCheck, require_deletable
from scorch.providers.slack.boundary import DELETED, change, read
from scorch.providers.slack.catalog import Conversation
from scorch.providers.slack.errors import FILE_GONE, AdapterCode, adapter_error
from scorch.providers.slack.pages import (
    PAGE_SIZE_LIMIT,
    Numbering,
    OverBudgetError,
    combined_listing,
    numbered_pages,
)
from scorch.providers.slack.payloads import (
    ChannelId,
    Count,
    EpochSeconds,
    FileId,
    SlackPayload,
    SlackTimestamp,
    UserId,
)
from scorch.providers.slack.scopes import FILE_DISCOVERY
from scorch.providers.slack.times import epoch_seconds
from scorch.providers.slack.validation import (
    FILE_ID,
    check_target,
)
from scorch.values import unique

# Uploads stored by Slack and text snippets, the kinds whose share lists were
# verified. Everything else is never deleted: placeholders for deleted files,
# references to externally hosted files, canvases and lists, which other
# people edit (docs/providers/slack/behaviour.md), and any kind not seen yet.
_DELETABLE_MODES = frozenset({"hosted", "snippet"})
# Why a file of the user's is not deletable, as a plan's notes say after the
# number of files.
NOT_AN_UPLOAD = Ineligibility(
    code="not_an_upload",
    message="canvases, lists, or other files that are not uploads",
)
SHARES_INCOMPLETE = Ineligibility(
    code="shares_incomplete", message="with shares Slack did not list in full"
)

# Slack lists shares in private conversations only where the caller is a
# member, and drops the others without a sign, yet files.delete removes the
# file there too (docs/providers/slack/behaviour.md). It cannot be detected,
# so every file plan states it, and so does the confirmation.
UNREPORTED_SHARES = Limitation(
    code="unreported_private_shares",
    message=(
        "Shares in private conversations you are not a member of are not "
        "reported; deleting a file removes it from them too"
    ),
    subjects=frozenset({"files"}),
    at_confirmation=True,
)
# A file attached in Slack's app to a message scheduled there, or to a draft,
# has no share Slack reports, and neither message can be read
# (docs/providers/slack/behaviour.md), so it cannot be told from an orphaned
# file: every plan of orphaned files states it, and so does the confirmation.
UNSENT_ATTACHMENTS = Limitation(
    code="unsent_attachments_orphaned",
    message=(
        "Files attached to messages scheduled in Slack's app, or to drafts, have "
        "no shares Slack reports, so they are listed as orphaned"
    ),
    subjects=frozenset({"files"}),
    at_confirmation=True,
    condition="orphaned",
)


class ShareEntry(SlackPayload):
    """One message that shares a file in a conversation: its timestamp and
    who shared it. Each is optional: a file whose entries leave one out is
    simply not one whose shares Scorch can take out."""

    ts: SlackTimestamp | MISSING = MISSING
    share_user_id: UserId | MISSING = MISSING


# ``{"public": {"C…": [entry, ...]}, "private": {...}}``: a file's share
# messages by conversation, under each kind of conversation Slack names.
type _SharesByKind = ReadOnlyMap[str, ReadOnlyMap[ChannelId, Array[ShareEntry]]]


class FileRecord(SlackPayload):
    """A file object from ``files.list`` or ``files.info``."""

    id: FileId
    user: UserId
    mode: StrictStr | MISSING = MISSING
    filetype: StrictStr = ""
    # The label is the title, else the name; only the one used must be text.
    title: JsonValue = None
    name: JsonValue = None
    size: Count | None = None
    created: EpochSeconds
    # Required: a missing list would read as "no shares", which is exactly
    # what selects a file for deletion in orphan mode.
    channels: Array[ChannelId]
    groups: Array[ChannelId]
    ims: Array[ChannelId]
    # Slack leaves ``shares`` out of a file shared nowhere; the three lists
    # above already name every conversation, so it only adds evidence.
    shares: _SharesByKind = Field(default_factory=empty_map)
    # Slack marks a file whose share list in this response is incomplete.
    has_more_shares: StrictBool = False
    skipped_shares: StrictBool = False

    @property
    def kind(self) -> str | None:
        """Slack's file type, else its storage mode; None when it states neither."""
        mode = None if self.mode is MISSING else self.mode
        return self.filetype or mode or None

    @property
    def shares_omitted(self) -> bool:
        return self.has_more_shares or self.skipped_shares

    def shared_in(self) -> tuple[ChannelId, ...]:
        """Every conversation the file is shared in, from every list."""
        named = [
            channel for by_channel in self.shares.values() for channel in by_channel
        ]
        return unique((*self.channels, *self.groups, *self.ims, *named))

    def entry(self, channel_id: str, ts: str) -> ShareEntry | None:
        """The share message at ``ts`` in ``channel_id``, if Slack lists it."""
        for by_channel in self.shares.values():
            for entry in by_channel.get(channel_id, ()):
                if entry.ts == ts:
                    return entry
        return None

    def share_messages(self) -> tuple[ShareMessage, ...]:
        """The messages that share the file, when Slack names each one's
        timestamp and sharer in every conversation the file is in; else none."""
        messages: list[ShareMessage] = []
        for by_channel in self.shares.values():
            for channel_id, entries in by_channel.items():
                for entry in entries:
                    if entry.ts is MISSING or entry.share_user_id is MISSING:
                        return ()
                    messages.append(
                        ShareMessage(
                            channel_id=channel_id,
                            message_id=entry.ts,
                            author_id=entry.share_user_id,
                        )
                    )
        if {message.channel_id for message in messages} != set(self.shared_in()):
            return ()
        return tuple(messages)


class _FileInfo(SlackPayload):
    file: FileRecord


class _FilePaging(SlackPayload):
    total: Count
    pages: Count
    # An absent page means the request's; an explicit null is malformed.
    page: Annotated[StrictInt, Field(ge=1)] | MISSING = MISSING
    count: Annotated[StrictInt, Field(ge=1)] = PAGE_SIZE_LIMIT


class FilePage[Row](SlackPayload):
    """One numbered ``files.list`` page, each file parsed as the reader's ``Row``."""

    paging: _FilePaging
    files: Array[Row]

    def numbering(self) -> Numbering:
        paging = self.paging
        return Numbering(
            number=None if paging.page is MISSING else paging.page,
            total=paging.total,
            pages=paging.pages,
            size=paging.count,
            on_page=len(self.files),
            exact_total=False,
        )


_PAGE_CODES: Mapping[str, AdapterCode] = MappingProxyType(
    {
        "paging": "invalid_file_list",
        "paging.total": "invalid_pagination",
        "paging.pages": "invalid_pagination",
        "paging.page": "invalid_pagination",
        "paging.count": "invalid_pagination",
        "files.*": "invalid_file",
    }
)


def _ineligibility(
    record: FileRecord, *, shares_complete: bool
) -> Ineligibility | None:
    """Why the file is not deletable, or None when it is."""
    if record.mode not in _DELETABLE_MODES:
        return NOT_AN_UPLOAD
    return None if shares_complete else SHARES_INCOMPLETE


def _file(record: FileRecord, *, shares_complete: bool = True) -> File:
    """Convert one file object; an incomplete share list makes it undeletable.

    The scope rule and orphan selection both decide on the file's shares, so a
    file whose shares Slack did not fully report is never offered for deletion.
    """
    label = record.title or record.name or None
    if label is not None and not isinstance(label, str):
        raise adapter_error("invalid_file")
    reason = _ineligibility(record, shares_complete=shares_complete)
    return File(
        id=record.id,
        owner_id=record.user,
        created_at=record.created,
        channel_ids=record.shared_in(),
        share_messages=record.share_messages() if shares_complete else (),
        deletable=reason is None,
        ineligible_reason=reason,
        file_type=record.kind,
        size=record.size,
        name=label,
    )


async def reread(client: AsyncWebClient, listed: File) -> tuple[File, FileRecord]:
    """``files.info`` for ``listed``, which must name the same upload: the
    file as it is now, and the record it was read from."""
    record = (
        await read(
            client.files_info(file=listed.id),
            _FileInfo,
            "invalid_file",
            scope=FILE_DISCOVERY,
        )
    ).file
    current = _file(record, shares_complete=not record.shares_omitted)
    if (current.id, current.owner_id, current.created_at) != (
        listed.id,
        listed.owner_id,
        listed.created_at,
    ):
        raise adapter_error("invalid_file")
    return current, record


async def _complete_shares(client: AsyncWebClient, listed: File) -> File:
    """Re-read a file whose listing omitted shares; ``files.info`` adds the rest.

    The re-read only ever adds evidence: shares the listing already reported
    stay (Slack can drop a share between reads, for example after the user
    leaves a private channel), the file stays undeletable if either read says
    so, and a re-read that disagrees on identity, owner, or upload time is
    refused rather than allowed to move the file into scope.
    """
    complete, _record = await reread(client, listed)
    return _merged(listed, complete)


def _merged(listed: File, complete: File) -> File:
    """``listed`` with what a re-read adds: its shares, and its share
    messages only when they name every share of both."""
    shares = unique((*listed.channel_ids, *complete.channel_ids))
    held = {message.channel_id for message in complete.share_messages}
    # Both versions are validated File records; the merge only combines them.
    return complete.model_copy(
        update={
            "channel_ids": shares,
            "share_messages": complete.share_messages if held == set(shares) else (),
            "deletable": listed.deletable and complete.deletable,
        }
    )


class _Wanted(Record):
    """Whose files a listing reads, the conversations the run selected, and
    the time bounds it may read within."""

    user_id: UserId
    selected: frozenset[ChannelId]
    bounds: TimeBounds


async def _list(
    client: AsyncWebClient,
    wanted: _Wanted,
    *,
    channel_id: str | None,
    budget: int | None = None,
) -> list[File]:
    """Own files listed for ``channel_id``, or for every channel when it is None.

    ``budget`` is the most requests a listing across every selected channel
    may take, its pages and its share re-reads together: past it, the listing
    raises ``OverBudgetError`` before another request. Every share is still
    completed for the files it lists, so stopping early never drops one. A
    listing across every channel reports its pages as discovery progress.
    """
    user_id, selected, bounds = wanted.user_id, wanted.selected, wanted.bounds

    async def page(number: int) -> FilePage[FileRecord]:
        return await read(
            client.files_list(
                user=user_id,
                channel=channel_id,
                count=PAGE_SIZE_LIMIT,
                page=number,
                # files.list takes exact timestamps, so the bounds' exact
                # limits are read, never widened as search's days are.
                ts_from=epoch_seconds(bounds.start),
                ts_to=epoch_seconds(bounds.end, rounded_up=True),
            ),
            FilePage[FileRecord],
            "invalid_file_list",
            codes=_PAGE_CODES,
            scope=FILE_DISCOVERY,
        )

    files: dict[str, File] = {}
    rereads = 0
    async for listed in numbered_pages(
        page, budget=budget, report_progress=channel_id is None
    ):
        pages = listed.numbering.pages
        for record in listed.page.files:
            # A listing that omits shares is completed by a re-read below.
            file = _file(record)
            if file.id in files:
                raise adapter_error("repeated_file")
            if file.owner_id != user_id:
                continue
            if record.shares_omitted or _needs_messages(file, selected):
                rereads += 1
                if budget is not None and pages + rereads > budget:
                    raise OverBudgetError
                file = await _complete_shares(client, file)
            files[file.id] = file
    return list(files.values())


async def list_files(
    client: AsyncWebClient,
    user_id: UserId,
    conversations: Sequence[Conversation],
    *,
    files_scope: FileScope,
    bounds: TimeBounds = ALL_DATES,
) -> list[File]:
    """Own files in ``files_scope``, with all of their shares: those shared in
    any of ``conversations``, those shared nowhere, or both.

    Orphaned files need one listing of all the user's files, which then serves
    the channels too. Otherwise, for several channels, that listing is used
    when its pages and share re-reads take no more requests than there are
    channels; past that, each channel is listed, and a file shared in several
    of them is returned once, unless its listings disagree, which the engine
    reconciles: so its share messages are judged once. Progress is reported
    per page or per channel.
    """
    selected = frozenset(conversation.id for conversation in conversations)
    scope = _Wanted(user_id=user_id, selected=selected, bounds=bounds)
    if files_scope != "channels":
        every = await _list(client, scope, channel_id=None)
    else:
        every = await combined_listing(
            conversations,
            lambda budget: _list(client, scope, channel_id=None, budget=budget),
        )
    if every is not None:
        return [file for file in every if file.in_listing(files_scope, selected)]
    listed = await per_channel(
        conversations,
        lambda conversation: _list(client, scope, channel_id=conversation.id),
        step="search",
    )
    return list(unique(listed))


def _needs_messages(file: File, selected: frozenset[str]) -> bool:
    """Whether ``file`` is shared both in and beyond the selected
    conversations without its share messages: only they can take it out of
    the selected ones, and ``files.list`` sometimes leaves them out."""
    shares = set(file.channel_ids)
    return (
        not file.share_messages and bool(shares & selected) and not shares <= selected
    )


async def _still_present(client: AsyncWebClient, file: File) -> bool:
    """Re-read a planned file right before deleting it; False if it is gone.

    Shares can grow between the preview and DELETE. A file now shared in a
    conversation the plan did not show, or whose shares Slack no longer reports
    fully, is refused without being deleted. This narrows the window; it cannot
    close it, and it sees no more of private conversations the user is not a
    member of than the plan.
    """
    try:
        current, _record = await reread(client, file)
    except ProviderError as error:
        if error.code in FILE_GONE:
            return False
        raise
    if current.changed_since(file):
        raise adapter_error("file_changed", outcome="refused")
    return True


def check_file(file: File) -> None:
    """Refuse, before any request, a file Scorch did not find deletable."""
    check_target(FILE_ID, file.id, file.owner_id)
    require_deletable(file, adapter_error)


async def delete_file(
    client: AsyncWebClient, file: File, *, check_owner: OwnerCheck
) -> DeleteOutcome:
    """Delete one own file; files.delete acknowledges without echoing the target."""
    check_file(file)
    await check_owner(file.owner_id)
    if not await _still_present(client, file):
        return "already_gone"
    applied = await change(client.files_delete(file=file.id), "file_delete")
    return DELETED[applied]
