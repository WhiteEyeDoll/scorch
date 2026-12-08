import random
from datetime import date
from decimal import Decimal

import pytest
from slack_sdk.web.async_slack_response import AsyncSlackResponse

from scorch.errors import ProviderError
from scorch.providers.events import observe_discovery_notes
from scorch.providers.models import NO_HINTS, DateHints
from scorch.providers.slack.message_discovery import ARCHIVED_EDITS, discover_messages
from scorch.providers.slack.times import widened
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


def test_hints_that_cannot_be_widened_are_omitted():
    assert widened(DateHints(before=date.max)) == NO_HINTS
    assert widened(DateHints(after=date.min)) == NO_HINTS
    assert widened(DateHints(before=date(2024, 1, 10), after=date(2024, 1, 5))) == (
        DateHints(before=date(2024, 1, 11), after=date(2024, 1, 3))
    )


@pytest.mark.parametrize("before", [None, date(2025, 1, 1)])
async def test_lower_hint_narrows_the_search_subject_to_the_same_cap(before):
    client = discovery_client()

    async def search(*, query, **kwargs):
        if "after:2023-11-12" in query:
            return search_response([search_hit()])
        return search_response([], total=10000, pages=100, count=100)

    client.search_messages.side_effect = search
    with pytest.raises(ProviderError, match="search_result_limit"):
        await discover(client, hints=DateHints(before=before))
    client.conversations_history.assert_not_awaited()
    assert [
        item.id
        for item in await discover(
            client, hints=DateHints(before=before, after=date(2023, 11, 14))
        )
    ] == [FIRST]
    assert client.search_messages.await_count == 2
    client.conversations_history.assert_awaited_once()
    client.chat_delete.assert_not_awaited()
    client.chat_update.assert_not_awaited()


@pytest.mark.parametrize("before", [None, date(2025, 1, 1)])
async def test_lower_hint_does_not_bypass_cap_or_hydrate_partial_results(before):
    client = discovery_client()
    client.search_messages.return_value = search_response(
        [search_hit()], total=10000, pages=100, count=100
    )
    with pytest.raises(ProviderError, match="search_result_limit") as caught:
        await discover(client, hints=DateHints(before=before, after=date(2023, 11, 14)))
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
        lambda note: notes.append((note.kind, note.channel_id))
    ):
        found = await discover(client, wait=waits)
    assert [message.id for message in found] == [FIRST, SECOND]
    assert notes == [("search_retry", "C123")] * 2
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
    found = await discover_messages(client, "U123", [channel], hints=NO_HINTS)
    assert [(m.editable, m.not_editable_reason) for m in found] == [(editable, reason)]
    assert [message.can_edit for message in found] == [archived is not True]
    assert all(message.deletable for message in found)
