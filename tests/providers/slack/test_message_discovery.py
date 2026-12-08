import random
from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from slack_sdk.web.async_slack_response import AsyncSlackResponse

from scorch.errors import ProviderError
from scorch.providers.events import observe_discovery_notes
from scorch.providers.models import ALL_DATES
from scorch.providers.slack.message_discovery import ARCHIVED_EDITS, discover_messages
from tests.support.items import excluding
from tests.support.secrets import assert_sanitized
from tests.support.slack import (
    CONVERSATION,
    FIRST,
    SECOND,
    THIRD,
    api_error,
    discover,
    discovery_client,
    history_response,
    history_row,
    sdk_response,
    search_hit,
    search_response,
)
from tests.support.wire import RecordedWaits


@pytest.fixture
def waits() -> RecordedWaits:
    return RecordedWaits()


def with_pagination(
    search: AsyncSlackResponse, pagination: object
) -> AsyncSlackResponse:
    assert isinstance(search.data, dict)
    search.data["messages"]["pagination"] = pagination
    return search


# Search's secondary pagination for one hit. ``with_pagination`` keeps the
# object it is given, so tests pass a copy, such as ``PAGINATION | changes``.
PAGINATION = {
    "total_count": 1,
    "page": 1,
    "page_count": 1,
    "per_page": 100,
    "first": 1,
    "last": 1,
}


@pytest.mark.parametrize("count", [2, None])
async def test_consistent_secondary_pagination_includes_a_partial_last_page(count):
    client = discovery_client([search_hit(), search_hit(SECOND), search_hit(THIRD)])
    first = PAGINATION | {"total_count": 3, "page_count": 2, "per_page": 2, "last": 2}
    client.search_messages.side_effect = [
        with_pagination(
            search_response(
                [search_hit(), search_hit(SECOND)], total=3, pages=2, count=count
            ),
            first,
        ),
        with_pagination(
            search_response([search_hit(THIRD)], total=3, page=2, pages=2, count=count),
            first | {"page": 2, "first": 3, "last": 3},
        ),
    ]
    assert [item.id for item in await discover(client)] == [FIRST, SECOND, THIRD]
    assert client.search_messages.await_count == 2
    client.chat_delete.assert_not_awaited()
    client.chat_update.assert_not_awaited()


@pytest.mark.parametrize(("pages", "first", "last"), [(0, 1, 0), (1, 1, 0), (0, 0, 0)])
async def test_empty_secondary_pagination_does_not_assume_a_nonempty_index_range(
    pages, first, last
):
    client = discovery_client([])
    client.search_messages.return_value = with_pagination(
        search_response([], pages=pages, count=100),
        {
            "total_count": 0,
            "page": 1,
            "page_count": pages,
            "per_page": 100,
            "first": first,
            "last": last,
        },
    )
    assert await discover(client) == []
    client.conversations_history.assert_not_awaited()
    client.conversations_replies.assert_not_awaited()


async def test_secondary_pagination_does_not_require_unsupplied_fields():
    client = discovery_client()
    client.search_messages.return_value = with_pagination(
        search_response([search_hit()], count=100), {"total_count": 1}
    )
    assert [item.id for item in await discover(client)] == [FIRST]


@pytest.mark.parametrize(
    "pagination",
    [
        None,
        [],
        "private pagination",
        True,
        PAGINATION | {"total_count": True},
        PAGINATION | {"page": "1"},
        PAGINATION | {"page_count": -1},
        PAGINATION | {"per_page": False},
        PAGINATION | {"per_page": 0},
        PAGINATION | {"per_page": 101},
        PAGINATION | {"first": None},
        PAGINATION | {"last": 1.0},
        PAGINATION | {"total_count": 2},
        PAGINATION | {"page": 2},
        PAGINATION | {"page_count": 2},
        PAGINATION | {"per_page": 50},
        PAGINATION | {"first": 2},
        PAGINATION | {"last": 2},
    ],
)
async def test_malformed_or_inconsistent_secondary_pagination_stops_before_metadata(
    pagination,
):
    client = discovery_client()
    client.search_messages.return_value = with_pagination(
        search_response([search_hit()], count=100), pagination
    )
    with pytest.raises(ProviderError, match="invalid_pagination") as caught:
        await discover(client)
    assert caught.value.outcome != "refused"
    assert caught.value.fallback != "redact"
    assert_sanitized(caught.value)
    assert "private pagination" not in str(caught.value)
    client.conversations_history.assert_not_awaited()
    client.conversations_replies.assert_not_awaited()
    client.chat_delete.assert_not_awaited()
    client.chat_update.assert_not_awaited()


@pytest.mark.parametrize(
    "changes",
    [{"total_count": 10000}, {"total_count": 10001}, {"page_count": 101}],
)
async def test_secondary_search_cap_cannot_be_hidden_by_smaller_primary_totals(
    changes,
):
    client = discovery_client()
    client.search_messages.return_value = with_pagination(
        search_response([search_hit()], count=100), PAGINATION | changes
    )
    with pytest.raises(ProviderError, match="search_result_limit") as caught:
        await discover(client)
    assert caught.value.outcome != "refused"
    assert caught.value.fallback != "redact"
    client.conversations_history.assert_not_awaited()
    client.chat_delete.assert_not_awaited()
    client.chat_update.assert_not_awaited()


@pytest.mark.parametrize(("count", "per_page"), [(True, 1), (100.0, 100)])
async def test_secondary_capacity_cannot_normalize_malformed_primary_count(
    count, per_page
):
    client = discovery_client()
    client.search_messages.return_value = with_pagination(
        search_response([search_hit()], count=count),
        PAGINATION | {"per_page": per_page},
    )
    with pytest.raises(ProviderError, match="invalid_pagination") as caught:
        await discover(client)
    assert caught.value.outcome != "refused"
    assert caught.value.fallback != "redact"
    assert_sanitized(caught.value)
    # Inconsistent pagination is retried from page 1 before it stops the run.
    assert client.search_messages.await_count == 4
    client.conversations_history.assert_not_awaited()
    client.conversations_replies.assert_not_awaited()
    client.chat_delete.assert_not_awaited()
    client.chat_update.assert_not_awaited()


async def test_secondary_per_page_checks_page_count_when_primary_count_is_absent():
    client = discovery_client()
    client.search_messages.return_value = with_pagination(
        search_response([search_hit()], total=2, pages=2), {"per_page": 100}
    )
    with pytest.raises(ProviderError, match="invalid_pagination"):
        await discover(client)
    assert client.search_messages.await_count == 4
    client.conversations_history.assert_not_awaited()


@pytest.mark.parametrize(
    ("total", "pages", "count"),
    [
        (10000, 100, 100),
        (10001, 101, 100),
        (1, 101, None),
        (True, 1, None),
        (-1, 1, None),
        (1, True, None),
        (1, 0, None),
        (0, 2, None),
        (2, 1, 1),
        (1, 1, 0),
        (1, 1, True),
        (1, 1, 101),
    ],
)
async def test_invalid_or_truncated_pagination_cannot_make_a_plan(total, pages, count):
    client = discovery_client()
    client.search_messages.return_value = search_response(
        [search_hit()], total=total, pages=pages, count=count
    )
    with pytest.raises(ProviderError) as caught:
        await discover(client)
    assert caught.value.outcome != "refused"
    client.conversations_history.assert_not_awaited()


@pytest.mark.parametrize(
    "data",
    [
        {"ok": True},
        {"ok": True, "messages": []},
        {"ok": True, "messages": {"matches": [], "total": 0}},
        {"ok": True, "messages": {"matches": [], "total": 1, "paging": {"pages": 1}}},
        {
            "ok": True,
            "messages": {"matches": [search_hit()], "total": 2, "paging": {"pages": 1}},
        },
        {
            "ok": True,
            "messages": {
                "matches": [search_hit()],
                "total": 1,
                "paging": {"pages": 1, "page": 2},
            },
        },
        {
            "ok": True,
            "messages": {
                "matches": [search_hit()],
                "total": 1,
                "paging": {"pages": 1, "total": 2},
            },
        },
        {
            "ok": True,
            "messages": {"matches": [None], "total": 1, "paging": {"pages": 1}},
        },
        {
            "ok": True,
            "messages": {
                "matches": [search_hit(ts=1.1)],
                "total": 1,
                "paging": {"pages": 1},
            },
        },
    ],
)
async def test_malformed_search_metadata_is_sanitized(data):
    client = discovery_client()
    client.search_messages.return_value = sdk_response(data)
    with pytest.raises(ProviderError) as caught:
        await discover(client)
    assert_sanitized(caught.value)


@pytest.mark.parametrize(
    ("second", "code"),
    [
        (
            search_response([search_hit()], total=2, page=2, pages=2, count=1),
            "repeated_message",
        ),
        (
            search_response([search_hit(SECOND)], total=3, page=2, pages=3, count=1),
            "listing_changed",
        ),
        (search_response([], total=2, page=2, pages=2, count=1), "incomplete_listing"),
        (
            search_response([search_hit(SECOND)], total=2, page=2, pages=2),
            "listing_changed",
        ),
        (
            with_pagination(
                search_response(
                    [search_hit(SECOND)], total=2, page=2, pages=2, count=1
                ),
                {"total_count": 3},
            ),
            "invalid_pagination",
        ),
    ],
)
async def test_overlap_changed_totals_or_missing_page_stop(second, code, waits):
    client = discovery_client()
    client.search_messages.side_effect = [
        search_response([search_hit()], total=2, pages=2, count=1),
        second,
    ] * 4
    with pytest.raises(ProviderError, match=code):
        await discover(client, wait=waits)
    # Only inconsistency between pages is retried; a repeated record is final.
    retried = code != "repeated_message"
    assert client.search_messages.await_count == (8 if retried else 2)
    assert waits.delays == ([10, 10, 20] if retried else [])
    client.conversations_history.assert_not_awaited()


async def test_search_cannot_silently_discard_cursor_metadata():
    client = discovery_client()
    data = search_response([search_hit()]).data
    assert isinstance(data, dict)
    data["response_metadata"] = {"next_cursor": "ignored"}
    client.search_messages.return_value = sdk_response(data)
    with pytest.raises(ProviderError, match="invalid_pagination"):
        await discover(client)


async def test_search_hits_are_checked_only_for_what_discovery_reads():
    # Eligibility comes from history; a hit's other fields are not evidence.
    client = discovery_client(
        [search_hit(hidden="false", subtype=1, text=None)], records=[history_row()]
    )
    assert [message.id for message in await discover(client)] == [FIRST]


async def test_other_authors_channels_and_authorless_events_are_not_hydrated():
    client = discovery_client(
        [
            search_hit(user="U999"),
            search_hit(SECOND, channel="C999"),
            search_hit("1700000000.000003", user=""),
        ]
    )
    assert (await discover(client)) == []
    client.conversations_history.assert_not_awaited()
    client.conversations_replies.assert_not_awaited()


@pytest.mark.parametrize("before", [None, date(2025, 1, 1)])
async def test_lower_limit_narrows_the_search_subject_to_the_same_cap(before):
    client = discovery_client()

    async def search(*, query, **kwargs):
        if "after:2023-11-12" in query:
            return search_response([search_hit()])
        return search_response([], total=10000, pages=100, count=100)

    client.search_messages.side_effect = search
    with pytest.raises(ProviderError, match="search_result_limit"):
        await discover(client, bounds=excluding(before=before))
    client.conversations_history.assert_not_awaited()
    assert [
        item.id
        for item in await discover(
            client, bounds=excluding(before=before, after=date(2023, 11, 14))
        )
    ] == [FIRST]
    assert client.search_messages.await_count == 2
    client.conversations_history.assert_awaited_once()
    client.chat_delete.assert_not_awaited()
    client.chat_update.assert_not_awaited()


@pytest.mark.parametrize("before", [None, date(2025, 1, 1)])
async def test_lower_limit_does_not_bypass_cap_or_hydrate_partial_results(before):
    client = discovery_client()
    client.search_messages.return_value = search_response(
        [search_hit()], total=10000, pages=100, count=100
    )
    with pytest.raises(ProviderError, match="search_result_limit") as caught:
        await discover(
            client, bounds=excluding(before=before, after=date(2023, 11, 14))
        )
    assert caught.value.outcome != "refused"
    assert caught.value.fallback != "redact"
    assert "after:2023-11-12" in client.search_messages.await_args.kwargs["query"]
    client.conversations_history.assert_not_awaited()
    client.conversations_replies.assert_not_awaited()
    client.chat_delete.assert_not_awaited()
    client.chat_update.assert_not_awaited()


async def test_exact_decimal_bounds_not_float_or_lexicographic():
    client = discovery_client(
        [search_hit("10.000002"), search_hit("9.999999"), search_hit("10.000001")]
    )
    assert [item.id for item in (await discover(client))] == [
        "10.000002",
        "9.999999",
        "10.000001",
    ]
    kwargs = client.conversations_history.await_args.kwargs
    assert kwargs["oldest"] == "9.999999"
    assert kwargs["latest"] == "10.000002"


def _stale_total_page():
    # One visible match while the stale total still counts a deleted message.
    return search_response([search_hit()], total=2, count=100)


def _stale_secondary_page():
    return with_pagination(
        search_response([search_hit(), search_hit(SECOND)], count=100),
        {
            "total_count": 3,
            "page": 1,
            "page_count": 1,
            "per_page": 100,
            "first": 1,
            "last": 2,
        },
    )


def _changed_between_pages():
    return [
        search_response([search_hit()], total=2, pages=2, count=1),
        search_response([search_hit(SECOND)], total=3, page=2, pages=3, count=1),
    ]


@pytest.mark.parametrize(
    "stale_attempt",
    [
        [_stale_total_page()],
        [_stale_secondary_page()],
        _changed_between_pages(),
    ],
    ids=["incomplete_listing", "invalid_pagination", "listing_changed"],
)
async def test_inconsistent_search_is_restarted_until_it_settles(stale_attempt, waits):
    client = discovery_client([search_hit(), search_hit(SECOND)])
    settled = [
        search_response([search_hit()], total=2, pages=2, count=1),
        search_response([search_hit(SECOND)], total=2, page=2, pages=2, count=1),
    ]
    client.search_messages.side_effect = [*stale_attempt, *stale_attempt, *settled]
    notes = []
    with observe_discovery_notes(
        lambda note: notes.append((note.kind, note.channel_id, note.channel_name))
    ):
        found = await discover(client, wait=waits)
    assert [message.id for message in found] == [FIRST, SECOND]
    assert notes == [("search_retry", "C123", "general")] * 2
    assert waits.delays == [10, 10]
    pages = [call.kwargs["page"] for call in client.search_messages.await_args_list]
    assert pages == [*range(1, len(stale_attempt) + 1)] * 2 + [1, 2]
    # Metadata reads happen once, for the settled candidate set only.
    assert client.conversations_history.await_count == 1


async def test_persistently_inconsistent_search_stops_with_a_retry_hint(
    waits,
):
    client = discovery_client()
    client.search_messages.return_value = _stale_total_page()
    notes = []
    with (
        observe_discovery_notes(lambda note: notes.append(note.kind)),
        pytest.raises(ProviderError, match="incomplete_listing") as caught,
    ):
        await discover(client, wait=waits)
    assert client.search_messages.await_count == 4
    assert waits.delays == [10, 10, 20]
    assert notes == ["search_retry"] * 3
    # Only search's inconsistency names the index lag.
    assert "search" in str(caught.value)
    assert caught.value.outcome != "refused"
    assert caught.value.fallback != "redact"
    assert_sanitized(caught.value)
    client.conversations_history.assert_not_awaited()
    client.conversations_replies.assert_not_awaited()


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (
            search_response([search_hit()], total=10000, pages=100, count=100),
            "search_result_limit",
        ),
        (api_error("no_query"), "no_query"),
        (api_error("not_allowed_token_type"), "not_allowed_token_type"),
        (api_error("internal_error", status=500), "http_error"),
    ],
)
async def test_search_failures_outside_the_inconsistency_set_are_not_retried(
    failure, code, waits
):
    client = discovery_client()
    if isinstance(failure, Exception):
        client.search_messages.side_effect = failure
    else:
        client.search_messages.return_value = failure
    notes = []
    with (
        observe_discovery_notes(lambda note: notes.append(note.kind)),
        pytest.raises(ProviderError, match=code) as caught,
    ):
        await discover(client, wait=waits)
    assert client.search_messages.await_count == 1
    assert waits.delays == []
    assert notes == []
    assert caught.value.outcome != "refused"
    assert_sanitized(caught.value)
    client.conversations_history.assert_not_awaited()


DAY = 86400


def _ts(seconds: int) -> str:
    return f"{seconds}.000001"


def _filler(start: int, count: int, step: int = 1) -> list[dict]:
    """Other people's messages, one every ``step`` seconds from ``start``."""
    return [
        {"type": "message", "ts": _ts(start + index * step), "user": "U999"}
        for index in range(count)
    ]


def _channel_history(client, rows):
    """History over a channel's messages: newest first, 100 rows per page."""
    ordered = sorted(rows, key=lambda row: Decimal(row["ts"]), reverse=True)

    async def history(*, channel, oldest, latest, inclusive, limit, cursor):
        assert inclusive is True
        window = [
            row
            for row in ordered
            if Decimal(oldest) <= Decimal(row["ts"]) <= Decimal(latest)
        ]
        start = int(cursor or 0)
        if start + limit >= len(window):
            return history_response(window[start:])
        return history_response(
            window[start : start + limit],
            response_metadata={"next_cursor": str(start + limit)},
        )

    client.conversations_history.side_effect = history


def _reads(client) -> list[tuple[str, str]]:
    return [
        (call.kwargs["oldest"], call.kwargs["latest"])
        for call in client.conversations_history.await_args_list
    ]


async def test_hits_in_a_quiet_channel_share_one_span_read():
    # Twenty hits two days apart among 200 messages: twenty clusters, but one
    # span read across all of them takes two pages.
    hits = [_ts(1700000000 + index * 2 * DAY) for index in range(20)]
    rows = [history_row(hit) for hit in hits]
    for index in range(20):
        rows += _filler(1700000000 + index * 2 * DAY + 1, 9, step=3600)
    client = discovery_client([search_hit(hit) for hit in hits])
    _channel_history(client, rows)
    found = await discover(client)
    assert sorted(message.id for message in found) == hits
    assert _reads(client) == [(hits[0], hits[-1])] * 2
    client.conversations_replies.assert_not_awaited()


async def test_a_busy_channel_falls_back_to_clusters_and_exact_reads():
    # Hits years apart, separated by thousands of other messages: the span
    # is given up once it is on course to take more than one page per hit. A
    # cluster of two hits a minute apart shares one read; the isolated old hit
    # is read exactly.
    old, middle, beside, recent = (
        _ts(1500000000),
        _ts(1600000000),
        _ts(1600000060),
        _ts(1700000000),
    )
    rows = [
        history_row(old),
        history_row(middle),
        history_row(beside),
        history_row(recent),
    ]
    rows += _filler(1500000001, 1000, step=60)
    rows += _filler(1600000001, 50)
    rows += _filler(1600000061, 1000, step=60)
    client = discovery_client(
        [search_hit(old), search_hit(middle), search_hit(beside), search_hit(recent)]
    )
    _channel_history(client, rows)
    found = await discover(client)
    assert sorted(message.id for message in found) == [old, middle, beside, recent]
    assert _reads(client) == [
        *[(old, recent)] * 2,
        (middle, beside),
        (old, old),
    ]
    client.conversations_replies.assert_not_awaited()


async def test_hits_years_apart_are_read_exactly_after_the_span_gives_up():
    old, middle, recent = _ts(1500000000), _ts(1600000000), _ts(1700000000)
    rows = [history_row(old), history_row(middle), history_row(recent)]
    rows += _filler(1500000001, 500, step=60) + _filler(1600000001, 500, step=60)
    client = discovery_client([search_hit(old), search_hit(middle), search_hit(recent)])
    _channel_history(client, rows)
    found = await discover(client)
    assert sorted(message.id for message in found) == [old, middle, recent]
    assert _reads(client) == [*[(old, recent)] * 2, (old, old), (middle, middle)]


async def test_worst_case_reads_stay_within_three_pages_per_hit():
    # Every strategy runs out: the span finds only the newest hit before it
    # is given up, and the dense cluster spends its pages before its hits are
    # read exactly.
    first, second = _ts(1500000000), _ts(1500000600)
    third, fourth = _ts(1600000000), _ts(1600000600)
    hits = [first, second, third, fourth]
    rows = [history_row(hit) for hit in hits]
    rows += _filler(1500000001, 300) + _filler(1500000601, 1000, step=60)
    rows += _filler(1600000001, 450)
    client = discovery_client([search_hit(hit) for hit in hits])
    _channel_history(client, rows)
    found = await discover(client)
    assert sorted(message.id for message in found) == hits
    assert _reads(client) == [
        (first, fourth),
        *[(first, second)] * 2,
        (first, first),
        (third, third),
    ]
    assert len(_reads(client)) <= 3 * len(hits)


@pytest.mark.parametrize("seed", range(30))
async def test_history_reads_stay_within_three_pages_per_hit(seed):
    # Quiet to busy channels, with hits both isolated and within a day.
    generator = random.Random(seed)  # noqa: S311 - Seeded test data, not a secret.
    density = generator.choice((2, 20, 400))
    moments = generator.sample(range(1500000000, 1500000000 + 40 * DAY, 1000), 30)
    hits = [_ts(moment) for moment in generator.sample(moments, 10)]
    rows = [history_row(hit) for hit in hits]
    for moment in moments:
        if _ts(moment) not in hits:
            rows += _filler(moment + 1, generator.randint(0, density))
    client = discovery_client([search_hit(hit) for hit in hits])
    _channel_history(client, rows)
    found = await discover(client)
    assert sorted(message.id for message in found) == sorted(hits, key=Decimal)
    assert client.conversations_history.await_count <= 3 * len(hits)


async def test_close_hits_share_one_read_that_gives_up_early_on_a_dense_span():
    # Two hits an hour apart, separated by pages of other people's messages:
    # the first page shows the span would take more than a page per hit, so
    # the read stops there and the rest is read exactly.
    first, second = _ts(1700000000), _ts(1700003600)
    client = discovery_client([search_hit(first), search_hit(second)])
    rows = [history_row(first), history_row(second), *_filler(1700000001, 300, step=10)]
    _channel_history(client, rows)
    found = await discover(client)
    assert sorted(message.id for message in found) == [first, second]
    assert _reads(client) == [(first, second), (first, first)]


@pytest.mark.parametrize(
    ("archived", "editable", "reason"),
    [(True, False, ARCHIVED_EDITS), (False, None, None), (None, None, None)],
)
async def test_messages_in_archived_channels_are_marked_not_editable(
    archived, editable, reason
):
    # Slack refuses edits in archived channels (is_inactive). Elsewhere, an
    # unknown state included, a message may be edited when it may be deleted.
    client = discovery_client([search_hit()])
    channel = CONVERSATION.model_copy(update={"archived": archived})
    found = await discover_messages(client, "U123", [channel], bounds=ALL_DATES)
    assert [(m.editable, m.not_editable_reason) for m in found] == [(editable, reason)]
    assert [message.can_edit for message in found] == [archived is not True]
    assert all(message.deletable for message in found)


# A thread started by someone else, whose replies follow it a second apart.
PARENT = _ts(1700000000)


def _reply(number: int) -> str:
    return _ts(1700000000 + number)


def _parent(replies: int, **summary) -> dict:
    """The thread's first message as history lists it, summarizing its
    ``replies``: by default the user and one other person replied."""
    return history_row(
        PARENT,
        user="U999",
        thread_ts=PARENT,
        reply_count=replies,
        latest_reply=_reply(replies),
        **({"reply_users": ["U999", "U123"], "reply_users_count": 2} | summary),
    )


def _thread_client(own: list[int], replies: int, *, parent: dict) -> AsyncMock:
    """A channel holding the user's top-level message, then ``parent``'s
    thread with ``replies`` replies, ``own`` of them the user's, all found
    by search. Replies come oldest first, ``limit`` to a page after the
    parent, which every page repeats; a reply's own ``ts`` reads its thread,
    as the parent's does, and any other answers ``thread_not_found``."""
    earlier = _ts(1690000000)
    thread = [
        history_row(_reply(number), user="U123" if number in own else "U999")
        for number in range(1, replies + 1)
    ]
    client = discovery_client(
        [search_hit(earlier), *(search_hit(_reply(number)) for number in own)]
    )
    _channel_history(client, [history_row(earlier), parent])

    async def replies_read(*, channel, ts, oldest, latest, inclusive, limit, cursor):
        assert (channel, inclusive) == ("C123", True)
        if ts != PARENT and ts not in {row["ts"] for row in thread}:
            raise api_error("thread_not_found")
        window = [
            row
            for row in thread
            if Decimal(oldest) <= Decimal(row["ts"]) <= Decimal(latest)
        ]
        start = int(cursor or 0)
        page = [parent, *window[start : start + limit]]
        if start + limit >= len(window):
            return history_response(page)
        return history_response(
            page, response_metadata={"next_cursor": str(start + limit)}
        )

    client.conversations_replies.side_effect = replies_read
    return client


def _thread_reads(client) -> list[tuple[str, str, str]]:
    return [
        (call.kwargs["ts"], call.kwargs["oldest"], call.kwargs["latest"])
        for call in client.conversations_replies.await_args_list
    ]


@pytest.mark.parametrize(
    "summary",
    [
        {},
        # Slack's list of repliers need not name everyone: one shorter than
        # its count may leave the user out.
        {"reply_users": ["U999"], "reply_users_count": 7},
        {"reply_users": ["U999", "U123"], "reply_users_count": "two"},
    ],
)
async def test_a_thread_holding_many_candidates_is_read_once(summary):
    own = list(range(2, 42, 2))
    client = _thread_client(own, 60, parent=_parent(60, **summary))
    found = await discover(client)
    assert sorted(message.id for message in found) == sorted(
        [_ts(1690000000), *map(_reply, own)], key=Decimal
    )
    assert _thread_reads(client) == [(PARENT, _reply(own[0]), _reply(own[-1]))]


@pytest.mark.parametrize(
    "summary",
    [
        # Every replier is named, and the user is not among them.
        {"reply_users": ["U999"], "reply_users_count": 1},
        # Summaries a read cannot use, on someone else's message, state
        # nothing and stop nothing.
        {"latest_reply": 1700000060},
        {"reply_count": "60"},
        {"thread_ts": None},
    ],
)
async def test_candidates_outside_any_thread_that_may_hold_them_are_read_exactly(
    summary,
):
    own = [5, 10, 15]
    client = _thread_client(own, 60, parent=_parent(60) | summary)
    found = await discover(client)
    assert len(found) == 1 + len(own)
    assert _thread_reads(client) == [(_reply(n), _reply(n), _reply(n)) for n in own]


async def test_a_single_candidate_in_a_thread_keeps_its_exact_read():
    client = _thread_client([7], 60, parent=_parent(60))
    assert len(await discover(client)) == 2
    assert _thread_reads(client) == [(_reply(7), _reply(7), _reply(7))]


async def test_a_thread_read_out_of_pages_leaves_the_rest_to_exact_reads():
    # Two candidates 450 replies apart: the thread read may take two pages,
    # one per candidate, and finds only the first.
    client = _thread_client([1, 451], 500, parent=_parent(500))
    found = await discover(client)
    assert len(found) == 3
    assert _thread_reads(client) == [
        *[(PARENT, _reply(1), _reply(451))] * 2,
        (_reply(451), _reply(451), _reply(451)),
    ]


async def test_a_candidate_gone_from_a_read_thread_is_still_stale():
    client = _thread_client([3, 6, 9], 60, parent=_parent(60))
    # The reply at 6 was deleted after search listed it.
    rows = client.conversations_replies.side_effect
    deleted = _reply(6)

    async def without_deleted(**request):
        answer = await rows(**request)
        answer.data["messages"] = [
            row for row in answer.data["messages"] if row["ts"] != deleted
        ]
        if request["ts"] == deleted:
            raise api_error("thread_not_found")
        return answer

    client.conversations_replies.side_effect = without_deleted
    notes = []
    with observe_discovery_notes(lambda note: notes.append(note.kind)):
        found = await discover(client)
    assert deleted not in {message.id for message in found}
    assert len(found) == 3
    assert notes == ["stale_candidate"]
    assert _thread_reads(client) == [
        (PARENT, _reply(3), _reply(9)),
        (deleted, deleted, deleted),
    ]


async def test_a_thread_deleted_after_history_listed_it_falls_back_to_exact_reads():
    client = _thread_client([3, 6], 60, parent=_parent(60))
    rows = client.conversations_replies.side_effect

    async def parent_gone(**request):
        if request["ts"] == PARENT:
            raise api_error("thread_not_found")
        return await rows(**request)

    client.conversations_replies.side_effect = parent_gone
    assert len(await discover(client)) == 3
    assert [read[0] for read in _thread_reads(client)] == [
        PARENT,
        _reply(3),
        _reply(6),
    ]


async def test_a_candidate_is_looked_for_in_one_thread_at_most():
    # An earlier thread whose replies span the same time may hold them too;
    # once it is read without them, they are read exactly, never in a
    # second thread, so the thread reads stay within a page per candidate.
    own = [3, 6]
    earlier = history_row(
        _ts(1699999990),
        user="U999",
        thread_ts=_ts(1699999990),
        reply_count=9,
        latest_reply=_reply(60),
    )
    client = _thread_client(own, 60, parent=_parent(60))
    _channel_history(client, [history_row(_ts(1690000000)), earlier, _parent(60)])
    rows = client.conversations_replies.side_effect

    async def replies(**request):
        if request["ts"] == earlier["ts"]:
            return history_response([earlier])
        return await rows(**request)

    client.conversations_replies.side_effect = replies
    assert len(await discover(client)) == 3
    assert [read[0] for read in _thread_reads(client)] == [
        earlier["ts"],
        *map(_reply, own),
    ]
