import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from scorch.cleanup import (
    CleanupCancelledError,
    CleanupStoppedError,
    IneligibleCount,
    MessageCleanup,
    MessageRequest,
    TimeBounds,
)
from scorch.errors import ChatError
from scorch.providers.models import Identity
from scorch.providers.slack.message_discovery import NOT_USER_CONTENT
from scorch.providers.slack.provider import SlackProvider
from tests.support.secrets import assert_sanitized
from tests.support.slack import (
    FIRST,
    SECOND,
    THIRD,
    ObserverAbortError,
    api_error,
    assert_nothing_changed,
    auth_test,
    discovery_client,
    history_response,
    history_row,
    sdk_response,
    search_hit,
    search_response,
    users_info,
)

DAY = datetime(2025, 1, 1, tzinfo=UTC)
MIDNIGHT = str(int(DAY.timestamp()))


@pytest.mark.parametrize("replies", [False, True])
@pytest.mark.parametrize(
    ("end", "query_dates"),
    [
        (None, "after:2024-12-30"),
        (datetime(2025, 1, 3, tzinfo=UTC), "before:2025-01-04 after:2024-12-30"),
        (datetime(2025, 1, 2, 12, tzinfo=UTC), "before:2025-01-04 after:2024-12-30"),
    ],
)
async def test_utc_limits_filter_verified_history_and_replies(
    *, replies, end, query_dates
):
    start = DAY + timedelta(days=1)
    lower = Decimal(int(start.timestamp()))
    upper = Decimal(int((end or datetime(2025, 1, 3, tzinfo=UTC)).timestamp()))
    microsecond = Decimal("0.000001")
    timestamps = [
        format(value, ".6f")
        for value in (
            lower - microsecond,
            lower,
            lower + microsecond,
            upper - microsecond,
            upper,
            upper + microsecond,
        )
    ]
    client = discovery_client([search_hit(timestamp) for timestamp in timestamps])
    if replies:
        client.conversations_history.return_value = history_response([])
        client.conversations_replies.side_effect = lambda *, ts, **kwargs: (
            history_response([history_row(ts)])
        )

    plan = await MessageCleanup(SlackProvider(client)).discover(
        ["C123"], bounds=TimeBounds(start=start, end=end)
    )
    expected = timestamps[1:] if end is None else timestamps[1:4]
    assert [item.id for item in plan.messages] == expected
    assert all(item.created_at.tzinfo is UTC for item in plan.messages)
    assert plan.bounds.start == start
    assert client.search_messages.await_args.kwargs["query"] == (
        f"from:<@U123> in:<#C123> {query_dates}"
    )
    if replies:
        assert [
            call.kwargs["ts"] for call in client.conversations_replies.await_args_list
        ] == (timestamps)
    else:
        client.conversations_replies.assert_not_awaited()
    assert_nothing_changed(client)


async def test_exact_instant_retention_does_not_drop_same_day_candidates():
    cutoff = datetime(2023, 11, 14, 22, 13, 20, 2, tzinfo=UTC)
    client = discovery_client([search_hit(), search_hit(SECOND), search_hit(THIRD)])

    plan = await MessageCleanup(SlackProvider(client)).discover(
        ["C123"], bounds=TimeBounds(end=cutoff)
    )
    assert [item.id for item in plan.messages] == [FIRST]
    assert plan.bounds.end == cutoff
    assert "before:2023-11-16" in client.search_messages.await_args.kwargs["query"]


async def test_search_without_subtype_cannot_make_system_notice_eligible():
    client = discovery_client(
        [search_hit(), search_hit(SECOND)],
        records=[history_row(subtype="channel_join"), history_row(SECOND)],
    )

    plan = await MessageCleanup(SlackProvider(client)).discover(["C123"])
    assert [item.id for item in plan.messages] == [SECOND]
    assert plan.ineligible_reasons == (
        IneligibleCount(reason=NOT_USER_CONTENT, count=1),
    )
    client.chat_delete.assert_not_awaited()


async def test_apply_preserves_exact_timestamp_and_rechecks_identity():
    client = discovery_client()

    cleanup = MessageCleanup(SlackProvider(client))
    plan = await cleanup.discover(["C123"])
    client.chat_delete.assert_not_awaited()
    result = await cleanup.apply(plan)
    assert (result.eligible, result.deleted, result.failed) == (1, 1, 0)
    client.chat_delete.assert_awaited_once_with(channel="C123", ts=FIRST)
    # Resolution, discovery's identity, the listing, and apply each verify
    # the account.
    assert client.auth_test.await_count == 4


@pytest.mark.parametrize(
    "changed",
    [
        Identity(user_id="U999", workspace_id="T123"),
        Identity(user_id="U123", workspace_id="T999"),
    ],
)
async def test_apply_refuses_changed_identity(changed):
    client = discovery_client()

    cleanup = MessageCleanup(SlackProvider(client))
    plan = await cleanup.discover(["C123"])
    client.auth_test.return_value = auth_test(changed)
    client.users_info.return_value = users_info(changed)
    with pytest.raises(ChatError, match="different user or workspace"):
        await cleanup.apply(plan)
    client.chat_delete.assert_not_awaited()


@pytest.mark.parametrize(
    "change",
    [
        {"channel_id": "C999"},
        {"author_id": "U999"},
        {"deletable": False},
        {"created_at": datetime(2025, 1, 1, tzinfo=UTC)},
        {"id": ""},
    ],
)
async def test_entire_plan_validated_before_first_mutation(change):
    client = discovery_client([search_hit(), search_hit(SECOND)])

    cleanup = MessageCleanup(SlackProvider(client))
    plan = await cleanup.discover(["C123"], bounds=TimeBounds(end=DAY))
    bad = plan.messages[-1].model_copy(update=change)
    changed = plan.model_copy(update={"messages": (plan.messages[0], bad)})
    with pytest.raises(ChatError):
        await cleanup.apply(changed)
    client.chat_delete.assert_not_awaited()


async def test_duplicate_plan_items_refused():
    client = discovery_client()

    cleanup = MessageCleanup(SlackProvider(client))
    plan = await cleanup.discover(["C123"])
    with pytest.raises(ChatError, match=r"^Invalid message cleanup plan\."):
        await cleanup.apply(plan.model_copy(update={"messages": plan.messages * 2}))
    client.chat_delete.assert_not_awaited()


@pytest.mark.parametrize("workspace_wide", [True, False])
async def test_later_channel_discovery_failure_never_applies_partial_plan(
    workspace_wide,
):
    """A failure in the second channel stops discovery, however it was searched."""
    client = discovery_client([search_hit(), search_hit(SECOND, channel="C456")])
    if not workspace_wide:

        def search(*, query, **kwargs):
            if "in:" not in query:
                # Three pages for two channels: each channel is searched instead.
                hits = [search_hit(f"1700000001.{n:06d}") for n in range(100)]
                return search_response(hits, total=300, pages=3)
            if "in:<#C456>" in query:
                return search_response([search_hit(SECOND, channel="C456")])
            return search_response([search_hit()])

        client.search_messages.side_effect = search

    def history(*, channel, **kwargs):
        if channel == "C456":
            raise api_error("missing_scope")
        return history_response([history_row()])

    client.conversations_history.side_effect = history

    with pytest.raises(ChatError):
        await MessageCleanup(SlackProvider(client)).discover(["C123", "C456"])
    queries = [call.kwargs["query"] for call in client.search_messages.await_args_list]
    # Channels are searched one by one only in the fallback; there, the first
    # channel's failure stops discovery before the next is searched.
    assert any("in:" in query for query in queries) != workspace_wide
    client.chat_delete.assert_not_awaited()


async def test_a_discovery_callback_exception_reaches_the_caller_unchanged():
    # Real adapter discovery with named SDK mocks: the provider's translation of
    # request errors must not turn the caller's exception into request_failed.
    client = discovery_client([search_hit(), search_hit(SECOND)])
    client.conversations_history.return_value = history_response(
        [history_row(), history_row(SECOND)], is_limited=True
    )

    def on_note(note):
        raise ObserverAbortError(note.kind)

    with pytest.raises(ObserverAbortError, match="history_limited"):
        await MessageCleanup(SlackProvider(client)).discover(["C123"], on_note=on_note)
    client.chat_delete.assert_not_awaited()


async def test_limited_history_keeps_an_absent_candidate_unverifiable():
    client = discovery_client([search_hit(), search_hit(SECOND)])
    client.conversations_history.return_value = history_response(
        [history_row()], is_limited=True
    )
    client.conversations_replies.return_value = history_response([])
    cleanup = MessageCleanup(SlackProvider(client))
    with pytest.raises(ChatError, match="message_metadata_unverified"):
        await cleanup.discover(["C123"])
    client.chat_delete.assert_not_awaited()


async def test_item_refusals_and_already_gone_continue():
    client = discovery_client([search_hit(), search_hit(SECOND), search_hit(THIRD)])
    client.chat_delete.side_effect = [
        api_error("message_not_found"),
        api_error("cant_delete_message"),
        sdk_response({"ok": True, "channel": "C123", "ts": THIRD}),
    ]

    cleanup = MessageCleanup(SlackProvider(client))
    result = await cleanup.apply(await cleanup.discover(["C123"]))
    assert (
        result.eligible,
        result.deleted,
        result.already_gone,
        result.failed,
    ) == (3, 1, 1, 1)
    assert result.failures[0].code == "cant_delete_message"
    assert client.chat_delete.await_count == 3


@pytest.mark.parametrize(
    "error",
    [
        api_error("invalid_auth"),
        api_error("missing_scope"),
        api_error("ratelimited", status=429),
        api_error("internal_error"),
        api_error("confidential_acquisition_codename"),
        api_error("cant_delete_message_private_suffix"),
        api_error(None),
        api_error("cant_delete_message", status=503),
        api_error("message_not_found", status=500),
        TimeoutError("private data"),
        sdk_response({"ok": True}),
    ],
)
async def test_ambiguous_or_fatal_delete_stops_without_edit_fallback(error):
    client = discovery_client([search_hit(), search_hit(SECOND), search_hit(THIRD)])
    client.chat_delete.side_effect = [
        sdk_response({"ok": True, "channel": "C123", "ts": FIRST}),
        error,
    ]

    cleanup = MessageCleanup(SlackProvider(client))
    with pytest.raises(CleanupStoppedError) as caught:
        await cleanup.apply(
            await cleanup.discover(
                ["C123"], request=MessageRequest(action="delete_or_redact")
            )
        )
    result = caught.value.result
    assert (result.eligible, result.deleted, result.failed) == (3, 1, 1)
    assert client.chat_delete.await_count == 2
    client.chat_update.assert_not_awaited()
    assert_sanitized(caught.value)


async def test_only_explicit_delete_refusal_can_fall_back_to_redaction():
    client = discovery_client()
    client.chat_delete.side_effect = api_error("cant_delete_message")

    cleanup = MessageCleanup(SlackProvider(client))
    result = await cleanup.apply(
        await cleanup.discover(
            ["C123"], request=MessageRequest(action="delete_or_redact")
        )
    )
    assert (result.deleted, result.redacted, result.failed) == (0, 1, 0)
    client.chat_delete.assert_awaited_once()
    client.chat_update.assert_awaited_once()


async def test_cancellation_preserves_partial_results():
    client = discovery_client([search_hit(), search_hit(SECOND), search_hit(THIRD)])
    client.chat_delete.side_effect = [
        sdk_response({"ok": True, "channel": "C123", "ts": FIRST}),
        asyncio.CancelledError(),
    ]

    cleanup = MessageCleanup(SlackProvider(client))
    with pytest.raises(CleanupCancelledError) as caught:
        await cleanup.apply(await cleanup.discover(["C123"]))
    result = caught.value.result
    assert (result.eligible, result.deleted, result.failed) == (3, 1, 1)
    assert result.failures[0].code == "interrupted"
    assert client.chat_delete.await_count == 2
    client.chat_update.assert_not_awaited()


async def test_empty_search_is_valid_preview_and_noop_apply():
    client = discovery_client([])

    cleanup = MessageCleanup(SlackProvider(client))
    plan = await cleanup.discover(["C123"])
    assert plan.messages == ()
    result = await cleanup.apply(plan)
    assert result.eligible == result.deleted == result.failed == 0
    client.chat_delete.assert_not_awaited()
