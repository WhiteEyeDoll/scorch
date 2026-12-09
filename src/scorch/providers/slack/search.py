"""Message search: the query, Slack's numbered pages checked against
themselves, retries while the index settles, and the choice between one
search across every channel and one search per channel.

Search only proposes candidates; ``message_discovery`` confirms each one against
history before it can be changed.
"""

from collections.abc import Collection, Iterable, Mapping, Sequence
from types import MappingProxyType
from typing import Annotated

from pydantic import MISSING, Field, StrictInt, StrictStr
from slack_sdk.web.async_client import AsyncWebClient

from scorch.errors import ProviderError
from scorch.models import Array
from scorch.providers.events import (
    DiscoveryNote,
    Wait,
    notify_discovery_note,
    shown_name,
)
from scorch.providers.models import TimeBounds
from scorch.providers.slack.boundary import read
from scorch.providers.slack.catalog import Conversation
from scorch.providers.slack.errors import (
    AdapterCode,
    adapter_error,
    search_inconsistency,
)
from scorch.providers.slack.pages import (
    CURSOR_CODES,
    NUMBERED_PAGE_LIMIT,
    PAGE_SIZE_LIMIT,
    CursorPage,
    Numbering,
    combined_listing,
    numbered_pages,
)
from scorch.providers.slack.payloads import (
    ChannelId,
    Count,
    SlackPayload,
    SlackTimestamp,
    UserId,
    differs,
)
from scorch.providers.slack.scopes import MESSAGE_SEARCH
from scorch.providers.slack.times import widened
from scorch.providers.slack.validation import require_search_target

# Slack search returns at most this many results: its page limit of full pages.
_SEARCH_RESULT_LIMIT = NUMBERED_PAGE_LIMIT * PAGE_SIZE_LIMIT

# Right after deletions, Slack's search index is inconsistent for about half a
# minute: its total still counts deleted messages that its matches leave out,
# and ``pagination.total_count`` differs between pages. Searching only reads,
# so restarting it is safe; these bounded waits cover that window, and a
# persistent inconsistency still stops the run.
_SEARCH_RETRY_DELAYS = (10, 10, 20)
_INCONSISTENT_SEARCH = frozenset(
    {"incomplete_listing", "invalid_pagination", "listing_changed"}
)


class _SearchChannel(SlackPayload):
    id: ChannelId


class SearchMatch(SlackPayload):
    """A search hit: only a candidate, named by conversation and timestamp."""

    ts: SlackTimestamp
    # Absent means no author; an explicit null is malformed.
    user: StrictStr | MISSING = MISSING
    channel: _SearchChannel


class _SearchPagingBlock(SlackPayload):
    pages: Count
    # An absent page or total means the request's; an explicit null is malformed.
    page: Annotated[StrictInt, Field(ge=1)] | MISSING = MISSING
    total: Count | MISSING = MISSING
    count: Annotated[StrictInt, Field(ge=1, le=PAGE_SIZE_LIMIT)] | None = None


class _SearchPositions(SlackPayload):
    """Search's secondary ``pagination`` block; each field is optional."""

    total_count: Count | MISSING = MISSING
    page: Count | MISSING = MISSING
    page_count: Count | MISSING = MISSING
    first: Count | MISSING = MISSING
    last: Count | MISSING = MISSING
    per_page: Annotated[StrictInt, Field(ge=1, le=PAGE_SIZE_LIMIT)] | MISSING = MISSING


class _SearchMessages(CursorPage):
    total: Count
    paging: _SearchPagingBlock
    pagination: _SearchPositions | MISSING = MISSING
    matches: Array[SearchMatch]


def _check_result_limit(total: int, pages: int) -> None:
    """Slack search returns at most 100 pages of 100: a larger result is cut."""
    if total >= _SEARCH_RESULT_LIMIT or pages > NUMBERED_PAGE_LIMIT:
        raise adapter_error("search_result_limit")


def _with_positions(positions: _SearchPositions, primary: Numbering) -> Numbering:
    """The secondary block, checked against the primary paging, filling its gaps."""
    _check_result_limit(
        0 if positions.total_count is MISSING else positions.total_count,
        0 if positions.page_count is MISSING else positions.page_count,
    )
    if differs(
        (positions.total_count, primary.total),
        (positions.page_count, primary.pages),
    ):
        raise adapter_error("invalid_pagination")
    number, size = primary.number, primary.size
    if positions.page is not MISSING:
        if number is not None and positions.page != number:
            raise adapter_error("invalid_pagination")
        number = positions.page
    if positions.per_page is not MISSING:
        if size is not None and positions.per_page != size:
            raise adapter_error("invalid_pagination")
        size = positions.per_page
    # Both values are validated counts.
    return primary.model_copy(update={"number": number, "size": size})


class _SearchPage(CursorPage):
    """One page of ``search.messages``, which Slack pages by number."""

    messages: _SearchMessages

    def numbering(self) -> Numbering:
        """What the page says about the whole result, checked against itself."""
        result = self.messages
        # Page pagination: never silently discard a cursor.
        if self.next_cursor() is not None or result.next_cursor() is not None:
            raise adapter_error("invalid_pagination")
        block = result.paging
        total, pages = result.total, block.pages
        _check_result_limit(total, pages)
        if differs((block.total, total)):
            raise adapter_error("invalid_pagination")
        numbering = Numbering(
            number=None if block.page is MISSING else block.page,
            total=total,
            pages=pages,
            size=block.count,
            on_page=len(result.matches),
            exact_total=True,
        )
        if result.pagination is not MISSING:
            numbering = _with_positions(result.pagination, numbering)
        size = numbering.size
        if size is not None and total > 0 and pages != (total + size - 1) // size:
            raise adapter_error("invalid_pagination")
        return numbering


_SEARCH_CODES: Mapping[str, AdapterCode] = MappingProxyType(
    {
        **CURSOR_CODES,
        "messages": "invalid_search_results",
        "messages.has_more": "invalid_pagination",
        "messages.response_metadata": "invalid_pagination",
        "messages.total": "invalid_pagination",
        "messages.paging": "invalid_pagination",
        "messages.pagination": "invalid_pagination",
        "messages.matches": "invalid_search_results",
        "messages.matches.*": "invalid_message",
        "messages.matches.*.channel.id": "invalid_channel_id",
    }
)


def search_query(
    user_id: UserId, conversation: Conversation | None, bounds: TimeBounds
) -> str:
    # Channels are searched by conversation ID and DMs by their verified peer;
    # display names never enter the query. Without a channel the search covers
    # every conversation, and its hits are kept by channel ID.
    query = f"from:<@{user_id}>"
    if conversation is not None:
        query += f" in:{require_search_target(conversation.search_target)}"
    # Slack documents calendar dates, not exact UTC instants.
    wide = widened(bounds)
    if wide.before is not None:
        query += f" before:{wide.before.isoformat()}"
    if wide.after is not None:
        query += f" after:{wide.after.isoformat()}"
    return query


def _check_matches(
    result: _SearchMessages, numbering: Numbering, *, collected: int
) -> None:
    """The page holds as many matches as the paging promises, at the right place.

    ``collected`` counts the matches of the earlier pages.
    """
    matches = result.matches
    total, size = numbering.total, numbering.size
    if (total > 0 and not matches) or (
        size is not None and len(matches) != min(size, max(0, total - collected))
    ):
        raise adapter_error("incomplete_listing")
    # Positions describe results, not page capacity. Empty-result first/last
    # sentinels are unspecified, so compare positions only on nonempty pages.
    positions = result.pagination
    if (
        matches
        and positions is not MISSING
        and differs(
            (positions.first, collected + 1),
            (positions.last, collected + len(matches)),
        )
    ):
        raise adapter_error("invalid_pagination")


def _unique_match(match: SearchMatch, seen: set[tuple[str, str]]) -> SearchMatch:
    """A search match, refused if an earlier page already had it."""
    key = (match.channel.id, match.ts)
    if key in seen:
        raise adapter_error("repeated_message")
    seen.add(key)
    return match


async def _search(
    client: AsyncWebClient, query: str, *, page_budget: int | None = None
) -> list[SearchMatch]:
    """Every hit of ``query``, from one consistent result.

    ``page_budget`` makes it a search across every channel; see
    ``numbered_pages``.
    """

    async def page(number: int) -> _SearchPage:
        return await read(
            client.search_messages(
                query=query,
                sort="timestamp",
                sort_dir="asc",
                count=PAGE_SIZE_LIMIT,
                page=number,
            ),
            _SearchPage,
            "invalid_pagination",
            codes=_SEARCH_CODES,
            scope=MESSAGE_SEARCH,
        )

    collected: list[SearchMatch] = []
    seen: set[tuple[str, str]] = set()
    async for listed in numbered_pages(
        page, budget=page_budget, report_progress=page_budget is not None
    ):
        result = listed.page.messages
        _check_matches(result, listed.numbering, collected=len(collected))
        collected.extend(_unique_match(match, seen) for match in result.matches)
    return collected


async def settled_search(
    client: AsyncWebClient,
    query: str,
    *,
    channel: Conversation | None,
    wait: Wait,
    page_budget: int | None = None,
) -> list[SearchMatch]:
    """Restart an inconsistent search from its first page; never merge attempts.

    ``channel`` is the searched channel, None for a workspace-wide search.
    After the last attempt the inconsistency is raised with its code, worded
    for search's index lag.
    """
    delays = iter(_SEARCH_RETRY_DELAYS)
    while True:
        try:
            return await _search(client, query, page_budget=page_budget)
        except ProviderError as error:
            if error.code not in _INCONSISTENT_SEARCH:
                raise
            delay = next(delays, None)
            if delay is None:
                raise search_inconsistency(error.code) from None
        notify_discovery_note(
            DiscoveryNote(
                kind="search_retry",
                channel_id=None if channel is None else channel.id,
                channel_name=None if channel is None else shown_name(channel),
            )
        )
        await wait(delay)


def own_hits(
    matches: Iterable[SearchMatch],
    user_id: UserId,
    channel_ids: Collection[ChannelId],
) -> dict[ChannelId, list[SlackTimestamp]]:
    """The hits search names as the user's in ``channel_ids``, by channel, in
    search order; only candidates until history confirms them."""
    found: dict[ChannelId, list[SlackTimestamp]] = {}
    for match in matches:
        if match.user == user_id and match.channel.id in channel_ids:
            found.setdefault(match.channel.id, []).append(match.ts)
    return found


async def workspace_candidates(
    client: AsyncWebClient,
    user_id: UserId,
    conversations: Sequence[Conversation],
    *,
    bounds: TimeBounds,
    wait: Wait,
) -> dict[ChannelId, list[SlackTimestamp]] | None:
    """The user's search hits in ``conversations`` from one workspace-wide search.

    None when searching channel by channel takes fewer requests: for a single
    channel, when the search has more pages than there are channels, or when
    it has more results than Slack's search returns. Each per-channel search
    takes at least one request, so falling back costs at most one page more.
    Hits are kept by channel ID. That the workspace-wide search finds what the
    per-channel ones would is not verified live; a hit it missed would only
    leave that message alone, and every hit is still confirmed by history.
    """

    async def search(budget: int) -> list[SearchMatch] | None:
        try:
            return await settled_search(
                client,
                search_query(user_id, None, bounds),
                channel=None,
                wait=wait,
                page_budget=budget,
            )
        except ProviderError as error:
            if error.code != "search_result_limit":
                raise
            return None

    matches = await combined_listing(conversations, search)
    if matches is None:
        return None
    return own_hits(
        matches, user_id, {conversation.id for conversation in conversations}
    )
