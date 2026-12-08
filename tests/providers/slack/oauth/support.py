import asyncio
import socket
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs, urlencode, urlsplit

from slack_sdk.web.async_client import AsyncWebClient

from scorch.providers.sign_in import Grant
from scorch.providers.slack import oauth, oauth_tokens
from scorch.providers.slack.oauth_callback import HEADER_LIMIT
from tests.support.slack import (
    AUTHORIZATION_CODE,
    CLIENT_SECRET,
    COOKIE,
    IDENTITY,
    SCOPE,
    TOKEN,
    oauth_access_body,
    sdk_response,
)

CLIENT_ID = "123456.789012"


def credentials(**changes):
    """A Slack-app sign-in's provider credentials."""
    return {
        "client_id": CLIENT_ID,
        "redirect_uri": oauth.DEFAULT_REDIRECT_URI,
        "token": TOKEN,
        "scope": SCOPE,
        "refresh_token": "xoxe-1-old-refresh-token",
    } | changes


def grant(*, expires: float | None = 1000, **changes) -> Grant:
    """A saved Slack-app grant for ``IDENTITY``, expiring at ``expires``."""
    return Grant(
        credentials=credentials(**changes),
        expires_at=None if expires is None else datetime.fromtimestamp(expires, UTC),
        identity=IDENTITY,
    )


def install_sdk(monkeypatch):
    """Replace the SDK session the token exchange opens; nothing reaches Slack."""
    client = AsyncMock(spec=AsyncWebClient)
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = client
    monkeypatch.setattr(oauth_tokens, "open_client", factory)
    return client, factory


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def refuses(port: int, host: str = "127.0.0.1") -> bool:
    """Whether nothing listens on the loopback ``port`` any more."""
    try:
        with socket.create_connection((host, port), timeout=1):
            return False
    except ConnectionRefusedError:
        return True


async def visit(
    port: int, request: bytes, *, host: str = "127.0.0.1", eof: bool = True
) -> bytes:
    """Send one raw request to the loopback listener and read its whole answer."""
    reader, writer = await asyncio.open_connection(host, port)
    try:
        writer.write(request)
        await writer.drain()
        if eof:
            writer.write_eof()
        async with asyncio.timeout(2):
            return await reader.read()
    finally:
        writer.close()
        await writer.wait_closed()


async def closed_unanswered(stalled: asyncio.Task[bytes]) -> bool:
    """Whether the listener closed a stalled connection without answering it.

    The connection ends cleanly when the listener had read what was sent, and
    is reset when those bytes were still unread, which depends on timing.
    """
    try:
        return await stalled == b""
    except ConnectionResetError:
        return True


class BrowserFlow:
    """A browser that follows the approval link to the real loopback listener.

    Only the browser and the Slack API are fake: the listener, its sockets,
    request parsing, and teardown are the production ones.
    """

    def __init__(
        self,
        monkeypatch,
        requests: Callable[[BrowserFlow], list[bytes]] | bool | None = None,
        *,
        path: str = "/oauth/callback",
    ):
        self.port = free_port()
        self.redirect_uri = f"http://localhost:{self.port}{path}"
        self.opened = asyncio.Event()
        self.urls: list[str] = []
        self.query: dict[str, list[str]] = {}
        self.outputs: list[bytes] = []
        self.jobs: list[asyncio.Task[None]] = []
        self.requests = requests
        self.api_requests: list[dict[str, str]] = []
        self.sdk, self.factory = install_sdk(monkeypatch)

    def request(self, query=None, *, path=None, host=None, method="GET", extra=b""):
        redirect = urlsplit(self.query["redirect_uri"][0])
        if query is None:
            query = {"state": self.query["state"][0], "code": AUTHORIZATION_CODE}
        encoded = query if isinstance(query, str) else urlencode(query, doseq=True)
        return (
            f"{method} {path or redirect.path}?{encoded} HTTP/1.1\r\n"
            f"Host: {host or redirect.netloc}\r\n".encode()
            + extra
            + b"\r\n"
        )

    async def send(self, request: bytes, *, eof: bool = True) -> bytes:
        output = await visit(self.port, request, eof=eof)
        self.outputs.append(output)
        return output

    def open(self, url: str) -> bool:
        # The listener is serving before the browser is opened.
        assert not refuses(self.port)
        self.urls.append(url)
        self.query = parse_qs(urlsplit(url).query)
        self.opened.set()
        if self.requests is not False:

            async def drive():
                requests = (
                    self.requests(self) if callable(self.requests) else [self.request()]
                )
                for request in requests:
                    await self.send(request)

            self.jobs.append(asyncio.create_task(drive()))
        return True

    async def authorize(self, payload=None, *, handler=None, settings=None, **kwargs):
        def respond(api_method, *, http_verb, data):
            assert api_method == "oauth.v2.access"
            assert http_verb == "POST"
            self.api_requests.append(data)
            # The code is exchanged only after the listener is closed.
            assert refuses(self.port)
            if handler is not None:
                return handler(data)
            return sdk_response(oauth_access_body() if payload is None else payload)

        self.sdk.api_call.side_effect = respond
        try:
            return await oauth.authorize(
                {
                    "client_id": CLIENT_ID,
                    "client_secret": CLIENT_SECRET,
                    "cookie": COOKIE,
                    "redirect_uri": self.redirect_uri,
                }
                | (settings or {}),
                browser_opener=self.open,
                **kwargs,
            )
        finally:
            await asyncio.gather(*self.jobs)
            if self.api_requests:
                self.factory.assert_called_once_with(None, timeout=30.0, retries=False)
                self.sdk.oauth_v2_access.assert_not_awaited()

    def assert_closed(self):
        assert refuses(self.port)
        if socket.has_ipv6:
            # A machine without an IPv6 loopback raises OSError here.
            with suppress(OSError):
                assert refuses(self.port, "::1")


def invalid_requests(flow):
    state = flow.query["state"][0]
    netloc = f"localhost:{flow.port}"
    return [
        flow.request(path="/favicon.ico"),
        flow.request({"state": "wrong", "code": AUTHORIZATION_CODE}),
        flow.request({"state": "wrong", "error": "access_denied"}),
        flow.request({"code": AUTHORIZATION_CODE}),
        flow.request({"state": state}),
        flow.request({"state": [state, state], "code": AUTHORIZATION_CODE}),
        flow.request(
            {"state": state, "code": [AUTHORIZATION_CODE, AUTHORIZATION_CODE]}
        ),
        flow.request({"state": state, "error": ["denied", "denied"]}),
        flow.request({"state": state, "code": AUTHORIZATION_CODE, "error": "denied"}),
        flow.request({"state": state, "code": ""}),
        flow.request({"state": state, "error": ""}),
        flow.request({"state": state, "code": "\nprivate"}),
        flow.request({"state": "é", "code": AUTHORIZATION_CODE}),
        flow.request(host=f"evil.example:{flow.port}"),
        flow.request(host=f"127.0.0.1:{flow.port}"),
        flow.request(host="localhost"),
        flow.request(host=f"localhost:{flow.port + 1}"),
        flow.request(method="POST"),
        flow.request(extra=f"Host: {netloc}\r\n".encode()),
        flow.request(extra=b"Content-Length: 10\r\n"),
        flow.request(extra=b"Transfer-Encoding: chunked\r\n"),
        flow.request(path="//evil.example/oauth/callback"),
        flow.request(path=f"http://{netloc}/oauth/callback"),
        flow.request(path="/oauth/callback#fragment"),
        flow.request(f"state={state}&code=%FF"),
        flow.request(f"state={state}&code={AUTHORIZATION_CODE}&" + "x=y&" * 40 + "z=w"),
        b"invalid request\r\n\r\n",
        b"GET / HTTP/1.1\r\n",  # EOF before a complete header
        flow.request(extra=b"X-Huge: " + b"x" * (HEADER_LIMIT + 1) + b"\r\n"),
        flow.request(),
    ]
