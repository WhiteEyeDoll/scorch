"""Sign-in finished on another device: the user pastes the redirect address."""

from datetime import UTC, datetime
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from scorch.errors import ProviderError, RefusedInputError
from scorch.providers.sign_in import PastedSignIn
from scorch.providers.slack import oauth
from tests.providers.slack.oauth.support import CLIENT_ID
from tests.support.secrets import assert_sanitized
from tests.support.slack import (
    AUTHORIZATION_CODE,
    IDENTITY,
    TOKEN,
    oauth_access_body,
    rotated_access_body,
    sdk_response,
)


def state_of(attempt: oauth.PastedAuthorization) -> str:
    return parse_qs(urlsplit(attempt.url).query)["state"][0]


def redirect(attempt: oauth.PastedAuthorization, **query) -> str:
    values = {"state": state_of(attempt), "code": AUTHORIZATION_CODE} | query
    values = {key: value for key, value in values.items() if value is not None}
    return f"{attempt.redirect_uri}?{urlencode(values)}"


@pytest.fixture
def exchange_client(sdk):
    """The SDK client the exchange opens, answering it with a new sign-in."""
    client, _ = sdk
    client.api_call.return_value = sdk_response(oauth_access_body())
    return client


async def test_a_pasted_redirect_completes_sign_in_with_one_exchange(exchange_client):
    # Used only through the shared contract, which the type checker verifies.
    attempt: PastedSignIn = oauth.PastedAuthorization({"client_id": CLIENT_ID})
    assert attempt.url.startswith("https://slack.com/oauth/v2/authorize?")
    assert attempt.redirect_uri == oauth.DEFAULT_REDIRECT_URI
    assert attempt.valid_for == 600
    assert attempt.check("  " + redirect(attempt) + "\n") is None
    exchange_client.api_call.assert_not_awaited()  # checking never contacts Slack
    result = await attempt.finish(7)
    assert result.credentials["token"] == TOKEN
    assert result.identity == IDENTITY
    (call,) = exchange_client.api_call.await_args_list
    form = call.kwargs["data"]
    assert form["code"] == AUTHORIZATION_CODE
    assert form["code_verifier"]
    assert form["redirect_uri"] == oauth.DEFAULT_REDIRECT_URI
    # The code is exchanged once; a second finish never reaches Slack.
    with pytest.raises(RefusedInputError):
        await attempt.finish(7)
    assert exchange_client.api_call.await_count == 1


async def test_a_renewing_token_s_expiry_counts_from_the_given_clock(sdk):
    client, _ = sdk
    body = oauth_access_body()
    body["authed_user"].update(rotated_access_body())
    client.api_call.return_value = sdk_response(body)
    attempt = oauth.PastedAuthorization({"client_id": CLIENT_ID}, clock=lambda: 1000)
    assert attempt.check(redirect(attempt)) is None
    result = await attempt.finish(7)
    assert result.expires_at == datetime.fromtimestamp(1000 + 43200, UTC)


async def test_finishing_before_an_address_was_accepted_is_refused(exchange_client):
    attempt = oauth.PastedAuthorization({"client_id": CLIENT_ID})
    assert attempt.check("not it") is not None
    with pytest.raises(RefusedInputError):
        await attempt.finish(7)
    exchange_client.api_call.assert_not_awaited()


@pytest.mark.parametrize(
    "wrong",
    [
        "",
        "not a url",
        "https://localhost:8765/oauth/callback?code=x&state=y",
        "http://localhost:9999/oauth/callback?code=x&state=y",
        "http://127.0.0.1:8765/oauth/callback?code=x&state=y",
        "http://localhost:8765/other?code=x&state=y",
        "http://localhost:8765/oauth/callback",
        "http://localhost:8765/oauth/callback?state=y",
        "http://localhost:8765/oauth/callback?code=x&error=y&state=y",
        "http://localhost:8765/oauth/callback?code=x&code=z&state=y",
        "http://localhost:8765/oauth/callback?code=x&state=y#frag",
        "http://localhost:8765/oauth/callback?code=a b&state=y",
        "http://localhost:8765/oauth/callback?code=x\x00&state=y",
        "http://localhost:8765/oauth/callback?" + "a=1&" * 600,
    ],
)
def test_an_unusable_paste_gets_a_hint_and_can_be_retried(wrong):
    attempt = oauth.PastedAuthorization({"client_id": CLIENT_ID})
    hint = attempt.check(wrong)
    assert hint is not None
    assert oauth.DEFAULT_REDIRECT_URI in hint
    assert attempt.check(redirect(attempt)) is None


@pytest.mark.parametrize("cut", ["missing", "empty", "partial"])
def test_a_cut_off_copy_is_incomplete_not_another_attempt(cut):
    attempt = oauth.PastedAuthorization({"client_id": CLIENT_ID})
    state = state_of(attempt)
    query = {
        "missing": {"state": None},
        "empty": {"state": ""},
        "partial": {"state": state[:10]},
    }[cut]
    assert attempt.check(redirect(attempt, **query)) is not None
    assert attempt.check(redirect(attempt)) is None


def test_a_redirect_from_another_attempt_ends_it():
    attempt = oauth.PastedAuthorization({"client_id": CLIENT_ID})
    with pytest.raises(ProviderError, match="oauth_state_mismatch") as caught:
        attempt.check(redirect(attempt, state="someone-elses-attempt"))
    assert_sanitized(caught.value)


def test_declining_in_slack_ends_the_attempt():
    attempt = oauth.PastedAuthorization({"client_id": CLIENT_ID})
    with pytest.raises(ProviderError, match="oauth_authorization_denied"):
        attempt.check(redirect(attempt, code=None, error="access_denied"))


async def test_a_paste_after_the_codes_lifetime_is_never_sent(exchange_client):
    now = iter([0.0, 601.0])
    attempt = oauth.PastedAuthorization(
        {"client_id": CLIENT_ID}, deadline_clock=lambda: next(now)
    )
    with pytest.raises(ProviderError, match="oauth_authorization_timeout"):
        attempt.check(redirect(attempt))
    exchange_client.api_call.assert_not_awaited()


async def test_a_failed_exchange_is_sanitized_and_never_retried(exchange_client):
    exchange_client.api_call.side_effect = RuntimeError(AUTHORIZATION_CODE + TOKEN)
    attempt = oauth.PastedAuthorization({"client_id": CLIENT_ID})
    assert attempt.check(redirect(attempt)) is None
    with pytest.raises(ProviderError) as caught:
        await attempt.finish(7)
    assert_sanitized(caught.value)
    with pytest.raises(RefusedInputError):
        await attempt.finish(7)
    assert exchange_client.api_call.await_count == 1


async def test_a_custom_registered_redirect_is_the_one_expected(exchange_client):
    custom = "http://localhost:9123/scorch/done"
    attempt = oauth.PastedAuthorization(
        {"client_id": CLIENT_ID, "redirect_uri": custom}
    )
    assert attempt.redirect_uri == custom
    default = (
        f"{oauth.DEFAULT_REDIRECT_URI}"
        f"?state={state_of(attempt)}&code={AUTHORIZATION_CODE}"
    )
    assert attempt.check(default) is not None
    assert attempt.check(redirect(attempt)) is None
    assert (await attempt.finish(7)).credentials["redirect_uri"] == custom


@pytest.mark.parametrize("extra", [".", "'", ")", '"', "%20and some more text"])
def test_anything_stuck_to_the_end_of_the_state_is_a_copy_mistake(extra):
    attempt = oauth.PastedAuthorization({"client_id": CLIENT_ID})
    hint = attempt.check(redirect(attempt, state=state_of(attempt) + extra))
    assert hint is not None
    assert "paste only the whole address" in hint
    assert attempt.check(redirect(attempt)) is None


@pytest.mark.parametrize("timeout", [0, -1, float("nan")])
async def test_a_bad_timeout_does_not_use_up_the_approval(exchange_client, timeout):
    attempt = oauth.PastedAuthorization({"client_id": CLIENT_ID})
    assert attempt.check(redirect(attempt)) is None
    with pytest.raises(RefusedInputError):
        await attempt.finish(timeout)
    exchange_client.api_call.assert_not_awaited()
    assert (await attempt.finish(7)).credentials["token"] == TOKEN
