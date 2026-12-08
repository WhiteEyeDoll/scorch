"""Slack file listing and deletion for the authenticated user's own uploads."""

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Annotated

from pydantic import MISSING, Field, JsonValue, StrictBool, StrictInt, StrictStr
from slack_sdk.web.async_client import AsyncWebClient

from scorch.errors import ProviderError
from scorch.models import Array
from scorch.providers.models import (
    NO_HINTS,
    DateHints,
    DeleteOutcome,
    File,
    FileScope,
    Ineligibility,
    Limitation,
)
from scorch.providers.slack.boundary import DELETED, change, read
from scorch.providers.slack.catalog import Conversation
from scorch.providers.slack.errors import FILE_GONE, AdapterCode, adapter_error
from scorch.providers.slack.pages import (
    PAGE_SIZE_LIMIT,
    Numbering,
    OverBudgetError,
    combined_listing,
    numbered_pages,
    per_channel,
)
from scorch.providers.slack.payloads import (
    ChannelId,
    Count,
    EpochSeconds,
    FileId,
    SharedIn,
    SlackPayload,
    UserId,
)
from scorch.providers.slack.scopes import FILE_DISCOVERY
from scorch.providers.slack.times import day_start, widened
from scorch.providers.slack.validation import (
    FILE_ID,
    AccountUser,
    check_owner,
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


class _FileRecord(SlackPayload):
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
    shares: SharedIn = ()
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


class _FileInfo(SlackPayload):
    file: _FileRecord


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
    record: _FileRecord, *, shares_complete: bool
) -> Ineligibility | None:
    """Why the file is not deletable, or None when it is."""
    if record.mode not in _DELETABLE_MODES:
        return NOT_AN_UPLOAD
    return None if shares_complete else SHARES_INCOMPLETE


def _file(record: _FileRecord, *, shares_complete: bool = True) -> File:
    """Convert one file object; an incomplete share list makes it undeletable.

    The scope rule and orphan selection both decide on the file's shares, so a
    file whose shares Slack did not fully report is never offered for deletion.
    """
    label = record.title or record.name or None
    if label is not None and not isinstance(label, str):
        raise adapter_error("invalid_file")
    shares = (*record.channels, *record.groups, *record.ims, *record.shares)
    reason = _ineligibility(record, shares_complete=shares_complete)
    return File(
        id=record.id,
        owner_id=record.user,
        created_at=record.created,
        channel_ids=shares,
        deletable=reason is None,
        ineligible_reason=reason,
        file_type=record.kind,
        size=record.size,
        name=label,
    )


async def _reread(client: AsyncWebClient, listed: File) -> File:
    """``files.info`` for ``listed``, which must name the same upload."""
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
    return current


async def _complete_shares(client: AsyncWebClient, listed: File) -> File:
    """Re-read a file whose listing omitted shares; ``files.info`` adds the rest.

    The re-read only ever adds evidence: shares the listing already reported
    stay (Slack can drop a share between reads, for example after the user
    leaves a private channel), the file stays undeletable if either read says
    so, and a re-read that disagrees on identity, owner, or upload time is
    refused rather than allowed to move the file into scope.
    """
    complete = await _reread(client, listed)
    # Both versions are validated File records; the merge only combines them.
    return complete.model_copy(
        update={
            "channel_ids": unique((*listed.channel_ids, *complete.channel_ids)),
            "deletable": listed.deletable and complete.deletable,
        }
    )


async def _list(
    client: AsyncWebClient,
    user_id: UserId,
    *,
    channel_id: str | None,
    hints: DateHints,
    budget: int | None = None,
) -> list[File]:
    """Own files listed for ``channel_id``, or for every channel when it is None.

    ``budget`` is the most requests a listing across every selected channel
    may take, its pages and its share re-reads together: past it, the listing
    raises ``OverBudgetError`` before another request. Every share is still
    completed for the files it lists, so stopping early never drops one. A
    listing across every channel reports its pages as discovery progress.
    """
    wide = widened(hints)

    async def page(number: int) -> FilePage[_FileRecord]:
        return await read(
            client.files_list(
                user=user_id,
                channel=channel_id,
                count=PAGE_SIZE_LIMIT,
                page=number,
                ts_from=day_start(wide.after),
                ts_to=day_start(wide.before),
            ),
            FilePage[_FileRecord],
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
            if record.shares_omitted:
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
    hints: DateHints = NO_HINTS,
) -> list[File]:
    """Own files in ``files_scope``, with all of their shares: those shared in
    any of ``conversations``, those shared nowhere, or both.

    Orphaned files need one listing of all the user's files, which then serves
    the channels too. Otherwise, for several channels, that listing is used
    when its pages and share re-reads take no more requests than there are
    channels; past that, each channel is listed, and a file shared in several
    of them is listed once per channel. Progress is reported per page or per
    channel.
    """
    selected = {conversation.id for conversation in conversations}

    def wanted(file: File) -> bool:
        if not file.channel_ids:
            return files_scope != "channels"
        return files_scope != "orphaned" and bool(
            selected.intersection(file.channel_ids)
        )

    if files_scope != "channels":
        every = await _list(client, user_id, channel_id=None, hints=hints)
        return [file for file in every if wanted(file)]
    every = await combined_listing(
        conversations,
        lambda budget: _list(
            client, user_id, channel_id=None, hints=hints, budget=budget
        ),
    )
    if every is not None:
        return [file for file in every if wanted(file)]
    return await per_channel(
        conversations,
        lambda conversation: _list(
            client, user_id, channel_id=conversation.id, hints=hints
        ),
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
        current = await _reread(client, file)
    except ProviderError as error:
        if error.code in FILE_GONE:
            return False
        raise
    if not current.deletable or not set(current.channel_ids) <= set(file.channel_ids):
        raise adapter_error("file_changed", outcome="refused")
    return True


def _check_target(file: File) -> None:
    """Refuse, before any request, a file Scorch did not find deletable."""
    check_target(FILE_ID, file.id, file.owner_id)
    if file.deletable is not True:
        raise adapter_error("file_not_deletable")


async def delete_file(
    client: AsyncWebClient, file: File, *, account_user: AccountUser
) -> DeleteOutcome:
    """Delete one own file; files.delete acknowledges without echoing the target."""
    _check_target(file)
    await check_owner(file.owner_id, account_user)
    if not await _still_present(client, file):
        return "already_gone"
    applied = await change(client.files_delete(file=file.id), "file_delete")
    return DELETED[applied]
