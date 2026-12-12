"""Message discovery: search finds candidates, and history and replies
confirm each one as the user's own message before it can be changed."""

import asyncio
from collections.abc import (
    Awaitable,
    Callable,
    Collection,
    Iterable,
    MutableMapping,
    Sequence,
)
from collections.abc import Set as AbstractSet
from decimal import Decimal
from functools import partial
from typing import Protocol

from slack_sdk.web.async_client import AsyncWebClient

from scorch.errors import ProviderError
from scorch.providers.events import (
    DiscoveryNote,
    DiscoveryProgress,
    Wait,
    notify_discovery_note,
    notify_discovery_progress,
    per_channel,
)
from scorch.providers.models import ALL_DATES, Ineligibility, Message, TimeBounds
from scorch.providers.slack.catalog import Conversation
from scorch.providers.slack.errors import adapter_error
from scorch.providers.slack.history import (
    HistoryMessage,
    HistoryRead,
    HistoryWindow,
    Thread,
    read_targets,
)
from scorch.providers.slack.payloads import ChannelId, SlackTimestamp, UserId
from scorch.providers.slack.search import (
    own_hits,
    search_query,
    settled_search,
    workspace_candidates,
)
from scorch.providers.slack.validation import timestamp_instant, user_content

# When one span read across all hits runs out of pages, hits further apart
# than this get reads of their own: a busy channel can hold thousands of
# messages per day, so one read across the gap could cost more pages than
# reading each hit exactly.
_CLUSTER_GAP = Decimal(86400)


def _clusters(targets: Collection[SlackTimestamp]) -> list[list[SlackTimestamp]]:
    """Group candidate timestamps that are close in time, oldest first."""
    ordered = sorted(targets, key=Decimal)
    groups: list[list[SlackTimestamp]] = [[ordered[0]]]
    for timestamp in ordered[1:]:
        if Decimal(timestamp) - Decimal(groups[-1][-1]) > _CLUSTER_GAP:
            groups.append([])
        groups[-1].append(timestamp)
    return groups


class _Read(Protocol):
    """One authoritative read of a confirm step: ``read_targets`` for its
    client, counting the candidates it finds."""

    def __call__(
        self,
        window: HistoryWindow,
        targets: AbstractSet[SlackTimestamp],
        *,
        page_budget: int | None = None,
    ) -> Awaitable[HistoryRead]: ...


def _confirming(total: int) -> Callable[[int], None]:
    """A count of the candidates one confirm step has settled, out of
    ``total``; the step's start and each advance are reported as discovery
    progress."""
    done = 0

    def report() -> None:
        notify_discovery_progress(
            DiscoveryProgress(step="confirm", unit="candidates", done=done, total=total)
        )

    def settled(count: int) -> None:
        nonlocal done
        if count:
            done += count
            report()

    if total:
        report()
    return settled


async def _read_candidates(
    read: _Read, channel_id: ChannelId, targets: AbstractSet[SlackTimestamp]
) -> HistoryRead:
    """History records for the candidates, and whether history is limited.

    Hits first share one span read across all of them, given at most one page
    per hit: in a quiet channel that finishes well within its pages. Hits years
    apart in a busy channel would make it page through the whole history, so
    the read is given up as soon as it is on course to take more pages than it
    has hits, and the hits it did not reach fall back to clusters: hits within
    a day of each other share a span read on the same terms, and isolated
    hits, or hits a cluster did not reach, are read exactly. A single cluster
    is the first span itself and goes straight to exact reads. In a busy
    channel the cost is therefore about one page per hit, and it never passes
    about three.
    """
    found: dict[SlackTimestamp, HistoryMessage] = {}
    threads: dict[SlackTimestamp, Thread] = {}
    limited = False

    def keep(result: HistoryRead) -> None:
        nonlocal limited
        found.update(result.by_timestamp())
        threads.update((thread.ts, thread) for thread in result.threads)
        limited = limited or result.limited

    async def unreached(group: Sequence[SlackTimestamp]) -> set[SlackTimestamp]:
        """Read one sorted span of hits; the hits it did not settle."""
        span = await read(
            HistoryWindow(channel_id=channel_id, oldest=group[0], latest=group[-1]),
            set(group),
            page_budget=len(group),
        )
        keep(span)
        # Absent hits a read settled go to the replies check.
        return set(span.unsettled)

    missing = set(targets)
    if len(targets) > 1:
        missing = await unreached(sorted(targets, key=Decimal))
        if missing and len(_clusters(targets)) > 1:
            remaining: set[SlackTimestamp] = set()
            for group in _clusters(missing):
                remaining |= await unreached(group) if len(group) > 1 else set(group)
            missing = remaining
    for timestamp in sorted(missing, key=Decimal):
        keep(
            await read(
                HistoryWindow(
                    channel_id=channel_id, oldest=timestamp, latest=timestamp
                ),
                {timestamp},
            )
        )
    return HistoryRead(
        messages=tuple(found.values()),
        limited=limited,
        threads=tuple(threads.values()),
    )


def _now_limited(result: HistoryRead, channel_id: ChannelId, *, limited: bool) -> bool:
    """Whether history is limited after ``result``, noting it the first time."""
    if result.limited and not limited:
        notify_discovery_note(
            DiscoveryNote(kind="history_limited", channel_id=channel_id)
        )
        return True
    return limited


async def _read_threads(
    read: _Read,
    channel_id: ChannelId,
    threads: Iterable[Thread],
    *,
    unsettled: Collection[SlackTimestamp],
    user_id: UserId,
) -> HistoryRead:
    """The ``unsettled`` candidates whole threads hold as replies, read for
    threads that may hold more than one of them.

    A thread is read once, from its first to its last such candidate, with
    one page per candidate, and each candidate is looked for in one thread
    at most: what it leaves unsettled, found nowhere or out of pages, gets
    its exact replies read, so the pages spent here never pass one per
    candidate. A single candidate is left to that read, which costs the same.
    """
    found: dict[SlackTimestamp, HistoryMessage] = {}
    limited = False
    tried: set[SlackTimestamp] = set()
    for thread in sorted(threads, key=lambda thread: Decimal(thread.ts)):
        targets = {
            timestamp
            for timestamp in unsettled
            if timestamp not in tried and thread.may_hold(timestamp, user_id)
        }
        if len(targets) <= 1:
            continue
        tried |= targets
        ordered = sorted(targets, key=Decimal)
        try:
            replies = await read(
                HistoryWindow(
                    channel_id=channel_id,
                    oldest=ordered[0],
                    latest=ordered[-1],
                    thread_ts=thread.ts,
                ),
                targets,
                page_budget=len(targets),
            )
        except ProviderError as error:
            # The thread's first message was deleted since history listed
            # it; its candidates are read exactly, which judges them.
            if error.code != "thread_not_found":
                raise
            continue
        found.update(replies.by_timestamp())
        limited = limited or replies.limited
    return HistoryRead(messages=tuple(found.values()), limited=limited)


async def _thread_read(
    read: _Read,
    channel_id: ChannelId,
    timestamp: SlackTimestamp,
    *,
    limited: bool,
) -> HistoryRead:
    """An exact replies read of one candidate that history did not return."""
    try:
        return await read(
            HistoryWindow(
                channel_id=channel_id,
                oldest=timestamp,
                latest=timestamp,
                thread_ts=timestamp,
            ),
            {timestamp},
        )
    except ProviderError as error:
        # Slack answers thread_not_found for a deleted top-level message
        # (docs/providers/slack/behaviour.md). After a complete history read
        # without hidden history, that is the stale case.
        if error.code != "thread_not_found":
            raise
        if limited:
            # Hidden-by-cap and deleted are indistinguishable here.
            raise adapter_error("message_metadata_unverified") from None
        return HistoryRead(messages=(), limited=False)


async def _confirm_in_threads(
    read: _Read,
    channel_id: ChannelId,
    missing: Iterable[SlackTimestamp],
    *,
    found: MutableMapping[SlackTimestamp, HistoryMessage],
    limited: bool,
) -> set[SlackTimestamp]:
    """Read candidates history did not return as thread replies; the stale ones.

    What a replies read finds is added to ``found``. A candidate neither read
    returns is stale only when no history was hidden; otherwise it cannot be
    verified and discovery fails.
    """
    stale: set[SlackTimestamp] = set()
    for timestamp in missing:
        if timestamp in found:
            continue
        # An exact replies read may find a thread reply absent from history.
        # Neither a refusal nor missing metadata is evidence of eligibility.
        replies = await _thread_read(read, channel_id, timestamp, limited=limited)
        limited = _now_limited(replies, channel_id, limited=limited)
        reply = replies.by_timestamp().get(timestamp)
        if reply is None:
            if limited:
                # Hidden-by-cap and deleted are indistinguishable here.
                raise adapter_error("message_metadata_unverified")
            # Both authoritative reads succeeded without the message: a
            # stale candidate. Dropping it attempts nothing.
            notify_discovery_note(
                DiscoveryNote(kind="stale_candidate", channel_id=channel_id)
            )
            stale.add(timestamp)
            continue
        found[timestamp] = reply
    return stale


# Why a message of the user's is not deletable, as a plan's notes say after
# the number of messages.
NOT_USER_CONTENT = Ineligibility(
    code="not_user_content",
    message="system notices, bot posts, or records Slack hides",
)
# Why a message of the user's is not editable: Slack refuses edits in
# archived channels (is_inactive).
ARCHIVED_EDITS = Ineligibility(
    code="archived_channel", message="in archived channels, where Slack refuses edits"
)


def _message(
    row: HistoryMessage, *, conversation: Conversation, user_id: UserId
) -> Message:
    """A verified own message, from its authoritative metadata."""
    deletable = user_content(
        message_type=row.type,
        subtype=row.subtype,
        hidden=row.hidden,
        bot_id=row.bot_id,
    )
    # Slack refuses edits in archived channels. Elsewhere it lets the user
    # edit what they may delete; an archived state not known counts as
    # editable, and a refusal is then recorded as a failure.
    archived = conversation.archived is True
    return Message(
        id=row.ts,
        channel_id=conversation.id,
        author_id=user_id,
        created_at=timestamp_instant(row.ts),
        text=row.text,
        deletable=deletable,
        ineligible_reason=None if deletable else NOT_USER_CONTENT,
        editable=False if archived else None,
        not_editable_reason=ARCHIVED_EDITS if archived else None,
    )


async def discover_messages(
    client: AsyncWebClient,
    user_id: UserId,
    conversations: Sequence[Conversation],
    *,
    bounds: TimeBounds = ALL_DATES,
    wait: Wait = asyncio.sleep,
) -> list[Message]:
    """Search is only a candidate index; history/replies establish eligibility.

    ``wait`` sleeps between search attempts; see ``search.settled_search``.
    Progress is reported per page of a search across every channel, or per
    channel searched, and per candidate confirmed: across every channel after
    a search that covered them all, within each channel otherwise.
    """
    hits_by_channel = await workspace_candidates(
        client, user_id, conversations, bounds=bounds, wait=wait
    )
    if hits_by_channel is None:
        return await _search_each(
            client, user_id, conversations, bounds=bounds, wait=wait
        )
    # Only the channels with hits are read; their count is the confirm step's.
    with_hits = [
        conversation
        for conversation in conversations
        if conversation.id in hits_by_channel
    ]
    settled = _confirming(
        sum(len(hits_by_channel[conversation.id]) for conversation in with_hits)
    )
    verified: list[Message] = []
    for conversation in with_hits:
        verified.extend(
            await _verified(
                client,
                user_id,
                conversation,
                candidates=hits_by_channel[conversation.id],
                settled=settled,
            )
        )
    return verified


async def _search_each(
    client: AsyncWebClient,
    user_id: UserId,
    conversations: Sequence[Conversation],
    *,
    bounds: TimeBounds,
    wait: Wait,
) -> list[Message]:
    """Search each channel, confirming its hits before the next."""

    async def search(conversation: Conversation) -> list[Message]:
        matches = await settled_search(
            client,
            search_query(user_id, conversation, bounds),
            channel=conversation,
            wait=wait,
        )
        candidates = own_hits(matches, user_id, {conversation.id}).get(
            conversation.id, []
        )
        return await _verified(
            client,
            user_id,
            conversation,
            candidates=candidates,
            settled=_confirming(len(candidates)),
        )

    return await per_channel(conversations, search, step="search")


async def _verified(
    client: AsyncWebClient,
    user_id: UserId,
    conversation: Conversation,
    *,
    candidates: Sequence[SlackTimestamp],
    settled: Callable[[int], None],
) -> list[Message]:
    """The candidates history and replies confirm as the user's, in order.

    A candidate the reads show gone, or written by someone else or by no one,
    is a stale candidate: counted, never changed. ``settled`` receives the
    number of candidates each read found, and at the end the number gone.
    """
    if not candidates:
        return []
    read = partial(read_targets, client, on_found=settled)
    history_read = await _read_candidates(read, conversation.id, set(candidates))
    limited = _now_limited(history_read, conversation.id, limited=False)
    found = history_read.by_timestamp()
    in_threads = await _read_threads(
        read,
        conversation.id,
        history_read.threads,
        unsettled=[timestamp for timestamp in candidates if timestamp not in found],
        user_id=user_id,
    )
    found.update(in_threads.by_timestamp())
    limited = _now_limited(in_threads, conversation.id, limited=limited)
    stale = await _confirm_in_threads(
        read, conversation.id, candidates, found=found, limited=limited
    )
    settled(len(stale))
    verified: list[Message] = []
    for timestamp in candidates:
        if timestamp in stale:
            continue
        row = found[timestamp]
        if row.user != user_id:
            # Search named the user as the author; the authoritative row
            # disagrees, so the hit is as stale as one that is gone.
            notify_discovery_note(
                DiscoveryNote(kind="stale_candidate", channel_id=conversation.id)
            )
            continue
        verified.append(_message(row, conversation=conversation, user_id=user_id))
    return verified
