from datetime import UTC, date, datetime, timedelta, timezone

import pytest
from aiohttp import web

from scorch.providers.slack import session as slack_session
from scorch.providers.slack.message_discovery import discover_messages
from scorch.providers.slack.provider import SlackProvider
from tests.providers.slack.transport.support import server
from tests.support.items import excluding
from tests.support.slack import (
    CONVERSATION,
    FIRST,
    IDENTITY,
    SECOND,
    TOKEN_ONLY,
    auth_test_body,
    conversation_row,
    history_row,
    search_body,
    search_hit,
)
from tests.support.wire import RecordedWaits

CHANNEL_INFO = {"ok": True, "channel": conversation_row("C123")}


@pytest.mark.parametrize(
    ("before", "after", "query_dates"),
    [
        (None, None, ""),
        (date(2024, 1, 10), None, " before:2024-01-11"),
        (None, date(2024, 1, 2), " after:2023-12-31"),
        (
            date(2024, 1, 10),
            date(2024, 1, 2),
            " before:2024-01-11 after:2023-12-31",
        ),
        (None, date(2024, 3, 1), " after:2024-02-28"),
        (None, date.min, ""),
        (None, date(1, 1, 2), ""),
        (None, date(1, 1, 3), " after:0001-01-01"),
        (None, date(9999, 12, 30), " after:9999-12-28"),
        (date(2024, 1, 10), date.min, " before:2024-01-11"),
    ],
)
async def test_real_sdk_search_date_limits_preserve_resolved_scope(
    before, after, query_dates
):
    calls = []

    async def handler(request):
        if request.path == "/api/auth.test":
            return web.json_response(auth_test_body())
        assert request.method == "GET"
        calls.append((request.path, dict(request.query)))
        if request.path == "/api/conversations.info":
            return web.json_response(CHANNEL_INFO)
        assert request.path == "/api/search.messages"
        return web.json_response(search_body([], pages=0))

    async with (
        server(handler) as base_url,
        slack_session.open_client(TOKEN_ONLY) as client,
    ):
        client.base_url = base_url
        provider = SlackProvider(client)
        channel = (await provider.resolve_channels(["C123"]))[0]
        found = await provider.list_messages(
            IDENTITY, [channel], bounds=excluding(before=before, after=after)
        )
        assert found == []
    assert calls == [
        ("/api/conversations.info", {"channel": "C123"}),
        (
            "/api/search.messages",
            {
                "query": f"from:<@U123> in:<#C123>{query_dates}",
                "sort": "timestamp",
                "sort_dir": "asc",
                "count": "100",
                "page": "1",
            },
        ),
    ]


@pytest.mark.parametrize("offset_hours", [-12, 0, 14])
async def test_lower_limit_is_a_superset_even_if_slack_excludes_the_named_local_day(
    offset_hours,
):
    lower = date(2024, 1, 2)
    just_after = "1704153600.000001"
    local_day = (
        datetime(2024, 1, 2, 0, 0, 0, 1, tzinfo=UTC)
        .astimezone(timezone(timedelta(hours=offset_hours)))
        .date()
    )
    calls = []

    async def handler(request):
        calls.append(request.path)
        if request.path == "/api/search.messages":
            query = request.query["query"]
            search_day = date.fromisoformat(query.split("after:", 1)[1])
            # Model the stricter date interpretation, not a claimed Slack wire
            # guarantee: exclude the entire named date in the user's timezone.
            matches = [search_hit(just_after)] if local_day > search_day else []
            return web.json_response(search_body(matches))
        assert request.path == "/api/conversations.history"
        return web.json_response({"ok": True, "messages": [history_row(just_after)]})

    async with (
        server(handler) as base_url,
        slack_session.open_client(TOKEN_ONLY) as client,
    ):
        client.base_url = base_url
        found = await discover_messages(
            client,
            "U123",
            [CONVERSATION],
            bounds=excluding(after=lower),
        )
    assert [item.id for item in found] == [just_after]
    assert found[0].created_at == datetime(2024, 1, 2, 0, 0, 0, 1, tzinfo=UTC)
    assert calls == ["/api/search.messages", "/api/conversations.history"]


async def test_real_sdk_restarts_an_inconsistent_search_from_page_one():
    """Stale totals right after deletions settle; every attempt starts at page 1."""
    pages = []

    async def handler(request):
        if request.path == "/api/auth.test":
            return web.json_response(auth_test_body())
        if request.path == "/api/conversations.info":
            return web.json_response(CHANNEL_INFO)
        if request.path == "/api/conversations.history":
            return web.json_response(
                {"ok": True, "messages": [history_row(FIRST), history_row(SECOND)]}
            )
        assert request.path == "/api/search.messages"
        pages.append(int(request.query["page"]))
        # The first two attempts still count a deleted message in the total.
        total = 3 if len(pages) <= 2 else 2
        body = search_body(
            [search_hit(FIRST), search_hit(SECOND)], total=total, count=100
        )
        body["messages"]["pagination"] = {
            "total_count": total,
            "page": 1,
            "per_page": 100,
            "page_count": 1,
            "first": 1,
            "last": 2,
        }
        return web.json_response(body)

    async with (
        server(handler) as base_url,
        slack_session.open_client(TOKEN_ONLY) as client,
    ):
        client.base_url = base_url
        waits = RecordedWaits()
        provider = SlackProvider(client, wait=waits)
        channel = (await provider.resolve_channels(["C123"]))[0]
        found = await provider.list_messages(IDENTITY, [channel])
    assert [message.id for message in found] == [FIRST, SECOND]
    assert pages == [1, 1, 1]
    assert waits.delays == [10, 10]
