"""Slack's registration: its credential fields and sign-in hooks, and the
factory that opens one SDK session per provider context."""

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import MagicMock

import pytest

from scorch.errors import ChatError, RefusedInputError
from scorch.providers import registry
from scorch.providers.sign_in import BrowserApproval, EnteredValues
from scorch.providers.slack import oauth, registration
from scorch.providers.slack import session as slack_session
from scorch.providers.slack.provider import SlackProvider
from scorch.providers.slack.session import SlackCredentials
from tests.support.registry import recording
from tests.support.secrets import assert_sanitized
from tests.support.slack import (
    COOKIE,
    LABELLED_IDENTITY,
    TOKEN,
    TOKEN_ONLY,
    mock_client,
)


def test_slack_is_registered_with_its_own_registration():
    assert registry.registration_of("slack") is registration.REGISTRATION


@pytest.mark.parametrize(
    "credentials",
    [
        {},
        {"token": ""},
        {"token": " "},
        {"token": 123},
        {"token": f"{TOKEN}\r"},
        {"token": f"{TOKEN}\n"},
        {"token": f"{TOKEN}\t"},
        {"token": f"{TOKEN}\x00"},
        {"token": f"{TOKEN}\x1f"},
        {"token": f"{TOKEN}\x7f"},
        {"token": "xoxc-browser"},
        {"token": "xoxc-browser", "cookie": " "},
        {"token": TOKEN, "cookie": None},
        {"token": TOKEN, "cookie": 123},
        {"token": TOKEN, "cookie": f"d={COOKIE}; extra=value"},
        *[
            {"token": TOKEN, "cookie": f"{COOKIE}{control}"}
            for control in "\r\n\t\x00\x1f\x7f"
        ],
    ],
)
def test_slack_registry_invalid_config_has_no_secret_leak_or_client_creation(
    credentials, monkeypatch
):
    constructor = MagicMock()
    monkeypatch.setattr(registration, "open_client", constructor)
    with pytest.raises(RefusedInputError) as caught:
        registry.create_provider("slack", credentials)
    assert isinstance(caught.value, ChatError)
    assert_sanitized(caught.value)
    constructor.assert_not_called()


@pytest.mark.parametrize(
    "credentials", [{"token": ""}, {"token": " ", "cookie": COOKIE}]
)
def test_a_missing_token_is_refused_as_one_and_not_for_a_cookie(credentials):
    with pytest.raises(RefusedInputError) as caught:
        registry.create_provider("slack", credentials)
    assert "token" in str(caught.value)
    assert "cookie" not in str(caught.value)


@pytest.mark.parametrize("token", ["xoxb-private-bot-token", " xoxb-private-bot-token"])
def test_a_bot_token_is_refused_before_any_client_exists(token, monkeypatch):
    constructor = MagicMock()
    monkeypatch.setattr(registration, "open_client", constructor)
    with pytest.raises(RefusedInputError, match="bot_token_unsupported") as caught:
        registry.create_provider("slack", {"token": token})
    assert "private-bot-token" not in str(caught.value)
    # Coded and meaning as auth.test's refusal of a bot token is.
    assert (caught.value.provider_code, caught.value.meaning) == (
        "bot_token_unsupported",
        "setup_required",
    )
    constructor.assert_not_called()


@pytest.mark.parametrize("cookie", [None, COOKIE])
async def test_slack_registry_preserves_credentials_json_and_lazily_constructs_client(
    cookie, monkeypatch
):
    client = mock_client()
    events = []

    constructor = MagicMock(
        side_effect=lambda credentials, *, timeout: recording(client, events)
    )
    monkeypatch.setattr(registration, "open_client", constructor)
    credentials = {"token": f" {'xoxc-browser' if cookie else TOKEN} "}
    if cookie:
        credentials["cookie"] = f" {cookie} "
    manager = registry.create_provider("slack", credentials, timeout=4.5)
    constructor.assert_not_called()

    async with manager as provider:
        assert isinstance(provider, SlackProvider)
        constructor.assert_called_once_with(
            SlackCredentials(token="xoxc-browser" if cookie else TOKEN, cookie=cookie),
            timeout=4.5,
        )
        assert await provider.get_identity() == LABELLED_IDENTITY
    constructor.assert_called_once()
    assert events == ["enter", "exit"]


@pytest.mark.parametrize("outcome", ["success", "error", "cancel"])
async def test_slack_factory_owns_real_session_lifecycle(outcome, monkeypatch):
    sessions = []
    entered = asyncio.Event()
    waiting = asyncio.Event()

    @asynccontextmanager
    async def context(credentials, *, timeout):
        async with slack_session.open_client(credentials, timeout=timeout) as client:
            session = client.session
            assert session is not None
            sessions.append(session)
            yield client

    constructor = MagicMock(side_effect=context)
    monkeypatch.setattr(registration, "open_client", constructor)
    manager = registry.create_provider("slack", {"token": TOKEN})
    constructor.assert_not_called()
    assert sessions == []

    providers = []

    async def use_provider():
        async with manager as provider:
            providers.append(provider)
            entered.set()
            await waiting.wait()
            if outcome == "error":
                raise RuntimeError(TOKEN + COOKIE)

    task = asyncio.create_task(use_provider())
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        assert len(providers) == 1
        assert isinstance(providers[0], SlackProvider)
        assert len(sessions) == 1
        assert not sessions[0].closed
        if outcome == "cancel":
            task.cancel()
        else:
            waiting.set()
        if outcome == "success":
            await task
        elif outcome == "cancel":
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            # A consumer exception is not a Slack failure: it propagates unchanged
            # (the CLI sanitizes its own output) while the session still closes.
            with pytest.raises(RuntimeError) as caught:
                await task
            assert str(caught.value) == TOKEN + COOKIE
        constructor.assert_called_once_with(TOKEN_ONLY, timeout=30.0)
        assert len(sessions) == 1
        assert sessions[0].closed
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_slack_offers_the_app_then_a_browser_session():
    registered = registry.registration_of("slack")
    assert [method.name for method in registered.sign_in] == [
        "app",
        "browser-session",
    ]
    assert [method.renews for method in registered.sign_in] == [True, False]


def test_slack_browser_session_asks_for_its_token_and_cookie_hidden():
    registered = registry.registration_of("slack")
    session = registered.method("browser-session")
    assert session is not None
    assert isinstance(session.flow, EnteredValues)
    session_token, cookie = session.flow.fields
    assert (session_token.key, cookie.key) == ("token", "cookie")
    assert all(
        field.required and field.secret and field.applies({})
        for field in (session_token, cookie)
    )
    assert "xoxc" in session_token.label
    assert "xoxd" in cookie.label


def test_slack_app_method_names_the_slack_sign_in_hooks():
    app = registry.registration_of("slack").method("app")
    assert app is not None
    approval = app.flow
    assert isinstance(approval, BrowserApproval)
    # The app's settings, neither secret; the redirect URI may be left out.
    assert [(field.key, field.required, field.secret) for field in approval.fields] == [
        ("client_id", True, False),
        ("redirect_uri", False, False),
    ]
    assert approval.authorize is oauth.authorize
    assert approval.refresh is oauth.refresh
    assert approval.start_pasted is oauth.PastedAuthorization


@pytest.mark.parametrize(
    "details",
    [
        ("set or pattern", "hundreds of channels", "takes longer"),
        ("browser session", "reactions", "slow"),
        ("Archived channels stay in scope", "messages", "exclude set:archived"),
    ],
)
def test_slack_limits_name_what_they_slow_or_refuse(details):
    assert any(
        all(detail in limit for detail in details)
        for limit in registration.REGISTRATION.platform_limits
    )


def test_slack_limits_leave_setup_to_sign_in():
    # Permissions are settled at sign-in; the limits are Slack's facts for
    # running a cleanup.
    assert not [
        limit
        for limit in registration.REGISTRATION.platform_limits
        if "permission" in limit or ":read" in limit
    ]
