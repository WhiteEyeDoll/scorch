"""Reading a conversation's history, or a thread's replies, page by page,
and finding given messages in it as the authoritative record of them."""

from collections.abc import AsyncGenerator, Callable, Mapping, MutableMapping
from collections.abc import Set as AbstractSet
from decimal import Decimal
from types import MappingProxyType
from typing import Annotated

from pydantic import MISSING, JsonValue, StrictBool, StrictStr
from slack_sdk.web.async_client import AsyncWebClient

from scorch.models import Array, Record
from scorch.providers.slack.boundary import read
from scorch.providers.slack.errors import AdapterCode, adapter_error
from scorch.providers.slack.pages import (
    CURSOR_CODES,
    CURSOR_PAGE_LIMIT,
    CursorPage,
    cursor_pages,
)
from scorch.providers.slack.payloads import (
    ChannelId,
    Count,
    Hint,
    Malformed,
    SlackPayload,
    SlackTimestamp,
    UserId,
    accepted,
    deferred,
    differs,
    essentials,
)
from scorch.providers.slack.scopes import history_scope


class HistoryWindow(Record):
    """What one read covers: a conversation's history, or with ``thread_ts`` one
    thread's replies, between the inclusive ``oldest`` and ``latest`` timestamps.

    An absent bound leaves that side open. A bound is a time in a message
    timestamp's form, not necessarily a message's: a scan's may be the epoch.
    """

    channel_id: ChannelId
    oldest: str | None = None
    latest: str | None = None
    thread_ts: SlackTimestamp | None = None


class HistoryPage[Row](CursorPage):
    """One page of messages, each parsed as the reader's ``Row``.

    ``is_limited`` says Slack hid older history (a free workspace at its
    message cap); ``has_next_page`` says another page follows.
    """

    is_limited: StrictBool = False
    messages: Array[Row]

    @property
    def has_next_page(self) -> bool:
        return self.next_cursor() is not None


_PAGE_CODES: Mapping[str, AdapterCode] = MappingProxyType(
    {
        **CURSOR_CODES,
        "is_limited": "invalid_pagination",
        "messages.*": "invalid_message",
    }
)


async def history_pages[Page: HistoryPage](
    client: AsyncWebClient,
    window: HistoryWindow,
    page_model: type[Page],
    *,
    limit: int,
    purpose: str,
) -> AsyncGenerator[Page]:
    """Every page of ``conversations.history`` in the window, or of
    ``conversations.replies`` for a thread's window, as ``page_model``.

    ``purpose`` names the read when a missing scope is reported. A caller may
    stop early; the cursor of every page it received has been checked.
    """
    scope = history_scope(purpose)

    async def page(cursor: str | None) -> Page:
        # The SDK leaves None parameters, such as an absent bound, out of the
        # request.
        if window.thread_ts is None:
            request = client.conversations_history(
                channel=window.channel_id,
                oldest=window.oldest,
                latest=window.latest,
                inclusive=True,
                limit=limit,
                cursor=cursor,
            )
        else:
            request = client.conversations_replies(
                channel=window.channel_id,
                ts=window.thread_ts,
                oldest=window.oldest,
                latest=window.latest,
                inclusive=True,
                limit=limit,
                cursor=cursor,
            )
        parsed = await read(
            request, page_model, "invalid_message_list", codes=_PAGE_CODES, scope=scope
        )
        if len(parsed.messages) > rows_allowed:
            raise adapter_error("invalid_message_list")
        return parsed

    # Every conversations.replies page repeats the thread's parent before up
    # to ``limit`` replies (observed live with both kinds of token; see
    # docs/providers/slack/behaviour.md), so a full page holds one row more.
    rows_allowed = limit if window.thread_ts is None else limit + 1

    async for parsed in cursor_pages(page):
        yield parsed


# Messages one verification read asks for per page; each candidate's page
# budget counts pages of this size.
_VERIFICATION_PAGE_SIZE = 100


class Thread(Record):
    """A thread a read passed, as its first message summarizes it: replies
    were posted from after ``ts`` up to ``latest_reply``.

    ``repliers`` holds everyone who replied when the summary names them all,
    and is None when it does not.
    """

    ts: SlackTimestamp
    latest_reply: SlackTimestamp
    repliers: frozenset[UserId] | None

    def may_hold(self, timestamp: SlackTimestamp, author: UserId) -> bool:
        """Whether ``author``'s reply at ``timestamp`` may be in the thread."""
        return Decimal(self.ts) < Decimal(timestamp) <= Decimal(self.latest_reply) and (
            self.repliers is None or author in self.repliers
        )


class _HistoryEssentials(SlackPayload):
    """What every history or replies row must have, whatever else it holds,
    and what it says of a thread it starts."""

    ts: SlackTimestamp
    # Compared with the conversation read: any other value is a mismatch.
    channel: JsonValue | MISSING = MISSING
    # A thread's first message states its own ``ts`` as ``thread_ts`` and
    # summarizes its replies (Slack's conversations.replies documentation;
    # docs/providers/slack/behaviour.md). Read only to choose thread reads.
    thread_ts: Hint[SlackTimestamp] = MISSING
    reply_count: Hint[Count] = MISSING
    latest_reply: Hint[SlackTimestamp] = MISSING
    reply_users: Hint[Array[UserId]] = MISSING
    reply_users_count: Hint[Count] = MISSING

    def thread(self) -> Thread | None:
        """The thread this row starts, if it has replies and says when the
        latest was posted."""
        if (
            self.thread_ts != self.ts
            or self.reply_count is MISSING
            or self.reply_count == 0
            or self.latest_reply is MISSING
        ):
            return None
        # Only a list as long as the count names every replier.
        complete = self.reply_users is not MISSING and self.reply_users_count == len(
            self.reply_users
        )
        return Thread(
            ts=self.ts,
            latest_reply=self.latest_reply,
            repliers=frozenset(self.reply_users) if complete else None,
        )


class HistoryMessage(_HistoryEssentials):
    """A history or replies row; authoritative, so it must state its type."""

    # Absent means no author; an explicit null is malformed.
    user: StrictStr | MISSING = MISSING
    text: StrictStr = ""
    hidden: StrictBool = False
    subtype: StrictStr | None = None
    bot_id: StrictStr | None = None
    type: StrictStr


# Only the rows a read looks for must be well formed: someone else's odd
# message in the same span must not stop discovery.
type _HistoryRow = Annotated[
    HistoryMessage | Malformed[_HistoryEssentials],
    deferred(HistoryMessage, _HistoryEssentials, "invalid_message"),
]


class _VerificationPage(HistoryPage[_HistoryRow]):
    pass


class HistoryRead(Record):
    """The target rows a history read found, and how the read went."""

    messages: tuple[HistoryMessage, ...]
    # Slack reported older history hidden by the free plan's message cap.
    limited: bool
    # The targets the read neither found nor ruled out before its page budget
    # ran out; a read to the end settles every target, found or absent.
    unsettled: frozenset[SlackTimestamp] = frozenset()
    # The threads with replies that the pages read started, found or not.
    threads: tuple[Thread, ...] = ()

    def by_timestamp(self) -> dict[SlackTimestamp, HistoryMessage]:
        return {message.ts: message for message in self.messages}


def _collect_targets(
    page: _VerificationPage,
    channel_id: ChannelId,
    targets: AbstractSet[SlackTimestamp],
    *,
    found: MutableMapping[SlackTimestamp, HistoryMessage],
) -> None:
    """Add the page's target rows to ``found``; refuse a repeat or a mismatch."""
    for row in page.messages:
        row_essentials = essentials(row)
        if row_essentials.ts not in targets:
            continue
        if row_essentials.ts in found:
            raise adapter_error("repeated_message")
        if differs((row_essentials.channel, channel_id)):
            raise adapter_error("invalid_message")
        found[row_essentials.ts] = accepted(row)


def _on_course(
    window: HistoryWindow, page: _VerificationPage, *, pages_read: int, budget: int
) -> bool:
    """Whether a budgeted read looks like finishing within its budget.

    Slack returns history newest first (docs/providers/slack/behaviour.md),
    so the pages read cover the window from its newest end down to the oldest
    row received. At that rate the whole window takes ``pages_read`` times
    the window over the part covered.
    A window whose bounds are open, a thread's replies, which do not come
    newest first, or a page without rows, says nothing.
    This decides only what a read costs, never what it finds: what a read
    given up did not settle is read another way.
    """
    if (
        window.oldest is None
        or window.latest is None
        or window.thread_ts is not None
        or not page.messages
    ):
        return True
    latest = Decimal(window.latest)
    covered = latest - min(Decimal(essentials(row).ts) for row in page.messages)
    return covered <= 0 or pages_read * (latest - Decimal(window.oldest)) <= (
        budget * covered
    )


async def read_targets(
    client: AsyncWebClient,
    window: HistoryWindow,
    targets: AbstractSet[SlackTimestamp],
    *,
    page_budget: int | None = None,
    on_found: Callable[[int], None] | None = None,
) -> HistoryRead:
    """The target rows in ``window``, as history or replies report them.

    With ``page_budget``, the read gives up after that many pages, or as soon
    as it is on course to take more (``_on_course``), and reports the targets
    it did not settle; without it, the read goes to the end, and one that
    cannot is an error. A budget never reaches the bound on a cursor listing,
    so a read that runs out of pages is given up rather than refused as
    runaway pagination. ``on_found`` receives the number of targets each page
    added.
    """
    budget = None if page_budget is None else min(page_budget, CURSOR_PAGE_LIMIT)
    found: dict[SlackTimestamp, HistoryMessage] = {}
    threads: dict[SlackTimestamp, Thread] = {}
    limited = False
    finished = False
    pages_read = 0
    async for page in history_pages(
        client,
        window,
        _VerificationPage,
        limit=_VERIFICATION_PAGE_SIZE,
        purpose="message verification",
    ):
        pages_read += 1
        # Free workspaces at the message cap: older history is hidden, but
        # every candidate that is visible is still verified individually.
        limited = limited or page.is_limited
        for row in page.messages:
            thread = essentials(row).thread()
            if thread is not None:
                threads[thread.ts] = thread
        before = len(found)
        _collect_targets(page, window.channel_id, targets, found=found)
        if on_found is not None and len(found) > before:
            on_found(len(found) - before)
        finished = targets <= found.keys() or not page.has_next_page
        if finished or (
            budget is not None
            and (
                pages_read == budget
                or not _on_course(window, page, pages_read=pages_read, budget=budget)
            )
        ):
            break
    return HistoryRead(
        messages=tuple(found.values()),
        limited=limited,
        unsettled=frozenset() if finished else frozenset(targets - found.keys()),
        threads=tuple(threads.values()),
    )
