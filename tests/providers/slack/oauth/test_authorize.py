import base64
import hashlib
import socket
import ssl
import threading
import webbrowser
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import aiohttp
import pytest
from slack_sdk.errors import SlackApiError

from scorch.errors import BrowserUnavailableError, ProviderError, RefusedInputError
from scorch.providers.events import ApprovalWait, observe_approvals
from scorch.providers.models import Identity
from scorch.providers.sign_in import Grant
from scorch.providers.slack import oauth, scopes
from scorch.providers.transport import RedirectRefusedError
from tests.providers.slack.oauth.support import CLIENT_ID, BrowserFlow, credentials
from tests.support.secrets import assert_sanitized
from tests.support.slack import (
    AUTHORIZATION_CODE,
    CLIENT_SECRET,
    COOKIE,
    IDENTITY,
    REFRESH_TOKEN,
    ROTATING_TOKEN,
    SCOPE,
    TOKEN,
    oauth_access_body,
    rotated_access_body,
    sdk_response,
)


async def test_authorize_pkce_public_client_exact_contract_and_security_headers(
    monkeypatch,
):
    flow = BrowserFlow(monkeypatch)
    result = await flow.authorize()
    # A token that does not rotate never expires and has no refresh token.
    assert result == Grant(
        credentials={
            "client_id": CLIENT_ID,
            "redirect_uri": flow.redirect_uri,
            "token": TOKEN,
            "scope": SCOPE,
        },
        identity=IDENTITY,
    )
    assert flow.urls[0].startswith("https://slack.com/oauth/v2/authorize?")
    assert flow.query["user_scope"] == [SCOPE]
    assert set(flow.query) == {
        "client_id",
        "redirect_uri",
        "user_scope",
        "state",
        "code_challenge",
        "code_challenge_method",
    }
    (form,) = flow.api_requests
    assert set(form) == {
        "grant_type",
        "client_id",
        "code",
        "code_verifier",
        "redirect_uri",
    }
    assert form["client_id"] == CLIENT_ID
    assert form["redirect_uri"] == flow.redirect_uri
    assert form["code"] == AUTHORIZATION_CODE
    assert form["grant_type"] == "authorization_code"
    verifier = form["code_verifier"]
    assert 43 <= len(verifier) <= 128
    assert all(c.isalnum() or c in "-._~" for c in verifier)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    assert flow.query["code_challenge"] == [challenge]
    assert "=" not in challenge
    assert flow.query["code_challenge_method"] == ["S256"]
    assert len(flow.query["state"][0]) >= 32
    for value in (TOKEN, COOKIE, CLIENT_SECRET, AUTHORIZATION_CODE, verifier):
        assert value not in flow.urls[0]
    response = flow.outputs[0]
    assert b"200 OK" in response
    assert b"Cache-Control: no-store" in response
    assert b"Referrer-Policy: no-referrer" in response
    assert (
        b"Content-Security-Policy: default-src 'none'; frame-ancestors 'none'"
        in response
    )
    for value in (AUTHORIZATION_CODE, TOKEN, flow.query["state"][0]):
        assert value.encode() not in response
    flow.assert_closed()
    assert parse_qs(urlsplit(flow.urls[0]).query, keep_blank_values=True)["scope"] == [
        ""
    ]
    second = BrowserFlow(monkeypatch)
    await second.authorize()
    assert second.query["state"] != flow.query["state"]
    assert second.query["code_challenge"] != flow.query["code_challenge"]
    second.assert_closed()


@pytest.mark.parametrize("failing", [False, True], ids=["shown", "display-fails"])
async def test_the_wait_for_an_approval_is_reported_until_it_ends(monkeypatch, failing):
    waits: list[ApprovalWait] = []

    def observe(wait: ApprovalWait) -> None:
        waits.append(wait)
        if failing:
            raise RuntimeError("the display failed")

    flow = BrowserFlow(monkeypatch)
    with observe_approvals(observe):
        result = await flow.authorize(authorization_timeout=90.5)
    assert waits == [ApprovalWait(seconds=91), ApprovalWait()]
    # A failing display changes nothing about the sign-in.
    assert result.identity == IDENTITY


@pytest.mark.parametrize(
    ("workspace_id", "user_id"), [("TOTHER", "U123"), ("T123", "W456")]
)
async def test_authorize_preserves_exact_user_workspace_pair(
    monkeypatch, workspace_id, user_id
):
    payload = oauth_access_body()
    payload["team"]["id"] = workspace_id
    payload["authed_user"]["id"] = user_id
    flow = BrowserFlow(monkeypatch)
    result = await flow.authorize(payload)
    assert result.identity == Identity(user_id=user_id, workspace_id=workspace_id)
    flow.assert_closed()


@pytest.mark.parametrize(
    "path",
    [
        "/registered/callback",
        "/callback&scope=admin%26state%3Devil;=+/@",
        "/",
        "/.well-known/oauth/callback",
        "/oauth/callback..",
        "/oauth/.../callback",
        "/oauth/%2ehidden/callback",
        "/oauth/%252e/callback",
    ],
)
async def test_registered_custom_fixed_localhost_uri(monkeypatch, path):
    flow = BrowserFlow(monkeypatch, path=path)
    uri = flow.redirect_uri
    # The browser's request to exactly this path finishes the sign-in.
    result = await flow.authorize()
    assert result.credentials["redirect_uri"] == uri
    assert flow.query["redirect_uri"] == [uri]
    assert flow.api_requests[0]["redirect_uri"] == uri
    assert flow.query["user_scope"] == [SCOPE]
    assert len(flow.query["state"]) == 1
    assert parse_qs(urlsplit(flow.urls[0]).query, keep_blank_values=True)["scope"] == [
        ""
    ]
    flow.assert_closed()


@pytest.mark.parametrize("raises", [False, True])
async def test_browser_failure_is_safe_and_closes_listener(monkeypatch, raises):
    flow = BrowserFlow(monkeypatch, False)
    launches = []

    def fail(url):
        # The default opener may block, so it runs off the event loop's thread.
        launches.append(threading.current_thread() is threading.main_thread())
        assert url.startswith("https://slack.com/oauth/v2/authorize?")
        if raises:
            raise RuntimeError(CLIENT_SECRET + TOKEN + AUTHORIZATION_CODE)
        return False

    monkeypatch.setattr(webbrowser, "open", fail)
    # A distinct type lets the CLI point at --no-browser.
    with pytest.raises(
        BrowserUnavailableError, match="Could not open a browser"
    ) as caught:
        await oauth.authorize(
            {"client_id": CLIENT_ID, "redirect_uri": flow.redirect_uri}
        )
    assert launches == [False]
    assert_sanitized(caught.value)
    flow.factory.assert_not_called()
    flow.assert_closed()


async def test_a_busy_port_is_safe_and_does_not_open_browser(monkeypatch):
    flow = BrowserFlow(monkeypatch, False)
    with socket.socket() as squatter:
        squatter.bind(("127.0.0.1", flow.port))
        squatter.listen()
        with pytest.raises(ProviderError, match="oauth_callback_unavailable") as caught:
            await flow.authorize()
    assert_sanitized(caught.value)
    assert not flow.urls
    flow.factory.assert_not_called()


async def test_a_machine_without_ipv6_listens_on_127_0_0_1_only(monkeypatch):
    flow = BrowserFlow(monkeypatch)
    monkeypatch.setattr(socket, "has_ipv6", False)
    assert (await flow.authorize()).credentials["token"] == TOKEN
    flow.assert_closed()


@pytest.mark.parametrize(
    ("kind", "code"),
    [
        ("http", "oauth_request_failed"),
        ("redirect", "redirect_rejected"),
        ("json", "oauth_request_failed"),
        ("deep_json", "oauth_request_failed"),
        ("api", "oauth_request_failed"),
        ("shape", "oauth_request_failed"),
        ("network", "request_failed"),
    ],
)
async def test_exchange_failures_are_sanitized_and_never_retried(
    monkeypatch, kind, code
):
    flow = BrowserFlow(monkeypatch)

    def handler(form):
        if kind == "network":
            raise aiohttp.ClientConnectionError(
                CLIENT_SECRET + AUTHORIZATION_CODE + TOKEN
            )
        if kind == "http":
            return sdk_response({"ok": True, "secret": CLIENT_SECRET + TOKEN}, 500)
        if kind == "redirect":
            raise RedirectRefusedError
        if kind == "json":
            raise ValueError(CLIENT_SECRET + TOKEN)
        if kind == "deep_json":
            raise RecursionError(CLIENT_SECRET + TOKEN)
        if kind == "shape":
            return sdk_response([CLIENT_SECRET, TOKEN])
        raise SlackApiError(
            CLIENT_SECRET + TOKEN,
            sdk_response({"ok": False, "error": CLIENT_SECRET + TOKEN}),
        )

    with pytest.raises(ProviderError) as caught:
        await flow.authorize(handler=handler)
    assert caught.value.code == code
    assert_sanitized(caught.value)
    assert len(flow.api_requests) == 1
    flow.assert_closed()


@pytest.mark.parametrize(
    "change",
    [
        {"team": None},
        {"team": {"id": ""}},
        {"team": {"id": "E123"}},
        {"authed_user": None},
        # A bot-only install: its top-level token is never taken for the user's.
        {
            "authed_user": None,
            "token_type": "bot",
            "access_token": "xoxb-private-bot-token",
            "scope": SCOPE,
        },
        {"authed_user": {"id": "B123"}},
        {"authed_user": {"id": ""}},
        {"authed_user": {"token_type": "bot"}},
        {"authed_user": {"access_token": "xoxb-private-bot-token"}},
        {"authed_user": {"access_token": "xoxc-private-browser-token"}},
        {"authed_user": {"access_token": "xoxe.xoxb-private-bot-token"}},
        {"authed_user": {"access_token": TOKEN + "\n"}},
        {"authed_user": {"access_token": "xoxp-"}},
        {"authed_user": {"scope": "search:read"}},
        {"authed_user": {"scope": None}},
        {"authed_user": {"refresh_token": REFRESH_TOKEN}},
        {"authed_user": {"expires_in": 3600}},
        {"authed_user": {"refresh_token": "", "expires_in": 3600}},
        {"authed_user": {"refresh_token": REFRESH_TOKEN, "expires_in": 0}},
        {"authed_user": {"refresh_token": REFRESH_TOKEN, "expires_in": True}},
        {"authed_user": {"refresh_token": REFRESH_TOKEN, "expires_in": "3600"}},
    ],
)
async def test_invalid_initial_user_identity_scopes_or_rotation(monkeypatch, change):
    payload = oauth_access_body()
    for key, value in change.items():
        if key == "authed_user" and isinstance(value, dict):
            payload[key].update(value)
        else:
            payload[key] = value
    flow = BrowserFlow(monkeypatch)
    with pytest.raises(ProviderError) as caught:
        await flow.authorize(payload)
    assert_sanitized(caught.value)
    flow.assert_closed()


async def test_initial_rotation_nested_under_authed_user(monkeypatch):
    payload = oauth_access_body()
    payload["authed_user"].update(rotated_access_body())
    flow = BrowserFlow(monkeypatch)
    result = await flow.authorize(payload, clock=lambda: 1000.75)
    assert result == Grant(
        credentials=credentials(
            token=ROTATING_TOKEN,
            refresh_token=REFRESH_TOKEN,
            redirect_uri=flow.redirect_uri,
        ),
        expires_at=datetime.fromtimestamp(44200, UTC),
        identity=IDENTITY,
    )
    flow.assert_closed()


async def test_enterprise_grid_installs_are_refused_with_a_clear_message(monkeypatch):
    payload = oauth_access_body()
    payload["is_enterprise_install"] = True
    flow = BrowserFlow(monkeypatch)
    with pytest.raises(RefusedInputError, match="Enterprise Grid"):
        await flow.authorize(payload)
    flow.assert_closed()


async def test_email_scope_is_optional_at_authorization(monkeypatch):
    granted = [scope for scope in scopes.USER_SCOPES if scope != "users:read.email"]
    payload = oauth_access_body()
    payload["authed_user"]["scope"] = ",".join(granted)
    flow = BrowserFlow(monkeypatch)
    result = await flow.authorize(payload)
    assert result.credentials["scope"] == ",".join(granted)
    flow.assert_closed()


@pytest.mark.parametrize("required", scopes.REQUIRED_SCOPES)
async def test_every_other_scope_is_still_required(monkeypatch, required):
    payload = oauth_access_body()
    payload["authed_user"]["scope"] = ",".join(
        scope for scope in scopes.USER_SCOPES if scope != required
    )
    flow = BrowserFlow(monkeypatch)
    with pytest.raises(ProviderError, match="oauth_missing_scopes"):
        await flow.authorize(payload)
    flow.assert_closed()


async def test_a_certificate_failure_in_the_exchange_says_so(monkeypatch):
    flow = BrowserFlow(monkeypatch)

    def handler(form):
        raise ssl.SSLCertVerificationError(
            1, CLIENT_SECRET + AUTHORIZATION_CODE + TOKEN
        )

    with pytest.raises(ProviderError, match="request_failed") as caught:
        await flow.authorize(handler=handler)
    assert "TLS certificate" in str(caught.value)
    assert_sanitized(caught.value)
    assert len(flow.api_requests) == 1
    flow.assert_closed()
