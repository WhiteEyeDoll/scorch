import pytest
from pydantic import ValidationError

from scorch.errors import ProviderError, RefusedInputError
from scorch.providers.slack.catalog import Conversation
from tests.support.secrets import assert_sanitized
from tests.support.slack import (
    DIRECT_MESSAGE,
    LISTED_CONVERSATION,
    catalog_request,
    catalog_response,
    conversation_row,
    info_by_id,
    mock_client,
    resolve,
    sdk_response,
)


@pytest.mark.parametrize(
    "requested",
    [
        None,
        # A lone string is not a list of selectors; any other sequence is.
        "general",
        [],
        [None],
        [123],
        [""],
        [" "],
        ["#"],
        ["##general"],
        ["# general"],
        ["general other"],
        ["general\x00"],
        ["general\x1b[31m"],
        ["general\n*"],
        ["general\nin:elsewhere"],
        ["general # inline comment"],
        ["a/b"],
        ["from:<@U123>"],
        ["general OR in:private"],
        ["C123", "general before:2024-01-01"],
        ["C123", None],
    ],
)
async def test_all_references_validated_before_io(requested):
    client = mock_client()
    with pytest.raises(RefusedInputError) as caught:
        await resolve(client, requested)
    assert_sanitized(caught.value)
    client.conversations_info.assert_not_awaited()
    client.conversations_list.assert_not_awaited()
    client.auth_test.assert_not_awaited()


async def test_names_ids_cursor_pagination_and_stable_deduplication():
    client = mock_client()
    client.conversations_list.side_effect = [
        catalog_response([conversation_row("C123", "general")], cursor="next="),
        catalog_response([conversation_row("G456", "private", "private_channel")]),
    ]
    found = await resolve(client, [" #general ", "C123", "private", "#general", "C123"])
    assert found == [
        LISTED_CONVERSATION,
        Conversation(
            id="G456",
            name="private",
            conversation_type="private_channel",
            archived=False,
        ),
    ]
    client.conversations_info.assert_awaited_once_with(channel="C123")
    assert client.conversations_list.await_count == 2
    assert client.conversations_list.await_args_list[1].kwargs == catalog_request(
        "next="
    )
    with pytest.raises(ValidationError, match="frozen"):
        setattr(found[0], "name", "deleted")  # noqa: B010 - Exercise the frozen model at runtime.


@pytest.mark.parametrize(
    ("fields", "kind"),
    [
        ({"is_im": False, "is_mpim": False, "is_private": True}, "private_channel"),
        ({"is_im": False, "is_mpim": False, "is_private": False}, "public_channel"),
    ],
)
async def test_literal_ids_are_classified_in_the_verified_workspace(fields, kind):
    client = mock_client()
    client.conversations_info.side_effect = info_by_id(
        {"id": "C123", "name": "general", **fields}
    )
    assert await resolve(client, ["C123"]) == [
        Conversation(id="C123", name="general", conversation_type=kind, archived=None)
    ]
    client.auth_test.assert_awaited_once_with()
    client.conversations_list.assert_not_awaited()


async def test_dm_scope_uses_peer_not_conversation_name_or_id():
    # mock_client describes D123 as Slack does: an IM row with only its peer.
    resolved = await resolve(mock_client(), ["D123"])
    assert resolved == [DIRECT_MESSAGE]
    assert resolved[0].search_target == "<@U456>"


@pytest.mark.parametrize(
    "raw",
    [
        None,
        {},
        {"id": "C999", "name": "general"},
        {"id": "C123", "name": "general OR in:private"},
        {"id": "C123", "name": None},
        {"id": "C123", "is_im": True, "user": "U456"},
        {"id": "C123", "is_im": "false"},
    ],
)
async def test_info_requires_exact_safe_channel_metadata(raw):
    client = mock_client()
    client.conversations_info.side_effect = None
    client.conversations_info.return_value = sdk_response({"ok": True, "channel": raw})
    with pytest.raises(ProviderError):
        await resolve(client, ["C123"])


async def test_info_describing_another_channel_is_malformed():
    client = mock_client()
    client.conversations_info.side_effect = None
    client.conversations_info.return_value = sdk_response(
        {"ok": True, "channel": conversation_row("C999")}
    )
    with pytest.raises(ProviderError) as caught:
        await resolve(client, ["C123"])
    assert caught.value.code == "invalid_channel"
    assert_sanitized(caught.value)


@pytest.mark.parametrize(
    "raw",
    [
        {"id": "D123"},
        {"id": "D123", "is_im": True},
        {"id": "D123", "is_im": True, "user": "B123"},
    ],
)
async def test_dm_without_verified_peer_fails_closed(raw):
    client = mock_client()
    client.conversations_info.side_effect = None
    client.conversations_info.return_value = sdk_response({"ok": True, "channel": raw})
    with pytest.raises(ProviderError):
        await resolve(client, ["D123"])


@pytest.mark.parametrize(
    "data",
    [
        {"ok": True},
        {"ok": True, "channels": None},
        {"ok": True, "channels": [None]},
        {"ok": True, "channels": [], "response_metadata": None},
        {"ok": True, "channels": [], "response_metadata": {"next_cursor": 1}},
        {"ok": True, "channels": [], "response_metadata": {"next_cursor": " next "}},
        {"ok": True, "channels": [], "has_more": True},
    ],
)
async def test_invalid_channel_pages_stop(data):
    client = mock_client()
    client.conversations_list.return_value = sdk_response(data)
    with pytest.raises(ProviderError):
        await resolve(client, ["private"])


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        (None, "invalid_channel"),
        ({}, "invalid_channel_id"),
        ({"id": "C123", "is_im": "false"}, "invalid_channel"),
        ({"id": "D123", "is_im": True}, "invalid_user_id"),
        ({"id": "C123", "name": "general", "is_private": 0}, "invalid_channel"),
        # A literal is classified only by the type flags Slack gives it.
        *[
            ({"id": "C123", "name": "general", **flags}, "invalid_channel_type")
            for flags in (
                {},
                {"is_private": False},
                {"is_im": False, "is_mpim": False},
                {"is_im": False, "is_private": True},
            )
        ],
    ],
)
async def test_malformed_conversation_metadata_keeps_its_code(raw, code):
    client = mock_client()
    client.conversations_info.side_effect = None
    client.conversations_info.return_value = sdk_response({"ok": True, "channel": raw})
    with pytest.raises(ProviderError) as caught:
        await resolve(client, [raw["id"] if raw and "id" in raw else "C123"])
    assert caught.value.code == code


@pytest.mark.parametrize(
    "row",
    [
        {"name": "other", "is_private": "no"},
        {"name": 5, "is_mpim": None},
        {"is_im": 1},
        {"id": None},
    ],
)
async def test_a_name_lookup_checks_only_the_rows_it_selects(row):
    client = mock_client()
    other = {"id": "C999", **row}
    client.conversations_list.return_value = catalog_response(
        [other, conversation_row("G456", "private", "private_channel")], scopes=None
    )
    assert await resolve(client, ["private"]) == [
        Conversation(
            id="G456",
            name="private",
            conversation_type="private_channel",
            archived=False,
        )
    ]
    client.conversations_list.return_value = catalog_response(
        [{**other, "name": "private"}], scopes=None
    )
    with pytest.raises(ProviderError):
        await resolve(client, ["private"])


async def test_repeated_cursor_and_missing_name_fail_closed():
    client = mock_client()
    client.conversations_list.return_value = sdk_response(
        {"ok": True, "channels": [], "response_metadata": {"next_cursor": "repeat"}}
    )
    with pytest.raises(ProviderError, match="repeated_cursor"):
        await resolve(client, ["private"])
    assert client.conversations_list.await_count == 2
    client.conversations_list.return_value = sdk_response({"ok": True, "channels": []})
    with pytest.raises(ProviderError, match="channel_not_found"):
        await resolve(client, ["private"])
