"""Every HTTP attempt the real SDK makes is traced by method, status, and time."""

import asyncio

import aiohttp
import pytest
from aiohttp import web

from scorch.errors import ProviderError
from scorch.providers import events
from scorch.providers.events import RequestTrace, observe_requests
from scorch.providers.models import DeleteOutcome
from scorch.providers.slack import SlackProvider
from scorch.providers.slack import session as slack_session
from scorch.providers.transport import RedirectRefusedError
from tests.providers.slack.transport.support import BODY, server, signed_in
from tests.support.secrets import COOKIE, TOKEN
from tests.support.slack import TOKEN_AND_COOKIE, message
from tests.support.wire import RecordedWaits


def _fields(traces: list[RequestTrace]) -> list[tuple[object, ...]]:
    """What each trace says, without its timing."""
    return [
        (trace.operation, trace.status, trace.failure, trace.retry_after)
        for trace in traces
    ]


async def test_an_answer_is_traced_by_method_and_status_only():
    traces: list[RequestTrace] = []

    async def handler(request):
        return web.json_response({"ok": True, "text": BODY})

    with observe_requests(traces.append):
        async with (
            server(handler) as base_url,
            slack_session.open_client(TOKEN_AND_COOKIE) as client,
        ):
            client.base_url = base_url
            await client.conversations_history(channel="C123", cursor="private")
    assert _fields(traces) == [("conversations.history", 200, None, None)]
    assert traces[0].seconds >= 0
    # The record holds nothing else: no URL, query, headers, or answer.
    assert set(RequestTrace.model_fields) == {
        "operation",
        "seconds",
        "status",
        "failure",
        "retry_after",
    }
    for secret in (TOKEN, COOKIE, BODY, "C123", "private"):
        assert secret not in repr(traces)


async def test_each_rate_limited_attempt_is_traced_with_its_wait():
    traces: list[RequestTrace] = []
    calls = []

    async def handler(request):
        calls.append(request.path)
        if len(calls) == 1:
            return web.json_response(
                {"ok": False}, status=429, headers={"Retry-After": "7"}
            )
        return web.json_response({"ok": True})

    with observe_requests(traces.append):
        async with (
            server(handler) as base_url,
            slack_session.open_client(wait=RecordedWaits()) as client,
        ):
            client.base_url = base_url
            await client.chat_delete(channel="C123", ts="1.0")
    assert _fields(traces) == [
        ("chat.delete", 429, None, 7),
        ("chat.delete", 200, None, None),
    ]


async def test_an_ambiguous_wait_is_traced_once_and_refused():
    traces: list[RequestTrace] = []

    async def handler(request):
        response = web.json_response({"ok": False}, status=429)
        response.headers.add("Retry-After", "1")
        response.headers.add("Retry-After", "2")
        return response

    with observe_requests(traces.append):
        async with server(handler) as base_url, slack_session.open_client() as client:
            client.base_url = base_url
            with pytest.raises(ProviderError):
                await client.chat_delete(channel="C123", ts="1.0")
    assert _fields(traces) == [("chat.delete", 429, None, None)]


async def test_a_redirect_is_traced_once_with_its_status():
    traces: list[RequestTrace] = []

    async def handler(request):
        raise web.HTTPFound("/elsewhere?token=private")

    with observe_requests(traces.append):
        async with server(handler) as base_url, slack_session.open_client() as client:
            client.base_url = base_url
            with pytest.raises(RedirectRefusedError):
                await client.auth_test()
    assert _fields(traces) == [("auth.test", 302, None, None)]


async def test_a_request_without_an_answer_is_traced_by_its_exception_type():
    traces: list[RequestTrace] = []
    with observe_requests(traces.append):
        async with slack_session.open_client() as client:
            # Nothing listens on port 9 of the loopback address.
            client.base_url = "http://127.0.0.1:9/api/"
            with pytest.raises(aiohttp.ClientError) as caught:
                await client.auth_test()
    assert _fields(traces) == [("auth.test", None, type(caught.value).__name__, None)]


async def test_a_failing_observer_changes_nothing_about_the_request():
    calls = []

    def observe(trace: RequestTrace) -> None:
        raise RuntimeError("observer failed")

    async def handler(request):
        calls.append(request.path)
        return web.json_response({"ok": True})

    # The request was already sent: the observer's failure must not turn its
    # answer into an error, which would count a change as not attempted.
    with observe_requests(observe):
        async with server(handler) as base_url, slack_session.open_client() as client:
            client.base_url = base_url
            assert (await client.chat_delete(channel="C123", ts="1.0"))["ok"]
    assert calls == ["/api/chat.delete"]


_MESSAGE = message("1.0")


def _unbuildable(**fields: object) -> RequestTrace:
    """A trace record that fails to validate, as an unexpected field would."""
    return RequestTrace.model_validate({})


async def _deleted(handler) -> DeleteOutcome:
    async with (
        server(signed_in(handler)) as base_url,
        slack_session.open_client() as client,
    ):
        client.base_url = base_url
        return await SlackProvider(client).delete_message(_MESSAGE)


async def test_a_trace_that_cannot_be_built_leaves_a_confirmed_deletion_deleted(
    monkeypatch,
):
    async def handler(request):
        return web.json_response({"ok": True, "channel": "C123", "ts": "1.0"})

    monkeypatch.setattr(events, "RequestTrace", _unbuildable)
    with observe_requests(lambda trace: None):
        assert await _deleted(handler) == "deleted"


async def test_nothing_is_traced_or_built_without_an_observer(monkeypatch):
    async def handler(request):
        return web.json_response({"ok": True, "channel": "C123", "ts": "1.0"})

    def built(**fields: object) -> RequestTrace:
        raise AssertionError("no trace is built without an observer")

    monkeypatch.setattr(events, "RequestTrace", built)
    assert await _deleted(handler) == "deleted"


async def test_a_trace_that_cannot_be_built_keeps_the_original_failure(monkeypatch):
    monkeypatch.setattr(events, "RequestTrace", _unbuildable)
    with observe_requests(lambda trace: None):
        async with slack_session.open_client() as client:
            client.base_url = "http://127.0.0.1:9/api/"
            with pytest.raises(aiohttp.ClientError):
                await client.auth_test()


async def test_a_trace_that_cannot_be_built_keeps_a_cancellation(monkeypatch):
    answered, released = asyncio.Event(), asyncio.Event()

    async def handler(request):
        answered.set()
        await released.wait()
        return web.json_response({"ok": True})

    monkeypatch.setattr(events, "RequestTrace", _unbuildable)
    with observe_requests(lambda trace: None):
        async with server(handler) as base_url, slack_session.open_client() as client:
            client.base_url = base_url
            task = asyncio.create_task(client.auth_test())
            await answered.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            released.set()
    assert task.cancelled()
