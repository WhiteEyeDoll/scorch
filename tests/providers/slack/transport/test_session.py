import asyncio
import inspect
from unittest.mock import Mock

import aiohttp
import pytest
from slack_sdk.http_retry.async_handler import AsyncRetryHandler
from slack_sdk.web.async_client import AsyncWebClient

from scorch.providers.slack import session as slack_session
from tests.support.secrets import COOKIE, TOKEN


def test_shared_api_context_construction_needs_no_running_loop(monkeypatch):
    with pytest.raises(RuntimeError, match="no running event loop"):
        asyncio.get_running_loop()
    create_session = Mock(side_effect=AssertionError("Session created before entry"))
    monkeypatch.setattr(slack_session.aiohttp, "ClientSession", create_session)

    slack_session.open_client(TOKEN, cookie=COOKIE, timeout=7.125)

    create_session.assert_not_called()


async def test_shared_api_is_lazy_and_yields_raw_sdk_with_owned_session(monkeypatch):
    sessions = []
    real_session = aiohttp.ClientSession

    def create(**kwargs):
        session = real_session(**kwargs)
        sessions.append(session)
        return session

    monkeypatch.setattr(slack_session.aiohttp, "ClientSession", create)
    assert list(inspect.signature(slack_session.open_client).parameters) == [
        "token",
        "cookie",
        "timeout",
        "retries",
        "wait",
    ]
    context = slack_session.open_client(TOKEN, cookie=COOKIE, timeout=7.125)
    assert sessions == []  # The session is not created until context entry.

    async with context as client:
        assert type(client) is AsyncWebClient
        assert client.session is sessions[0]
        assert client.session is not None
        assert not client.session.closed
        assert client.session.timeout.total == 7.125
        assert isinstance(client.session.cookie_jar, aiohttp.DummyCookieJar)
        assert client.session.trust_env is False
        assert client.proxy is None
        assert len(client.retry_handlers) == 1
        assert isinstance(client.retry_handlers[0], AsyncRetryHandler)
        assert client.retry_handlers[0].max_retry_count == 3
    assert sessions[0].closed
    async with slack_session.open_client(retries=False) as client:
        assert client.token is None
        assert "Cookie" not in client.headers
        assert client.retry_handlers == []
    assert all(session.closed for session in sessions)


@pytest.mark.parametrize("failure", ["body", "cancel", "constructor"])
async def test_session_closes_on_body_exception_cancellation_or_failed_sdk_construction(
    monkeypatch, failure
):
    sessions = []
    real_session = aiohttp.ClientSession

    def create(**kwargs):
        session = real_session(**kwargs)
        sessions.append(session)
        return session

    monkeypatch.setattr(slack_session.aiohttp, "ClientSession", create)
    if failure == "constructor":

        def fail(**kwargs):
            raise RuntimeError("constructor failed")

        monkeypatch.setattr(slack_session, "AsyncWebClient", fail)

    async def operation():
        async with slack_session.open_client():
            if failure == "cancel":
                task = asyncio.current_task()
                assert task is not None
                task.cancel()
                await asyncio.sleep(0)
            raise RuntimeError("body failed")

    with pytest.raises(asyncio.CancelledError if failure == "cancel" else RuntimeError):
        await asyncio.create_task(operation())
    assert len(sessions) == 1
    assert sessions[0].closed


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf"), True])
async def test_invalid_timeout_is_rejected_without_session(timeout):
    with pytest.raises(ValueError, match="timeout"):
        async with slack_session.open_client(timeout=timeout):
            pytest.fail("Invalid timeout must not yield a client")
