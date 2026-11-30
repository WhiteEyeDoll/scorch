import asyncio

import aiohttp
import pytest
from aiohttp import web

from scorch.providers.events import observe_rate_limits
from scorch.providers.slack import SlackProvider
from scorch.providers.slack import session as slack_session
from tests.providers.slack.transport.support import server
from tests.support.slack import RecordedWaits
from tests.support.slack import message as slack_message


async def test_notifications_surround_actual_wait_before_retry(monkeypatch):
    events = []
    calls = []

    async def sleep(delay):
        events.append(("sleep", delay))

    async def handler(request):
        calls.append(request.path)
        events.append("request")
        if len(calls) == 1:
            return web.json_response(
                {"ok": False}, status=429, headers={"Retry-After": "60"}
            )
        return web.json_response({"ok": True})

    with observe_rate_limits(lambda wait: events.append(wait.seconds)):
        async with (
            server(handler) as base_url,
            slack_session.open_client(wait=sleep) as client,
        ):
            client.base_url = base_url
            assert (await client.chat_delete(channel="C123", ts="1.0"))["ok"]
    assert events == ["request", 60, ("sleep", 60), None, "request"]


@pytest.mark.parametrize("failure_on", [0, None])
@pytest.mark.parametrize("error_type", [RuntimeError, asyncio.CancelledError])
async def test_callback_failure_aborts_without_replay(
    monkeypatch, failure_on, error_type
):
    waits = RecordedWaits()
    events = []
    calls = []
    error = error_type("observer failed")

    def observe(wait):
        delay = wait.seconds
        events.append(delay)
        if delay == failure_on:
            raise error
        if delay is None:
            raise ValueError("cleanup must not mask start failure")

    async def handler(request):
        calls.append(request.path)
        return web.json_response(
            {"ok": False}, status=429, headers={"Retry-After": "0"}
        )

    # The observer's own error passes every error translation and reaches the
    # scope that installed it unchanged.
    # The client's exit is inside the block on purpose: the error passes it too.
    with pytest.raises(error_type) as caught, observe_rate_limits(observe):  # noqa: PT012
        async with (
            server(handler) as base_url,
            slack_session.open_client(wait=waits) as client,
        ):
            client.base_url = base_url
            await client.chat_delete(channel="C123", ts="1.0")
    assert caught.value is error
    assert client.session is not None
    assert client.session.closed
    assert len(calls) == 1
    assert waits.delays == ([] if failure_on == 0 else [0])
    assert events == [0, None]


@pytest.mark.parametrize(
    "error_type",
    [RuntimeError, aiohttp.ClientConnectionError, TimeoutError, asyncio.CancelledError],
)
@pytest.mark.parametrize("cleanup_error", [None, RuntimeError, asyncio.CancelledError])
async def test_wait_failure_preserved_when_end_notification_fails(
    monkeypatch, error_type, cleanup_error
):
    events = []
    calls = []
    error = error_type("wait failed")

    async def sleep(delay):
        raise error

    def observe(wait):
        delay = wait.seconds
        events.append(delay)
        if delay is None and cleanup_error is not None:
            raise cleanup_error("end observer failed")

    async def handler(request):
        calls.append(request.path)
        return web.json_response(
            {"ok": False}, status=429, headers={"Retry-After": "1"}
        )

    with observe_rate_limits(observe):
        async with (
            server(handler) as base_url,
            slack_session.open_client(wait=sleep) as client,
        ):
            client.base_url = base_url
            with pytest.raises(error_type) as caught:
                await client.chat_delete(channel="C123", ts="1.0")
            assert caught.value is error
    assert len(calls) == 1
    assert events == [1, None]


@pytest.mark.parametrize("cleanup_fails", [False, True])
async def test_task_cancellation_ends_wait_without_replay(monkeypatch, cleanup_fails):
    events = []
    calls = []
    waiting = asyncio.Event()
    never = asyncio.Event()

    async def sleep(delay):
        waiting.set()
        await never.wait()

    def observe(wait):
        delay = wait.seconds
        events.append(delay)
        if delay is None and cleanup_fails:
            raise RuntimeError("end observer failed")

    async def handler(request):
        calls.append(request.path)
        return web.json_response(
            {"ok": False}, status=429, headers={"Retry-After": "60"}
        )

    with observe_rate_limits(observe):
        async with (
            server(handler) as base_url,
            slack_session.open_client(wait=sleep) as client,
        ):
            client.base_url = base_url
            async with asyncio.TaskGroup() as group, asyncio.timeout(5):
                task = group.create_task(client.chat_delete(channel="C123", ts="1.0"))
                await waiting.wait()
                task.cancel("stop waiting")
                with pytest.raises(asyncio.CancelledError, match="stop waiting"):
                    await task
                assert task.cancelled()
        assert client.session is not None
        assert client.session.closed
    assert len(calls) == 1
    assert events == [60, None]


async def test_a_provider_never_reports_an_observer_failure_as_a_request_failure():
    async def handler(request):
        return web.json_response(
            {"ok": False}, status=429, headers={"Retry-After": "0"}
        )

    def observe(wait):
        raise RuntimeError("observer failed")

    message = slack_message("1.0")
    async with server(handler) as base_url, slack_session.open_client() as client:
        client.base_url = base_url
        with (
            pytest.raises(RuntimeError, match="observer failed"),
            observe_rate_limits(observe),
        ):
            await SlackProvider(client).delete_message(message)
