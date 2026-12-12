"""Slack reactions: index path, token-type fallback to a bounded scan, and removal."""

from datetime import UTC, date, datetime

import pytest

from scorch.errors import ProviderError
from scorch.providers.events import (
    DiscoveryProgress,
    observe_discovery_notes,
    observe_discovery_progress,
)
from scorch.providers.models import (
    Reaction,
    TimeBounds,
)
from scorch.providers.slack.catalog import Conversation
from scorch.providers.slack.provider import SlackProvider
from scorch.providers.slack.reactions import SCAN_THREADS, list_reactions
from tests.support.items import excluding
from tests.support.secrets import assert_sanitized
from tests.support.slack import (
    CONVERSATION,
    FIRST,
    IDENTITY,
    SECOND,
    THIRD,
    ObserverAbortError,
    api_error,
    history_response,
    mock_client,
    sdk_response,
)

PRIVATE = "private-reacted-message-text"


def message(ts=FIRST, *reactions, text=PRIVATE, **fields):
    return {
        "type": "message",
        "ts": ts,
        "user": "U999",
        "text": text,
        "reactions": [
            {"name": name, "count": len(users), "users": list(users)}
            for name, users in reactions
        ],
        **fields,
    }


def cut_short(ts, users, count, *, name="fire"):
    """A message whose one reaction lists ``users`` of ``count`` reacting, or
    without a count when it is None."""
    raw = message(ts, (name, users))
    if count is None:
        del raw["reactions"][0]["count"]
    else:
        raw["reactions"][0]["count"] = count
    return raw


def reactions_of(raw, channel="C123"):
    """A ``reactions.get`` answer for one message."""
    return sdk_response(
        {"ok": True, "type": "message", "channel": channel, "message": raw}
    )


def item(channel, raw):
    return {"type": "message", "channel": channel, "message": raw}


def index_response(items, cursor=""):
    data = {"ok": True, "items": items}
    if cursor:
        data["response_metadata"] = {"next_cursor": cursor}
    return sdk_response(data)


def expected(ts, name, channel="C123", text=PRIVATE):
    return Reaction(
        channel_id=channel,
        message_id=ts,
        user_id="U123",
        emoji_id=name,
        name=name,
        created_at=datetime.fromtimestamp(float(ts), UTC),
        text=text,
    )


async def test_index_is_read_once_per_discovery_and_filtered_to_channels_and_user():
    client = mock_client()
    client.reactions_list.side_effect = [
        index_response(
            [
                item(
                    "C123",
                    message(FIRST, ("fire", ["U123", "U999"]), ("tada", ["U999"])),
                ),
                {"type": "file", "file": {"id": "F1"}},
                item("C777", message(SECOND, ("fire", ["U123"]))),
                item("C999", message(SECOND, ("fire", ["U123"]))),
            ],
            cursor="more",
        ),
        index_response(
            [item("C123", message(THIRD, ("eyes", ["U123"]), text="second"))]
        ),
    ]
    notes = []
    progress: list[DiscoveryProgress] = []
    with (
        observe_discovery_notes(lambda note: notes.append(note.kind)),
        observe_discovery_progress(progress.append),
    ):
        found = await list_reactions(
            client,
            "U123",
            [
                CONVERSATION,
                Conversation(
                    id="C777", name="other", conversation_type="public_channel"
                ),
            ],
        )
    assert found == [
        expected(FIRST, "fire"),
        expected(THIRD, "eyes", text="second"),
        expected(SECOND, "fire", channel="C777"),
    ]
    assert notes == []
    # The index never says how many pages it has; its start comes first.
    assert progress == [
        DiscoveryProgress(step="search", unit="pages", done=done) for done in (0, 1, 2)
    ]
    # Two pages of one index read serve both channels.
    assert client.reactions_list.await_count == 2
    first, second = client.reactions_list.await_args_list
    assert first.kwargs == {"user": "U123", "limit": 100, "full": True, "cursor": None}
    assert second.kwargs["cursor"] == "more"
    client.conversations_history.assert_not_awaited()


async def test_a_later_discovery_reads_the_index_again():
    client = mock_client()
    client.reactions_list.side_effect = [
        index_response([item("C123", message(FIRST, ("fire", ["U123"])))]),
        index_response([item("C123", message(SECOND, ("eyes", ["U123"])))]),
    ]
    assert await list_reactions(client, "U123", [CONVERSATION]) == [
        expected(FIRST, "fire")
    ]
    assert await list_reactions(client, "U123", [CONVERSATION]) == [
        expected(SECOND, "eyes")
    ]
    assert client.reactions_list.await_count == 2


async def test_browser_tokens_fall_back_to_a_bounded_scan_with_one_note_per_channel():
    client = mock_client()
    client.reactions_list.side_effect = api_error("not_allowed_token_type")
    client.conversations_history.return_value = history_response(
        [
            message(FIRST, ("fire", ["U123"]), reply_count=1, thread_ts=FIRST),
            message(SECOND, ("tada", ["U999"])),
        ]
    )
    client.conversations_replies.return_value = history_response(
        [
            message(FIRST, ("fire", ["U123"]), reply_count=1, thread_ts=FIRST),
            message(THIRD, ("heart", ["U123"]), thread_ts=FIRST, text="reply"),
        ]
    )
    other = Conversation(id="C777", name="other", conversation_type="public_channel")
    notes = []
    with observe_discovery_notes(
        lambda note: notes.append((note.kind, note.channel_id))
    ):
        found = await list_reactions(
            client,
            "U123",
            [CONVERSATION, other],
            bounds=TimeBounds(
                start=datetime(2024, 1, 3, 0, 0, 0, 1, tzinfo=UTC),
                end=datetime(2024, 1, 10, 12, 30, 0, 250000, tzinfo=UTC),
            ),
        )
        await list_reactions(
            client, "U123", [CONVERSATION], bounds=excluding(after=date(2024, 1, 2))
        )
    assert found == [
        expected(FIRST, "fire"),
        expected(THIRD, "heart", text="reply"),
        expected(FIRST, "fire", channel="C777"),
        expected(THIRD, "heart", channel="C777", text="reply"),
    ]
    assert notes == [
        ("reaction_scan", "C123"),
        ("reaction_scan", "C777"),
        ("reaction_scan", "C123"),
    ]
    # Every discovery asks the index once; nothing is remembered between them.
    assert client.reactions_list.await_count == 2
    # History takes exact timestamps, so the read starts and ends at the
    # limits themselves, to the microsecond, not at the midnights around them.
    assert client.conversations_history.await_args_list[0].kwargs == {
        "channel": "C123",
        "inclusive": True,
        "limit": 200,
        "oldest": "1704240000.000001",
        "latest": "1704889800.250000",
        "cursor": None,
    }
    assert client.conversations_replies.await_args_list[0].kwargs["ts"] == FIRST


async def test_scans_require_a_date_window_and_report_limited_history():
    client = mock_client()
    with pytest.raises(ProviderError, match="reaction_scan_needs_dates"):
        await list_reactions(client, "U123", [CONVERSATION], scan=True)
    client.conversations_history.assert_not_awaited()
    client.conversations_history.return_value = history_response(
        [message(FIRST, ("fire", ["U123"]))], is_limited=True
    )
    notes = []
    with observe_discovery_notes(lambda note: notes.append(note.kind)):
        found = await list_reactions(
            client,
            "U123",
            [CONVERSATION],
            bounds=excluding(before=date(2024, 1, 10)),
            scan=True,
        )
    assert found == [expected(FIRST, "fire")]
    assert notes == ["reaction_scan", "history_limited"]
    client.reactions_list.assert_not_awaited()


async def test_a_reaction_note_callback_exception_reaches_the_caller_unchanged():
    client = mock_client()
    client.conversations_history.return_value = history_response(
        [message(FIRST, ("fire", ["U123"]))], is_limited=True
    )

    def on_note(note):
        raise ObserverAbortError(note.kind)

    with (
        pytest.raises(ObserverAbortError, match="reaction_scan"),
        observe_discovery_notes(on_note),
    ):
        await list_reactions(
            client,
            "U123",
            [CONVERSATION],
            bounds=excluding(before=date(2024, 1, 10)),
            scan=True,
        )


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (
            history_response([message(FIRST, ("fire:face", ["U123"]))]),
            "invalid_reaction",
        ),
        (
            history_response([{"type": "message", "ts": FIRST, "reactions": "fire"}]),
            "invalid_reaction",
        ),
        (
            history_response(
                [{"type": "message", "ts": FIRST, "reactions": [{"name": "fire"}]}]
            ),
            "invalid_reaction",
        ),
        # Without a count, a cut-short user list cannot be told apart.
        (history_response([cut_short(FIRST, ["U123"], None)]), "invalid_reaction"),
        (history_response([cut_short(FIRST, ["U123", "U9"], 1)]), "invalid_reaction"),
        (
            history_response([message(FIRST, ("fire", ["U123"]), text=None)]),
            "invalid_message",
        ),
        (history_response([{"type": "message", "ts": "bad"}]), "invalid_message"),
        (history_response(["not a message"]), "invalid_message"),
        # The page around the rows is checked as strictly.
        (history_response([], is_limited="yes"), "invalid_pagination"),
        (history_response([{"ts": FIRST}] * 201), "invalid_message_list"),
        (history_response("rows"), "invalid_message_list"),
        (sdk_response({"ok": True}), "invalid_message_list"),
    ],
)
async def test_malformed_scan_pages_and_rows_fail_closed_without_echoing_text(
    answer, code
):
    client = mock_client()
    client.conversations_history.return_value = answer
    with pytest.raises(ProviderError, match=code) as caught:
        await list_reactions(
            client,
            "U123",
            [CONVERSATION],
            bounds=excluding(before=date(2024, 1, 10)),
            scan=True,
        )
    assert PRIVATE not in str(caught.value)
    assert_sanitized(caught.value)


@pytest.mark.parametrize(("replies", "accepted"), [(200, True), (201, False)])
async def test_a_full_replies_page_may_repeat_the_parent_beyond_the_limit(
    replies, accepted
):
    client = mock_client()
    client.reactions_list.side_effect = api_error("not_allowed_token_type")
    client.conversations_history.return_value = history_response(
        [message(FIRST, reply_count=replies, thread_ts=FIRST)]
    )
    client.conversations_replies.return_value = history_response(
        [
            message(FIRST, reply_count=replies, thread_ts=FIRST),
            *(
                message(f"1700000001.{number:06d}", thread_ts=FIRST)
                for number in range(replies)
            ),
        ]
    )
    scan = list_reactions(
        client, "U123", [CONVERSATION], bounds=excluding(before=date(2024, 1, 10))
    )
    if accepted:
        assert await scan == []
    else:
        with pytest.raises(ProviderError, match="invalid_message_list"):
            await scan


async def test_another_users_odd_reaction_or_message_does_not_block_discovery():
    client = mock_client()
    client.conversations_history.return_value = history_response(
        [
            message(
                FIRST, ("Weird Name!", ["U999"]), (None, ["U998"]), ("fire", ["U123"])
            ),
            # Text is read only from a message the user reacted to; this one's
            # thread is still scanned.
            message(
                SECOND, ("eyes", ["U999"]), text=None, reply_count=1, thread_ts=SECOND
            ),
        ]
    )
    client.conversations_replies.return_value = history_response(
        [message(THIRD, ("eyes", ["U123"]), thread_ts=SECOND)]
    )
    found = await list_reactions(
        client,
        "U123",
        [CONVERSATION],
        bounds=excluding(before=date(2024, 1, 10)),
        scan=True,
    )
    assert found == [expected(FIRST, "fire"), expected(THIRD, "eyes")]


def _indexed(client, raw):
    client.reactions_list.return_value = index_response([item("C123", raw)])
    return {}


def _scanned(client, raw):
    client.conversations_history.return_value = history_response([raw])
    return {"bounds": excluding(before=date(2024, 1, 10)), "scan": True}


LISTINGS = {"index": _indexed, "scan": _scanned}


@pytest.mark.parametrize("listing", LISTINGS.values(), ids=LISTINGS.keys())
async def test_a_cut_short_user_list_without_the_user_is_read_again_in_full(listing):
    client = mock_client()
    listed = message(FIRST, ("fire", ["U999"]), ("eyes", ["U123"]))
    # Slack listed one of 60 users for each; only the first can hide the user.
    for reaction in listed["reactions"]:
        reaction["count"] = 60
    options = listing(client, listed)
    client.reactions_get.return_value = reactions_of(
        message(FIRST, ("fire", ["U999", "U123"]), ("eyes", ["U123"]))
    )
    found = await list_reactions(client, "U123", [CONVERSATION], **options)
    assert found == [expected(FIRST, "fire"), expected(FIRST, "eyes")]
    client.reactions_get.assert_awaited_once_with(
        channel="C123", timestamp=FIRST, full=True
    )


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        # The full read is cut short too.
        (reactions_of(cut_short(FIRST, ["U999"], 60)), "invalid_reaction_list"),
        # It describes another message, or another channel's.
        (reactions_of(message(SECOND, ("fire", ["U123"]))), "invalid_reaction_list"),
        (
            reactions_of(message(FIRST, ("fire", ["U123"])), channel="C999"),
            "invalid_reaction_list",
        ),
        (sdk_response({"ok": True}), "invalid_reaction_list"),
        (reactions_of(cut_short(FIRST, ["U123"], "60")), "invalid_reaction"),
        (api_error("not_allowed_token_type"), "not_allowed_token_type"),
    ],
)
async def test_a_full_read_that_cannot_settle_the_list_stops_discovery(answer, code):
    client = mock_client()
    options = _scanned(client, cut_short(FIRST, ["U999"], 60))
    if isinstance(answer, Exception):
        client.reactions_get.side_effect = answer
    else:
        client.reactions_get.return_value = answer
    with pytest.raises(ProviderError, match=code) as caught:
        await list_reactions(client, "U123", [CONVERSATION], **options)
    assert caught.value.outcome != "refused"
    assert_sanitized(caught.value)


@pytest.mark.parametrize(
    ("items", "code"),
    [
        ("nope", "invalid_reaction_list"),
        ([{"type": 3}], "invalid_reaction_list"),
        (
            [{"type": "message", "channel": "bad", "message": message()}],
            "invalid_reaction_list",
        ),
        (
            [{"type": "message", "channel": "C123", "message": {"ts": "x"}}],
            "invalid_reaction_list",
        ),
    ],
)
async def test_malformed_index_items_fail_closed(items, code):
    client = mock_client()
    client.reactions_list.return_value = sdk_response({"ok": True, "items": items})
    with pytest.raises(ProviderError, match=code):
        await list_reactions(client, "U123", [CONVERSATION])


@pytest.mark.parametrize(
    ("fields", "code"),
    [({"text": None}, "invalid_message"), ({"reactions": None}, "invalid_reaction")],
)
async def test_index_messages_are_checked_only_in_the_selected_channels(fields, code):
    client = mock_client()
    client.reactions_list.return_value = index_response(
        [
            item("C999", message(SECOND, ("fire", ["U123"]), **fields)),
            item("C123", message(FIRST, ("fire", ["U123"]))),
        ]
    )
    assert await list_reactions(client, "U123", [CONVERSATION]) == [
        expected(FIRST, "fire")
    ]
    with pytest.raises(ProviderError, match=code):
        await list_reactions(
            client,
            "U123",
            [Conversation(id="C999", name="other", conversation_type="public_channel")],
        )


async def test_a_malformed_copy_of_the_thread_parent_in_its_replies_is_skipped():
    client = mock_client()
    client.conversations_history.return_value = history_response(
        [message(FIRST, ("fire", ["U123"]), reply_count=1, thread_ts=FIRST)]
    )
    client.conversations_replies.return_value = history_response(
        [{"ts": FIRST, "text": None}, message(THIRD, ("eyes", ["U123"]))]
    )
    found = await list_reactions(
        client,
        "U123",
        [CONVERSATION],
        bounds=excluding(before=date(2024, 1, 10)),
        scan=True,
    )
    assert found == [expected(FIRST, "fire"), expected(THIRD, "eyes")]


async def test_other_index_refusals_stop_without_scanning():
    client = mock_client()
    client.reactions_list.side_effect = api_error("invalid_auth")
    with pytest.raises(ProviderError, match="invalid_auth") as caught:
        await list_reactions(
            client, "U123", [CONVERSATION], bounds=excluding(before=date(2024, 1, 10))
        )
    assert caught.value.outcome != "refused"
    assert_sanitized(caught.value)
    client.conversations_history.assert_not_awaited()


async def test_a_repeated_index_cursor_fails_closed():
    client = mock_client()
    client.reactions_list.side_effect = [
        index_response([], cursor="again"),
        index_response([], cursor="again"),
    ]
    with pytest.raises(ProviderError, match="repeated_cursor"):
        await list_reactions(client, "U123", [CONVERSATION])
    assert client.reactions_list.await_count == 2


async def test_missing_reaction_scope_names_the_scope_to_add():
    client = mock_client()
    client.reactions_list.side_effect = api_error("missing_scope")
    with pytest.raises(ProviderError, match="missing_scope") as caught:
        await list_reactions(client, "U123", [CONVERSATION])
    assert "reactions:read" in str(caught.value)


@pytest.mark.parametrize("method", ["conversations_history", "conversations_replies"])
async def test_a_scan_without_history_scopes_names_them(method):
    client = mock_client()
    client.conversations_history.return_value = sdk_response(
        {
            "ok": True,
            "messages": [
                {"ts": "1.0", "thread_ts": "1.0", "reply_count": 1, "user": "U9"}
            ],
        }
    )
    getattr(client, method).side_effect = api_error("missing_scope")
    with pytest.raises(ProviderError, match="channels:history") as caught:
        await list_reactions(
            client,
            "U123",
            [CONVERSATION],
            bounds=excluding(before=date(2024, 1, 10)),
            scan=True,
        )
    assert "reaction scanning" in str(caught.value)
    assert_sanitized(caught.value)


async def test_the_provider_lists_and_removes_reactions_in_resolved_channels():
    client = mock_client()
    provider = SlackProvider(client)
    client.reactions_list.return_value = index_response(
        [item("C123", message(FIRST, ("fire", ["U123"])))]
    )
    [channel] = await provider.resolve_channels(["C123"])
    assert await provider.list_reactions(IDENTITY, [channel]) == [
        expected(FIRST, "fire")
    ]
    client.reactions_remove.return_value = sdk_response({"ok": True})
    assert await provider.delete_reaction(expected(FIRST, "fire")) == "deleted"


@pytest.mark.parametrize(
    ("start", "expected"),
    [
        (datetime.min.replace(tzinfo=UTC), "0.000000"),
        (datetime(1970, 1, 2, tzinfo=UTC), "86400.000000"),
        (datetime(2024, 1, 3, 0, 0, 0, 1, tzinfo=UTC), "1704240000.000001"),
    ],
)
async def test_scan_bounds_are_exact_and_clamped_at_the_epoch(start, expected):
    client = mock_client()
    client.conversations_history.return_value = history_response([])
    found = await list_reactions(
        client, "U123", [CONVERSATION], bounds=TimeBounds(start=start), scan=True
    )
    assert found == []
    kwargs = client.conversations_history.await_args.kwargs
    # None is an omitted parameter: the SDK leaves it out of the request.
    assert kwargs.get("oldest") == expected
    assert kwargs.get("latest") is None


def test_slack_states_that_a_scan_reaches_only_threads_inside_the_limits():
    # Only a scan has the gap, so only a scanned plan states it.
    provider = SlackProvider(mock_client())
    assert SCAN_THREADS in provider.limitations
    assert SCAN_THREADS.subjects == frozenset({"reactions"})
    assert SCAN_THREADS.condition == "scanned"
    assert not SCAN_THREADS.at_confirmation
