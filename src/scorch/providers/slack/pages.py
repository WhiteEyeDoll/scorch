"""The two ways Slack pages a listing: by cursor and by page number.

Slack can only describe a listing; it cannot prove one complete. Each loop
here reads to the end or fails, checks what every page says about the whole,
and stops at a bound instead of following a listing that never ends.
"""

from collections.abc import (
    AsyncGenerator,
    Awaitable,
    Callable,
    Iterable,
    Mapping,
    Sequence,
    Sized,
)
from types import MappingProxyType
from typing import Annotated, Protocol

from pydantic import MISSING, AfterValidator, StrictBool, StrictStr

from scorch.errors import ChatError
from scorch.models import Record
from scorch.providers.events import (
    DiscoveryProgress,
    notify_discovery_progress,
)
from scorch.providers.slack.errors import AdapterCode, adapter_error
from scorch.providers.slack.payloads import SlackPayload
from scorch.providers.slack.validation import token_shaped

# Cursor pages one listing may take before it is treated as runaway pagination.
CURSOR_PAGE_LIMIT = 1000
# Slack's numbered listings (search, files) return at most 100 pages of 100.
NUMBERED_PAGE_LIMIT = 100
PAGE_SIZE_LIMIT = 100
# Items a cursor listing of conversations, members, or scanned history asks
# for per page.
CURSOR_PAGE_SIZE = 200


def _cursor(value: str) -> str:
    # An empty cursor ends a listing; any other must be token-shaped.
    if value and not token_shaped(value):
        raise ValueError("Malformed cursor.")
    return value


type Cursor = Annotated[StrictStr, AfterValidator(_cursor)]


class _Continuation(SlackPayload):
    next_cursor: Cursor = ""


class CursorPage(SlackPayload):
    """A page of a cursor listing; its fields come first, so they are checked first."""

    has_more: StrictBool | MISSING = MISSING
    response_metadata: _Continuation = _Continuation()

    def next_cursor(self) -> str | None:
        """The next page's cursor, None on the last page; refused if inconsistent."""
        cursor = self.response_metadata.next_cursor
        if self.has_more is not MISSING and self.has_more != bool(cursor):
            raise adapter_error("invalid_pagination")
        return cursor or None


# Parse codes for a cursor page's own fields, to merge into a model's codes.
CURSOR_CODES: Mapping[str, AdapterCode] = MappingProxyType(
    {
        "has_more": "invalid_pagination",
        "response_metadata": "invalid_pagination",
    }
)


async def cursor_pages[Page: CursorPage](
    fetch: Callable[[str | None], Awaitable[Page]],
) -> AsyncGenerator[Page]:
    """Each page of a cursor listing, until Slack returns no cursor.

    ``fetch`` reads the page for a cursor (None for the first). A page's next
    cursor is checked and recorded before the page is yielded, so a malformed
    or repeated cursor fails even when the caller stops after that page.
    """
    cursor: str | None = None
    seen: set[str] = set()
    for _ in range(CURSOR_PAGE_LIMIT):
        page = await fetch(cursor)
        cursor = page.next_cursor()
        if cursor is not None:
            if cursor in seen:
                raise adapter_error("repeated_cursor")
            seen.add(cursor)
        yield page
        if cursor is None:
            return
    raise adapter_error("pagination_limit")


class Numbering(Record):
    """What one numbered page says about itself and the whole listing."""

    # The page's number, when Slack states it.
    number: int | None
    # Items in the whole listing, and the pages that hold them.
    total: int
    pages: int
    # Whether the total counts only items the listing returns. Slack's
    # files.list also counts files it no longer returns, for weeks after some
    # deletions, and leaves their places on its pages empty
    # (docs/providers/slack/behaviour.md); its total only bounds the listing.
    exact_total: bool
    # Items a full page holds, when Slack says.
    size: int | None
    # Items on this page.
    on_page: int


class NumberedPage(Protocol):
    def numbering(self) -> Numbering: ...


def _check_numbering(numbering: Numbering, number: int) -> None:
    """One page that is consistent with itself."""
    total, pages = numbering.total, numbering.pages
    if (
        (numbering.number is not None and numbering.number != number)
        or numbering.on_page > min(numbering.size or PAGE_SIZE_LIMIT, PAGE_SIZE_LIMIT)
        or (total > 0 and not 1 <= pages <= total)
        or (total == 0 and pages not in (0, 1))
    ):
        raise adapter_error("invalid_pagination")


class ListedPage[Page](Record):
    """One page of a numbered listing, with what it says about the listing,
    checked once."""

    page: Page
    numbering: Numbering


class OverBudgetError(ChatError):
    """A listing across every channel would take more requests than its budget.

    The adapter catches it and lists each channel instead; it never reaches a
    caller, and its message is safe if it ever did.
    """

    def __init__(self) -> None:
        super().__init__("A listing across every channel was over its budget.")


async def numbered_pages[Page: NumberedPage](
    fetch: Callable[[int], Awaitable[Page]],
    *,
    budget: int | None = None,
    report_progress: bool = False,
) -> AsyncGenerator[ListedPage[Page]]:
    """Each page of a numbered listing, with its numbering, which must add up
    to one listing.

    Every page must be consistent with itself and its number, and the items
    received may neither pass the total nor reach it before the last page
    (``invalid_pagination`` otherwise);
    every page must state the same total, page count, and page size
    (``listing_changed`` otherwise); and, for an exact total, the items
    received must reach it on the last page (``incomplete_listing``
    otherwise). A total that only bounds the listing is read to its last page
    and never passed.

    ``budget`` bounds a listing that covers every selected channel at once, in
    place of one listing per channel: a page that shows more pages than
    ``budget`` raises ``OverBudgetError`` before it is yielded, so the first
    page decides before anything is yielded. ``report_progress`` reports each
    page as discovery progress once the caller has finished with it.
    """
    listing: tuple[int, int, int | None] | None = None
    received = 0
    for number in range(1, NUMBERED_PAGE_LIMIT + 1):
        page = await fetch(number)
        numbering = page.numbering()
        _check_numbering(numbering, number)
        if budget is not None and numbering.pages > budget:
            raise OverBudgetError
        snapshot = (numbering.total, numbering.pages, numbering.size)
        if listing is not None and snapshot != listing:
            raise adapter_error("listing_changed")
        listing = snapshot
        received += numbering.on_page
        if received > numbering.total or (
            number < numbering.pages and received >= numbering.total
        ):
            raise adapter_error("invalid_pagination")
        yield ListedPage(page=page, numbering=numbering)
        if report_progress:
            notify_discovery_progress(
                DiscoveryProgress(
                    step="search",
                    unit="pages",
                    done=number,
                    total=max(1, numbering.pages),
                )
            )
        if number >= numbering.pages:
            if numbering.exact_total and received != numbering.total:
                raise adapter_error("incomplete_listing")
            return
    raise adapter_error("pagination_limit")


async def combined_listing[Listing](
    channels: Sized, listing: Callable[[int], Awaitable[Listing]]
) -> Listing | None:
    """One listing across every selected channel, given one request per channel
    as its budget; None when listing each channel costs no more.

    That is so for a single channel, and for a listing that would run over
    its budget (``OverBudgetError``).
    """
    if len(channels) <= 1:
        return None
    try:
        return await listing(len(channels))
    except OverBudgetError:
        return None


async def per_channel[Place, Item](
    channels: Sequence[Place],
    read: Callable[[Place], Awaitable[Iterable[Item]]],
) -> list[Item]:
    """What ``read`` finds in each channel, in order; each channel read is
    reported as discovery progress of the search step."""
    found: list[Item] = []
    for done, channel in enumerate(channels, 1):
        found.extend(await read(channel))
        notify_discovery_progress(
            DiscoveryProgress(
                step="search", unit="channels", done=done, total=len(channels)
            )
        )
    return found
