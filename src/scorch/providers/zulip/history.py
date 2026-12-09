"""Reading a narrow of ``GET /messages`` to its end, page by page.

Each page is anchored on the previous page's last message, which it leaves
out, and the server says when the newest message is reached. A listing that
does not advance, a missing flag, or a row out of order stops the read
rather than return what only looks complete. History the server hides, as
on a plan that limits it, is noted and the read goes on: the user cannot
see, or change, what it hides, and the rest is listed in full.
"""

import json
from collections.abc import Sequence
from typing import Any

from scorch.providers.events import DiscoveryNote, notify_discovery_note
from scorch.providers.models import ALL_DATES, OpaqueId, TimeBounds
from scorch.providers.zulip.boundary import Seen, read
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.payloads import Fetched, Identified, Page, Row
from scorch.providers.zulip.session import ZulipClient

# Messages a page asks for; the server allows 5000, and recommends 1000.
PAGE_SIZE = 1000
# Pages one narrow may take: a million messages.
PAGE_LIMIT = 1000
# Messages one read by ID asks for.
_BATCH = 100

# One operator of a narrow, such as ``{"operator": "is", "operand": "dm"}``.
type Term = dict[str, Any]


async def read_narrow[Item: Row](
    client: ZulipClient,
    narrow: Sequence[Term],
    page: type[Page[Item]],
    *,
    channel_id: OpaqueId | None,
    bounds: TimeBounds = ALL_DATES,
) -> list[Item]:
    """The messages of ``narrow`` within ``bounds``, oldest first, each read
    as ``page`` reads its rows: from the bounds' start, or the oldest message,
    to the newest, or no further than the first page that reaches their end.
    Messages past the end may be read too; the engine filters.

    History the server hides is noted once as ``history_limited``, for
    ``channel_id``, the conversation the narrow reads, or None for one that
    reads every conversation."""
    found: list[Item] = []
    request: dict[str, Any] = {
        "narrow": json.dumps(list(narrow)),
        "anchor": "oldest",
        "num_before": 0,
        "num_after": PAGE_SIZE,
        "apply_markdown": "false",
    }
    start, stop = bounds.start, bounds.end
    if start is not None:
        request |= {"anchor": "date", "anchor_date": start.isoformat()}
    limited = False
    for _ in range(PAGE_LIMIT):
        answer = await read(client, "messages", page, params=request)
        if answer.history_limited and not limited:
            limited = True
            notify_discovery_note(
                DiscoveryNote(kind="history_limited", channel_id=channel_id)
            )
        rows = answer.messages
        last = found[-1].id if found else None
        ids = [item.id for item in rows]
        if any(
            later <= earlier
            for earlier, later in zip([last or -1, *ids], ids, strict=False)
        ):
            raise adapter_error("invalid_pagination")
        found.extend(rows)
        if answer.found_newest or (
            stop is not None and rows and rows[-1].timestamp >= stop.timestamp()
        ):
            return found
        if not rows:
            # The newest is not reached, yet nothing came: it would never end.
            raise adapter_error("invalid_pagination")
        request |= {"anchor": str(ids[-1]), "include_anchor": "false"}
    raise adapter_error("pagination_limit")


async def by_ids[Item: Identified](
    client: ZulipClient, message_ids: Sequence[int], fetched: type[Fetched[Item]]
) -> tuple[Item, ...]:
    """The messages among ``message_ids`` the user can see, each read as
    ``fetched`` reads its rows, in their raw content, a hundred to a request;
    Zulip leaves out the others, gone or hidden alike. A message not asked
    for makes the answer invalid."""
    found: list[Item] = []
    for start in range(0, len(message_ids), _BATCH):
        batch = message_ids[start : start + _BATCH]
        answer = await read(
            client,
            "messages",
            fetched,
            params={
                "message_ids": json.dumps(list(batch)),
                "apply_markdown": "false",
            },
        )
        if not {message.id for message in answer.messages} <= set(batch):
            raise adapter_error("invalid_message")
        found.extend(answer.messages)
    return tuple(found)


async def message_seen(client: ZulipClient, message_id: int) -> Seen:
    """Whether a read by ID returns the message. One it leaves out may be
    gone or hidden from the user, as in a private channel they left, which
    the read cannot tell apart, so it is never taken for gone."""
    found = await by_ids(client, [message_id], Fetched[Identified])
    return "there" if found else "unseen"
