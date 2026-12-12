import pytest

from scorch.errors import RefusedInputError
from scorch.providers.slack import oauth
from tests.providers.slack.oauth.support import CLIENT_ID
from tests.support.secrets import assert_sanitized
from tests.support.slack import CLIENT_SECRET


@pytest.mark.parametrize(
    "client_id",
    [None, "", 123, "A123", "123", "123.abc", "1.2.3", "١.٢", "1.2\n", CLIENT_SECRET],
)
async def test_invalid_client_id_without_io(client_id):
    with pytest.raises(RefusedInputError) as caught:
        await oauth.authorize({"client_id": client_id})
    assert_sanitized(caught.value)


@pytest.mark.parametrize(
    "uri",
    [
        None,
        "",
        "http://localhost/oauth/callback",
        "http://127.0.0.1:8765/oauth/callback",
        "http://[::1]:8765/oauth/callback",
        "http://0.0.0.0:8765/oauth/callback",
        "http://evil.example:8765/oauth/callback",
        "https://localhost:8765/oauth/callback",
        "HTTP://localhost:8765/oauth/callback",
        "http://LOCALHOST:8765/oauth/callback",
        "http://localhost:0/oauth/callback",
        "http://localhost:80/oauth/callback",
        "http://localhost:1023/oauth/callback",
        "http://localhost:65536/oauth/callback",
        "http://localhost:08765/oauth/callback",
        "http://localhost:8765",
        "http://localhost:8765/oauth/callback?",
        "http://localhost:8765/oauth/callback#",
        "http://localhost:8765/oauth/callback?code=private",
        "http://localhost:8765/oauth/callback#fragment",
        "http://user@localhost:8765/oauth/callback",
        "http://localhost.evil:8765/oauth/callback",
        "http://localhost:8765/\x00callback",
        "http://localhost:8765/\x7fcallback",
        "http://localhost:8765/\ncallback",
        "http://localhost:8765/é",
        "http://localhost:8765/%xx",
        "http://localhost:8765/\\callback",
        "http://localhost:8765//evil.example/callback",
    ],
)
async def test_invalid_redirect_without_io(uri):
    with pytest.raises(RefusedInputError) as caught:
        await oauth.authorize({"client_id": CLIENT_ID, "redirect_uri": uri})
    assert_sanitized(caught.value)


@pytest.mark.parametrize(
    "segment",
    [
        ".",
        "..",
        "%2e",
        "%2E",
        ".%2e",
        ".%2E",
        "%2e.",
        "%2E.",
        "%2e%2e",
        "%2e%2E",
        "%2E%2e",
        "%2E%2E",
    ],
)
@pytest.mark.parametrize(
    "path", ["/{segment}", "/oauth/{segment}/callback", "/oauth/{segment}/"]
)
async def test_redirect_dot_segments_rejected_without_io(segment, path, sdk):
    uri = "http://localhost:8765" + path.format(segment=segment)
    with pytest.raises(RefusedInputError, match="dot") as caught:
        await oauth.authorize({"client_id": CLIENT_ID, "redirect_uri": uri})
    assert_sanitized(caught.value)
    sdk[1].assert_not_called()


@pytest.mark.parametrize("key", ["timeout", "authorization_timeout"])
@pytest.mark.parametrize("value", [0, -1, float("inf"), float("nan"), True, "30"])
async def test_invalid_timeouts_without_io(key, value):
    with pytest.raises(RefusedInputError):
        await oauth.authorize({"client_id": CLIENT_ID}, **{key: value})
