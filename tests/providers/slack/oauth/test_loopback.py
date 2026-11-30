import asyncio
import socket
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from scorch.errors import ProviderError
from scorch.providers.slack import oauth
from tests.providers.slack.oauth.support import CLIENT_ID, free_port, refuses, visit
from tests.support.secrets import AUTHORIZATION_CODE, TOKEN
from tests.support.slack import oauth_access_body, sdk_response


async def test_cancellation_while_the_browser_opens_closes_the_listener(sdk):
    port = free_port()
    owner = None

    def browser(url):
        # The listener is serving; the owner is cancelled before any redirect.
        assert not refuses(port)
        assert owner is not None
        owner.cancel()
        return True

    owner = asyncio.create_task(
        oauth.authorize(
            {
                "client_id": CLIENT_ID,
                "redirect_uri": f"http://localhost:{port}/oauth/callback",
            },
            browser_opener=browser,
        )
    )
    with pytest.raises(asyncio.CancelledError):
        await owner
    assert refuses(port)
    with socket.socket() as replacement:
        replacement.bind(("127.0.0.1", port))
    sdk[0].api_call.assert_not_awaited()
    sdk[1].assert_not_called()


def _free_port_on_both_loopbacks() -> int:
    for _ in range(20):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        try:
            with socket.socket(socket.AF_INET6) as other:
                other.bind(("::1", port))
        except OSError:
            continue
        return port
    pytest.skip("no port free on both loopback addresses")


@pytest.mark.skipif(not socket.has_ipv6, reason="no IPv6 on this host")
async def test_a_browser_reaching_localhost_over_ipv6_completes_sign_in(sdk):
    sdk[0].api_call.return_value = sdk_response(oauth_access_body())
    port = _free_port_on_both_loopbacks()
    jobs = []

    def browser(url):
        state = parse_qs(urlsplit(url).query)["state"][0]
        query = urlencode({"state": state, "code": AUTHORIZATION_CODE})
        request = (
            f"GET /oauth/callback?{query} HTTP/1.1\r\n"
            f"Host: localhost:{port}\r\n\r\n".encode()
        )
        jobs.append(asyncio.create_task(visit(port, request, host="::1")))
        return True

    result = await oauth.authorize(
        {
            "client_id": CLIENT_ID,
            "redirect_uri": f"http://localhost:{port}/oauth/callback",
        },
        browser_opener=browser,
    )
    await asyncio.gather(*jobs)
    assert result.credentials["token"] == TOKEN
    assert refuses(port)
    assert refuses(port, "::1")


@pytest.mark.skipif(not socket.has_ipv6, reason="no IPv6 on this host")
async def test_another_program_on_the_ipv6_port_stops_sign_in(sdk):
    port = _free_port_on_both_loopbacks()
    with socket.socket(socket.AF_INET6) as squatter:
        squatter.bind(("::1", port))
        squatter.listen()
        with pytest.raises(ProviderError, match="oauth_callback_unavailable"):
            await oauth.authorize(
                {
                    "client_id": CLIENT_ID,
                    "redirect_uri": f"http://localhost:{port}/oauth/callback",
                },
                browser_opener=lambda url: pytest.fail("browser opened"),
            )
    sdk[0].api_call.assert_not_awaited()
    # The IPv4 half was released again.
    with socket.socket() as again:
        again.bind(("127.0.0.1", port))
