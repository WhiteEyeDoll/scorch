"""The shapes of Zulip's IDs, in answers and as Scorch writes them, checked
before any request."""

import re
from typing import Annotated

from pydantic import Field, StrictInt

from scorch.providers.zulip.errors import AdapterCode, adapter_error

# A message, channel, user, group, or upload ID in an answer: a positive
# integer that fits Zulip's 64-bit IDs. An answer with any other is invalid.
ZulipId = Annotated[StrictInt, Field(ge=1, le=2**63 - 1)]
# The same IDs as Scorch writes them: written without leading zeros.
ID = re.compile(r"[1-9][0-9]{0,18}")
# A conversation as Scorch names one, in the reference forms that select it:
# "id:" and a channel's ID, or "dm:" and the participants' user IDs.
CONVERSATION_ID = re.compile(rf"id:{ID.pattern}|dm:{ID.pattern}(,{ID.pattern})*")


def require_conversation(value: str) -> None:
    """Refuse ``value``, a conversation's ID, before any request when it is
    not one Scorch writes, as no listing could have given it."""
    if not CONVERSATION_ID.fullmatch(value):
        raise adapter_error("invalid_channel_id")


def require_id(value: str, code: AdapterCode) -> int:
    """``value``, an ID as Scorch writes them, as the number it names;
    refused with ``code`` before any request when it is not one, as no
    listing could have given it."""
    if not ID.fullmatch(value):
        raise adapter_error(code)
    return int(value)
