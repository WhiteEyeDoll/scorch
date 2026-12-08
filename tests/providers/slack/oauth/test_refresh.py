import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_slack_response import AsyncSlackResponse

from scorch.errors import ProviderError, RefusedInputError
from scorch.providers.sign_in import Grant
from scorch.providers.slack import oauth
from scorch.providers.transport import RedirectRefusedError
from tests.providers.slack.oauth.support import CLIENT_ID, credentials, grant
from tests.support.secrets import (
    CLIENT_SECRET,
    REFRESH_TOKEN,
    ROTATING_TOKEN,
    TOKEN,
    assert_sanitized,
)
from tests.support.slack import (
    IDENTITY,
    oauth_access_body,
    rotated_access_body,
    sdk_response,
)


@pytest.mark.parametrize(
    "saved",
    [
        grant(expires=None),
        grant(expires=1601),
        Grant(credentials={"token": "xoxc-private-browser-token"}),
    ],
    ids=["never-expires", "not-due", "no-expiry-known"],
)
async def test_refresh_returns_the_grant_without_io_until_renewal_is_due(saved, sdk):
    assert await oauth.refresh(saved, clock=lambda: 1000) is saved
    sdk[1].assert_not_called()


@pytest.mark.parametrize("expires", [1600, 1599, 1000, 999])
async def test_refresh_rotates_a_due_token_without_sending_the_client_secret(
    expires, sdk
):
    saved = grant(expires=expires, client_secret=CLIENT_SECRET, custom="retained")
    client, factory = sdk
    client.api_call.return_value = sdk_response(rotated_access_body())
    renewed = await oauth.refresh(saved, clock=lambda: 1000)
    factory.assert_called_once_with(None, timeout=30.0, retries=False)
    client.api_call.assert_awaited_once_with(
        "oauth.v2.access",
        http_verb="POST",
        data={
            "grant_type": "refresh_token",
            "client_id": CLIENT_ID,
            "refresh_token": saved.credentials["refresh_token"],
        },
    )
    client.oauth_v2_access.assert_not_awaited()
    assert renewed == Grant(
        credentials={
            **saved.credentials,
            "token": ROTATING_TOKEN,
            "refresh_token": REFRESH_TOKEN,
        },
        expires_at=datetime.fromtimestamp(44200, UTC),
        identity=IDENTITY,
    )
    # The newly rotated grant must not trigger another immediate request.
    assert await oauth.refresh(renewed, clock=lambda: 1001) is renewed
    assert client.api_call.await_count == 1


async def test_refresh_uses_the_current_time_when_now_is_omitted(sdk):
    sdk[0].api_call.return_value = sdk_response(rotated_access_body())
    before = datetime.now(UTC)
    renewed = await oauth.refresh(grant())
    after = datetime.now(UTC)
    assert renewed.expires_at is not None
    lifetime = timedelta(seconds=43200)
    assert before + lifetime - timedelta(seconds=1) <= renewed.expires_at
    assert renewed.expires_at <= after + lifetime


@pytest.mark.parametrize(
    "changes",
    [
        {"refresh_token": ""},
        {"refresh_token": "bad\n"},
        {"client_id": "A123"},
        {"client_id": ""},
    ],
)
async def test_refresh_without_usable_renewal_details_fails_without_io(changes, sdk):
    with pytest.raises(RefusedInputError) as caught:
        await oauth.refresh(grant(**changes), clock=lambda: 1000)
    assert_sanitized(caught.value)
    sdk[1].assert_not_called()


async def test_a_due_grant_without_a_refresh_token_asks_to_reauthorize(sdk):
    saved = Grant(
        credentials={
            key: value for key, value in credentials().items() if key != "refresh_token"
        },
        expires_at=datetime.fromtimestamp(999, UTC),
        identity=IDENTITY,
    )
    with pytest.raises(RefusedInputError, match="sign in again"):
        await oauth.refresh(saved, clock=lambda: 1000)
    sdk[1].assert_not_called()


@pytest.mark.parametrize(
    "changes",
    [
        {"token_type": "bot"},
        {"access_token": "xoxb-private-bot-token"},
        {"access_token": "xoxc-private-browser-token"},
        {"access_token": None},
        {"refresh_token": ""},
        {"refresh_token": None},
        {"refresh_token": "bad\n"},
        {"expires_in": None},
        {"expires_in": 0},
        {"expires_in": -1},
        {"expires_in": True},
        {"expires_in": 3600.0},
        {"expires_in": "3600"},
        {"team": {"id": "TOTHER"}},
        {"authed_user": {"id": "UOTHER"}},
    ],
)
async def test_refresh_rejects_invalid_top_level_or_changed_exact_identity(
    changes, sdk
):
    sdk[0].api_call.return_value = sdk_response(rotated_access_body() | changes)
    with pytest.raises(ProviderError) as caught:
        await oauth.refresh(grant(), clock=lambda: 1000)
    assert_sanitized(caught.value)
    sdk[0].api_call.assert_awaited_once()


async def test_refresh_without_a_recorded_account_refuses_any_named_one(sdk):
    sdk[0].api_call.return_value = sdk_response(
        rotated_access_body() | {"team": {"id": "T123"}}
    )
    unbound = grant().model_copy(update={"identity": None})
    with pytest.raises(ProviderError, match="oauth_identity_mismatch"):
        await oauth.refresh(unbound, clock=lambda: 1000)


@pytest.mark.parametrize(
    "missing", ["refresh_token", "expires_in", "access_token", "token_type"]
)
async def test_refresh_requires_all_rotation_fields(missing, sdk):
    payload = rotated_access_body()
    del payload[missing]
    sdk[0].api_call.return_value = sdk_response(payload)
    with pytest.raises(ProviderError):
        await oauth.refresh(grant(), clock=lambda: 1000)


async def test_refresh_rejects_a_nested_oauth_access_body_instead_of_top_level_rotation(
    sdk,
):
    sdk[0].api_call.return_value = sdk_response(oauth_access_body())
    with pytest.raises(ProviderError):
        await oauth.refresh(grant(), clock=lambda: 1000)


@pytest.mark.parametrize(
    ("kind", "code"),
    [
        ("api", "oauth_request_failed"),
        ("json", "oauth_request_failed"),
        ("network", "request_failed"),
        ("redirect", "redirect_rejected"),
    ],
)
async def test_refresh_ambiguous_failures_no_retry_and_no_secret_leak(kind, code, sdk):
    errors = {
        "network": TimeoutError(REFRESH_TOKEN + TOKEN),
        "json": ValueError(REFRESH_TOKEN + TOKEN),
        "redirect": RedirectRefusedError(),
        "api": SlackApiError(
            REFRESH_TOKEN + TOKEN,
            sdk_response({"ok": False, "error": REFRESH_TOKEN + TOKEN}),
        ),
    }
    sdk[0].api_call.side_effect = errors[kind]
    with pytest.raises(ProviderError) as caught:
        await oauth.refresh(grant(), clock=lambda: 1000)
    assert caught.value.code == code
    assert_sanitized(caught.value)
    sdk[0].api_call.assert_awaited_once()
    sdk[1].assert_called_once_with(None, timeout=30.0, retries=False)


@pytest.mark.parametrize("code", ["invalid_refresh_token", "invalid_client_id"])
async def test_a_documented_refusal_is_named_with_its_fix(code, sdk):
    sdk[0].api_call.side_effect = SlackApiError(
        REFRESH_TOKEN + TOKEN, sdk_response({"ok": False, "error": code})
    )
    with pytest.raises(ProviderError) as caught:
        await oauth.refresh(grant(), clock=lambda: 1000)
    assert caught.value.code == code
    assert "sign in again" in str(caught.value)
    assert_sanitized(caught.value)
    sdk[0].api_call.assert_awaited_once()


@pytest.mark.parametrize(
    ("data", "status"),
    [
        ({"ok": False, "error": "something_new"}, 200),
        ({"ok": False, "error": ["invalid_code"]}, 200),
        ({"ok": False, "error": "invalid_code"}, 500),
        ({"ok": True, "error": "invalid_code"}, 200),
    ],
)
async def test_other_refusals_stay_generic(data, status, sdk):
    sdk[0].api_call.side_effect = SlackApiError("x", sdk_response(data, status))
    with pytest.raises(ProviderError, match="oauth_request_failed"):
        await oauth.refresh(grant(), clock=lambda: 1000)


async def test_refresh_cancel_not_converted_to_oauth_failure(sdk):
    entered = asyncio.Event()

    async def handler(*args, **kwargs):
        entered.set()
        return await asyncio.Future[AsyncSlackResponse]()

    sdk[0].api_call.side_effect = handler
    task = asyncio.create_task(oauth.refresh(grant(), clock=lambda: 1000))
    async with asyncio.timeout(5):
        await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_refresh_refuses_enterprise_grid_responses(sdk):
    sdk[0].api_call.return_value = sdk_response(
        rotated_access_body() | {"is_enterprise_install": True}
    )
    with pytest.raises(RefusedInputError, match="Enterprise Grid"):
        await oauth.refresh(grant(), clock=lambda: 1000)
