import pytest
from aiohttp import web

from scorch.cleanup import MessageCleanup
from scorch.errors import ProviderError
from scorch.providers.models import Channel
from scorch.providers.slack import session as slack_session
from scorch.providers.slack.provider import SlackProvider
from tests.providers.slack.transport.support import BODY, server
from tests.support.secrets import assert_sanitized
from tests.support.slack import (
    READ_SCOPES,
    TOKEN,
    TOKEN_ONLY,
    auth_test_body,
    conversation_row,
)


async def test_real_sdk_enumeration_binds_types_archive_and_workspace_on_every_page():
    calls = []

    async def handler(request):
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        calls.append((request.path, dict(request.query)))
        if request.path == "/api/auth.test":
            return web.json_response(auth_test_body())
        assert request.path == "/api/conversations.list"
        assert request.method == "GET"
        cursor = request.query.get("cursor")
        rows = []
        if cursor is None:
            rows = [conversation_row("C123", "general", is_archived=True)]
            next_cursor = "short="
        elif cursor == "short=":
            next_cursor = "empty="
        else:
            assert cursor == "empty="
            rows = [
                conversation_row("C456", "private", "private_channel"),
                conversation_row("D789", kind="im"),
                conversation_row("G999", "mpdm-first.user--second-1", "mpim"),
            ]
            next_cursor = ""
        return web.json_response(
            {
                "ok": True,
                "channels": rows,
                "context_team_id": "T123",
                "response_metadata": {"next_cursor": next_cursor},
            },
            headers={"x-OAUTH-scopes": READ_SCOPES},
        )

    async with (
        server(handler) as base_url,
        slack_session.open_client(TOKEN_ONLY) as client,
    ):
        client.base_url = base_url
        found = await SlackProvider(client).resolve_channels(
            ["set:all"], exclude=["set:group_direct_messages"]
        )
        assert found == [
            Channel(id="D789", name="dm:U456", kind="direct"),
            Channel(id="C123", name="general", kind="public"),
            Channel(id="C456", name="private", kind="private"),
        ]
    assert calls == [("/api/auth.test", {})] + [
        (
            "/api/conversations.list",
            {
                "types": "public_channel,private_channel,im,mpim",
                "exclude_archived": "0",
                "limit": "200",
                "team_id": "T123",
            }
            | ({"cursor": cursor} if cursor else {}),
        )
        for cursor in (None, "short=", "empty=")
    ]


@pytest.mark.parametrize("scopes", [None, "channels:read", "read,post,client"])
async def test_real_sdk_missing_scope_evidence_fails_instead_of_filtered_results(
    scopes,
):
    paths = []

    async def handler(request):
        paths.append(request.path)
        if request.path == "/api/auth.test":
            return web.json_response(auth_test_body())
        assert request.path == "/api/conversations.list"
        return web.json_response(
            {"ok": True, "channels": [conversation_row("C123", "general")]},
            headers={"X-OAuth-Scopes": scopes} if scopes is not None else {},
        )

    async with (
        server(handler) as base_url,
        slack_session.open_client(TOKEN_ONLY) as client,
    ):
        client.base_url = base_url
        with pytest.raises(ProviderError) as caught:
            await SlackProvider(client).resolve_channels(["*"])
        assert caught.value.code == (
            "missing_scope" if scopes is not None else "channel_scopes_unverified"
        )
        diagnostic = str(caught.value)
        if scopes == "channels:read":
            assert "groups:read" in diagnostic
            assert "channels:read" not in diagnostic
        elif scopes is not None:
            assert "channels:read, groups:read" in diagnostic
        assert_sanitized(caught.value, BODY)
    assert paths == ["/api/auth.test", "/api/conversations.list"]


async def test_real_sdk_scope_refusal_reports_requirements_without_response_details():
    paths = []

    async def handler(request):
        paths.append(request.path)
        if request.path == "/api/auth.test":
            return web.json_response(auth_test_body())
        assert request.path == "/api/conversations.list"
        return web.json_response(
            {
                "ok": False,
                "error": "missing_scope",
                "needed": "private_needed_scope",
                "provided": TOKEN,
            },
            headers={"X-OAuth-Scopes": "private_scope_header"},
        )

    async with (
        server(handler) as base_url,
        slack_session.open_client(TOKEN_ONLY) as client,
    ):
        client.base_url = base_url
        with pytest.raises(ProviderError) as caught:
            await SlackProvider(client).resolve_channels(["set:public_channels"])
        assert caught.value.code == "missing_scope"
        diagnostic = str(caught.value)
        assert "channels:read" in diagnostic
        assert "private_needed_scope" not in diagnostic
        assert "private_scope_header" not in diagnostic
        assert caught.value.outcome != "refused"
        assert caught.value.fallback != "redact"
        assert_sanitized(caught.value, BODY)
    assert paths == ["/api/auth.test", "/api/conversations.list"]


@pytest.mark.parametrize(
    ("changed_user", "changed_team"), [("U123", "T999"), ("U999", "T123")]
)
async def test_caller_owned_sdk_token_change_cannot_cross_resolution_context(
    changed_user, changed_team
):
    paths = []
    changed_token = "xoxp-other-synthetic-token"

    async def handler(request):
        paths.append(request.path)
        authorization = request.headers["Authorization"]
        if request.path == "/api/auth.test":
            if authorization == f"Bearer {TOKEN}":
                user_id, team_id = "U123", "T123"
            else:
                assert authorization == f"Bearer {changed_token}"
                user_id, team_id = changed_user, changed_team
            return web.json_response(auth_test_body(user_id=user_id, team_id=team_id))
        if request.path == "/api/conversations.list":
            assert authorization == f"Bearer {TOKEN}"
            assert request.query["team_id"] == "T123"
            # The embedding caller owns and can mutate the client between awaits.
            client.token = changed_token
            return web.json_response(
                {
                    "ok": True,
                    "channels": [conversation_row("C123", context_team_id="T123")],
                },
                headers={"X-OAuth-Scopes": READ_SCOPES},
            )
        assert request.path == "/api/users.info"
        assert authorization == f"Bearer {changed_token}"
        return web.json_response(
            {"ok": True, "user": {"id": changed_user, "team_id": changed_team}}
        )

    async with (
        server(handler) as base_url,
        slack_session.open_client(TOKEN_ONLY) as client,
    ):
        client.base_url = base_url
        cleanup = MessageCleanup(SlackProvider(client))
        # The listing verifies the account again and stops before any search.
        with pytest.raises(ProviderError, match="channel_identity_mismatch") as caught:
            await cleanup.discover(["set:public_channels"])
        assert_sanitized(caught.value, BODY)
        assert changed_token not in str(caught.value)
        assert client.session is not None
        assert not client.session.closed
    assert paths == [
        "/api/auth.test",
        "/api/conversations.list",
        "/api/auth.test",
        "/api/users.info",
        "/api/auth.test",
    ]
