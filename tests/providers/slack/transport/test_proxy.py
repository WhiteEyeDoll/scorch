from unittest.mock import AsyncMock

import aiohttp
import pytest
from aiohttp import web
from yarl import URL

from scorch.providers.slack import session as slack_session
from tests.providers.slack.transport.support import server
from tests.support.secrets import TOKEN


@pytest.mark.parametrize("token", [None, TOKEN])
@pytest.mark.parametrize("routing", ["direct", "proxy", "bypass"])
async def test_netrc_cannot_inject_origin_auth_or_conflict_with_sdk_bearer(
    *, monkeypatch, netrc_authorization, token, routing
):
    calls = []

    def handler_for(name):
        async def handler(request):
            calls.append(
                (
                    name,
                    request.headers.get("Authorization"),
                    request.headers.get("Proxy-Authorization"),
                )
            )
            return web.json_response({"ok": True})

        return handler

    async with (
        server(handler_for("origin")) as origin,
        server(handler_for("proxy")) as proxy,
    ):
        # Prove that this netrc fixture is effective, not merely an unused file.
        async with (
            aiohttp.ClientSession(trust_env=True) as control,
            control.get(origin) as response,
        ):
            assert response.status == 200
        assert calls == [("origin", netrc_authorization, None)]
        calls.clear()
        if routing != "direct":
            monkeypatch.setenv("HTTP_PROXY", proxy)
        if routing == "proxy":
            monkeypatch.setenv("NO_PROXY", "")
            monkeypatch.setenv("no_proxy", "")
        async with slack_session.open_client(token) as client:
            client.base_url = origin
            await client.auth_test()
        assert calls == [
            (
                "proxy" if routing == "proxy" else "origin",
                f"Bearer {token}" if token else None,
                None,
            )
        ]


@pytest.mark.parametrize("with_port", [False, True])
async def test_proxy_selection_respects_http_scheme_and_no_proxy(
    monkeypatch, with_port
):
    hits = []

    def handler_for(name):
        async def handler(request):
            hits.append(name)
            return web.json_response({"ok": True})

        return handler

    async with (
        server(handler_for("origin")) as origin,
        server(handler_for("http-proxy")) as http_proxy,
        server(handler_for("https-proxy")) as https_proxy,
    ):
        monkeypatch.setenv("HTTP_PROXY", http_proxy)
        monkeypatch.setenv("HTTPS_PROXY", https_proxy)
        exclusion = URL(origin).authority if with_port else "127.0.0.1"
        monkeypatch.setenv("NO_PROXY", exclusion)
        monkeypatch.setenv("no_proxy", exclusion)
        async with slack_session.open_client() as client:
            assert client.proxy is None
            client.base_url = origin
            await client.auth_test()
            monkeypatch.setenv("NO_PROXY", "")
            monkeypatch.setenv("no_proxy", "")
            await client.auth_test()
    assert hits == ["origin", "http-proxy"]


@pytest.mark.parametrize(
    ("origin_url", "exclusion", "expected_route"),
    [
        ("https://api.origin.invalid", "api.origin.invalid:443", "origin"),
        ("https://api.origin.invalid:443", "api.origin.invalid:443", "origin"),
        ("http://api.origin.invalid:8080", "api.origin.invalid:8080", "origin"),
        ("http://api.origin.invalid:8080", "api.origin.invalid:8081", "proxy"),
        ("https://api.origin.invalid", "api.origin.invalid:444", "proxy"),
        ("https://api.origin.invalid", "other.invalid:443", "proxy"),
        ("https://api.origin.invalid", "api.origin.invalid", "origin"),
        ("https://api.origin.invalid", "origin.invalid", "origin"),
        ("https://api.origin.invalid", ".origin.invalid", "origin"),
        ("https://api.origin.invalid", "origin.invalid:443", "origin"),
        ("http://notorigin.invalid:8080", "origin.invalid", "proxy"),
        ("http://[2001:db8::1]:8080", "2001:db8::1:8080", "proxy"),
        ("http://[2001:db8::1]:8080", "2001:db8::2", "proxy"),
        ("http://[2001:db8::1]:8080", "2001:db8::1", "origin"),
        ("http://[2001:db8::1]:8080", "[2001:db8::1]", "origin"),
        ("http://[2001:db8::1]:8080", "[2001:db8::1]:8080", "origin"),
        ("http://[2001:db8::1]:8080", "[2001:db8::1]:8081", "proxy"),
        ("https://[2001:db8::1]", "[2001:db8::1]:443", "origin"),
    ],
)
async def test_no_proxy_matches_effective_port_and_host_suffix(
    *, monkeypatch, origin_url: str, exclusion: str, expected_route: str
):
    proxy = URL("http://127.0.0.1:9080")
    monkeypatch.setenv("HTTP_PROXY", str(proxy))
    monkeypatch.setenv("HTTPS_PROXY", str(proxy))
    monkeypatch.setenv("NO_PROXY", exclusion)
    monkeypatch.setenv("no_proxy", exclusion)
    request = aiohttp.ClientRequest("POST", URL(origin_url + "/api/auth.test"))
    response = object()
    handler = AsyncMock(return_value=response)

    assert await slack_session._environment_proxy(request, handler) is response
    assert request.proxy == (None if expected_route == "origin" else proxy)
    handler.assert_awaited_once_with(request)


@pytest.mark.parametrize("scheme", ["http", "https"])
@pytest.mark.parametrize("case", ["upper", "lower"])
async def test_proxy_middleware_selects_scheme_and_explicit_proxy_auth(
    monkeypatch, scheme, case
):
    for proxy_scheme, port in (("http", 9080), ("https", 9081)):
        variable = f"{proxy_scheme}_proxy"
        monkeypatch.setenv(
            variable.upper() if case == "upper" else variable,
            f"http://{proxy_scheme}-user:{proxy_scheme}-password@127.0.0.1:{port}",
        )

    request = aiohttp.ClientRequest(
        "POST", URL(f"{scheme}://origin.invalid/api/auth.test")
    )
    response = object()
    handler = AsyncMock(return_value=response)
    assert await slack_session._environment_proxy(request, handler) is response
    assert request.proxy == URL(
        f"http://127.0.0.1:{9080 if scheme == 'http' else 9081}"
    )
    assert request.proxy_auth is not None
    assert request.proxy_auth.login == f"{scheme}-user"
    assert request.proxy_auth.password == f"{scheme}-password"
    assert "Authorization" not in request.headers
    handler.assert_awaited_once_with(request)


@pytest.mark.parametrize("token", [None, TOKEN])
async def test_explicit_environment_proxy_credentials_stay_separate_from_origin_auth(
    monkeypatch, token
):
    calls = []

    async def handler(request):
        calls.append(request.path)
        assert request.headers.get("Authorization") == (
            f"Bearer {token}" if token else None
        )
        assert request.headers["Proxy-Authorization"] == aiohttp.encode_basic_auth(
            "proxy-user", "proxy-password"
        )
        return web.json_response({"ok": True})

    async with server(handler) as proxy:
        monkeypatch.setenv(
            "HTTP_PROXY",
            str(URL(proxy).with_user("proxy-user").with_password("proxy-password")),
        )
        monkeypatch.setenv("NO_PROXY", "")
        monkeypatch.setenv("no_proxy", "")
        async with slack_session.open_client(token) as client:
            # Only the loopback proxy is contacted; no origin DNS/network I/O.
            client.base_url = "http://origin.invalid/api/"
            await client.auth_test()
    assert calls == ["/api/auth.test"]
