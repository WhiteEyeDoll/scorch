"""Slack's registration: its credential fields and sign-in hooks, and the
factory that opens one SDK session per provider context."""

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import MagicMock

import pytest

from scorch.errors import ChatError, ProviderError, RefusedInputError
from scorch.providers import registry
from scorch.providers.sign_in import BrowserApproval, EnteredValues
from scorch.providers.slack import oauth, registration
from scorch.providers.slack import session as slack_session
from scorch.providers.slack.provider import SlackProvider
from tests.support.registry import recording
from tests.support.secrets import assert_sanitized
from tests.support.slack import COOKIE, LABELLED_IDENTITY, TOKEN, mock_client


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


@pytest.mark.parametrize("token", ["xoxb-private-bot-token", " xoxb-private-bot-token"])
def test_a_bot_token_is_refused_before_any_client_exists(token, monkeypatch):
    constructor = MagicMock()
    monkeypatch.setattr(registration, "open_client", constructor)
    with pytest.raises(ProviderError, match="bot_token_unsupported") as caught:
        registry.create_provider("slack", {"token": token})
    assert caught.value.meaning == "setup_required"
    assert "private-bot-token" not in str(caught.value)
    constructor.assert_not_called()


@pytest.mark.parametrize("cookie", [None, COOKIE])
async def test_slack_registry_preserves_credentials_json_and_lazily_constructs_client(
    cookie, monkeypatch
):
    client = mock_client()
    events = []

    constructor = MagicMock(
        side_effect=lambda token, *, cookie, timeout: recording(client, events)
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
            "xoxc-browser" if cookie else TOKEN,
            cookie=cookie,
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
    async def context(token, *, cookie, timeout):
        async with slack_session.open_client(
            token, cookie=cookie, timeout=timeout
        ) as client:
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
        constructor.assert_called_once_with(TOKEN, cookie=None, timeout=30.0)
        assert len(sessions) == 1
        assert sessions[0].closed
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("phase", ["enter", "exit"])
async def test_slack_factory_sanitizes_only_session_entry_and_exit_failures(
    phase, monkeypatch
):
    events = []

    @asynccontextmanager
    async def context(token, *, cookie, timeout):
        events.append("enter")
        if phase == "enter":
            raise RuntimeError(TOKEN + COOKIE)
        yield mock_client()
        events.append("exit")
        raise RuntimeError(TOKEN + COOKIE)

    monkeypatch.setattr(registration, "open_client", MagicMock(side_effect=context))
    manager = registry.create_provider("slack", {"token": TOKEN})
    # The context's exit is what must fail, so the whole block is inside.
    with pytest.raises(ProviderError) as caught:  # noqa: PT012
        async with manager as provider:
            assert phase == "exit"
            assert isinstance(provider, SlackProvider)
            events.append("body")
    assert caught.value.code == "request_failed"
    assert caught.value.__cause__ is None
    assert_sanitized(caught.value)
    assert events == (["enter"] if phase == "enter" else ["enter", "body", "exit"])


async def test_slack_factory_passes_session_chat_errors_through_unchanged(
    monkeypatch,
):
    error = ProviderError("custom_session_refusal")

    class RefusedSession:
        async def __aenter__(self):
            raise error

        async def __aexit__(self, *exc_info):
            pytest.fail("A session that never opened must not be exited")

    monkeypatch.setattr(
        registration, "open_client", MagicMock(return_value=RefusedSession())
    )
    with pytest.raises(ProviderError) as caught:
        async with registry.create_provider("slack", {"token": TOKEN}):
            pytest.fail("A failed session entry must not yield a provider")
    assert caught.value is error


def test_slack_offers_the_app_then_a_token_then_a_browser_session():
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


def test_slack_limits_leave_setup_and_options_to_others():
    # Permissions are settled at sign-in, and the CLI states its own options;
    # the limits are Slack's facts for running a cleanup.
    assert not [
        limit
        for limit in registration.REGISTRATION.platform_limits
        if "permission" in limit or ":read" in limit or "--" in limit
    ]
