import pytest

from scorch.errors import ProviderError, RefusedInputError
from scorch.providers.models import Channel
from scorch.providers.slack.catalog import Conversation
from scorch.providers.slack.provider import SlackProvider
from scorch.providers.slack.selector_help import SELECTOR_HELP
from tests.support.secrets import assert_sanitized
from tests.support.slack import (
    DIRECT_MESSAGE,
    FIRST,
    IDENTITY,
    LISTED_CONVERSATION,
    LISTING_ACCEPTS,
    SECOND,
    SESSION_SCOPES,
    THIRD,
    auth_test,
    catalog_request,
    catalog_response,
    conversation_row,
    discovery_client,
    history_response,
    history_row,
    info_by_id,
    mock_client,
    resolve,
    search_hit,
    search_response,
)


@pytest.mark.parametrize(
    ("requested", "excluded"),
    [
        (["set:ALL"], ()),
        (["set:"], ()),
        (["#set:all"], ()),
        (["set:all*"], ()),
        (["!general"], ()),
        (["general", "general?"], ()),
        (["general", "[a-z]*"], ()),
        (["general", "event-.*"], ()),
        (["general", "event-* OR in:other"], ()),
        (["general", "set:all,other"], ()),
        (["C123"], "general"),
        (["C123"], [None]),
        (["C123"], [""]),
        (["C123"], ["set:unknown"]),
        (["set:all"], ["general before:2024-01-01"]),
        (["private*?"], ()),
        # Slack's names are lowercase; an uppercase pattern could never match,
        # and as an exclusion it would silently protect nothing.
        (["general"], ["HR-*"]),
        (["#Event-*"], ()),
        (["general"], ["Äiti-*"]),  # non-ASCII uppercase too
    ],
)
async def test_entire_expression_is_validated_before_any_sdk_call(requested, excluded):
    client = mock_client()
    with pytest.raises(RefusedInputError) as caught:
        await SlackProvider(client).resolve_channels(requested, exclude=excluded)
    assert_sanitized(caught.value)
    assert client.mock_calls == []


async def test_unknown_set_names_the_entry_and_lists_the_supported_sets():
    client = mock_client()
    unknown = "set:private_unknown"
    with pytest.raises(RefusedInputError) as caught:
        await resolve(client, [unknown])
    diagnostic = str(caught.value)
    # test_selector_help pins the sets the help advertises.
    for supported in SELECTOR_HELP.sets:
        assert supported.selector in diagnostic
    assert unknown in diagnostic
    assert client.mock_calls == []


async def test_invalid_selector_is_named_with_controls_escaped_and_length_capped():
    client = mock_client()
    with pytest.raises(RefusedInputError) as caught:
        await resolve(client, ["bad name\x1b[2J"])
    assert "bad name\\x1b[2J" in str(caught.value)
    assert "\x1b" not in str(caught.value)
    with pytest.raises(RefusedInputError) as caught:
        await resolve(client, ["x" * 200 + " "])
    assert "x" * 77 + "..." in str(caught.value)
    assert "x" * 78 not in str(caught.value)
    assert client.mock_calls == []


async def test_mixed_selectors_deduplicate_and_exclusions_always_win():
    client = mock_client()
    rows = [
        conversation_row("C123", "general"),
        conversation_row("G456", "private-event-summit", "private_channel"),
        conversation_row("C789", "hobby-cooking"),
        conversation_row("C234", "private-project-whale", "private_channel"),
        conversation_row("C888", "z-extra"),
    ]
    client.conversations_info.side_effect = info_by_id(*rows)
    client.conversations_list.side_effect = [
        catalog_response(rows[:2], cursor="next="),
        catalog_response([*rows[2:], rows[0]]),
    ]
    result = await SlackProvider(client).resolve_channels(
        [
            "set:public_channels",
            "private-event-*",
            "private-project-whale",
            "C888",
            "#general",
            "*event*",
            "C888",
        ],
        exclude=["C123", "hobby-*", "#private-event-summit"],
    )
    assert result == [
        Channel(id="C234", name="private-project-whale", kind="private"),
        Channel(id="C888", name="z-extra", kind="public"),
    ]
    assert [call.kwargs for call in client.conversations_info.await_args_list] == [
        {"channel": "C123"},
        {"channel": "C888"},
    ]
    client.auth_test.assert_awaited_once_with()
    client.users_info.assert_not_awaited()
    assert [call.kwargs for call in client.conversations_list.await_args_list] == [
        catalog_request(cursor) for cursor in (None, "next=")
    ]
    client.search_messages.assert_not_awaited()
    client.chat_delete.assert_not_awaited()
    client.chat_update.assert_not_awaited()
    client.session.close.assert_not_awaited()


@pytest.mark.parametrize(
    ("requested", "excluded"),
    [
        (["C123", "other"], ["general"]),
        (["C123", "other"], ["#general"]),
        (["general", "other", "#general"], ["C123"]),
        (["general", "C123", "other"], ["#general"]),
        (["general", "other"], ["C123"]),
    ],
)
async def test_literal_alias_exclusions_use_canonical_ids(requested, excluded):
    client = mock_client()
    client.conversations_list.return_value = catalog_response(
        [
            conversation_row("C123", "general"),
            conversation_row("G456", "other", "private_channel"),
        ],
        scopes=None,
    )
    assert await resolve(client, requested, exclude=excluded) == [
        Conversation(
            id="G456", name="other", conversation_type="private_channel", archived=False
        )
    ]
    client.users_info.assert_not_awaited()


async def test_all_minus_mpim_includes_archived_public_private_and_one_to_one_dms():
    client = mock_client()
    client.conversations_list.return_value = catalog_response(
        [
            conversation_row("G456", "z-public", is_archived=True, is_member=False),
            conversation_row("C123", "a-private", "private_channel"),
            conversation_row("D123", kind="im"),
            conversation_row("G999", "mpdm-first.user--second-1", "mpim"),
        ]
    )
    assert await resolve(
        client, ["set:all"], exclude=["set:group_direct_messages"]
    ) == [
        Conversation(
            id="C123",
            name="a-private",
            conversation_type="private_channel",
            archived=False,
        ),
        DIRECT_MESSAGE,
        Conversation(
            id="G456",
            name="z-public",
            conversation_type="public_channel",
            archived=True,
        ),
    ]
    assert client.conversations_list.await_args.kwargs == catalog_request() | {
        "types": "public_channel,private_channel,im,mpim"
    }


async def test_private_group_does_not_include_mpim_despite_shared_privacy_flag():
    # Slack marks group direct messages is_private, like private channels, so
    # excluding private channels must still leave a selected group DM.
    client = mock_client()
    client.conversations_list.return_value = catalog_response(
        [
            conversation_row("C123", "private", "private_channel"),
            conversation_row("G456", "mpdm-first.user--second-1", "mpim"),
        ]
    )
    assert await resolve(
        client,
        ["set:private_channels", "set:group_direct_messages"],
        exclude=["set:private_channels"],
    ) == [
        Conversation(
            id="G456",
            name="mpdm-first.user--second-1",
            conversation_type="mpim",
            archived=False,
        )
    ]
    assert (
        client.conversations_list.await_args.kwargs["types"] == "private_channel,mpim"
    )


async def test_name_globs_do_not_match_generated_dm_names_or_opaque_ids():
    client = mock_client()
    client.conversations_list.return_value = catalog_response(
        [
            conversation_row("C123", "event-channel"),
            conversation_row("D123", kind="im", name="event-generated-dm"),
            conversation_row("G123", "event-generated-mpim", "mpim"),
        ]
    )
    assert await resolve(
        client,
        ["event-*", "set:direct_messages", "set:group_direct_messages"],
        exclude=["event-*", "set:group_direct_messages"],
    ) == [DIRECT_MESSAGE]
    client.conversations_list.return_value = catalog_response(
        [conversation_row("C123", "other")]
    )
    with pytest.raises(ProviderError, match="selector_no_matches"):
        await resolve(client, ["c*"])


@pytest.mark.parametrize(
    ("pattern", "expected"),
    [
        ("event-*", ["C123"]),
        ("*event-*", ["C123", "C789"]),
        ("*", ["C456", "C123", "C789"]),
        ("event-**", ["C123"]),
    ],
)
async def test_patterns_are_full_name_case_sensitive_star_only(pattern, expected):
    client = mock_client()
    client.conversations_list.return_value = catalog_response(
        [
            conversation_row("C789", "pre-event-a"),
            conversation_row("C456", "Event-a"),
            conversation_row("C123", "event-a", "private_channel"),
        ]
    )
    result = await resolve(client, [pattern])
    assert [channel.id for channel in result] == expected


@pytest.mark.parametrize(
    "requested", [["set:all"], ["set:group_direct_messages"], ["G456"]]
)
async def test_a_group_direct_message_is_selected_and_searched_by_id(
    requested,
):
    client = mock_client()
    row = conversation_row("G456", "mpdm-first.user--second-1", "mpim")
    client.conversations_list.return_value = catalog_response([row])
    client.conversations_info.side_effect = info_by_id(row)
    provider = SlackProvider(client)
    (channel,) = await provider.resolve_channels(requested, exclude=[])
    assert channel == Channel(
        id="G456", name="mpdm-first.user--second-1", kind="group_direct"
    )
    client.search_messages.return_value = search_response([search_hit(channel="G456")])
    client.conversations_history.return_value = history_response([history_row()])
    messages = await provider.list_messages(IDENTITY, [channel])
    assert [(message.channel_id, message.id) for message in messages] == [
        ("G456", FIRST)
    ]
    query = client.search_messages.await_args.kwargs["query"]
    assert query == "from:<@U123> in:<#G456>"


async def test_an_explicit_group_dm_exclusion_wins_over_set_all():
    client = mock_client()
    row = conversation_row("G456", "mpdm-first.user--second-1", "mpim")
    client.conversations_info.side_effect = info_by_id(row)
    client.conversations_list.return_value = catalog_response(
        [conversation_row("C123", "general"), row]
    )
    assert await resolve(client, ["set:all", "G456"], exclude=["G456"]) == [
        LISTED_CONVERSATION
    ]


@pytest.mark.parametrize(
    ("requested", "excluded"),
    [
        (["set:public_channels"], ["set:all"]),
        (["set:public_channels", "C123"], ["general"]),
        (["general"], ["C123"]),
    ],
)
async def test_empty_final_selection_fails_without_fallback(requested, excluded):
    client = mock_client()
    client.conversations_list.return_value = catalog_response(
        [conversation_row("C123", "general")]
    )
    with pytest.raises(RefusedInputError, match="selection is empty"):
        await resolve(client, requested, exclude=excluded)
    client.search_messages.assert_not_awaited()


@pytest.mark.parametrize("selector", ["set:private_channels", "missing-*", "set:all"])
async def test_positive_group_or_glob_zero_matches_is_an_error(selector):
    client = mock_client()
    rows = [] if selector == "set:all" else [conversation_row("C123", "general")]
    requested = [selector] if selector == "set:all" else [selector, "general"]
    client.conversations_list.return_value = catalog_response(rows)
    with pytest.raises(ProviderError, match="selector_no_matches"):
        await resolve(client, requested)


async def test_empty_negative_group_and_glob_never_broaden_selection():
    client = mock_client()
    client.conversations_list.return_value = catalog_response(
        [conversation_row("C123", "general")]
    )
    assert await resolve(
        client, ["general"], exclude=["set:direct_messages", "missing-*"]
    ) == [LISTED_CONVERSATION]


@pytest.mark.parametrize("exclusion", [False, True])
async def test_missing_literal_is_an_error_even_when_used_as_an_exclusion(exclusion):
    client = mock_client()
    client.conversations_list.return_value = catalog_response(
        [conversation_row("C123", "general")]
    )
    requested = ["set:all"] if exclusion else ["set:all", "missing"]
    with pytest.raises(ProviderError, match="channel_not_found"):
        await resolve(client, requested, exclude=["missing"] if exclusion else ())


@pytest.mark.parametrize(
    "selectors",
    [
        ["set:all"],
        ["set:public_channels", "set:private_channels", "set:direct_messages"],
    ],
)
async def test_every_category_works_when_no_mpim_is_present(selectors):
    client = mock_client()
    client.conversations_list.return_value = catalog_response(
        [
            conversation_row("C123", "general"),
            conversation_row("C456", "private", "private_channel"),
            conversation_row("D123", kind="im"),
        ]
    )
    assert await resolve(client, selectors) == [
        DIRECT_MESSAGE,
        LISTED_CONVERSATION,
        Conversation(
            id="C456",
            name="private",
            conversation_type="private_channel",
            archived=False,
        ),
    ]


async def test_literal_only_mpim_exclusion_does_not_add_scope_requirements():
    client = mock_client()
    client.conversations_info.side_effect = info_by_id(
        conversation_row("C123", "general"),
        conversation_row("G456", "mpdm-first.user--second-1", "mpim"),
    )
    assert await resolve(client, ["G456", "C123"], exclude=["G456"]) == [
        LISTED_CONVERSATION
    ]
    client.users_info.assert_not_awaited()
    client.conversations_list.assert_not_awaited()


async def test_enumerated_dm_reuses_verified_peer_and_own_author_discovery_guards():
    client = discovery_client(
        [
            search_hit(FIRST, channel="D123"),
            search_hit(SECOND, channel="D123", user="U999"),
            search_hit(THIRD, channel="D999"),
        ],
        records=[history_row(FIRST, text="verified"), history_row(SECOND, user="U999")],
    )
    client.conversations_list.return_value = catalog_response(
        [conversation_row("D123", kind="im")]
    )
    provider = SlackProvider(client)
    assert await provider.resolve_channels(["set:direct_messages"]) == [
        Channel(id="D123", name="dm:U456", kind="direct")
    ]
    messages = await provider.list_messages(
        IDENTITY, [Channel(id="D123", name="caller-supplied-label")]
    )
    assert [(message.id, message.text) for message in messages] == [(FIRST, "verified")]
    client.search_messages.assert_awaited_once_with(
        query="from:<@U123> in:<@U456>",
        sort="timestamp",
        sort_dir="asc",
        count=100,
        page=1,
    )
    client.chat_delete.assert_not_awaited()
    client.chat_update.assert_not_awaited()
    client.session.close.assert_not_awaited()


async def test_unicode_names_resolve_by_literal_and_pattern():
    client = mock_client()
    client.conversations_list.return_value = catalog_response(
        [
            conversation_row("C123", "тест-канал"),
            conversation_row("C456", "тест-архив"),
            conversation_row("C789", "general"),
        ]
    )
    by_literal = await resolve(client, ["#тест-канал"])
    assert [channel.id for channel in by_literal] == ["C123"]
    by_pattern = await resolve(client, ["тест-*"], exclude=["тест-архив"])
    assert [channel.id for channel in by_pattern] == ["C123"]
    # Matching is exact: no case folding or Unicode normalization of names.
    client.conversations_list.return_value = catalog_response(
        [conversation_row("C123", "k-channel"), conversation_row("C456", "i-channel")]
    )
    for lookalike in ("\u212a-channel", "\u0130-channel", "K-channel"):
        with pytest.raises(ProviderError, match="channel_not_found"):
            await resolve(client, [lookalike])


async def test_included_archived_selects_every_archived_channel_from_a_full_listing():
    client = mock_client()
    client.conversations_list.return_value = catalog_response(
        [
            conversation_row("C123", "open"),
            conversation_row("C456", "closed", is_archived=True),
            conversation_row(
                "G789", "closed-private", "private_channel", is_archived=True
            ),
        ]
    )
    found = await resolve(client, ["set:archived"])
    assert [(channel.id, channel.archived) for channel in found] == [
        ("C456", True),
        ("G789", True),
    ]
    # A set: listed with the account check and scope proof of broad selections.
    client.auth_test.assert_awaited_once()
    assert client.conversations_list.await_args.kwargs["types"] == (
        "public_channel,private_channel"
    )


async def test_included_archived_must_match_something():
    client = mock_client()
    client.conversations_list.return_value = catalog_response(
        [conversation_row("C123", "open")]
    )
    with pytest.raises(ProviderError, match="selector_no_matches"):
        await resolve(client, ["set:archived"])


async def test_excluded_archived_set_removes_archived_channels():
    client = mock_client()
    rows = [
        conversation_row("C123", "open"),
        conversation_row("C456", "closed", is_archived=True),
        conversation_row("C789", "closed-private", "private_channel", is_archived=True),
        conversation_row("D123", kind="im"),
    ]
    client.conversations_list.return_value = catalog_response(rows)
    kept = await resolve(client, ["set:all"], exclude=["set:archived"])
    assert [channel.id for channel in kept] == ["D123", "C123"]
    assert client.conversations_list.await_args.kwargs["types"] == (
        "public_channel,private_channel,im,mpim"
    )
    # Excluded like any set, it lists the channel types it covers.
    client.conversations_list.reset_mock()
    client.conversations_list.return_value = catalog_response(rows[:3])
    only_public = await resolve(
        client, ["set:public_channels"], exclude=["set:archived"]
    )
    assert [channel.id for channel in only_public] == ["C123"]
    assert client.conversations_list.await_args.kwargs["types"] == (
        "public_channel,private_channel"
    )


async def test_excluded_archived_set_wins_over_explicit_archived_literals():
    client = mock_client()
    closed = conversation_row("C456", "closed", is_archived=True)
    client.conversations_info.side_effect = info_by_id(closed)
    client.conversations_list.return_value = catalog_response([closed])
    with pytest.raises(RefusedInputError, match="empty"):
        await resolve(client, ["C456"], exclude=["set:archived"])


@pytest.mark.parametrize(
    ("include", "exclude"),
    [(["set:archived"], []), (["set:public_channels"], ["set:archived"])],
)
async def test_archived_set_fails_closed_without_a_definite_flag(include, exclude):
    client = mock_client()
    row = conversation_row("C123", "general")
    row.pop("is_archived")
    client.conversations_list.return_value = catalog_response(
        [row, conversation_row("C456", "closed", is_archived=True)]
    )
    with pytest.raises(ProviderError, match="archived_state_unknown"):
        await resolve(client, include, exclude=exclude)
    # Without the set the flag is irrelevant.
    found = await resolve(client, ["set:public_channels"])
    assert [channel.id for channel in found] == ["C456", "C123"]


async def test_broad_resolution_refuses_enterprise_grid_before_enumeration():
    client = mock_client()
    client.auth_test.return_value = auth_test(enterprise_id="E123")
    with pytest.raises(RefusedInputError, match="Enterprise Grid"):
        await resolve(client, ["set:public_channels"])
    client.conversations_list.assert_not_awaited()


@pytest.mark.parametrize("excluded", ["set:private_channels", "secret-*"])
async def test_a_listing_that_omits_a_channel_never_lets_it_past_an_exclusion(
    excluded,
):
    # If Slack ever filtered a category for a legacy grant, a channel named by
    # ID would still be described directly, and the exclusion still matches it.
    client = mock_client()
    rows = {
        "C123": conversation_row("C123", "general"),
        "G456": conversation_row("G456", "secret-plans", "private_channel"),
    }
    client.conversations_info.side_effect = info_by_id(*rows.values())
    # The listing answers for the requested types, but leaves out G456.
    client.conversations_list.side_effect = lambda **sent: catalog_response(
        [rows["C123"]] if "public_channel" in sent["types"] else [],
        scopes=SESSION_SCOPES,
        accepted=LISTING_ACCEPTS,
    )
    resolved = await resolve(client, ["C123", "G456"], exclude=[excluded])
    assert [channel.id for channel in resolved] == ["C123"]
    with pytest.raises(RefusedInputError, match="empty"):
        await resolve(client, ["G456"], exclude=[excluded])
