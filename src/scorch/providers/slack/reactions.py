"""Slack reaction discovery and removal for the authenticated user.

``reactions.list`` is the index of everything the user reacted to, but Slack
refuses it for browser-session tokens (``not_allowed_token_type``). The
fallback scans channel history and thread replies within the requested date
window, where each message carries its reactions inline. Either way one
discovery reads the platform afresh; nothing is cached across discoveries.
"""

from collections.abc import Callable, Sequence
from typing import Annotated, Literal, Self

from pydantic import (
    MISSING,
    Discriminator,
    JsonValue,
    StrictStr,
    Tag,
    model_validator,
)
from slack_sdk.web.async_client import AsyncWebClient

from scorch.errors import ProviderError
from scorch.models import Array
from scorch.providers.events import (
    DiscoveryNote,
    DiscoveryProgress,
    notify_discovery_note,
    notify_discovery_progress,
)
from scorch.providers.models import (
    ALL_DATES,
    DeleteOutcome,
    Limitation,
    Reaction,
    TimeBounds,
)
from scorch.providers.resolution import OwnerCheck
from scorch.providers.slack.boundary import DELETED, change, read
from scorch.providers.slack.catalog import Conversation
from scorch.providers.slack.errors import adapter_error
from scorch.providers.slack.history import HistoryPage, HistoryWindow, history_pages
from scorch.providers.slack.pages import (
    CURSOR_CODES,
    CURSOR_PAGE_SIZE,
    CursorPage,
    cursor_pages,
)
from scorch.providers.slack.payloads import (
    ChannelId,
    Count,
    Malformed,
    SlackPayload,
    SlackTimestamp,
    UserId,
    accepted,
    deferred,
    essentials,
)
from scorch.providers.slack.scopes import REACTION_DISCOVERY
from scorch.providers.slack.times import message_ts
from scorch.providers.slack.validation import (
    CHANNEL_ID,
    check_target,
    timestamp_instant,
    valid_emoji_name,
)

# Items one reactions.list page asks for.
_INDEX_PAGE_SIZE = 100


# A scan reads replies only through the thread's first message, which history
# returns only inside the date limits; the index has no such gap.
SCAN_THREADS = Limitation(
    code="scan_reaches_threads_in_window",
    message=(
        "Reactions on thread replies are found only in threads whose first "
        "message is within the date limits"
    ),
    subjects=frozenset({"reactions"}),
    condition="scanned",
)


class _ReactionEntry(SlackPayload):
    # A malformed user list hides whether the reaction is ours, so it stops
    # discovery.
    users: Array[StrictStr]
    # How many reacted. Slack may list fewer users than that, so a missing
    # count would hide a list cut short.
    count: Count
    # Checked only when the reaction is ours to remove, so one odd reaction
    # from someone else cannot block the rest.
    name: JsonValue = None

    @model_validator(mode="after")
    def _count_covers_users(self) -> Self:
        if self.count < len(self.users):
            raise ValueError("More users than the reaction's count.")
        return self

    def hides(self, user_id: UserId) -> bool:
        """Whether a cut-short user list may leave ``user_id`` out."""
        return self.count > len(self.users) and user_id not in self.users


class _MessageEssentials(SlackPayload):
    ts: SlackTimestamp


class _ReactedMessage(SlackPayload):
    """A message with its reactions inline, from the index or a scan."""

    ts: SlackTimestamp
    # Checked only on a message with the user's reaction, so another user's
    # odd message in a scanned span cannot block the rest.
    text: JsonValue = ""
    reactions: Array[_ReactionEntry] = ()
    # Only pick thread parents for the scan; their types were never checked.
    reply_count: JsonValue = 0
    thread_ts: JsonValue | MISSING = MISSING


# A message is checked when its reactions are collected: the index lists
# messages in every channel, and a scan's thread replies include the parent.
type _ReactedRow = Annotated[
    _ReactedMessage | Malformed[_MessageEssentials],
    deferred(
        _ReactedMessage,
        _MessageEssentials,
        "invalid_message",
        codes={"reactions": "invalid_reaction"},
    ),
]


class _ScanPage(HistoryPage[_ReactedRow]):
    pass


class _IndexedMessage(SlackPayload):
    type: Literal["message"]
    channel: ChannelId
    message: _ReactedRow


class _OtherItem(SlackPayload):
    """Reactions on files and file comments are outside message cleanup."""

    type: StrictStr


def _item_kind(value: object) -> str:
    if isinstance(value, dict) and value.get("type") == "message":
        return "message"
    return "other"


type _IndexItem = Annotated[
    Annotated[_IndexedMessage, Tag("message")] | Annotated[_OtherItem, Tag("other")],
    Discriminator(_item_kind),
]


class _IndexPage(CursorPage):
    items: Array[_IndexItem]


class _ReactionsOfMessage(SlackPayload):
    """A ``reactions.get`` answer for one message, with every user listed."""

    type: Literal["message"]
    channel: ChannelId
    message: _ReactedMessage


def _hides(message: _ReactedMessage, user_id: UserId) -> bool:
    return any(entry.hides(user_id) for entry in message.reactions)


async def _complete(
    client: AsyncWebClient,
    message: _ReactedMessage,
    *,
    user_id: UserId,
    channel_id: ChannelId,
) -> _ReactedMessage:
    """``message``, or its ``reactions.get`` re-read with every user listed when
    a cut-short user list may leave out the user's reaction.

    The re-read is as authoritative as the listing it replaces: one that names
    another message, or is cut short itself, stops discovery.
    """
    if not _hides(message, user_id):
        return message
    answer = await read(
        client.reactions_get(channel=channel_id, timestamp=message.ts, full=True),
        _ReactionsOfMessage,
        "invalid_reaction_list",
        codes={"message.reactions": "invalid_reaction"},
        scope=REACTION_DISCOVERY,
    )
    complete = answer.message
    if (answer.channel, complete.ts) != (channel_id, message.ts) or _hides(
        complete, user_id
    ):
        raise adapter_error("invalid_reaction_list")
    return complete


async def _reactions_on(
    client: AsyncWebClient,
    row: _ReactedMessage | Malformed[_MessageEssentials],
    *,
    user_id: UserId,
    channel_id: ChannelId,
) -> list[Reaction]:
    message = await _complete(
        client, accepted(row), user_id=user_id, channel_id=channel_id
    )
    found: list[Reaction] = []
    for entry in message.reactions:
        if user_id in entry.users:
            name = entry.name
            if not valid_emoji_name(name):
                raise adapter_error("invalid_reaction")
            if not isinstance(message.text, str):
                raise adapter_error("invalid_message")
            found.append(
                Reaction(
                    channel_id=channel_id,
                    message_id=message.ts,
                    user_id=user_id,
                    # Slack's emoji names are unique, so the name is the emoji.
                    emoji_id=name,
                    name=name,
                    created_at=timestamp_instant(message.ts),
                    text=message.text,
                )
            )
    return found


async def _index(
    client: AsyncWebClient, user_id: UserId
) -> tuple[_IndexedMessage, ...] | None:
    """Messages the user reacted to; None when this token cannot ask."""

    async def page(cursor: str | None) -> _IndexPage:
        return await read(
            client.reactions_list(
                user=user_id, limit=_INDEX_PAGE_SIZE, full=True, cursor=cursor
            ),
            _IndexPage,
            "invalid_reaction_list",
            codes=CURSOR_CODES,
            scope=REACTION_DISCOVERY,
        )

    index: list[_IndexedMessage] = []
    pages = 0
    notify_discovery_progress(DiscoveryProgress(step="search", unit="pages", done=0))
    try:
        async for listed in cursor_pages(page):
            index.extend(
                item for item in listed.items if isinstance(item, _IndexedMessage)
            )
            pages += 1
            # The index covers every channel at once and never says how many
            # pages it has.
            notify_discovery_progress(
                DiscoveryProgress(step="search", unit="pages", done=pages)
            )
    except ProviderError as error:
        # Browser-session tokens may not read the index; discovery scans instead.
        if error.code != "not_allowed_token_type":
            raise
        return None
    return tuple(index)


async def _scan(
    client: AsyncWebClient,
    user_id: UserId,
    conversation: Conversation,
    *,
    bounds: TimeBounds,
    on_read: Callable[[int], None],
) -> list[Reaction]:
    """Own reactions in ``conversation``'s history and threads within the
    limits; ``on_read`` receives how many messages each page held once they
    are checked, a thread's replies without its first message."""
    found: list[Reaction] = []
    limited = False
    # History reads take exact timestamps, so the bounds' exact limits are
    # read, never widened as search's day-granular filters need.
    window = HistoryWindow(
        channel_id=conversation.id,
        oldest=message_ts(bounds.start),
        latest=message_ts(bounds.end),
    )
    async for page in history_pages(
        client, window, _ScanPage, limit=CURSOR_PAGE_SIZE, purpose="reaction scanning"
    ):
        limited = limited or page.is_limited
        for row in page.messages:
            # A malformed row raises here, before its thread is considered.
            found.extend(
                await _reactions_on(
                    client, row, user_id=user_id, channel_id=conversation.id
                )
            )
            if not (
                isinstance(row, _ReactedMessage)
                and row.reply_count
                and row.thread_ts == row.ts
            ):
                continue
            thread = window.model_copy(update={"thread_ts": row.ts})
            async for reply_page in history_pages(
                client,
                thread,
                _ScanPage,
                limit=CURSOR_PAGE_SIZE,
                purpose="reaction scanning",
            ):
                limited = limited or reply_page.is_limited
                replies = 0
                for reply in reply_page.messages:
                    if essentials(reply).ts != row.ts:
                        replies += 1
                        found.extend(
                            await _reactions_on(
                                client,
                                reply,
                                user_id=user_id,
                                channel_id=conversation.id,
                            )
                        )
                on_read(replies)
        on_read(len(page.messages))
    if limited:
        notify_discovery_note(
            DiscoveryNote(kind="history_limited", channel_id=conversation.id)
        )
    return found


async def list_reactions(
    client: AsyncWebClient,
    user_id: UserId,
    conversations: Sequence[Conversation],
    *,
    bounds: TimeBounds = ALL_DATES,
    scan: bool = False,
) -> list[Reaction]:
    """Own reactions in the given channels, via the index when the token can use it.

    The index is read once per call and never kept: a later discovery must see
    reactions added or removed since, so it asks the platform again.
    """
    index = None if scan else await _index(client, user_id)
    if index is None:
        if bounds == ALL_DATES:
            raise adapter_error("reaction_scan_needs_dates")

        # A scan reads everyone's messages, so one busy channel can take long:
        # the progress counts the messages read across every channel.
        read = 0

        def count(messages: int) -> None:
            nonlocal read
            read += messages
            notify_discovery_progress(
                DiscoveryProgress(step="scan", unit="messages", done=read)
            )

        count(0)
        scanned: list[Reaction] = []
        for conversation in conversations:
            notify_discovery_note(
                DiscoveryNote(kind="reaction_scan", channel_id=conversation.id)
            )
            scanned.extend(
                await _scan(client, user_id, conversation, bounds=bounds, on_read=count)
            )
        return scanned
    found: list[Reaction] = []
    for conversation in conversations:
        for item in index:
            if item.channel == conversation.id:
                found.extend(
                    await _reactions_on(
                        client,
                        item.message,
                        user_id=user_id,
                        channel_id=conversation.id,
                    )
                )
    return found


def _check_target(reaction: Reaction) -> None:
    """Refuse, before any request, a reaction Scorch could not have found,
    or one the plan did not mark deletable."""
    check_target(
        CHANNEL_ID,
        reaction.channel_id,
        reaction.user_id,
        message_id=reaction.message_id,
    )
    if not valid_emoji_name(reaction.name) or reaction.emoji_id != reaction.name:
        raise adapter_error("invalid_emoji_id")
    if reaction.deletable is not True:
        raise adapter_error("reaction_not_removable")


async def delete_reaction(
    client: AsyncWebClient, reaction: Reaction, *, check_owner: OwnerCheck
) -> DeleteOutcome:
    """Remove one own reaction; reactions.remove acknowledges without an echo."""
    _check_target(reaction)
    await check_owner(reaction.user_id)
    applied = await change(
        client.reactions_remove(
            name=reaction.name,
            channel=reaction.channel_id,
            timestamp=reaction.message_id,
        ),
        "reaction_delete",
    )
    return DELETED[applied]
