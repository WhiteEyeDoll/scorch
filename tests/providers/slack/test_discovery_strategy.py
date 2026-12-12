"""Discovery across several channels: one request that covers them all, or one
per channel when that takes fewer requests, with progress either way.

Messages are searched once across every conversation and kept by channel ID;
files are listed once for the user. When the first page shows more pages than
there are channels, or more results than search returns, each channel is
searched or listed instead.
"""

from datetime import date

import pytest

from scorch.cleanup import FileCleanup
from scorch.errors import ChatError
from scorch.providers.events import (
    DiscoveryProgress,
    DiscoveryStep,
    observe_discovery_notes,
    observe_discovery_progress,
)
from scorch.providers.models import ALL_DATES
from scorch.providers.slack.catalog import Conversation
from scorch.providers.slack.files import list_files
from scorch.providers.slack.pages import OverBudgetError
from scorch.providers.slack.provider import SlackProvider
from scorch.providers.slack.reactions import list_reactions
from tests.support.items import excluding
from tests.support.slack import (
    CONVERSATION,
    FIRST,
    SECOND,
    THIRD,
    discover,
    discovery_client,
    file_page,
    file_row,
    history_response,
    history_row,
    mock_client,
    sdk_response,
    search_hit,
    search_response,
)

RANDOM = Conversation(id="C456", name="random", conversation_type="public_channel")
CHANNELS = [CONVERSATION, RANDOM]
# A first page that announces three pages: more than two channels need.
MANY = [search_hit(f"1700000001.{n:06d}", channel="C999") for n in range(100)]


def channels_read(
    *channels: Conversation, step: DiscoveryStep = "search"
) -> list[DiscoveryProgress]:
    """A channel-by-channel step: each channel named as its read starts,
    then the step's end."""
    total = len(channels)
    return [
        *(
            DiscoveryProgress(
                step=step,
                done=done,
                unit="channels",
                total=total,
                channel_name=channel.name,
                channel_id=channel.id,
            )
            for done, channel in enumerate(channels)
        ),
        DiscoveryProgress(step=step, unit="channels", done=total, total=total),
    ]


# A listing across every channel, reported as it starts.
LISTING_STARTS = DiscoveryProgress(step="search", unit="pages", done=0)


def candidates_done(total: int) -> list[DiscoveryProgress]:
    """A confirm step, from its start to its total."""
    return [
        DiscoveryProgress(step="confirm", unit="candidates", done=done, total=total)
        for done in range(total + 1)
    ]


def history_by_channel(rows: dict[str, list[dict]]):
    return lambda *, channel, **kwargs: history_response(rows.get(channel, []))


async def discover_with_progress(client, channels=CHANNELS, *, bounds=ALL_DATES):
    progress: list[DiscoveryProgress] = []
    with observe_discovery_progress(progress.append):
        found = await discover(client, channels, bounds=bounds)
    return found, progress


def queries(client) -> list[str]:
    return [call.kwargs["query"] for call in client.search_messages.await_args_list]


async def test_several_channels_are_searched_once_and_hits_kept_by_channel():
    client = mock_client()
    client.search_messages.return_value = search_response(
        [
            search_hit(FIRST),
            search_hit(SECOND, channel="C456"),
            search_hit(THIRD, channel="C999"),
        ]
    )
    client.conversations_history.side_effect = history_by_channel(
        {"C123": [history_row(FIRST)], "C456": [history_row(SECOND)]}
    )
    found, progress = await discover_with_progress(
        client, bounds=excluding(before=date(2024, 1, 10), after=date(2024, 1, 5))
    )
    assert [(item.channel_id, item.id) for item in found] == [
        ("C123", FIRST),
        ("C456", SECOND),
    ]
    # No in: modifier; the dates are widened as for a channel's search.
    assert queries(client) == ["from:<@U123> before:2024-01-11 after:2024-01-03"]
    # A hit outside the selected channels is never read, let alone planned.
    read = [
        call.kwargs["channel"] for call in client.conversations_history.await_args_list
    ]
    assert sorted(read) == ["C123", "C456"]
    # One page of search, then the candidates of both channels are confirmed
    # as one count.
    assert progress == [
        LISTING_STARTS,
        DiscoveryProgress(step="search", unit="pages", done=1, total=1),
        *candidates_done(2),
    ]


async def test_hits_by_someone_else_are_not_candidates():
    client = mock_client()
    client.search_messages.return_value = search_response(
        [search_hit(FIRST, user="U999"), search_hit(SECOND, channel="C456")]
    )
    client.conversations_history.side_effect = history_by_channel(
        {"C456": [history_row(SECOND)]}
    )
    found, _ = await discover_with_progress(client)
    assert [item.id for item in found] == [SECOND]
    read = [
        call.kwargs["channel"] for call in client.conversations_history.await_args_list
    ]
    assert read == ["C456"]


@pytest.mark.parametrize(
    "first_page",
    [
        pytest.param(search_response(MANY, total=300, pages=3), id="more-pages"),
        pytest.param(search_response(MANY, total=10000, pages=100), id="search-cap"),
    ],
)
async def test_each_channel_is_searched_when_that_takes_fewer_requests(first_page):
    client = mock_client()

    def search(*, query, **kwargs):
        if "in:" not in query:
            return first_page
        if "in:<#C456>" in query:
            return search_response([search_hit(SECOND, channel="C456")])
        return search_response([search_hit(FIRST)])

    client.search_messages.side_effect = search
    client.conversations_history.side_effect = history_by_channel(
        {"C123": [history_row(FIRST)], "C456": [history_row(SECOND)]}
    )
    found, progress = await discover_with_progress(client)
    assert [item.id for item in found] == [FIRST, SECOND]
    # One page of the workspace-wide search, then one search per channel.
    assert queries(client) == [
        "from:<@U123>",
        "from:<@U123> in:<#C123>",
        "from:<@U123> in:<#C456>",
    ]
    # The abandoned search reports its start but no pages; each channel's
    # candidates are confirmed before the channel counts as searched.
    first, second, end = channels_read(CONVERSATION, RANDOM)
    assert progress == [
        LISTING_STARTS,
        first,
        *candidates_done(1),
        second,
        *candidates_done(1),
        end,
    ]


async def test_a_single_channel_is_searched_with_its_own_scope():
    client = mock_client()
    client.search_messages.return_value = search_response([search_hit()])
    client.conversations_history.return_value = history_response([history_row()])
    found, progress = await discover_with_progress(client, [CONVERSATION])
    assert [item.id for item in found] == [FIRST]
    assert queries(client) == ["from:<@U123> in:<#C123>"]
    start, end = channels_read(CONVERSATION)
    assert progress == [start, *candidates_done(1), end]


async def test_a_candidate_that_is_gone_still_counts_as_confirmed():
    # Two hits, one no longer in history or in a thread: the count reaches
    # its total, so a long confirmation never stops short of it.
    client = mock_client()
    client.search_messages.return_value = search_response(
        [search_hit(FIRST), search_hit(SECOND)]
    )
    client.conversations_history.return_value = history_response([history_row(FIRST)])
    found, progress = await discover_with_progress(client, [CONVERSATION])
    assert [item.id for item in found] == [FIRST]
    start, end = channels_read(CONVERSATION)
    assert progress == [start, *candidates_done(2), end]


async def test_an_inconsistent_workspace_search_is_restarted_without_a_channel():
    client = mock_client()
    stale = search_response([search_hit()], total=2, pages=1)
    settled = search_response([search_hit()])
    client.search_messages.side_effect = [stale, settled]
    client.conversations_history.return_value = history_response([history_row()])
    notes = []
    with observe_discovery_notes(
        lambda note: notes.append((note.kind, note.channel_id))
    ):
        found, _ = await discover_with_progress(client)
    assert [item.id for item in found] == [FIRST]
    assert notes == [("search_retry", None)]
    assert queries(client) == ["from:<@U123>"] * 2


async def test_several_channels_share_one_listing_of_the_users_files():
    client = mock_client()
    client.files_list.return_value = file_page(
        [
            file_row("F1", ("C123",)),
            file_row("F2", ("C456", "C999")),
            file_row("F3", ("C999",)),
            file_row("F4", ()),
        ]
    )
    progress: list[DiscoveryProgress] = []
    with observe_discovery_progress(progress.append):
        found = await list_files(client, "U123", CHANNELS, files_scope="channels")
    # Files shared only elsewhere, or nowhere, are not in this scope; one also
    # shared elsewhere keeps every share, for the engine's scope rule.
    assert [(file.id, file.channel_ids) for file in found] == [
        ("F1", ("C123",)),
        ("F2", ("C456", "C999")),
    ]
    (call,) = client.files_list.await_args_list
    assert call.kwargs["channel"] is None
    assert call.kwargs["user"] == "U123"
    assert progress == [
        LISTING_STARTS,
        DiscoveryProgress(step="search", unit="pages", done=1, total=1),
    ]


async def test_file_discovery_across_channels_keeps_the_scope_rule():
    client = discovery_client([])
    # The message that shares F2 in C456, which can take it out of there.
    client.conversations_history.return_value = history_response(
        [history_row("1.0", files=[{"id": "F2"}])]
    )
    client.files_list.return_value = file_page(
        [
            file_row("F1", ("C123",)),
            file_row("F2", ("C456", "C999")),
            file_row("F3", ("C123", "C456")),
            file_row("F4", ("C999",)),
        ]
    )
    plan = await FileCleanup(SlackProvider(client)).discover(["C123", "C456"])
    # Shared only inside the scope: deleted. Also shared outside it: only
    # taken out of the selected channel, because deleting it would remove it
    # there too. Elsewhere only: not counted.
    assert [file.id for file in plan.files] == ["F1", "F3"]
    assert [(s.file.id, s.message.channel_id) for s in plan.shares] == [("F2", "C456")]
    assert plan.shared_elsewhere == 0
    (call,) = client.files_list.await_args_list
    assert call.kwargs["channel"] is None


async def test_each_channel_is_listed_when_the_users_files_take_more_pages():
    client = mock_client()

    def files_list(*, channel, **kwargs):
        if channel is None:
            many = [file_row(f"F{n}", ("C999",)) for n in range(100)]
            return file_page(many, total=300, pages=3)
        return file_page([file_row({"C123": "F1", "C456": "F2"}[channel], (channel,))])

    client.files_list.side_effect = files_list
    progress: list[DiscoveryProgress] = []
    with observe_discovery_progress(progress.append):
        found = await list_files(client, "U123", CHANNELS, files_scope="channels")
    assert [file.id for file in found] == ["F1", "F2"]
    listed = [call.kwargs["channel"] for call in client.files_list.await_args_list]
    assert listed == [None, "C123", "C456"]
    assert progress == [LISTING_STARTS, *channels_read(CONVERSATION, RANDOM)]


async def test_a_reaction_scan_counts_the_messages_it_reads_across_channels():
    client = mock_client()
    client.conversations_history.side_effect = history_by_channel(
        {
            "C123": [
                history_row(FIRST, reply_count=2, thread_ts=FIRST),
                history_row(SECOND),
            ],
            "C456": [history_row(THIRD)],
        }
    )
    # The replies repeat the thread's first message, which is not counted twice.
    client.conversations_replies.return_value = history_response(
        [
            history_row(FIRST, reply_count=2, thread_ts=FIRST),
            history_row("1700000004.000000", thread_ts=FIRST),
            history_row("1700000005.000000", thread_ts=FIRST),
        ]
    )
    progress: list[DiscoveryProgress] = []
    with observe_discovery_progress(progress.append):
        found = await list_reactions(
            client,
            "U123",
            CHANNELS,
            bounds=excluding(after=date(2024, 1, 1)),
            scan=True,
        )
    assert found == []
    assert progress == [
        DiscoveryProgress(step="scan", unit="messages", done=done)
        for done in (0, 2, 4, 5)
    ]


async def test_channels_and_orphans_share_one_listing_of_the_users_files():
    client = mock_client()
    client.files_list.return_value = file_page(
        [
            file_row("F1", ("C123",)),
            file_row("F2", ()),
            file_row("F3", ("C999",)),
        ]
    )
    found = await list_files(
        client, "U123", [CONVERSATION], files_scope="channels_and_orphaned"
    )
    # In scope and shared nowhere: listed. Elsewhere only: not.
    assert [file.id for file in found] == ["F1", "F2"]
    (call,) = client.files_list.await_args_list
    assert call.kwargs["channel"] is None


async def test_share_rereads_count_towards_the_budget_and_force_the_fallback():
    client = mock_client()

    def files_list(*, channel, **kwargs):
        if channel is None:
            # One page, but three files whose shares must be read again: four
            # requests for two channels.
            omitted = [
                file_row(f"F{n}", ("C999",)) | {"has_more_shares": True}
                for n in range(3)
            ]
            return file_page(omitted)
        return file_page([file_row({"C123": "F7", "C456": "F8"}[channel], (channel,))])

    client.files_list.side_effect = files_list
    client.files_info.side_effect = lambda *, file: sdk_response(
        {"ok": True, "file": file_row(file, ("C999",))}
    )
    found = await list_files(client, "U123", CHANNELS, files_scope="channels")
    assert [file.id for file in found] == ["F7", "F8"]
    listed = [call.kwargs["channel"] for call in client.files_list.await_args_list]
    assert listed == [None, "C123", "C456"]
    # The listing stopped before a re-read would pass the budget of two.
    assert client.files_info.await_count == 1


async def test_omitted_shares_that_complete_into_scope_keep_the_file():
    client = mock_client()
    client.files_list.return_value = file_page(
        [file_row("F1", ("C999",)) | {"has_more_shares": True}]
    )
    client.files_info.return_value = sdk_response(
        {"ok": True, "file": file_row("F1", ("C999", "C123"))}
    )
    (found,) = await list_files(client, "U123", CHANNELS, files_scope="channels")
    assert set(found.channel_ids) == {"C999", "C123"}


async def test_the_orphan_listing_reports_its_pages():
    client = mock_client()
    client.files_list.return_value = file_page([file_row("F1", ())])
    progress: list[DiscoveryProgress] = []
    with observe_discovery_progress(progress.append):
        await list_files(client, "U123", [], files_scope="orphaned")
    assert progress == [
        LISTING_STARTS,
        DiscoveryProgress(step="search", unit="pages", done=1, total=1),
    ]


def test_a_listing_over_its_budget_is_a_safe_chat_error():
    assert issubclass(OverBudgetError, ChatError)
    assert "budget" in str(OverBudgetError())


async def test_each_step_is_reported_before_its_first_request():
    client = mock_client()
    client.search_messages.return_value = search_response([search_hit(FIRST)])
    client.conversations_history.return_value = history_response([history_row()])
    seen: list[str] = []
    client.search_messages.side_effect = lambda **_: (
        seen.append("search.messages") or client.search_messages.return_value
    )
    client.conversations_history.side_effect = lambda **_: (
        seen.append("conversations.history")
        or client.conversations_history.return_value
    )
    with observe_discovery_progress(
        lambda event: seen.append(f"{event.step} {event.done}")
    ):
        await discover(client, CHANNELS)
    assert seen == [
        "search 0",
        "search.messages",
        "search 1",
        "confirm 0",
        "conversations.history",
        "confirm 1",
    ]


async def test_a_file_listed_in_several_channels_has_its_share_messages_read_once():
    client = discovery_client([])
    client.conversations_history.return_value = history_response(
        [history_row("1.0", files=[{"id": "F2"}])]
    )

    def files_list(*, channel, **kwargs):
        if channel is None:
            many = [file_row(f"F{n}", ("C999",)) for n in range(100)]
            return file_page(many, total=300, pages=3)
        # Shared in both selected channels and beyond: listed for each.
        return file_page([file_row("F2", ("C123", "C456", "C999"))])

    client.files_list.side_effect = files_list
    plan = await FileCleanup(SlackProvider(client)).discover(["C123", "C456"])
    assert [(s.file.id, s.message.channel_id) for s in plan.shares] == [
        ("F2", "C123"),
        ("F2", "C456"),
    ]
    # One read of each of its messages in the selected channels.
    assert client.conversations_history.await_count == 2
