"""The loopback callback: what the listener accepts, refuses, and closes."""

import asyncio
import gc
from typing import cast

import pytest

from scorch.errors import ProviderError
from scorch.providers.slack.oauth_callback import MAX_CONNECTIONS, CallbackListener
from tests.providers.slack.oauth.support import (
    BrowserFlow,
    closed_unanswered,
    invalid_requests,
)
from tests.support.secrets import assert_sanitized
from tests.support.slack import AUTHORIZATION_CODE, CLIENT_SECRET, TOKEN


async def test_unsolicited_and_malformed_requests_do_not_consume_attempt(monkeypatch):
    flow = BrowserFlow(monkeypatch, invalid_requests)
    result = await flow.authorize()
    assert result.credentials["token"] == TOKEN
    assert len(flow.api_requests) == 1
    assert len(flow.outputs) == len(invalid_requests(flow))
    assert all(b"200 OK" not in output for output in flow.outputs[:-1])
    assert b"200 OK" in flow.outputs[-1]
    flow.assert_closed()


async def test_matching_denial_consumes_attempt_without_exchange_or_secret_leak(
    monkeypatch,
):
    flow = BrowserFlow(
        monkeypatch,
        lambda f: [
            f.request(
                {
                    "state": f.query["state"][0],
                    "error": CLIENT_SECRET,
                    "error_description": TOKEN,
                }
            )
        ],
    )
    with pytest.raises(ProviderError, match="oauth_authorization_denied") as caught:
        await flow.authorize()
    assert_sanitized(caught.value)
    assert not flow.api_requests
    # A denial is acknowledged with the fixed page, never echoed.
    assert b"200 OK" in flow.outputs[0]
    assert CLIENT_SECRET.encode() not in flow.outputs[0]
    flow.assert_closed()


async def test_authorization_timeout_closes_listener_and_pending_slow_request(
    monkeypatch,
):
    flow = BrowserFlow(monkeypatch, False)
    task = asyncio.create_task(flow.authorize(authorization_timeout=0.05))
    await flow.opened.wait()
    # The client stalls mid-header; the timeout still ends the attempt.
    stalled = asyncio.create_task(
        flow.send(b"GET /oauth/callback HTTP/1.1\r\n", eof=False)
    )
    with pytest.raises(ProviderError, match="oauth_callback_timeout"):
        await task
    assert await closed_unanswered(stalled)
    assert not flow.api_requests
    flow.assert_closed()


async def test_a_callback_with_a_browsers_many_localhost_cookies_completes(
    monkeypatch,
):
    # Every cookie a browser holds for localhost rides along on the callback.
    cookies = "; ".join(f"cookie{number}={'x' * 100}" for number in range(300))
    flow = BrowserFlow(
        monkeypatch, lambda f: [f.request(extra=f"Cookie: {cookies}\r\n".encode())]
    )
    result = await flow.authorize(authorization_timeout=5)
    assert result.credentials["token"] == TOKEN
    assert b"200 OK" in flow.outputs[0]
    flow.assert_closed()


async def test_cancel_closes_listener_and_open_connections(monkeypatch):
    flow = BrowserFlow(monkeypatch, False)
    task = asyncio.create_task(flow.authorize())
    await flow.opened.wait()
    stalled = asyncio.create_task(
        flow.send(b"GET /oauth/callback HTTP/1.1\r\n", eof=False)
    )
    # Let the listener accept the stalled connection before cancelling.
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await closed_unanswered(stalled)
    assert not flow.api_requests
    flow.assert_closed()


class Writer:
    """A stream writer that records what it is sent and when it is closed."""

    def __init__(self):
        self.output = b""
        self.closed = asyncio.Event()

    def write(self, data):
        self.output += data

    async def drain(self):
        pass

    def close(self):
        self.closed.set()

    async def wait_closed(self):
        await self.closed.wait()


def listener(**timeouts: float) -> CallbackListener:
    return CallbackListener("/oauth/callback", 8765, "state", **timeouts)


async def test_connection_limit_header_deadline_and_cleanup():
    callback = listener(request_timeout=0.005)
    writers = [Writer() for _ in range(MAX_CONNECTIONS + 1)]
    for writer in writers:
        callback.connected(asyncio.StreamReader(), cast("asyncio.StreamWriter", writer))
    assert writers[-1].closed.is_set()
    await asyncio.gather(*tuple(callback.tasks))
    assert all(writer.closed.is_set() for writer in writers)
    assert not callback.result.done()  # Slow requests do not consume OAuth.
    await callback.close()
    assert not callback.tasks


async def test_a_redirect_is_accepted_even_if_the_browser_resets_before_the_answer():
    callback = listener()

    class ResettingWriter(Writer):
        async def drain(self):
            raise ConnectionResetError

    reader = asyncio.StreamReader()
    reader.feed_data(
        f"GET /oauth/callback?state=state&code={AUTHORIZATION_CODE} HTTP/1.1\r\n"
        "Host: localhost:8765\r\n\r\n".encode()
    )
    callback.connected(reader, cast("asyncio.StreamWriter", ResettingWriter()))
    await asyncio.gather(*tuple(callback.tasks))
    assert callback.result.result().code == AUTHORIZATION_CODE
    await callback.close()


@pytest.mark.parametrize("outcome", ["success", "error", "cancelled"])
async def test_close_joins_finished_tasks_before_done_callbacks_run(outcome):
    callback = listener()
    finished = asyncio.get_running_loop().create_future()

    async def handler() -> None:
        finished.set_result(None)
        if outcome == "error":
            raise RuntimeError(CLIENT_SECRET)
        if outcome == "cancelled":
            raise asyncio.CancelledError

    task = asyncio.create_task(handler())
    callback.tasks.add(task)
    task.add_done_callback(callback.task_done)
    await finished
    # The task is complete, but this waiter resumes before its done callback.
    assert task.done()
    assert task in callback.tasks
    await callback.close()
    assert not callback.tasks
    assert not callback.writers
    assert callback.result.cancelled()
    await callback.close()  # Cleanup is also safe to repeat.


async def test_finished_handler_exception_is_retrieved_without_logging_secrets():
    callback = listener()
    loop = asyncio.get_running_loop()
    previous_handler = loop.get_exception_handler()
    reported = []
    loop.set_exception_handler(lambda loop, context: reported.append(context))
    try:

        async def fail() -> None:
            raise RuntimeError(CLIENT_SECRET + AUTHORIZATION_CODE)

        task = asyncio.create_task(fail())
        callback.tasks.add(task)
        task.add_done_callback(callback.task_done)
        # Let both the task and its done callback run before listener cleanup.
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not callback.tasks
        del task
        gc.collect()
        assert not reported
        await callback.close()
    finally:
        loop.set_exception_handler(previous_handler)


@pytest.mark.parametrize("outcome", ["closed", "error", "stalled"])
async def test_close_awaits_stream_when_handler_never_started(outcome):
    callback = listener(close_timeout=0.005)

    class TrackingWriter(Writer):
        wait_calls = 0

        async def wait_closed(self):
            self.wait_calls += 1
            assert self.closed.is_set()
            if outcome == "error":
                raise OSError(CLIENT_SECRET)
            if outcome == "stalled":
                await asyncio.Future[None]()
            await super().wait_closed()

    writer = TrackingWriter()
    existing_tasks = asyncio.all_tasks()
    callback.connected(asyncio.StreamReader(), cast("asyncio.StreamWriter", writer))
    (task,) = callback.tasks
    await callback.close()
    assert task.cancelled()
    assert writer.wait_calls == 1
    assert writer.closed.is_set()
    assert not callback.tasks
    assert not callback.writers
    assert asyncio.all_tasks() == existing_tasks
