"""Reading a conversation's history, or a thread's replies, page by page,
and finding given messages in it as the authoritative record of them."""

from collections.abc import AsyncGenerator, Mapping, MutableMapping
from collections.abc import Set as AbstractSet
from types import MappingProxyType
from typing import Annotated

from pydantic import MISSING, JsonValue, StrictBool, StrictStr
from slack_sdk.web.async_client import AsyncWebClient

from scorch.models import Record
from scorch.providers.slack.boundary import read
from scorch.providers.slack.errors import AdapterCode, adapter_error
from scorch.providers.slack.pages import CURSOR_CODES, CursorPage, cursor_pages
from scorch.providers.slack.payloads import (
    Array,
    ChannelId,
    Malformed,
    SlackPayload,
    SlackTimestamp,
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


class _HistoryEssentials(SlackPayload):
    """What every history or replies row must have, whatever else it holds."""

    ts: SlackTimestamp
    # Compared with the conversation read: any other value is a mismatch.
    channel: JsonValue | MISSING = MISSING


class HistoryMessage(SlackPayload):
    """A history or replies row; authoritative, so it must state its type."""

    ts: SlackTimestamp
    # Absent means no author; an explicit null is malformed.
    user: StrictStr | MISSING = MISSING
    text: StrictStr = ""
    hidden: StrictBool = False
    subtype: StrictStr | None = None
    bot_id: StrictStr | None = None
    type: StrictStr
    channel: JsonValue | MISSING = MISSING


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


async def read_targets(
    client: AsyncWebClient,
    window: HistoryWindow,
    targets: AbstractSet[SlackTimestamp],
    *,
    page_budget: int | None = None,
) -> HistoryRead:
    """The target rows in ``window``, as history or replies report them.

    With ``page_budget``, the read gives up after that many pages and reports
    the targets it did not settle; without it, the read goes to the end, and
    one that cannot is an error.
    """
    found: dict[SlackTimestamp, HistoryMessage] = {}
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
        _collect_targets(page, window.channel_id, targets, found=found)
        finished = targets <= found.keys() or not page.has_next_page
        if finished or pages_read == page_budget:
            break
    return HistoryRead(
        messages=tuple(found.values()),
        limited=limited,
        unsettled=frozenset() if finished else frozenset(targets - found.keys()),
    )
