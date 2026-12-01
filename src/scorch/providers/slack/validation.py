"""Slack's identifier, name, timestamp, and content rules, shared by every module."""

import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TypeGuard

from pydantic import MISSING

from scorch.models import Record
from scorch.providers.slack.errors import AdapterCode, adapter_error

# Slack timestamps count seconds from here.
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class SlackId(Record):
    """One kind of Slack ID: its form, and the code that refuses a malformed one.

    Payload fields check the form through their aliases (``payloads.py``);
    ``require`` checks a value from anywhere else, such as a target handed
    back for a change.
    """

    pattern: re.Pattern[str]
    code: AdapterCode

    def matches(self, value: object) -> TypeGuard[str]:
        return isinstance(value, str) and self.pattern.fullmatch(value) is not None

    def require(self, value: object) -> str:
        if not self.matches(value):
            raise adapter_error(self.code)
        return value


CHANNEL_ID = SlackId(pattern=re.compile(r"[CGD][A-Z0-9]+"), code="invalid_channel_id")
USER_ID = SlackId(pattern=re.compile(r"[UW][A-Z0-9]+"), code="invalid_user_id")
FILE_ID = SlackId(pattern=re.compile(r"F[A-Z0-9]+"), code="invalid_file_id")
TEAM_ID = SlackId(pattern=re.compile(r"T[A-Z0-9]+"), code="invalid_workspace")
# New Slack event subtypes are not implicitly user content; see user_content.
USER_CONTENT_SUBTYPES = frozenset(
    {
        None,
        "me_message",
        "file_share",
        "file_comment",
        "file_mention",
        "thread_broadcast",
        "reply_broadcast",
    }
)
_TIMESTAMP = re.compile(r"[0-9]+\.[0-9]+")
# Python's datetimes hold six fractional digits, microseconds.
_MICROSECOND_DIGITS = 6
NAME_LIMIT = 80
_SEARCH_TARGET = re.compile(r"<#[CG][A-Z0-9]+>|<@[UW][A-Z0-9]+>")


# An emoji name, and the skin-tone modifier Slack may append to it.
_EMOJI = re.compile(r"(?P<base>.+?)(?:::skin-tone-[2-6])?", re.DOTALL)


def token_shaped(value: str) -> bool:
    """Nonempty printable ASCII without spaces: the form of an OAuth code,
    state, token, or redirect address, and of a listing's cursor."""
    return bool(value) and all("!" <= char <= "~" for char in value)


def _name_character(char: str) -> bool:
    # Slack's documented rule for ASCII (letters, digits, hyphens, underscores),
    # plus any printable non-space character of other scripts, which Slack
    # accepts. Punctuation with grammar, wildcard, or mention meaning is ASCII,
    # so it stays excluded; names never enter search queries anyway.
    if char.isascii():
        return char.isalnum() or char in "-_"
    return _visible_character(char)


def valid_channel_name(value: object, *, pattern: bool = False) -> TypeGuard[str]:
    """Slack channel names: 1-80 characters; ``pattern`` additionally permits ``*``."""
    if not isinstance(value, str) or not 0 < len(value) <= NAME_LIMIT:
        return False
    return all(_name_character(char) or (pattern and char == "*") for char in value)


def _visible_character(char: str) -> bool:
    return char.isprintable() and not char.isspace()


def valid_emoji_name(value: object) -> TypeGuard[str]:
    """A standard or custom emoji name, in any script, with an optional skin
    tone: printable, without spaces, and without the colons that delimit it.

    Scorch sends the name back to Slack exactly as Slack gave it, never
    normalized, so only a name that could not be one is refused.
    """
    if not isinstance(value, str):
        return False
    match = _EMOJI.fullmatch(value)
    return match is not None and all(
        _visible_character(char) and char != ":" for char in match.group("base")
    )


def valid_group_dm_name(value: object) -> TypeGuard[str]:
    """A group direct message's generated name, made of its members' names: a
    channel name's characters in any script, and the dots member names have."""
    return (
        isinstance(value, str)
        and bool(value)
        and all(_name_character(char) or char == "." for char in value)
    )


def valid_timestamp(value: object) -> bool:
    return (
        isinstance(value, str)
        and _TIMESTAMP.fullmatch(value) is not None
        and Decimal(value) > 0
    )


def timestamp_instant(timestamp: str) -> datetime:
    """The instant a raw message timestamp names; refused if malformed."""
    if not valid_timestamp(timestamp):
        raise adapter_error("invalid_timestamp")
    seconds, fraction = timestamp.split(".")
    if len(fraction) > _MICROSECOND_DIGITS:
        raise adapter_error("invalid_timestamp")
    try:
        return EPOCH + timedelta(
            seconds=int(seconds), microseconds=int(fraction.ljust(6, "0"))
        )
    except ValueError, OverflowError:
        raise adapter_error("invalid_timestamp") from None


def check_target(
    id_shape: SlackId, target: object, owner: object, *, timestamp: str | None = None
) -> None:
    """Refuse, before any request, a change's target Scorch could not have found.

    ``target`` must be an ``id_shape`` ID, ``owner`` a user ID, and ``timestamp``,
    for a message or what is on one, a message timestamp. Whether the target
    may be changed is each subject's own check.
    """
    id_shape.require(target)
    USER_ID.require(owner)
    if timestamp is not None:
        timestamp_instant(timestamp)


# The user a change's target must belong to, asked only once the target's own
# checks pass: the signed-in account's, which may take a request to learn.
type AccountUser = Callable[[], Awaitable[str]]


async def check_owner(owner: str, account_user: AccountUser) -> None:
    """Refuse, before any change request, an item another user owns.

    The engine compares the plan's account before the first change and stays
    authoritative; this keeps a direct library call, or an engine regression,
    from changing someone else's item, which a token with admin rights could.
    """
    if owner != await account_user():
        raise adapter_error("item_owner_mismatch")


def user_content(
    *, message_type: object, subtype: str | None, hidden: bool, bot_id: str | None
) -> bool:
    """Whether a message record is a person's own content: its ``type``
    (``message_type``) is ``message``, it is neither hidden nor a bot's, and its
    subtype is one of ``USER_CONTENT_SUBTYPES``.

    Discovery and the redaction response check share this rule. An answer
    that leaves the type out (``MISSING``) is judged by the rest; a history
    row must state it.
    """
    return (
        (message_type is MISSING or message_type == "message")
        and subtype in USER_CONTENT_SUBTYPES
        and not hidden
        and bot_id is None
    )


def require_search_target(value: object) -> str:
    """Search targets are channel IDs (``<#C…>``) or DM peers (``<@U…>``), not names."""
    if not isinstance(value, str) or not _SEARCH_TARGET.fullmatch(value):
        raise adapter_error("invalid_search_target")
    return value
