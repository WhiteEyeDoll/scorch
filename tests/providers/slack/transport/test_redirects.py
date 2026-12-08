import pytest
from aiohttp import web

from scorch.providers.slack import session as slack_session
from scorch.providers.transport import RedirectRefusedError
from tests.providers.slack.transport.support import BODY, server
from tests.support.secrets import AUTHORIZATION_CODE, TOKEN, assert_sanitized
from tests.support.slack import TOKEN_AND_COOKIE


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("cross_origin", [False, True])
async def test_redirect_trace_blocks_before_any_followup(status, method, cross_origin):
    calls = []
    destination_calls = []

    async def destination(request):
        destination_calls.append(request.path)
        return web.json_response({"ok": True})

    async with server(destination) as target:

        async def handler(request):
            calls.append(request.path)
            location = target + TOKEN if cross_origin else "/api/" + TOKEN
            return web.Response(status=status, headers={"Location": location})

        async with (
            server(handler) as base_url,
            slack_session.open_client(TOKEN_AND_COOKIE) as client,
        ):
            client.base_url = base_url
            # The raw client raises the session's refusal; the request
            # boundary reports it as redirect_rejected.
            with pytest.raises(RedirectRefusedError) as caught:
                await client.api_call(
                    "auth.test", http_verb=method, data={"code": AUTHORIZATION_CODE}
                )
            assert_sanitized(caught.value, BODY)
    assert calls == ["/api/auth.test"]
    assert destination_calls == []
