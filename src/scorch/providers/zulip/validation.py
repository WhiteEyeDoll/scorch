"""The shapes of Zulip's IDs, checked before any request, and whose a
change's target must be."""

import re
from collections.abc import Awaitable, Callable
from typing import Annotated

from pydantic import Field, StrictInt

from scorch.providers.zulip.errors import adapter_error

# A message, channel, user, group, or upload ID in an answer: a positive
# integer that fits Zulip's 64-bit IDs. An answer with any other is invalid.
ZulipId = Annotated[StrictInt, Field(ge=1, le=2**63 - 1)]
# The same IDs as Scorch writes them: written without leading zeros.
ID = re.compile(r"[1-9][0-9]{0,18}")
# A conversation as Scorch names one: a channel's ID, or "dm:" and the
# participants' user IDs.
CONVERSATION_ID = re.compile(rf"{ID.pattern}|dm:{ID.pattern}(,{ID.pattern})*")

# The user a change's target must belong to, asked only once the target's own
# checks pass: the signed-in account's, which may take a request to learn.
type AccountUser = Callable[[], Awaitable[str]]


async def check_owner(owner: str, account_user: AccountUser) -> None:
    """Refuse, before any change request, an item another user owns.

    The engine compares the plan's account before the first change and stays
    authoritative; this keeps a direct library call, or an engine regression,
    from changing someone else's item, as an account allowed to delete
    anyone's messages could.
    """
    if owner != await account_user():
        raise adapter_error("item_owner_mismatch")
