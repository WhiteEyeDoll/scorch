from contextlib import asynccontextmanager

from aiohttp import web

from scorch.providers.slack import session as slack_session
from tests.support.slack import auth_test_body

# Client deadline for deliberate-failure tests: generous enough for loaded CI
# runners, short enough to keep the suite fast.
CLIENT_TIMEOUT = 0.25
BODY = "private-message-body"


async def request_params(request: web.Request) -> dict:
    """Every parameter the SDK sent, whether as query string, form, or JSON body."""
    if request.content_type == "application/json":
        body = await request.json()
    else:
        body = dict(await request.post())
    return dict(request.query) | body


def signed_in(handler):
    """``handler`` behind an ``auth.test`` that answers for ``IDENTITY``: a
    provider learns the account its changes must belong to that way when no
    read has told it, and the test's handler sees only the other requests."""

    async def answer(request: web.Request) -> web.StreamResponse:
        if request.path == "/api/auth.test":
            return web.json_response(auth_test_body())
        return await handler(request)

    return answer


@asynccontextmanager
async def server(handler):
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", handler)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = runner.addresses[0][1]
        yield f"http://127.0.0.1:{port}/api/"
    finally:
        await runner.cleanup()


@asynccontextmanager
async def local_client(handler, *args, **kwargs):
    """A client from ``open_client(*args, **kwargs)`` whose requests reach
    ``handler`` on a local server."""
    async with (
        server(handler) as base_url,
        slack_session.open_client(*args, **kwargs) as client,
    ):
        client.base_url = base_url
        yield client
