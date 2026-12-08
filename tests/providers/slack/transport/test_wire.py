import logging

import pytest
from aiohttp import web
from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_client import AsyncWebClient

from scorch.providers.models import Identity
from scorch.providers.sign_in import Grant
from scorch.providers.slack import oauth_tokens
from scorch.providers.slack import session as slack_session
from tests.providers.slack.transport.support import BODY, request_params, server
from tests.support.secrets import (
    AUTHORIZATION_CODE,
    COOKIE,
    REFRESH_TOKEN,
    ROTATING_TOKEN,
    TOKEN,
)
from tests.support.slack import TOKEN_AND_COOKIE, oauth_access_body, rotated_access_body


async def test_real_sdk_headers_bodies_and_dummy_cookie_jar():
    calls = []

    async def handler(request):
        calls.append(
            (request.method, request.headers.copy(), await request_params(request))
        )
        return web.json_response(
            {"ok": True}, headers={"Set-Cookie": "unwanted=secret"}
        )

    async with (
        server(handler) as base_url,
        slack_session.open_client(TOKEN_AND_COOKIE) as client,
    ):
        client.base_url = base_url
        await client.chat_postMessage(channel="C123", text=BODY)
        await client.chat_delete(channel="C123", ts="1700000000.000001")
        assert client.session is not None
        assert not list(client.session.cookie_jar)
    assert len(calls) == 2
    assert calls[0][2] == {"channel": "C123", "text": BODY}
    assert calls[1][2] == {"channel": "C123", "ts": "1700000000.000001"}
    for method, headers, _ in calls:
        assert method == "POST"
        assert headers["Authorization"] == f"Bearer {TOKEN}"
        assert headers["Cookie"] == f"d={COOKIE}"


@pytest.mark.parametrize("grant", ["authorization_code", "refresh_token"])
@pytest.mark.parametrize("routing", ["proxy", "bypass"])
async def test_public_oauth_sdk_wire_contract_has_no_secret_auth_or_cookie(
    *, monkeypatch, netrc_authorization, grant, routing
):
    calls = []
    form = {"grant_type": grant, "client_id": "123.456"}
    form.update(
        {
            "code": AUTHORIZATION_CODE,
            "code_verifier": BODY,
            "redirect_uri": "http://localhost:8765/callback",
        }
        if grant == "authorization_code"
        else {"refresh_token": REFRESH_TOKEN}
    )

    async def handler(request):
        calls.append(request.path)
        assert request.method == "POST"
        assert request.content_type == "application/x-www-form-urlencoded"
        assert "Authorization" not in request.headers
        assert "Proxy-Authorization" not in request.headers
        assert "Cookie" not in request.headers
        assert request.raw_path.startswith("http://") is (routing == "proxy")
        assert dict(await request.post()) == form
        if grant == "refresh_token":
            return web.json_response(rotated_access_body())
        return web.json_response(oauth_access_body())

    async with server(handler) as base_url:
        # Configure only the SDK endpoint; exercise the real OAuth exchange,
        # shared client context, middleware and HTTP layer without Slack I/O.
        def local_sdk(**kwargs):
            return AsyncWebClient(base_url=base_url, **kwargs)

        monkeypatch.setattr(slack_session, "AsyncWebClient", local_sdk)
        monkeypatch.setenv("HTTP_PROXY", base_url)
        if routing == "proxy":
            monkeypatch.setenv("NO_PROXY", "")
            monkeypatch.setenv("no_proxy", "")
        if grant == "authorization_code":
            exchange = oauth_tokens.CodeExchange(
                client_id="123.456",
                redirect_uri="http://localhost:8765/callback",
                code=AUTHORIZATION_CODE,
                verifier=BODY,
            )
            result = await oauth_tokens.exchange_code(exchange, timeout=0.5, now=0)
        else:
            saved = Grant(
                credentials={"token": "xoxe.xoxp-1-old"},
                identity=Identity(user_id="U123", workspace_id="T123"),
            )
            result = await oauth_tokens.exchange_refresh_token(
                saved,
                client_id="123.456",
                refresh_token=REFRESH_TOKEN,
                timeout=0.5,
                now=0,
            )
        assert result.credentials["token"] == (
            TOKEN if grant == "authorization_code" else ROTATING_TOKEN
        )
    assert calls == ["/api/oauth.v2.access"]


async def test_sdk_logger_does_not_emit_secrets_at_root_or_sdk_debug(caplog):
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.DEBUG, logger="slack_sdk")

    async def handler(request):
        await request.read()
        return web.json_response(
            {
                "ok": False,
                "error": "ratelimited",
                "private": BODY + AUTHORIZATION_CODE + REFRESH_TOKEN,
            },
            status=429,
            headers={"Retry-After": "bad", "Set-Cookie": COOKIE},
        )

    async with (
        server(handler) as base_url,
        slack_session.open_client(TOKEN_AND_COOKIE) as client,
    ):
        client.base_url = base_url
        with pytest.raises(SlackApiError):
            await client.api_call(
                "oauth.v2.access",
                data={"code": AUTHORIZATION_CODE, "refresh_token": REFRESH_TOKEN},
            )
    for secret in (TOKEN, COOKIE, BODY, AUTHORIZATION_CODE, REFRESH_TOKEN):
        assert secret not in caplog.text
