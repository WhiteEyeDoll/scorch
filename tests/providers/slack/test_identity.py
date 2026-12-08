import pytest

from scorch.errors import ProviderError, RefusedInputError
from scorch.providers.models import Identity
from scorch.providers.slack.identity import get_identity
from scorch.providers.slack.provider import SlackProvider
from scorch.providers.slack.scopes import USER_SCOPES
from tests.support.secrets import assert_sanitized
from tests.support.slack import (
    api_error,
    auth_test,
    mock_client,
    sdk_response,
    users_info,
)


@pytest.mark.parametrize(
    "email", ["alice@example.test", "Alice.Example+cleanup@sub.example.test"]
)
async def test_identity_uses_full_profile_email_not_auth_username(email):
    client = mock_client()
    client.users_info.return_value = users_info(email=email)
    identity = await get_identity(client)
    assert identity.user == email
    assert identity.workspace == "team"
    assert identity.user_id == "U123"
    assert identity.workspace_id == "T123"
    client.users_info.assert_awaited_once_with(user="U123")


@pytest.mark.parametrize("profile", [{}, {"email": ""}, {"email": None}])
async def test_missing_email_does_not_substitute_username(profile):
    client = mock_client()
    client.users_info.return_value = sdk_response(
        {"ok": True, "user": {"id": "U123", "profile": profile}}
    )
    assert (await get_identity(client)).user is None


async def test_missing_email_scope_keeps_verified_ids_and_workspace_name():
    client = mock_client()
    client.users_info.side_effect = api_error("missing_scope")
    identity = await get_identity(client)
    assert identity.user is None
    assert identity.user_id == "U123"
    assert identity.workspace == "team"
    # Without users.info, the account's role is unknown too.
    assert identity.may_delete_others is None


@pytest.mark.parametrize(
    ("roles", "may_delete_others"),
    [
        ({"is_admin": True, "is_owner": False}, True),
        ({"is_admin": False, "is_owner": True}, True),
        ({"is_admin": False, "is_owner": False}, False),
        ({"is_admin": False}, False),
        ({}, None),
    ],
)
async def test_an_admin_or_owner_may_delete_others_messages(roles, may_delete_others):
    client = mock_client()
    client.users_info.return_value = sdk_response(
        {"ok": True, "user": {"id": "U123", "profile": {}, **roles}}
    )
    assert (await get_identity(client)).may_delete_others is may_delete_others


@pytest.mark.parametrize("flag", ["yes", 1, None])
async def test_a_malformed_role_is_a_malformed_identity(flag):
    client = mock_client()
    client.users_info.return_value = sdk_response(
        {"ok": True, "user": {"id": "U123", "is_admin": flag}}
    )
    with pytest.raises(ProviderError) as caught:
        await get_identity(client)
    assert caught.value.code == "invalid_identity"


@pytest.mark.parametrize(
    "user",
    [
        None,
        {},
        {"id": "U999"},
        {"id": "U123", "team_id": "T999"},
        {"id": "U123", "profile": None},
        {"id": "U123", "profile": {"email": 123}},
        {"id": "U123", "profile": {"email": "username"}},
        {"id": "U123", "profile": {"email": "alice@@example.test"}},
        {"id": "U123", "profile": {"email": "alice@example.test\n"}},
        {"id": "U123", "profile": {"email": "alice@example.test\x1b[2J"}},
    ],
)
async def test_invalid_or_mismatched_profile_stops_without_mutation(user):
    client = mock_client()
    client.users_info.return_value = sdk_response({"ok": True, "user": user})
    with pytest.raises(ProviderError, match="invalid_identity") as caught:
        await get_identity(client)
    assert caught.value.outcome != "refused"
    assert_sanitized(caught.value)
    client.chat_delete.assert_not_awaited()
    client.chat_update.assert_not_awaited()


@pytest.mark.parametrize(
    "error",
    [
        api_error("invalid_auth"),
        api_error("ratelimited", status=429),
        TimeoutError("private-token"),
    ],
)
async def test_non_scope_profile_failures_are_not_silently_ignored(error):
    client = mock_client()
    client.users_info.side_effect = error
    with pytest.raises(ProviderError) as caught:
        await get_identity(client)
    assert caught.value.outcome != "refused"
    assert_sanitized(caught.value)
    assert "private-token" not in str(caught.value)


def test_oauth_requests_user_profile_and_email_scopes():
    assert {"users:read", "users:read.email"} <= set(USER_SCOPES)


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        *[
            ({"team_id": team_id}, "invalid_workspace")
            for team_id in (None, "", "W123", "T123 ", 123)
        ],
        *[({"team": team}, "invalid_identity") for team in (None, 5, ["t"])],
    ],
)
async def test_a_malformed_workspace_stops_before_the_profile_lookup(fields, code):
    client = mock_client()
    client.auth_test.return_value = auth_test(**fields)
    with pytest.raises(ProviderError) as caught:
        await get_identity(client)
    assert caught.value.code == code
    assert caught.value.outcome != "refused"
    assert_sanitized(caught.value)
    client.users_info.assert_not_awaited()


@pytest.mark.parametrize(
    "fields", [{"enterprise_id": "E123"}, {"is_enterprise_install": True}]
)
async def test_enterprise_grid_identities_are_refused_before_profile_lookup(fields):
    client = mock_client()
    client.auth_test.return_value = auth_test(**fields)
    with pytest.raises(RefusedInputError, match="Enterprise Grid"):
        await get_identity(client)
    client.users_info.assert_not_awaited()


@pytest.mark.parametrize("bot_id", ["B123", "", 0])
async def test_a_bot_token_is_refused_before_profile_lookup(bot_id):
    # A bot token without its usual prefix still signs in as the bot.
    client = mock_client()
    client.auth_test.return_value = auth_test(bot_id=bot_id)
    with pytest.raises(ProviderError, match="bot_token_unsupported") as caught:
        await SlackProvider(client).get_identity()
    assert caught.value.meaning == "setup_required"
    assert_sanitized(caught.value)
    client.users_info.assert_not_awaited()


@pytest.mark.parametrize(
    "fields", [{"enterprise_id": ""}, {"enterprise_id": None}, {"bot_id": None}]
)
async def test_absent_or_empty_enterprise_id_is_an_ordinary_workspace(fields):
    client = mock_client()
    client.auth_test.return_value = auth_test(**fields)
    assert (await get_identity(client)).workspace_id == "T123"


async def test_a_session_checks_the_account_every_time_but_reads_each_email_once():
    client = mock_client()
    client.users_info.return_value = users_info(email="alice@example.test")
    provider = SlackProvider(client)
    first = await provider.get_identity()
    second = await provider.get_identity()
    assert first == second
    assert first.user == "alice@example.test"
    assert client.auth_test.await_count == 2
    client.users_info.assert_awaited_once_with(user="U123")
    # Another account signed in to the same session has its own email read.
    other = Identity(user_id="U999", workspace_id="T123")
    client.auth_test.return_value = auth_test(other)
    client.users_info.return_value = users_info(other, email="bo@example.test")
    third = await provider.get_identity()
    assert (third.user_id, third.user) == ("U999", "bo@example.test")
    assert client.users_info.await_count == 2


async def test_an_email_lookup_that_fails_is_not_remembered():
    client = mock_client()
    client.users_info.side_effect = [
        api_error("internal_error"),
        users_info(email="a@example.test"),
    ]
    provider = SlackProvider(client)
    with pytest.raises(ProviderError):
        await provider.get_identity()
    assert (await provider.get_identity()).user == "a@example.test"
