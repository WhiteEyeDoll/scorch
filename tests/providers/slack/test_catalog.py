import pytest

from scorch.errors import ProviderError
from scorch.providers.events import DiscoveryProgress, observe_discovery_progress
from scorch.providers.slack.catalog import Conversation
from scorch.providers.slack.errors import MESSAGES
from tests.support.secrets import assert_sanitized
from tests.support.slack import (
    COOKIE,
    LISTED_CONVERSATION,
    LISTING_ACCEPTS,
    READ_SCOPES,
    SESSION_SCOPES,
    TOKEN,
    api_error,
    assert_no_conversation_read,
    catalog_request,
    catalog_response,
    conversation_row,
    mock_client,
    resolve,
    sdk_response,
)


@pytest.mark.parametrize(
    ("selector", "scope", "kind", "channel_id"),
    [
        ("set:public_channels", "channels:read", "public_channel", "G123"),
        ("set:private_channels", "groups:read", "private_channel", "C123"),
        ("set:direct_messages", "im:read", "im", "D123"),
    ],
)
async def test_groups_use_only_required_read_scopes_and_metadata_not_id_prefixes(
    *, selector, scope, kind, channel_id
):
    client = mock_client()
    client.conversations_list.return_value = catalog_response(
        [conversation_row(channel_id, "general", kind)], scopes=scope
    )
    result = await resolve(client, [selector])
    assert len(result) == 1
    assert result[0].id == channel_id
    assert client.conversations_list.await_args.kwargs["types"] == kind
    client.auth_test.assert_awaited_once_with()
    client.users_info.assert_not_awaited()


@pytest.mark.parametrize(
    ("selector", "excluded", "scopes"),
    [
        ("set:public_channels", (), "groups:read,im:read,mpim:read"),
        ("set:private_channels", (), "channels:read,im:read,mpim:read"),
        ("set:direct_messages", (), "channels:read,groups:read,mpim:read"),
        ("set:all", ["set:group_direct_messages"], "channels:read,groups:read,im:read"),
        ("general*", (), "channels:read"),
        ("set:public_channels", ["set:private_channels"], "channels:read"),
    ],
)
async def test_missing_read_scope_never_masquerades_as_an_empty_category(
    selector, excluded, scopes
):
    client = mock_client()
    client.conversations_list.return_value = catalog_response([], scopes=scopes)
    with pytest.raises(ProviderError, match="missing_scope"):
        await resolve(client, [selector], exclude=excluded)


@pytest.mark.parametrize("kind", [list, tuple], ids=["list", "tuple"])
async def test_any_sequence_of_selectors_resolves(kind):
    client = mock_client()
    client.conversations_list.return_value = catalog_response(
        [conversation_row("C123", "general"), conversation_row("C456", "protected")],
        scopes="channels:read",
    )
    resolved = await resolve(client, kind(["general"]), exclude=kind(["protected"]))
    assert [channel.id for channel in resolved] == ["C123"]


async def test_named_exclusion_adds_private_scope_proof_only_for_broad_resolution():
    client = mock_client()
    rows = [
        conversation_row("C123", "general"),
        conversation_row("C456", "protected"),
    ]
    client.conversations_list.return_value = catalog_response(
        rows, scopes="channels:read"
    )
    assert await resolve(client, ["general"], exclude=["protected"]) == [
        LISTED_CONVERSATION
    ]

    with pytest.raises(ProviderError) as caught:
        await resolve(client, ["set:public_channels"], exclude=["protected"])
    assert caught.value.code == "missing_scope"
    assert "groups:read" in str(caught.value)
    assert "channels:read" not in str(caught.value)
    assert caught.value.outcome != "refused"
    assert caught.value.fallback != "redact"
    assert [call.kwargs for call in client.conversations_list.await_args_list] == [
        catalog_request(),
        catalog_request(),
    ]

    client.conversations_list.return_value = catalog_response(
        rows, scopes="channels:read,groups:read"
    )
    assert await resolve(client, ["set:public_channels"], exclude=["protected"]) == [
        LISTED_CONVERSATION
    ]
    client.search_messages.assert_not_awaited()
    client.chat_delete.assert_not_awaited()
    client.chat_update.assert_not_awaited()


@pytest.mark.parametrize(
    "selection",
    [
        (["set:all"], ["set:group_direct_messages"]),
        (["set:public_channels"], ["set:private_channels", "set:direct_messages"]),
        (["general*"], ["set:archived"]),
        (["C123"], ["secret-*"]),
    ],
)
async def test_a_legacy_read_grant_the_method_accepts_proves_every_category(
    selection,
):
    client = mock_client()
    client.conversations_list.return_value = catalog_response(
        [conversation_row("C123")], scopes=SESSION_SCOPES, accepted=LISTING_ACCEPTS
    )
    include, exclude = selection
    resolved = await resolve(client, include, exclude=exclude)
    assert [channel.id for channel in resolved] == ["C123"]


@pytest.mark.parametrize(
    ("scopes", "accepted"),
    [
        # The method does not say it accepts the legacy grant.
        (SESSION_SCOPES, None),
        (SESSION_SCOPES, "channels:read,groups:read,mpim:read,im:read"),
        (SESSION_SCOPES, "read,"),
        # The method accepts it, but the credential lacks it.
        ("identify,post,client", LISTING_ACCEPTS),
        ("reads,client", LISTING_ACCEPTS),
    ],
)
async def test_legacy_or_unrecognized_grants_are_not_assumed_to_prove_broad_access(
    scopes, accepted
):
    client = mock_client()
    client.token = "xoxc-synthetic-session"
    client.conversations_list.return_value = catalog_response(
        [conversation_row("C123")],
        scopes=f"{scopes},private_scope_sentinel",
        accepted=accepted,
    )
    with pytest.raises(ProviderError) as caught:
        await resolve(client, ["set:all"], exclude=["set:group_direct_messages"])
    diagnostic = str(caught.value)
    assert caught.value.code == "missing_scope"
    assert "channels:read, groups:read, im:read, mpim:read" in diagnostic
    assert "private_scope_sentinel" not in diagnostic
    assert client.token not in diagnostic
    assert_sanitized(caught.value)
    client.chat_delete.assert_not_awaited()
    client.chat_update.assert_not_awaited()


async def test_the_legacy_read_grant_is_checked_on_each_page():
    client = mock_client()
    client.conversations_list.side_effect = [
        catalog_response(
            [conversation_row("C123")],
            cursor="next",
            scopes=SESSION_SCOPES,
            accepted=LISTING_ACCEPTS,
        ),
        catalog_response([], scopes=SESSION_SCOPES),
    ]
    with pytest.raises(ProviderError, match="missing_scope"):
        await resolve(client, ["set:public_channels"])
    assert client.conversations_list.await_count == 2


async def test_slack_scope_refusal_is_distinct_from_local_scope_evidence_failure():
    client = mock_client()
    refusal = api_error("missing_scope")
    refusal.response.data.update(needed="private_needed_scope", provided=TOKEN + COOKIE)
    client.conversations_list.side_effect = [
        catalog_response([conversation_row("C123")], cursor="next"),
        refusal,
    ]
    with pytest.raises(ProviderError) as caught:
        await resolve(client, ["set:public_channels"])
    assert caught.value.code == "missing_scope"
    assert "channels:read" in str(caught.value)
    assert "private_needed_scope" not in str(caught.value)
    assert caught.value.outcome != "refused"
    assert caught.value.fallback != "redact"
    assert_sanitized(caught.value)
    assert client.conversations_list.await_count == 2
    client.chat_delete.assert_not_awaited()
    client.chat_update.assert_not_awaited()


@pytest.mark.parametrize(
    ("status", "ok", "expected_code"),
    [
        (429, False, "ratelimited"),
        (503, False, "http_error"),
        (200, True, "http_error"),
        (200, 0, "http_error"),
    ],
)
async def test_nondefinitive_sdk_errors_are_not_attributed_to_missing_grants(
    status, ok, expected_code
):
    client = mock_client()
    client.conversations_list.side_effect = api_error(
        "missing_scope", status=status, ok=ok
    )
    with pytest.raises(ProviderError) as caught:
        await resolve(client, ["set:public_channels"])
    assert caught.value.code == expected_code
    assert caught.value.outcome != "refused"
    assert caught.value.fallback != "redact"
    assert_sanitized(caught.value)
    client.conversations_list.assert_awaited_once()


async def test_a_scope_failure_of_the_account_check_keeps_the_plain_description():
    client = mock_client()
    client.auth_test.side_effect = api_error("missing_scope")
    with pytest.raises(ProviderError) as caught:
        await resolve(client, ["set:public_channels"])
    assert MESSAGES["missing_scope"] in str(caught.value)
    assert caught.value.code == "missing_scope"
    assert caught.value.outcome != "refused"
    assert caught.value.fallback != "redact"
    assert_sanitized(caught.value)


@pytest.mark.parametrize(
    ("method", "requested"),
    [("conversations_list", ["general"]), ("conversations_info", ["C123"])],
)
async def test_a_refused_literal_lookup_names_the_read_scopes_it_needs(
    method, requested
):
    client = mock_client()
    getattr(client, method).side_effect = api_error("missing_scope")
    with pytest.raises(ProviderError) as caught:
        await resolve(client, requested)
    assert caught.value.code == "missing_scope"
    assert "channels:read, groups:read" in str(caught.value)
    assert_sanitized(caught.value)


@pytest.mark.parametrize(
    "headers",
    [
        {},
        None,
        [],
        {"x-oauth-scopes": 123},
        {"x-oauth-scopes": ""},
        {"x-oauth-scopes": " "},
        {"x-oauth-scopes": "channels:read,"},
        {"x-oauth-scopes": "channels:read\nprivate"},
        {"x-oauth-scopes": ["channels:read"]},
        {"x-oauth-scopes": READ_SCOPES, "X-OAuth-Scopes": "channels:read"},
        {"x-oauth-scopes": TOKEN + " " + COOKIE},
        {"x-accepted-oauth-scopes": "channels:read"},
    ],
)
async def test_unverifiable_scope_headers_fail_with_fixed_sanitized_error(headers):
    client = mock_client()
    page = catalog_response([conversation_row("C123")])
    page.headers = headers
    client.conversations_list.return_value = page
    with pytest.raises(ProviderError, match="channel_scopes_unverified") as caught:
        await resolve(client, ["set:public_channels"])
    assert_sanitized(caught.value)


async def test_scope_header_names_are_case_insensitive_but_body_is_not_proof():
    client = mock_client()
    page = catalog_response([conversation_row("C123")])
    page.headers = {
        "x-OaUtH-sCoPeS": " channels:read , search:read, admin.conversations:read "
    }
    client.conversations_list.return_value = page
    assert await resolve(client, ["set:public_channels"]) == [LISTED_CONVERSATION]
    page.headers = {}
    assert isinstance(page.data, dict)
    page.data["scope"] = READ_SCOPES
    with pytest.raises(ProviderError, match="channel_scopes_unverified"):
        await resolve(client, ["set:public_channels"])


async def test_scope_proof_is_required_on_each_page_not_just_the_first():
    client = mock_client()
    client.conversations_list.side_effect = [
        catalog_response([conversation_row("C123")], cursor="next"),
        catalog_response([], scopes=None),
    ]
    with pytest.raises(ProviderError, match="channel_scopes_unverified"):
        await resolve(client, ["set:public_channels"])
    assert client.conversations_list.await_count == 2


@pytest.mark.parametrize("team_id", [None, "", "work", "E123", "T123 ", 123, []])
async def test_broad_selectors_require_a_verified_remote_team_id(team_id):
    client = mock_client()
    client.auth_test.return_value = sdk_response({"ok": True, "team_id": team_id})
    with pytest.raises(ProviderError, match="invalid_workspace"):
        await resolve(client, ["set:all"])
    assert_no_conversation_read(client)


@pytest.mark.parametrize(
    "location", ["auth", "login", "page", "row", "info", "info_response"]
)
@pytest.mark.parametrize("context", ["T999", None, 123, "T123 "])
async def test_context_team_must_match_verified_request_workspace(location, context):
    client = mock_client()
    row = conversation_row("C123")
    page = catalog_response([row])
    client.conversations_list.return_value = page
    requested = ["set:public_channels"]
    if location == "auth":
        client.auth_test.return_value.data["context_team_id"] = context
    elif location == "page":
        assert isinstance(page.data, dict)
        page.data["context_team_id"] = context
    elif location == "row":
        row["context_team_id"] = context
    else:
        # The literal is described by its own lookup, apart from the listing.
        requested.append("C123")
        described = conversation_row("C123")
        data = {"ok": True, "channel": described}
        if location == "info":
            described["context_team_id"] = context
        else:
            data["context_team_id"] = context
        client.conversations_info.side_effect = None
        client.conversations_info.return_value = sdk_response(data)
    with pytest.raises(ProviderError) as caught:
        await resolve(client, requested)
    # auth.test describes no channel, so its inconsistency is its own.
    expected = (
        "invalid_workspace" if location == "auth" else "channel_workspace_mismatch"
    )
    assert caught.value.code == expected


async def test_slack_connect_host_team_is_not_the_request_context():
    client = mock_client()
    row = conversation_row(
        "C123",
        context_team_id="T123",
        team_id="T999",
        conversation_host_id="E999",
        shared_team_ids=["T123", "T999"],
    )
    client.conversations_list.return_value = catalog_response(
        [row], context_team_id="T123"
    )
    assert await resolve(client, ["set:public_channels"]) == [LISTED_CONVERSATION]
    assert client.conversations_list.await_args.kwargs["team_id"] == "T123"


@pytest.mark.parametrize(
    "fields",
    [
        {"is_im": "false"},
        {"is_mpim": 0},
        {"is_private": None},
        {"is_private": "false"},
        {"is_im": True},
        {"is_im": True, "is_mpim": True, "is_private": True, "user": "U456"},
        {"is_mpim": True, "is_private": False},
        {"name": None},
        {"name": []},
        {"name": "general OR in:other"},
        {"name": "<@U456>"},
        {"id": "not-an-id"},
        {"id": "D123"},
        {"is_archived": "true"},
        {"is_archived": 1},
        {"is_archived": None},
    ],
)
async def test_broad_metadata_is_strict_even_if_the_bad_row_would_be_excluded(fields):
    client = mock_client()
    row = conversation_row("C123") | fields
    client.conversations_list.return_value = catalog_response([row])
    with pytest.raises(ProviderError) as caught:
        await resolve(client, ["set:all"], exclude=["set:all"])
    assert_sanitized(caught.value)


@pytest.mark.parametrize("missing", ["is_im", "is_mpim", "is_private", "name"])
async def test_named_channel_classification_needs_explicit_boolean_metadata(missing):
    client = mock_client()
    row = conversation_row("C123")
    row.pop(missing)
    client.conversations_list.return_value = catalog_response([row])
    with pytest.raises(ProviderError):
        await resolve(client, ["general*"])


@pytest.mark.parametrize(
    "fields",
    [
        {"is_mpim": True},
        {"is_private": False},
        {"is_private": "true"},
        {"user": None},
        {"user": "B123"},
        {"id": "C123"},
    ],
)
async def test_one_to_one_dm_requires_verified_peer_and_consistent_type(fields):
    client = mock_client()
    client.conversations_list.return_value = catalog_response(
        [conversation_row("D123", kind="im", **fields)]
    )
    with pytest.raises(ProviderError):
        await resolve(client, ["set:direct_messages"])


async def test_unrequested_type_is_not_silently_ignored():
    client = mock_client()
    client.conversations_list.return_value = catalog_response(
        [conversation_row("C123", kind="private_channel")]
    )
    with pytest.raises(ProviderError, match="invalid_channel_type"):
        await resolve(client, ["set:public_channels"])


async def test_short_empty_and_duplicate_pages_are_exhausted_with_stable_parameters():
    client = mock_client()
    row = conversation_row("C123", "general")
    client.conversations_list.side_effect = [
        catalog_response([row], cursor="short="),
        catalog_response([], cursor="empty="),
        catalog_response([row, conversation_row("C456", "other")]),
    ]
    assert await resolve(client, ["set:public_channels", "general*"]) == [
        LISTED_CONVERSATION,
        Conversation(
            id="C456", name="other", conversation_type="public_channel", archived=False
        ),
    ]
    assert [call.kwargs for call in client.conversations_list.await_args_list] == [
        catalog_request(cursor) for cursor in (None, "short=", "empty=")
    ]


@pytest.mark.parametrize("negative", [False, True])
async def test_ambiguous_literal_names_fail_across_pages_of_a_broad_listing(negative):
    client = mock_client()
    client.conversations_list.side_effect = [
        catalog_response([conversation_row("C123", "duplicate")], cursor="next"),
        catalog_response([conversation_row("C456", "duplicate")]),
    ]
    requested = ["set:public_channels"] + ([] if negative else ["duplicate"])
    with pytest.raises(ProviderError, match="ambiguous_channel"):
        await resolve(client, requested, exclude=["duplicate"] if negative else ())
    assert client.conversations_list.await_count == 2


async def test_a_name_lookup_stops_at_the_page_that_finds_its_last_name():
    client = mock_client()
    client.conversations_list.side_effect = [
        catalog_response([conversation_row("C123", "general")], cursor="next"),
        catalog_response([conversation_row("C456", "other")], cursor="more"),
        # Never read: both lists' names were found on the pages before.
        catalog_response([conversation_row("C789", "general")]),
    ]
    found = await resolve(client, ["general"], exclude=["other"])
    assert [conversation.id for conversation in found] == ["C123"]
    assert client.conversations_list.await_count == 2


async def test_a_listing_reports_each_page_without_a_total():
    client = mock_client()
    client.conversations_list.side_effect = [
        catalog_response([conversation_row("C123", "general")], cursor="next"),
        catalog_response([], cursor="more"),
        catalog_response([]),
    ]
    reported: list[DiscoveryProgress] = []
    with observe_discovery_progress(reported.append):
        await resolve(client, ["set:public_channels"])
    assert reported == [
        DiscoveryProgress(step="channels", unit="pages", done=page)
        for page in (0, 1, 2, 3)
    ]


async def test_final_sort_uses_name_then_canonical_id_not_api_order():
    client = mock_client()
    client.conversations_list.return_value = catalog_response(
        [
            conversation_row("C999", "same"),
            conversation_row("C555", "aaa"),
            conversation_row("C123", "same"),
        ]
    )
    result = await resolve(client, ["set:public_channels"])
    assert [(channel.name, channel.id) for channel in result] == [
        ("aaa", "C555"),
        ("same", "C123"),
        ("same", "C999"),
    ]


@pytest.mark.parametrize("field", ["name", "is_private"])
async def test_conflicting_duplicate_metadata_is_not_silently_overwritten(field):
    client = mock_client()
    row = conversation_row("C123")
    changed = row | {field: "renamed" if field == "name" else True}
    client.conversations_list.side_effect = [
        catalog_response([row], cursor="next"),
        catalog_response([changed]),
    ]
    with pytest.raises(ProviderError, match="channel_metadata_changed"):
        await resolve(client, ["set:public_channels", "set:private_channels"])


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"channels": None}, "invalid_channel_list"),
        ({"channels": [None]}, "invalid_channel"),
        ({"channels": [conversation_row("C123")] * 201}, "invalid_channel_list"),
        ({"response_metadata": None}, "invalid_pagination"),
        ({"response_metadata": {"next_cursor": " bad "}}, "invalid_pagination"),
        ({"has_more": True}, "invalid_pagination"),
        ({"has_more": "false"}, "invalid_pagination"),
        (
            {"has_more": False, "response_metadata": {"next_cursor": "next"}},
            "invalid_pagination",
        ),
        ({"is_limited": True}, "incomplete_channel_list"),
        ({"is_limited": 1}, "invalid_channel_list"),
    ],
)
async def test_malformed_or_truncated_pages_never_return_partial_results(fields, code):
    client = mock_client()
    client.conversations_list.side_effect = [
        catalog_response([conversation_row("C123")], cursor="next"),
        catalog_response([], **fields),
    ]
    with pytest.raises(ProviderError, match=code):
        await resolve(client, ["set:public_channels"])


async def test_repeated_cursor_is_checked_even_after_a_positive_selector_matches():
    client = mock_client()
    client.conversations_list.return_value = catalog_response(
        [conversation_row("C123")], cursor="repeat"
    )
    with pytest.raises(ProviderError, match="repeated_cursor"):
        await resolve(client, ["general*"])
    assert client.conversations_list.await_count == 2


async def test_broad_enumeration_remains_bounded():
    client = mock_client()
    client.conversations_list.side_effect = [
        catalog_response([], cursor=f"page-{page}") for page in range(1000)
    ]
    with pytest.raises(ProviderError, match="pagination_limit"):
        await resolve(client, ["set:all"])
    assert client.conversations_list.await_count == 1000


@pytest.mark.parametrize("method", ["auth_test", "conversations_list"])
@pytest.mark.parametrize(
    "sdk_error", [api_error("missing_scope"), TimeoutError(TOKEN + COOKIE)]
)
async def test_broad_sdk_failures_are_sanitized_and_never_return_partial_scope(
    *, method, sdk_error, caplog, capsys
):
    client = mock_client()
    if method == "auth_test":
        client.auth_test.side_effect = sdk_error
    else:
        client.conversations_list.side_effect = [
            catalog_response([conversation_row("C123")], cursor="next"),
            sdk_error,
        ]
    with pytest.raises(ProviderError) as caught:
        await resolve(client, ["set:public_channels"])
    assert_sanitized(caught.value)
    captured = capsys.readouterr()
    rendered = caplog.text + captured.out + captured.err
    assert TOKEN not in rendered
    assert COOKIE not in rendered
    client.chat_delete.assert_not_awaited()
    client.chat_update.assert_not_awaited()
    client.session.close.assert_not_awaited()


@pytest.mark.parametrize(
    "name", [None, "", "mpdm-user OR in:other", "mpdm-user:*", "mpdm-ä\u200b"]
)
async def test_mpim_metadata_names_are_not_arbitrary_query_expressions_even_if_excluded(
    name,
):
    client = mock_client()
    row = conversation_row("G456", "mpdm-first.user--second-1", "mpim") | {"name": name}
    client.conversations_list.return_value = catalog_response(
        [conversation_row("C123", "general"), row]
    )
    with pytest.raises(ProviderError, match="invalid_channel"):
        await resolve(client, ["set:all"], exclude=["set:group_direct_messages"])
