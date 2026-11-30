import pytest

from scorch.errors import ProviderError
from scorch.providers.events import observe_discovery_notes
from scorch.providers.slack.history import HistoryWindow, read_targets
from tests.support.secrets import assert_sanitized
from tests.support.slack import (
    FIRST,
    SECOND,
    THIRD,
    api_error,
    discover,
    discovery_client,
    history_response,
    history_row,
    mock_client,
    search_hit,
)


@pytest.mark.parametrize(
    ("fields", "eligible"),
    [
        # Independent policy cases: https://docs.slack.dev/reference/events/message/
        *[
            ({"subtype": subtype}, True)
            for subtype in (
                None,
                "me_message",
                "file_share",
                "file_comment",
                "file_mention",
                "thread_broadcast",
                "reply_broadcast",
            )
        ],
        *[
            ({"subtype": f"{scope}_{event}"}, False)
            for scope in ("channel", "group")
            for event in (
                "archive",
                "unarchive",
                "join",
                "leave",
                "name",
                "purpose",
                "topic",
            )
        ],
        *[
            ({"subtype": subtype}, False)
            for subtype in (
                "future_subtype",
                "bot_message",
                "message_changed",
                "message_deleted",
                "message_replied",
                "assistant_app_thread",
                "pinned_item",
                "reminder_add",
            )
        ],
        ({"hidden": True}, False),
        ({"bot_id": "B123"}, False),
        ({"type": "im"}, False),
        ({"type": "future_type"}, False),
    ],
)
async def test_eligibility_uses_authoritative_metadata_not_search_defaults(
    fields, eligible
):
    client = discovery_client([search_hit()], records=[history_row(**fields)])
    found = await discover(client)
    assert len(found) == 1
    assert found[0].deletable is eligible


@pytest.mark.parametrize(
    ("row", "code"),
    [
        *[
            (history_row(**fields), "invalid_message")
            for fields in (
                {"type": None},
                {"type": 1},
                {"subtype": False},
                {"subtype": []},
                {"hidden": "false"},
                {"hidden": 0},
                {"hidden": None},
                {"bot_id": {}},
                {"user": None},
                {"text": []},
                # A row naming another conversation is a malformed answer.
                {"channel": "C999"},
                {"channel": None},
                {"channel": {"id": "C123"}},
            )
        ],
        ({"ts": FIRST, "user": "U123"}, "invalid_message"),
    ],
)
@pytest.mark.parametrize("replies", [False, True])
async def test_malformed_authoritative_fields_fail_closed(row, code, replies):
    client = discovery_client()
    target = client.conversations_replies if replies else client.conversations_history
    if replies:
        client.conversations_history.return_value = history_response([])
    target.return_value = history_response([row])
    with pytest.raises(ProviderError) as caught:
        await discover(client)
    assert caught.value.code == code
    assert_sanitized(caught.value)


@pytest.mark.parametrize(
    "fields",
    [{"type": None}, {"user": None}, {"hidden": 0}, {"text": []}, {"channel": "C9"}],
)
async def test_malformed_rows_a_read_does_not_look_for_do_not_stop_it(fields):
    client = discovery_client(records=[history_row(), history_row(SECOND, **fields)])
    assert [message.id for message in await discover(client)] == [FIRST]


@pytest.mark.parametrize(
    "row", [history_row(user="U999"), {"type": "message", "ts": FIRST}]
)
async def test_a_hit_the_authoritative_row_says_is_not_the_user_s_is_stale(row):
    client = discovery_client([search_hit(text="private search text")], records=[row])
    notes = []
    with observe_discovery_notes(
        lambda note: notes.append((note.kind, note.channel_id))
    ):
        assert (await discover(client)) == []
    assert notes == [("stale_candidate", "C123")]


async def test_search_metadata_and_text_are_not_merged_into_the_message():
    client = discovery_client(
        [search_hit(text="search", subtype="channel_join", hidden=True)],
        records=[{"type": "message", "ts": FIRST, "user": "U123"}],
    )
    found = await discover(client)
    assert found[0].text == ""
    assert found[0].deletable


async def test_history_cursor_pagination_preserves_candidate_order_and_exact_bounds():
    client = discovery_client([search_hit(SECOND), search_hit()])
    client.conversations_history.side_effect = [
        history_response(
            [history_row(), {"ts": "1.000001", "type": None, "hidden": []}],
            has_more=True,
            response_metadata={"next_cursor": "page2="},
        ),
        history_response([history_row(SECOND)], has_more=False),
    ]
    assert [item.id for item in (await discover(client))] == [SECOND, FIRST]
    assert client.conversations_history.await_args_list[1].kwargs == {
        "channel": "C123",
        "oldest": FIRST,
        "latest": SECOND,
        "inclusive": True,
        "limit": 100,
        "cursor": "page2=",
    }
    client.conversations_replies.assert_not_awaited()


async def test_a_read_with_more_targets_than_a_listing_has_pages_gives_up():
    # One target on every page. The first pages cross most of the window, so
    # the read stays on course, and 2000 targets wait within its oldest
    # second: only the bound on a cursor listing stops it. It reports what it
    # did not reach, to be read another way, instead of failing as runaway
    # pagination.
    oldest = [f"1700000000.{index:06d}" for index in range(1, 2001)]
    newest_first = ["1701000000.000001", "1700500000.000001", *reversed(oldest)]

    async def history(*, cursor, **request):
        start = int(cursor or 0)
        return history_response(
            [history_row(newest_first[start])],
            response_metadata={"next_cursor": str(start + 1)},
        )

    client = mock_client()
    client.conversations_history.side_effect = history
    read = await read_targets(
        client,
        HistoryWindow(channel_id="C123", oldest=oldest[0], latest=newest_first[0]),
        set(newest_first),
        page_budget=len(newest_first),
    )
    assert client.conversations_history.await_count == 1000
    assert len(read.messages) == 1000
    assert read.unsettled == frozenset(oldest[:1002])


async def test_an_empty_page_does_not_end_a_shared_read():
    # Slack may send a page without rows before the rest: it says nothing
    # about how far the read has come, so the read goes on.
    client = mock_client()
    client.conversations_history.side_effect = [
        history_response([], response_metadata={"next_cursor": "more="}),
        history_response([history_row(SECOND), history_row(FIRST)]),
    ]
    read = await read_targets(
        client,
        HistoryWindow(channel_id="C123", oldest=FIRST, latest=SECOND),
        {FIRST, SECOND},
        page_budget=2,
    )
    assert sorted(read.by_timestamp()) == [FIRST, SECOND]
    assert read.unsettled == frozenset()


@pytest.mark.parametrize(
    "history_rows", [[], [history_row(SECOND)], [history_row(FIRST + "0")]]
)
async def test_replies_fallback_requires_exact_target_not_nearest_or_numeric_equivalent(
    history_rows,
):
    client = discovery_client()
    client.conversations_history.return_value = history_response(history_rows)
    client.conversations_replies.return_value = history_response(
        [
            history_row("1600000000.000001", text="parent"),
            history_row(subtype="thread_broadcast"),
        ]
    )
    assert (await discover(client))[0].id == FIRST
    client.conversations_replies.assert_awaited_once_with(
        channel="C123",
        ts=FIRST,
        oldest=FIRST,
        latest=FIRST,
        inclusive=True,
        limit=100,
        cursor=None,
    )


async def test_replies_paginate_only_missing_targets_in_candidate_order():
    client = discovery_client([search_hit(THIRD), search_hit(SECOND), search_hit()])
    client.conversations_history.return_value = history_response([history_row(SECOND)])
    client.conversations_replies.side_effect = [
        history_response(
            [history_row("1600000000.000001")],
            response_metadata={"next_cursor": "thread2"},
        ),
        history_response([history_row(THIRD)]),
        history_response([history_row()]),
    ]
    assert [item.id for item in (await discover(client))] == [THIRD, SECOND, FIRST]
    calls = client.conversations_replies.await_args_list
    assert [call.kwargs["ts"] for call in calls] == [THIRD, THIRD, FIRST]
    assert calls[1].kwargs["cursor"] == "thread2"


@pytest.mark.parametrize(
    "reply", [history_response([]), history_response([history_row(FIRST + "0")])]
)
async def test_replies_without_the_candidate_drop_it_as_stale(reply):
    client = discovery_client([search_hit(SECOND), search_hit()])
    client.conversations_history.return_value = history_response([history_row(SECOND)])
    client.conversations_replies.return_value = reply
    notes = []
    with observe_discovery_notes(
        lambda note: notes.append((note.kind, note.channel_id))
    ):
        found = await discover(client)
    assert [item.id for item in found] == [SECOND]
    assert notes == [("stale_candidate", "C123")]
    # The span read covered both hits; only the missing one is read exactly.
    assert client.conversations_history.await_count == 1
    client.conversations_replies.assert_awaited_once()
    assert client.conversations_replies.await_args.kwargs["ts"] == FIRST


async def test_a_deleted_message_slack_calls_thread_not_found_is_stale():
    # Slack's answer for a deleted top-level message (disposable workspace).
    client = discovery_client([search_hit(SECOND), search_hit()])
    client.conversations_history.return_value = history_response([history_row(SECOND)])
    client.conversations_replies.side_effect = api_error("thread_not_found")
    notes = []
    with observe_discovery_notes(lambda note: notes.append(note.kind)):
        found = await discover(client)
    assert [item.id for item in found] == [SECOND]
    assert notes == ["stale_candidate"]


async def test_thread_not_found_under_hidden_history_stays_unverifiable():
    client = discovery_client([search_hit(SECOND), search_hit()])
    client.conversations_history.return_value = history_response(
        [history_row(SECOND)], is_limited=True
    )
    client.conversations_replies.side_effect = api_error("thread_not_found")
    with pytest.raises(ProviderError, match="message_metadata_unverified"):
        await discover(client)


@pytest.mark.parametrize("code", ["channel_not_found", "internal_error"])
async def test_failed_replies_read_never_makes_a_partial_plan(code):
    client = discovery_client([search_hit(SECOND), search_hit()])
    client.conversations_history.return_value = history_response([history_row(SECOND)])
    client.conversations_replies.side_effect = api_error(code)
    with pytest.raises(ProviderError):
        await discover(client)


async def test_missing_search_scope_names_the_scope_to_add():
    client = discovery_client()
    client.search_messages.side_effect = api_error("missing_scope")
    with pytest.raises(ProviderError, match="missing_scope") as caught:
        await discover(client)
    assert "search:read" in str(caught.value)
    assert_sanitized(caught.value)
    client.conversations_history.assert_not_awaited()


@pytest.mark.parametrize("replies", [False, True])
async def test_missing_history_scope_names_the_scopes_to_add(replies):
    client = discovery_client()
    if replies:
        client.conversations_history.return_value = history_response([])
    target = client.conversations_replies if replies else client.conversations_history
    target.side_effect = api_error("missing_scope")
    with pytest.raises(
        ProviderError,
        match=r"channels:history.*groups:history.*im:history.*mpim:history",
    ) as caught:
        await discover(client)
    assert caught.value.code == "missing_scope"
    assert_sanitized(caught.value)


@pytest.mark.parametrize(
    "page",
    [
        history_response(None),
        history_response([None]),
        history_response([{}]),
        history_response([{"ts": 1.1}]),
        history_response([history_row()] * 101),
        history_response([], response_metadata=None),
        history_response([], response_metadata={"next_cursor": None}),
        history_response([], response_metadata={"next_cursor": " "}),
        history_response([], response_metadata={"next_cursor": "private\nvalue"}),
        history_response([], has_more=1),
        history_response([], has_more=True),
        history_response([history_row()], has_more=True),
        history_response(
            [], has_more=False, response_metadata={"next_cursor": "contradiction"}
        ),
    ],
)
@pytest.mark.parametrize("replies", [False, True])
async def test_invalid_pagination_or_rows_fail_even_when_target_present(page, replies):
    client = discovery_client()
    if replies:
        client.conversations_history.return_value = history_response([])
    target = client.conversations_replies if replies else client.conversations_history
    target.return_value = page
    with pytest.raises(ProviderError) as caught:
        await discover(client)
    assert_sanitized(caught.value)


@pytest.mark.parametrize("replies", [False, True])
@pytest.mark.parametrize("later_page", [False, True])
@pytest.mark.parametrize("flag", [None, 0, 1, "false", "true", [], {}])
async def test_a_malformed_is_limited_flag_fails_even_with_a_valid_target(
    *, replies, later_page, flag
):
    client = discovery_client()
    if replies:
        client.conversations_history.return_value = history_response([])
    target = client.conversations_replies if replies else client.conversations_history
    pages = [history_response([history_row()], has_more=False, is_limited=flag)]
    if later_page:
        pages.insert(
            0,
            history_response([], response_metadata={"next_cursor": "next"}),
        )
    target.side_effect = pages
    with pytest.raises(ProviderError) as caught:
        await discover(client)
    assert caught.value.code == "invalid_pagination"
    assert caught.value.outcome != "refused"
    assert caught.value.fallback != "redact"
    assert target.await_count == len(pages)
    assert_sanitized(caught.value)
    client.chat_delete.assert_not_awaited()
    client.chat_update.assert_not_awaited()
    if not replies:
        client.conversations_replies.assert_not_awaited()


@pytest.mark.parametrize("replies", [False, True])
@pytest.mark.parametrize("later_page", [False, True])
async def test_limited_history_is_a_note_not_a_failure(replies, later_page):
    client = discovery_client()
    if replies:
        client.conversations_history.return_value = history_response([])
    target = client.conversations_replies if replies else client.conversations_history
    pages = [history_response([history_row()], has_more=False, is_limited=True)]
    if later_page:
        pages.insert(0, history_response([], response_metadata={"next_cursor": "next"}))
    target.side_effect = pages
    notes = []
    with observe_discovery_notes(
        lambda note: notes.append((note.kind, note.channel_id))
    ):
        found = await discover(client)
    assert len(found) == 1
    assert found[0].id == FIRST
    assert found[0].deletable
    assert notes == [("history_limited", "C123")]
    assert target.await_count == len(pages)
    client.chat_delete.assert_not_awaited()


@pytest.mark.parametrize("replies", [False, True])
async def test_explicit_unlimited_metadata_accepts_verified_target(replies):
    client = discovery_client()
    if replies:
        client.conversations_history.return_value = history_response([])
    target = client.conversations_replies if replies else client.conversations_history
    target.return_value = history_response([history_row()], is_limited=False)
    found = await discover(client)
    assert len(found) == 1
    assert found[0].id == FIRST
    assert found[0].deletable
    client.chat_delete.assert_not_awaited()
    client.chat_update.assert_not_awaited()


@pytest.mark.parametrize("replies", [False, True])
async def test_repeated_cursors_and_bounded_pagination(replies):
    client = discovery_client()
    if replies:
        client.conversations_history.return_value = history_response([])
    target = client.conversations_replies if replies else client.conversations_history
    target.return_value = history_response(
        [], response_metadata={"next_cursor": "repeat"}
    )
    with pytest.raises(ProviderError, match="repeated_cursor"):
        await discover(client)
    assert target.await_count == 2
    target.side_effect = [
        history_response([], response_metadata={"next_cursor": f"page{i}"})
        for i in range(1000)
    ]
    with pytest.raises(ProviderError, match="pagination_limit"):
        await discover(client)


async def test_duplicate_target_records_in_or_across_pages_fail_closed():
    client = discovery_client()
    client.conversations_history.return_value = history_response(
        [history_row(), history_row(text="conflicting")]
    )
    with pytest.raises(ProviderError, match="repeated_message"):
        await discover(client)
    client = discovery_client([search_hit(), search_hit(SECOND)])
    client.conversations_history.side_effect = [
        history_response([history_row()], response_metadata={"next_cursor": "next"}),
        history_response([history_row(), history_row(SECOND)]),
    ]
    with pytest.raises(ProviderError, match="repeated_message"):
        await discover(client)
