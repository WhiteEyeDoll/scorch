"""Reading a narrow of ``GET /messages`` to its end, page by page.

Each page is anchored on the previous page's last message, which it leaves
out, and the server says when the newest message is reached. A listing that
does not advance, a missing flag, a row out of order, or history the server
hides stops the read rather than return what only looks complete.
"""

import json
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from scorch.providers.zulip.boundary import read
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.payloads import Fetched, Page, Row
from scorch.providers.zulip.session import ZulipClient

# Messages a page asks for; the server allows 5000, and recommends 1000.
PAGE_SIZE = 1000
# Pages one narrow may take: a million messages.
PAGE_LIMIT = 1000

# One operator of a narrow, such as ``{"operator": "is", "operand": "dm"}``.
type Term = dict[str, Any]


async def read_narrow[Item: Row](
    client: ZulipClient,
    narrow: Sequence[Term],
    row: type[Item],
    *,
    start: datetime | None = None,
    stop: datetime | None = None,
) -> list[Item]:
    """The messages of ``narrow``, oldest first: from ``start``, or the
    oldest, to the newest, or no further than the first page that reaches
    ``stop``. Messages past ``stop`` may be among them."""
    found: list[Item] = []
    request: dict[str, Any] = {
        "narrow": json.dumps(list(narrow)),
        "anchor": "oldest",
        "num_before": 0,
        "num_after": PAGE_SIZE,
        "apply_markdown": "false",
    }
    if start is not None:
        request |= {"anchor": "date", "anchor_date": start.isoformat()}
    for _ in range(PAGE_LIMIT):
        page = await read(client, "messages", Page, params=request)
        if page.history_limited:
            raise adapter_error("incomplete_listing")
        try:
            rows = [row.model_validate(message) for message in page.messages]
        except ValidationError:
            raise adapter_error("invalid_response") from None
        last = found[-1].id if found else None
        ids = [item.id for item in rows]
        if any(
            later <= earlier
            for earlier, later in zip([last or -1, *ids], ids, strict=False)
        ):
            raise adapter_error("invalid_pagination")
        found.extend(rows)
        if page.found_newest or (
            stop is not None and rows and rows[-1].timestamp >= stop.timestamp()
        ):
            return found
        if not rows:
            # The newest is not reached, yet nothing came: it would never end.
            raise adapter_error("invalid_pagination")
        request |= {"anchor": str(ids[-1]), "include_anchor": "false"}
    raise adapter_error("pagination_limit")


async def by_ids(client: ZulipClient, message_ids: Sequence[int]) -> Fetched:
    """The messages among ``message_ids`` the user can see, in their raw
    content; Zulip leaves out the others, gone or hidden alike."""
    return await read(
        client,
        "messages",
        Fetched,
        params={
            "message_ids": json.dumps(list(message_ids)),
            "apply_markdown": "false",
        },
    )
