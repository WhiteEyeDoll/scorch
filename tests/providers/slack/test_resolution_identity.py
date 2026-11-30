import pytest

from scorch.cleanup import MessageCleanup
from scorch.errors import ProviderError
from scorch.providers.models import Channel, Identity
from scorch.providers.slack.provider import SlackProvider
from tests.support.secrets import assert_sanitized
from tests.support.slack import (
    FIRST,
    IDENTITY,
    api_error,
    assert_no_conversation_read,
    auth_test,
    catalog_response,
    conversation_row,
    discovery_client,
    history_row,
    mock_client,
    resolve,
    search_hit,
    users_info,
)

CHANGED_IDENTITIES = [
    Identity(user_id="U123", workspace_id="T999"),
    Identity(user_id="U999", workspace_id="T123"),
]


@pytest.mark.parametrize("changed", CHANGED_IDENTITIES)
async def test_cleanup_rejects_resolution_identity_change_before_message_reads(
    changed,
):
    client = discovery_client(
        [search_hit(user=changed.user_id)], records=[history_row(user=changed.user_id)]
    )
    client.conversations_list.return_value = catalog_response(
        [conversation_row("C123", context_team_id="T123")]
    )
    client.auth_test.side_effect = [
        auth_test(IDENTITY),
        auth_test(changed),
        auth_test(changed),
    ]
    client.users_info.return_value = users_info(changed)
    cleanup = MessageCleanup(SlackProvider(client))

    # The listing verifies the account again and stops before any search: no
    # plan exists.
    with pytest.raises(ProviderError, match="channel_identity_mismatch") as caught:
        await cleanup.discover(["set:public_channels"])

    assert client.auth_test.await_count == 3
    client.search_messages.assert_not_awaited()
    client.conversations_history.assert_not_awaited()
    client.conversations_replies.assert_not_awaited()
    client.chat_delete.assert_not_awaited()
    client.chat_update.assert_not_awaited()
    client.session.close.assert_not_awaited()
    assert_sanitized(caught.value)


async def test_matching_resolution_and_apply_ids_ignore_display_label_changes():
    client = discovery_client()
    client.conversations_list.return_value = catalog_response(
        [conversation_row("C123", context_team_id="T123")]
    )
    client.auth_test.side_effect = [
        auth_test(team=team) for team in ("before", "renamed", "listed", "again")
    ]
    client.users_info.side_effect = [
        users_info(email=email)
        for email in ("before@example.test", "after@example.test")
    ]
    cleanup = MessageCleanup(SlackProvider(client))
    plan = await cleanup.discover(["set:public_channels"])
    assert (plan.identity.user_id, plan.identity.workspace_id) == ("U123", "T123")
    assert (plan.identity.workspace, plan.identity.user) == (
        "renamed",
        "before@example.test",
    )
    assert [message.id for message in plan.messages] == [FIRST]
    client.chat_delete.assert_not_awaited()
    result = await cleanup.apply(plan)
    assert (result.eligible, result.deleted, result.failed) == (1, 1, 0)
    assert client.auth_test.await_count == 4
    client.search_messages.assert_awaited_once()
    client.chat_delete.assert_awaited_once_with(channel="C123", ts=FIRST)
    client.session.close.assert_not_awaited()


@pytest.mark.parametrize("reference", ["C123", "#C123", "general", "#general"])
@pytest.mark.parametrize("changed", CHANGED_IDENTITIES)
async def test_literal_reresolution_verifies_the_account_and_keeps_its_binding(
    reference, changed
):
    client = mock_client()
    client.conversations_list.return_value = catalog_response(
        [conversation_row("C123")]
    )
    provider = SlackProvider(client)
    channel = (await provider.resolve_channels(["set:public_channels"]))[0]
    client.auth_test.reset_mock()
    client.users_info.reset_mock()

    assert await provider.resolve_channels([reference]) == [channel]
    client.auth_test.assert_awaited_once_with()
    client.users_info.assert_not_awaited()
    with pytest.raises(ProviderError, match="channel_identity_mismatch"):
        await provider.list_messages(changed, [channel])
    client.search_messages.assert_not_awaited()
    client.conversations_history.assert_not_awaited()
    client.conversations_replies.assert_not_awaited()


@pytest.mark.parametrize("changed", CHANGED_IDENTITIES)
@pytest.mark.parametrize("later", [["set:public_channels"], ["C111"], ["aaa-new"]])
async def test_a_resolution_for_another_account_is_refused_before_listing(
    changed, later
):
    client = mock_client()
    # The credential signs in as another account, then as the bound one again.
    client.auth_test.side_effect = [
        auth_test(IDENTITY),
        auth_test(changed),
        auth_test(changed),
        auth_test(IDENTITY),
    ]
    client.conversations_list.side_effect = [
        catalog_response([conversation_row("C123")]),
        catalog_response(
            [
                conversation_row("C111", "aaa-new"),
                conversation_row("C123"),
            ]
        ),
    ]
    provider = SlackProvider(client)
    original = (await provider.resolve_channels(["set:public_channels"]))[0]
    with pytest.raises(ProviderError, match="channel_identity_mismatch"):
        await provider.resolve_channels(later)
    client.conversations_list.assert_awaited_once()
    client.conversations_info.assert_not_awaited()
    with pytest.raises(ProviderError, match="channel_identity_mismatch"):
        await provider.list_messages(changed, [original])
    with pytest.raises(ProviderError, match="channel_not_resolved"):
        await provider.list_messages(changed, [Channel(id="C111", name="aaa-new")])
    client.search_messages.assert_not_awaited()
    assert await provider.list_messages(IDENTITY, [original]) == []


@pytest.mark.parametrize("user_id", [None, "", "B123", "U123 ", "u123", 123, []])
async def test_broad_resolution_requires_a_verified_user_id_before_enumeration(user_id):
    client = mock_client()
    client.auth_test.return_value = auth_test(user_id=user_id)
    with pytest.raises(ProviderError, match="invalid_user_id"):
        await resolve(client, ["set:all"])
    assert_no_conversation_read(client)


async def test_matching_broad_refresh_can_update_metadata_without_rebinding_identity():
    client = mock_client()
    client.conversations_list.side_effect = [
        catalog_response([conversation_row("C123")]),
        catalog_response([conversation_row("C123", "renamed")]),
    ]
    provider = SlackProvider(client)
    original = (await provider.resolve_channels(["set:public_channels"]))[0]
    refreshed = (await provider.resolve_channels(["set:public_channels"]))[0]
    assert refreshed == Channel(id="C123", name="renamed", kind="public")
    identity_with_labels = IDENTITY.model_copy(
        update={"user": "display@example.test", "workspace": "renamed-workspace"}
    )
    assert await provider.list_messages(identity_with_labels, [original]) == []
    client.search_messages.assert_awaited_once_with(
        query="from:<@U123> in:<#C123>",
        sort="timestamp",
        sort_dir="asc",
        count=100,
        page=1,
    )


LISTINGS = {
    "messages": lambda provider, identity: provider.list_messages(identity, []),
    "orphaned files": lambda provider, identity: provider.list_files(
        identity, [], files_scope="orphaned"
    ),
    "reactions": lambda provider, identity: provider.list_reactions(identity, []),
}


@pytest.mark.parametrize("listing", LISTINGS.values(), ids=LISTINGS.keys())
@pytest.mark.parametrize("changed", CHANGED_IDENTITIES)
async def test_a_listing_without_channels_still_verifies_the_account(listing, changed):
    # Nothing was resolved, so only the live account can refuse the identity.
    client = mock_client()
    client.auth_test.return_value = auth_test(changed)
    with pytest.raises(ProviderError, match="channel_identity_mismatch"):
        await listing(SlackProvider(client), IDENTITY)
    client.auth_test.assert_awaited_once_with()
    for read in ("search_messages", "files_list", "reactions_list"):
        getattr(client, read).assert_not_awaited()


async def test_only_the_latest_resolution_s_channels_may_be_listed():
    client = mock_client()
    provider = SlackProvider(client)
    earlier = (await provider.resolve_channels(["C123"]))[0]
    latest = (await provider.resolve_channels(["C111"]))[0]
    with pytest.raises(ProviderError, match="channel_not_resolved"):
        await provider.list_messages(IDENTITY, [earlier])
    # A resolution that fails leaves nothing listable either.
    client.conversations_info.side_effect = api_error("channel_not_found")
    with pytest.raises(ProviderError, match="channel_not_found"):
        await provider.resolve_channels(["C111"])
    with pytest.raises(ProviderError, match="channel_not_resolved"):
        await provider.list_messages(IDENTITY, [latest])
    client.search_messages.assert_not_awaited()
