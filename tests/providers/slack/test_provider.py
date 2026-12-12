from datetime import UTC, date, datetime

import pytest

from scorch.errors import ProviderError
from scorch.providers.capabilities import CHANGES
from scorch.providers.conformance import implements
from scorch.providers.models import (
    Channel,
    Identity,
)
from scorch.providers.slack.provider import SlackProvider
from tests.support.items import excluding
from tests.support.secrets import assert_sanitized
from tests.support.slack import (
    CHANNEL,
    COOKIE,
    FIRST,
    IDENTITY,
    LABELLED_IDENTITY,
    TOKEN,
    discovery_client,
    history_row,
    message,
    mock_client,
    sdk_response,
    search_hit,
    search_request,
)


def test_slack_makes_every_change_scorch_makes_but_deleting_scheduled_messages():
    # Slack has no public way to read or delete a message scheduled in its app.
    provider = SlackProvider(mock_client())
    made = {change for change in CHANGES if implements(provider, change)}
    assert made == set(CHANGES) - {"scheduled_message_delete"}


async def test_identity_mapping_and_caller_owned_session():
    client = mock_client()
    provider = SlackProvider(client)
    assert not hasattr(provider, "__aenter__")
    assert not hasattr(provider, "__aexit__")
    assert await provider.get_identity() == LABELLED_IDENTITY
    client.users_info.assert_awaited_once_with(user="U123")
    # Resolution verifies the account again, without reading its labels.
    assert await provider.resolve_channels(["C123"]) == [CHANNEL]
    assert client.auth_test.await_count == 2
    client.users_info.assert_awaited_once()
    client.session.close.assert_not_awaited()
    assert not client.session.closed


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"user_id": "U123"},
        {"user_id": "B123", "team_id": "T123"},
        {"user_id": 123, "team_id": "T123"},
        {"user_id": "U123", "team_id": " "},
        {"user_id": "U123", "team_id": 123},
        {"user_id": "U123", "team_id": "T123", "team": []},
    ],
)
async def test_invalid_identity_is_sanitized(data):
    client = mock_client()
    client.auth_test.return_value = sdk_response({"ok": True, **data})
    with pytest.raises(ProviderError) as caught:
        await SlackProvider(client).get_identity()
    assert caught.value.outcome != "refused"
    assert_sanitized(caught.value)


@pytest.mark.parametrize("listing", ["messages", "files", "reactions"])
async def test_an_unresolved_channel_is_never_listed(listing):
    client = mock_client()
    provider = SlackProvider(client)
    listings = {
        "messages": lambda: provider.list_messages(IDENTITY, [CHANNEL]),
        "files": lambda: provider.list_files(
            IDENTITY, [CHANNEL], files_scope="channels"
        ),
        "reactions": lambda: provider.list_reactions(IDENTITY, [CHANNEL]),
    }
    with pytest.raises(ProviderError, match="channel_not_resolved"):
        await listings[listing]()
    assert client.mock_calls == []


async def test_dm_search_target_and_authoritative_metadata_exact_utc_time():
    timestamp = "0001704153599.999999"

    client = discovery_client(
        [search_hit(timestamp, channel="D123", text="search")],
        records=[history_row(timestamp, text="authoritative")],
    )
    provider = SlackProvider(client)
    channels = await provider.resolve_channels(["D123"])
    # A caller-supplied display name must not replace the resolved DM scope.
    found = await provider.list_messages(
        IDENTITY,
        [Channel(id="D123", name="other")],
        bounds=excluding(before=date(2024, 1, 2)),
    )
    assert channels[0].id == "D123"
    assert found[0].id == timestamp
    assert found[0].created_at == datetime(2024, 1, 1, 23, 59, 59, 999999, tzinfo=UTC)
    assert found[0].text == "authoritative"
    client.search_messages.assert_awaited_once_with(
        **search_request("from:<@U123> in:<@U456> before:2024-01-03")
    )
    assert await provider.delete_message(found[0]) == "deleted"
    client.chat_delete.assert_awaited_once_with(channel="D123", ts=timestamp)


@pytest.mark.parametrize(
    "data",
    [
        {"ok": True},
        {"ok": True, "channel": "C999", "ts": FIRST},
        {"ok": True, "channel": "C123", "ts": FIRST + "0"},
        {"ok": True, "channel": "C123", "ts": float(FIRST)},
        {"ok": True, "channel": None, "ts": FIRST},
        {"ok": False, "error": "message_not_found"},
    ],
)
async def test_delete_requires_exact_success_identity(data):
    client = mock_client()
    client.chat_delete.side_effect = None
    client.chat_delete.return_value = sdk_response(data)
    with pytest.raises(ProviderError) as caught:
        await SlackProvider(client).delete_message(message())
    assert caught.value.outcome == "uncertain"
    assert caught.value.fallback != "redact"
    client.chat_delete.assert_awaited_once()
    client.chat_update.assert_not_awaited()


@pytest.mark.parametrize(
    "error", [TimeoutError(TOKEN + COOKIE), RuntimeError(TOKEN + COOKIE)]
)
async def test_sdk_exceptions_do_not_leak_or_close_session(error):
    client = mock_client()
    client.auth_test.side_effect = error
    provider = SlackProvider(client)
    with pytest.raises(ProviderError) as caught:
        await provider.get_identity()
    assert_sanitized(caught.value)
    client.session.close.assert_not_awaited()
    assert not client.session.closed


@pytest.mark.parametrize("listing", ["messages", "files", "orphaned", "reactions"])
async def test_every_listing_refuses_a_malformed_user_before_any_request(listing):
    client = mock_client()
    provider = SlackProvider(client)
    nobody = Identity(user_id="not-a-user", workspace_id="T123")
    channel = Channel(id="C123", name="general")
    listings = {
        "messages": lambda: provider.list_messages(nobody, [channel]),
        "files": lambda: provider.list_files(nobody, [channel], files_scope="channels"),
        "orphaned": lambda: provider.list_files(nobody, [], files_scope="orphaned"),
        # No channel to resolve: the user ID must still be checked.
        "reactions": lambda: provider.list_reactions(nobody, []),
    }
    with pytest.raises(ProviderError, match="invalid_user_id"):
        await listings[listing]()
    assert client.mock_calls == []
