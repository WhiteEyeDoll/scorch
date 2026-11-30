"""POST mutations/OAuth must not replay; read-only GETs retain aiohttp's retry."""

import asyncio

import aiohttp
import pytest
from aiohttp import web
from slack_sdk.errors import SlackApiError

from scorch.errors import ProviderError
from scorch.providers.events import observe_rate_limits
from scorch.providers.slack import session as slack_session
from tests.providers.slack.transport.support import BODY, CLIENT_TIMEOUT, server
from tests.support.secrets import AUTHORIZATION_CODE, REFRESH_TOKEN
from tests.support.slack import RecordedWaits


@pytest.fixture
def rate_limit_events():
    events = []
    with observe_rate_limits(lambda wait: events.append(wait.seconds)):
        yield events


@pytest.mark.parametrize(
    "method", ["chat.postMessage", "chat.delete", "oauth.v2.access"]
)
@pytest.mark.parametrize("failure", ["disconnect", "timeout", "http", "json", "api"])
@pytest.mark.parametrize("retries", [False, True])
async def test_post_mutations_and_oauth_are_not_replayed_on_ambiguous_failure(
    *, method, failure, retries, rate_limit_events
):
    calls = []

    async def handler(request):
        calls.append(await request.read())
        if failure == "disconnect":
            assert request.transport is not None
            request.transport.close()
            return web.Response()
        if failure == "timeout":
            # Outlast the client's deadline, then finish once it has given up.
            # The transport offers no event for closing, so the handler polls.
            while request.transport is not None and not request.transport.is_closing():  # noqa: ASYNC110
                await asyncio.sleep(0.01)
            return web.Response()
        if failure == "http":
            return web.json_response({"ok": False, "error": "server_error"}, status=503)
        if failure == "json":
            return web.Response(text=BODY, content_type="application/json")
        return web.json_response({"ok": False, "error": "invalid_auth"})

    async with server(handler) as base_url:
        async with slack_session.open_client(
            timeout=CLIENT_TIMEOUT, retries=retries
        ) as client:
            client.base_url = base_url
            with pytest.raises((aiohttp.ClientError, TimeoutError, SlackApiError)):
                await client.api_call(
                    method,
                    http_verb="POST",
                    data={"code": AUTHORIZATION_CODE, "refresh_token": REFRESH_TOKEN},
                )
            assert len(calls) == 1
        assert client.session is not None
        assert client.session.closed
    assert rate_limit_events == []


async def test_read_only_get_retains_aiohttp_stale_connection_retry():
    calls = []

    async def handler(request):
        calls.append(request.method)
        if len(calls) == 1:
            assert request.transport is not None
            request.transport.close()
            return web.Response()
        return web.json_response({"ok": True})

    async with (
        server(handler) as base_url,
        slack_session.open_client(retries=False) as client,
    ):
        client.base_url = base_url
        response = await client.api_call("auth.test", http_verb="GET")
        assert response["ok"] is True
    assert calls == ["GET", "GET"]


@pytest.mark.parametrize("raw", [False, True])
@pytest.mark.parametrize("deadline", ["0", "1", "60"])
async def test_only_explicit_429_retries_have_three_attempt_budget(
    *, monkeypatch, raw, deadline, rate_limit_events
):
    waits = RecordedWaits()
    calls = []

    async def handler(request):
        calls.append(await request.read())
        headers = {"Retry-After": deadline}
        if raw:
            return web.Response(status=429, text="limited", headers=headers)
        return web.json_response(
            {"ok": False, "error": "ratelimited"}, status=429, headers=headers
        )

    async with (
        server(handler) as base_url,
        slack_session.open_client(wait=waits) as client,
    ):
        client.base_url = base_url
        with pytest.raises(SlackApiError):
            await client.chat_delete(channel="C123", ts="1700000000.000001")
    assert len(calls) == 4
    assert waits.delays == [int(deadline)] * 3
    assert rate_limit_events == [int(deadline), None] * 3


@pytest.mark.parametrize(
    "deadline", [None, "", "-1", "nan", "inf", "1.5", "61", "600", "invalid", "0, 1"]
)
async def test_invalid_or_over_budget_deadline_never_retries_or_shortens(
    monkeypatch, deadline, rate_limit_events
):
    waits = RecordedWaits()
    calls = []

    async def handler(request):
        calls.append(request.path)
        headers = {} if deadline is None else {"Retry-After": deadline}
        return web.json_response({"ok": False}, status=429, headers=headers)

    async with (
        server(handler) as base_url,
        slack_session.open_client(wait=waits) as client,
    ):
        client.base_url = base_url
        with pytest.raises(SlackApiError):
            await client.auth_test()
    assert len(calls) == 1
    assert waits.delays == []
    assert rate_limit_events == []


@pytest.mark.parametrize("deadlines", [("0", "60"), ("600", "0")])
async def test_duplicate_retry_after_is_not_an_unambiguous_deadline(
    monkeypatch, deadlines, rate_limit_events
):
    waits = RecordedWaits()
    calls = []

    async def handler(request):
        calls.append(request.path)
        return web.json_response(
            {"ok": False},
            status=429,
            headers=[("Retry-After", value) for value in deadlines],
        )

    async with (
        server(handler) as base_url,
        slack_session.open_client(wait=waits) as client,
    ):
        client.base_url = base_url
        with pytest.raises(ProviderError, match="slack_ambiguous_retry_after"):
            await client.auth_test()
    assert len(calls) == 1
    assert waits.delays == []
    assert rate_limit_events == []


@pytest.mark.parametrize(
    ("status", "retries", "expected"), [(429, True, 2), (429, False, 1), (200, True, 1)]
)
async def test_429_recovers_but_one_use_or_non_429_ratelimit_does_not(
    *, monkeypatch, status, retries, expected, rate_limit_events
):
    waits = RecordedWaits()
    calls = []

    async def handler(request):
        calls.append(await request.post())
        if len(calls) == 1:
            return web.json_response(
                {"ok": False, "error": "ratelimited"},
                status=status,
                headers={"Retry-After": "0"},
            )
        assert "Authorization" not in request.headers
        assert "Cookie" not in request.headers
        return web.json_response({"ok": True})

    async with (
        server(handler) as base_url,
        slack_session.open_client(retries=retries, wait=waits) as client,
    ):
        client.base_url = base_url
        if expected == 2:
            await client.api_call(
                "oauth.v2.access", http_verb="POST", data={"code": AUTHORIZATION_CODE}
            )
        else:
            with pytest.raises(SlackApiError):
                await client.api_call(
                    "oauth.v2.access",
                    http_verb="POST",
                    data={"code": AUTHORIZATION_CODE},
                )
    assert len(calls) == expected
    assert waits.delays == ([0] if expected == 2 else [])
    assert rate_limit_events == ([0, None] if expected == 2 else [])
