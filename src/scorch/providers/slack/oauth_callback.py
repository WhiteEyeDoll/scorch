"""The loopback listener that receives Slack's OAuth redirect, and its parsing.

Slack documents no callback listener and ``slack_sdk`` ships none; see the
SDK integration design for why this one is hand-written. It answers every
request with a fixed page and accepts only a well-formed ``GET`` of the
callback path with this attempt's ``state``; anything else cannot finish
the sign-in.
"""

import asyncio
import re
import secrets
import socket
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from http import HTTPStatus
from urllib.parse import parse_qs, urlsplit

from pydantic import Field

from scorch.models import Record
from scorch.providers.slack.errors import adapter_error
from scorch.providers.slack.validation import token_shaped
from scorch.values import has_controls

# A browser sends every cookie it holds for localhost with the callback, so
# the header may be far larger than the redirect; past this the connection is
# closed unanswered, like any other unreadable request.
HEADER_LIMIT = 64 * 1024
MAX_CONNECTIONS = 16
_BODY = b"Return to the application to continue.\n"


def loopback_host(port: int) -> str:
    """The ``host:port`` a registered redirect names, as browsers send it."""
    return f"localhost:{port}"


class Redirect(Record):
    """A redirect's state and exactly one of an approval code or an error."""

    state: str = Field(repr=False)
    code: str | None = Field(repr=False)
    error: str | None

    @property
    def denied(self) -> bool:
        return self.error is not None


def redirect_query(raw: str) -> Redirect | None:
    """A redirect's state and exactly one of code or error; None if malformed.

    Shared by the local listener and pasted addresses, so both accept the same
    redirects. The caller compares the state.
    """
    query = parse_qs(
        raw,
        keep_blank_values=True,
        strict_parsing=True,
        encoding="utf-8",
        errors="strict",
        max_num_fields=32,
    )
    if any(len(query.get(key, [])) > 1 for key in ("state", "code", "error")):
        return None
    if ("code" in query) == ("error" in query):
        return None
    code = query.get("code", [""])[0]
    error = query.get("error", [""])[0]
    if not token_shaped(code or error):
        return None
    return Redirect(
        state=query.get("state", [""])[0], code=code or None, error=error or None
    )


class _RefusedRequestError(Exception):
    """A callback request answered with ``status``; it cannot finish OAuth."""

    def __init__(self, status: int):
        super().__init__(status)
        self.status = status


def _headers(lines: Sequence[str]) -> dict[str, str]:
    """Header values by lowercase name; malformed or repeated fields are refused."""
    headers: dict[str, str] = {}
    for line in lines:
        name, value = line.split(":", 1)
        if not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name):
            raise _RefusedRequestError(400)
        if has_controls(value):
            raise _RefusedRequestError(400)
        name = name.lower()
        if name in headers:
            raise _RefusedRequestError(400)
        headers[name] = value.strip()
    return headers


def _callback_query(target: str, path: str) -> str:
    """The query of an origin-form request target for exactly the callback path."""
    if not target.startswith("/") or any(char <= " " for char in target):
        raise _RefusedRequestError(400)
    parsed = urlsplit(target)
    if parsed.scheme or parsed.netloc or parsed.fragment or "#" in target:
        raise _RefusedRequestError(400)
    if parsed.path != path:
        raise _RefusedRequestError(404)
    return parsed.query


class _Answer(Record):
    """The status a callback request gets, and the redirect it carried if usable."""

    status: int
    redirect: Redirect | None = None


def _callback_result(request: bytes, *, path: str, host: str, state: str) -> _Answer:
    """Parse a single bounded HTTP header; invalid traffic cannot finish OAuth."""
    try:
        if not request.endswith(b"\r\n\r\n"):
            return _Answer(status=400)
        lines = request[:-4].decode("ascii").split("\r\n")
        method, target, version = lines[0].split(" ")
        if version not in ("HTTP/1.0", "HTTP/1.1"):
            return _Answer(status=400)
        headers = _headers(lines[1:])
        if headers.get("host") != host:
            return _Answer(status=400)
        if "transfer-encoding" in headers or headers.get("content-length", "0") != "0":
            return _Answer(status=400)
        if method != "GET":
            return _Answer(status=405)
        redirect = redirect_query(_callback_query(target, path))
        if redirect is None:
            return _Answer(status=400)
        if not secrets.compare_digest(redirect.state.encode(), state.encode()):
            return _Answer(status=400)
        return _Answer(status=200, redirect=redirect)
    except _RefusedRequestError as refused:
        return _Answer(status=refused.status)
    except ValueError, UnicodeError:
        return _Answer(status=400)


def _response(status: int) -> bytes:
    return (
        f"HTTP/1.1 {status} {HTTPStatus(status).phrase}\r\n".encode()
        + b"Content-Type: text/plain; charset=utf-8\r\n"
        + b"Cache-Control: no-store\r\n"
        + b"Referrer-Policy: no-referrer\r\n"
        + b"Content-Security-Policy: default-src 'none'; "
        b"frame-ancestors 'none'\r\n"
        + b"Connection: close\r\n"
        + f"Content-Length: {len(_BODY)}\r\n\r\n".encode()
        + _BODY
    )


class CallbackListener:
    """The connections of one attempt; ``result`` is its first usable redirect.

    A connection has ``request_timeout`` seconds to send its request, and a
    closed stream ``close_timeout`` seconds to finish closing.
    """

    def __init__(
        self,
        path: str,
        port: int,
        state: str,
        *,
        request_timeout: float = 5.0,
        close_timeout: float = 1.0,
    ):
        self.path = path
        self.host = loopback_host(port)
        self._state = state
        self._request_timeout = request_timeout
        self._close_timeout = close_timeout
        self.result: asyncio.Future[Redirect] = (
            asyncio.get_running_loop().create_future()
        )
        self.tasks: set[asyncio.Task[None]] = set()
        self.writers: set[asyncio.StreamWriter] = set()

    def connected(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        if self.result.done() or len(self.tasks) >= MAX_CONNECTIONS:
            writer.close()
            return
        self.writers.add(writer)
        task = asyncio.create_task(self._serve(reader, writer))
        self.tasks.add(task)
        task.add_done_callback(self.task_done)

    def task_done(self, task: asyncio.Task[None]) -> None:
        self.tasks.discard(task)
        if not task.cancelled():
            # Unexpected stream failures must not become unhandled-task logs,
            # which could expose callback data from an exception message.
            task.exception()

    async def _wait_closed(self, writer: asyncio.StreamWriter) -> None:
        try:
            async with asyncio.timeout(self._close_timeout):
                await writer.wait_closed()
        except OSError, TimeoutError:
            # The connection is closed either way; a peer that does not
            # acknowledge in time must not hold up the sign-in.
            pass
        finally:
            self.writers.discard(writer)

    async def _serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            async with asyncio.timeout(self._request_timeout):
                request = await reader.readuntil(b"\r\n\r\n")
                answer = _callback_result(
                    request, path=self.path, host=self.host, state=self._state
                )
                # Accepted before answering: a browser that closes the
                # connection early has still delivered the redirect.
                if answer.redirect is not None and not self.result.done():
                    self.result.set_result(answer.redirect)
                writer.write(_response(answer.status))
                await writer.drain()
        except (
            OSError,
            ValueError,
            TimeoutError,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
        ):
            # A connection that breaks, stalls, or sends an unreadable request
            # gets no answer and is not the callback: the listener keeps
            # waiting for a valid one until the sign-in's own timeout.
            pass
        finally:
            writer.close()
            await self._wait_closed(writer)

    async def close(self) -> None:
        self.result.cancel()
        # Also close streams whose handler task has not started before cancellation.
        for writer in tuple(self.writers):
            writer.close()
        tasks = tuple(self.tasks)
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # Awaiting already-finished tasks need not yield to their done callbacks.
        # Clear the joined snapshot explicitly rather than relying on scheduling.
        self.tasks.difference_update(tasks)
        # Handlers cancelled before their first step never execute their finally.
        # Await those streams too, concurrently and with a bounded close deadline.
        await asyncio.gather(
            *(self._wait_closed(writer) for writer in tuple(self.writers)),
            return_exceptions=True,
        )


@asynccontextmanager
async def listening(
    path: str, port: int, state: str
) -> AsyncGenerator[CallbackListener]:
    """Serve the callback on the loopback ``port`` for both address families.

    The redirect names ``localhost``, which a browser may resolve to ``::1``
    first. Holding that port as well keeps another local program from taking
    the code there. asyncio skips an address family the machine cannot bind,
    so a machine without IPv6 loopback listens on 127.0.0.1 alone; a ``::1``
    port someone else holds fails like a busy port. A Python built without
    IPv6 cannot even name ``::1``, so it is left out there.

    On exit the server stops accepting, every callback stream is closed, and
    every handler is awaited, whether the attempt finished, failed, or was
    cancelled.
    """
    callback = CallbackListener(path, port, state)
    server = None
    try:
        try:
            # Own the bound sockets before starting to serve can yield to
            # cancellation.
            server = await asyncio.start_server(
                callback.connected,
                host=["127.0.0.1", "::1"] if socket.has_ipv6 else ["127.0.0.1"],
                port=port,
                limit=HEADER_LIMIT,
                start_serving=False,
            )
            await server.start_serving()
        except OSError, ValueError:
            raise adapter_error("oauth_callback_unavailable") from None
        yield callback
    finally:
        if server is not None:
            server.close()
        try:
            # Server.wait_closed() can wait for active connections on modern
            # Python, so cancel/close every callback stream before awaiting it.
            await callback.close()
        finally:
            if server is not None:
                await server.wait_closed()
