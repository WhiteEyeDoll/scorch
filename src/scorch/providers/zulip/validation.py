"""The shapes of Zulip's IDs, checked before any request, and whose a
change's target must be."""

import re
from collections.abc import Awaitable, Callable

# A message, channel, user, or upload ID: a positive integer that fits
# Zulip's 64-bit IDs, written without leading zeros.
ID = re.compile(r"[1-9][0-9]{0,18}")
# A conversation as Scorch names one: a channel's ID, or "dm:" and the
# participants' user IDs.
CONVERSATION_ID = re.compile(rf"{ID.pattern}|dm:{ID.pattern}(,{ID.pattern})*")

# The user a change's target must belong to: the signed-in account's.
type AccountUser = Callable[[], Awaitable[str]]
