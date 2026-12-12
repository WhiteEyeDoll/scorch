"""Slack pin resolution: literals become conversations, dynamic selectors stay None."""

import pytest

from scorch.errors import ProviderError, RefusedInputError
from scorch.providers.capabilities import LiteralResolver
from scorch.providers.models import Channel
from scorch.providers.slack.provider import SlackProvider
from tests.support.secrets import assert_sanitized
from tests.support.slack import (
    catalog_response,
    conversation_row,
    info_by_id,
    mock_client,
)


async def test_literals_resolve_positionally_with_one_enumeration():
    client = mock_client()
    client.conversations_list.return_value = catalog_response(
        [
            conversation_row("C123", "general"),
            conversation_row("G456", "private", "private_channel"),
        ]
    )
    pins = await SlackProvider(client).resolve_literals(
        [
            "set:public_channels",
            " #general ",
            "C123",
            "private",
            "project-*",
            "set:archived",
        ],
    )
    assert pins == [
        None,
        Channel(id="C123", name="general", kind="public"),
        Channel(id="C123", name="general", kind="public"),
        Channel(id="G456", name="private", kind="private"),
        None,
        None,
    ]
    # Names share one channel enumeration of the verified workspace; IDs use
    # direct lookups.
    client.auth_test.assert_awaited_once_with()
    client.conversations_list.assert_awaited_once()
    assert client.conversations_list.await_args.kwargs["team_id"] == "T123"
    client.conversations_info.assert_awaited_once_with(channel="C123")


async def test_direct_message_ids_pin_with_their_peer_label():
    client = mock_client()
    assert await SlackProvider(client).resolve_literals(["D789"]) == [
        Channel(id="D789", name="dm:U456", kind="direct")
    ]
    client.conversations_list.assert_not_awaited()


async def test_a_protected_group_dm_can_be_pinned():
    # A group DM, like any conversation, can be pinned by ID.
    client = mock_client()
    client.conversations_info.side_effect = info_by_id(
        conversation_row("G0ABC", "mpdm-alice--bob--carol-1", "mpim")
    )
    assert await SlackProvider(client).resolve_literals(["G0ABC"]) == [
        Channel(id="G0ABC", name="mpdm-alice--bob--carol-1", kind="group_direct")
    ]


async def test_only_dynamic_selectors_need_no_io():
    client = mock_client()
    assert await SlackProvider(client).resolve_literals(
        ["set:all", "project-*", "set:archived"]
    ) == [
        None,
        None,
        None,
    ]
    client.conversations_list.assert_not_awaited()
    client.conversations_info.assert_not_awaited()


@pytest.mark.parametrize(
    "references", [["general", 5], ["##bad"], [""], ["set:unknown"], ["general\x00"]]
)
async def test_invalid_references_fail_before_io(references):
    client = mock_client()
    with pytest.raises(RefusedInputError) as caught:
        await SlackProvider(client).resolve_literals(references)
    assert_sanitized(caught.value)
    client.auth_test.assert_not_awaited()
    client.conversations_list.assert_not_awaited()
    client.conversations_info.assert_not_awaited()


async def test_missing_and_ambiguous_names_fail_closed():
    client = mock_client()
    with pytest.raises(ProviderError, match="channel_not_found") as caught:
        await SlackProvider(client).resolve_literals(["general", "ghost"])
    assert caught.value.outcome != "refused"
    assert_sanitized(caught.value)
    client.conversations_list.return_value = catalog_response(
        [conversation_row("C1", "dup"), conversation_row("C2", "dup")]
    )
    with pytest.raises(ProviderError, match="ambiguous_channel"):
        await SlackProvider(client).resolve_literals(["dup"])


async def test_slack_provider_implements_pinning_without_a_declaration():
    # Pinning only reads, so like every read it needs only its protocol.
    provider = SlackProvider(mock_client())
    assert isinstance(provider, LiteralResolver)
    assert await provider.resolve_literals(["C123", "set:all"]) == [
        Channel(id="C123", name="general", kind="public"),
        None,
    ]


async def test_a_lone_string_is_refused_before_any_request():
    # A string is a sequence of letters, not of references.
    client = mock_client()
    with pytest.raises(RefusedInputError, match="Invalid Slack channel references"):
        await SlackProvider(client).resolve_literals("general")
    assert client.mock_calls == []


async def test_each_reference_is_read_as_a_name_an_id_a_set_or_a_pattern():
    client = mock_client()
    references = ["#general", "private", "C123", "set:all", "project-*"]
    assert await SlackProvider(client).reference_kinds(references) == [
        "name",
        "name",
        "id",
        "set",
        "pattern",
    ]
    assert client.mock_calls == []
