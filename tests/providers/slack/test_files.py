"""Slack file listing and deletion: pagination, conversion, outcomes, and scopes."""

from datetime import UTC, datetime

import pytest

from scorch.errors import ProviderError
from scorch.providers.models import File, ShareMessage, TimeBounds
from scorch.providers.slack.files import (
    NOT_AN_UPLOAD,
    SHARES_INCOMPLETE,
    UNREPORTED_SHARES,
    UNSENT_ATTACHMENTS,
    delete_file,
    list_files,
)
from scorch.providers.slack.provider import SlackProvider
from tests.support.secrets import assert_sanitized
from tests.support.slack import (
    CONVERSATION,
    IDENTITY,
    api_error,
    file_info,
    file_page,
    file_row,
    mock_client,
    owned_by_identity,
    sdk_response,
)


def unchanged(client):
    """files.info answers that the planned target (shared nowhere) is unchanged."""
    client.files_info.return_value = file_info(
        file_row(created=1704067200, channels=[], shares={})
    )
    return client


# The message that shares a file_row file in C123, its owner's.
OWN_SHARE = ShareMessage(channel_id="C123", message_id="1.0", author_id="U123")


async def test_files_are_converted_with_every_share_and_only_for_the_owner():
    client = mock_client()
    shared = file_row(
        "F1",
        groups=["G456"],
        ims=["D789"],
        shares={"public": {"C123": []}, "private": {"G456": [], "G999": []}},
    )
    # Shared beyond the selection without its share messages, so it is read
    # again for them; the re-read names none either.
    client.files_info.return_value = file_info(shared)
    client.files_list.return_value = file_page(
        [
            shared,
            file_row("F2", user="U999"),
            file_row("F3", mode="tombstone", title="", name="gone.txt"),
            file_row("F4", mode="external", filetype=""),
        ]
    )
    found = await list_files(client, "U123", [CONVERSATION], files_scope="channels")
    assert found == [
        File(
            id="F1",
            owner_id="U123",
            created_at=datetime(2024, 1, 1, 12, tzinfo=UTC),
            channel_ids=("C123", "G456", "D789", "G999"),
            deletable=True,
            file_type="text",
            size=35,
            name="Private title",
        ),
        File(
            id="F3",
            owner_id="U123",
            created_at=datetime(2024, 1, 1, 12, tzinfo=UTC),
            channel_ids=("C123",),
            share_messages=(OWN_SHARE,),
            deletable=False,
            ineligible_reason=NOT_AN_UPLOAD,
            file_type="text",
            size=35,
            name="gone.txt",
        ),
        File(
            id="F4",
            owner_id="U123",
            created_at=datetime(2024, 1, 1, 12, tzinfo=UTC),
            channel_ids=("C123",),
            share_messages=(OWN_SHARE,),
            deletable=False,
            ineligible_reason=NOT_AN_UPLOAD,
            file_type="external",
            size=35,
            name="Private title",
        ),
    ]
    client.files_list.assert_awaited_once_with(
        user="U123", channel="C123", count=100, page=1, ts_from=None, ts_to=None
    )


@pytest.mark.parametrize(
    ("mode", "deletable"),
    [
        ("hosted", True),
        ("snippet", True),
        # Canvases and lists are documents other people edit.
        ("quip", False),
        ("list", False),
        ("tombstone", False),
        ("external", False),
        ("a_kind_not_seen_yet", False),
        (None, False),
    ],
)
async def test_only_verified_kinds_of_file_are_deletable(mode, deletable):
    row = file_row(mode=mode)
    if mode is None:
        del row["mode"]  # Slack left the field out
    client = mock_client()
    client.files_list.return_value = file_page([row])
    [found] = await list_files(client, "U123", [CONVERSATION], files_scope="channels")
    assert found.deletable is deletable


@pytest.mark.parametrize("title", [None, ""])
async def test_an_empty_title_falls_back_to_the_name_and_size_is_optional(title):
    client = mock_client()
    client.files_list.return_value = file_page([file_row(title=title, size=None)])
    [found] = await list_files(client, "U123", [CONVERSATION], files_scope="channels")
    assert found.name == "private-name.txt"
    assert found.size is None


async def test_pages_are_walked_completely_and_time_bounds_are_read_exactly():
    client = mock_client()
    client.files_list.side_effect = [
        file_page([file_row("F1")], total=2, page=1, pages=2, count=1),
        file_page([file_row("F2")], total=2, page=2, pages=2, count=1),
    ]
    found = await list_files(
        client,
        "U123",
        [CONVERSATION],
        bounds=TimeBounds(
            start=datetime(2024, 1, 3, 9, 30, 0, 500000, tzinfo=UTC),
            end=datetime(2024, 1, 10, 12, 30, 0, 1, tzinfo=UTC),
        ),
        files_scope="channels",
    )
    assert [f.id for f in found] == ["F1", "F2"]
    for page, call in enumerate(client.files_list.await_args_list, start=1):
        assert call.kwargs == {
            "user": "U123",
            "channel": "C123",
            "count": 100,
            "page": page,
            # files.list takes exact timestamps in whole seconds: the limits
            # themselves, the start rounded down and the end up, not the
            # midnights around them.
            "ts_from": "1704274200",  # 2024-01-03T09:30:00Z
            "ts_to": "1704889801",  # 2024-01-10T12:30:01Z
        }


async def test_orphan_listing_omits_the_channel_filter_and_shared_files():
    client = mock_client()
    client.files_list.return_value = file_page(
        [file_row("F1", channels=[], shares={}), file_row("F2")]
    )
    found = await list_files(client, "U123", [], files_scope="orphaned")
    assert [f.id for f in found] == ["F1"]
    assert found[0].channel_ids == ()
    assert client.files_list.await_args.kwargs["channel"] is None


@pytest.mark.parametrize(
    ("rows", "code"),
    [
        ([file_row("bad id")], "invalid_file"),
        ([file_row(user="not-a-user")], "invalid_file"),
        ([file_row(created="yesterday")], "invalid_file"),
        ([file_row(channels="C123")], "invalid_file"),
        ([file_row(channels=["not-a-channel"])], "invalid_file"),
        ([file_row(shares=[])], "invalid_file"),
        ([file_row(size=-1)], "invalid_file"),
        ([file_row(), file_row()], "repeated_file"),
        ("not a list", "invalid_file_list"),
    ],
)
async def test_malformed_listings_fail_closed_without_echoing_names(rows, code):
    client = mock_client()
    client.files_list.return_value = file_page(rows)
    with pytest.raises(ProviderError, match=code) as caught:
        await list_files(client, "U123", [CONVERSATION], files_scope="channels")
    assert caught.value.outcome != "refused"
    assert "private" not in str(caught.value).lower()
    assert_sanitized(caught.value)


@pytest.mark.parametrize(
    "paging",
    [
        {"count": 100, "total": 1, "page": 2, "pages": 1},
        {"count": 100, "total": 1, "page": 1, "pages": 2},
        {"count": 100, "total": "1", "page": 1, "pages": 1},
        {"count": 100, "total": 0, "page": 1, "pages": 1},
        {"count": 100, "total": 1, "page": 1},
    ],
)
async def test_inconsistent_paging_stops_discovery(paging):
    client = mock_client()
    client.files_list.return_value = sdk_response(
        {"ok": True, "files": [file_row()], "paging": paging}
    )
    with pytest.raises(ProviderError, match="invalid_pagination"):
        await list_files(client, "U123", [CONVERSATION], files_scope="channels")


FILE_READS = {
    "files_list": lambda client: list_files(
        client, "U123", [CONVERSATION], files_scope="channels"
    ),
    # The re-read right before a deletion.
    "files_info": lambda client: delete_file(
        client, PLANNED, check_owner=owned_by_identity
    ),
}


@pytest.mark.parametrize(("method", "reading"), FILE_READS.items())
async def test_missing_file_scope_names_the_scope_to_add(method, reading):
    client = mock_client()
    getattr(client, method).side_effect = api_error("missing_scope")
    with pytest.raises(ProviderError, match="missing_scope") as caught:
        await reading(client)
    assert "files:read" in str(caught.value)
    assert_sanitized(caught.value)
    client.files_delete.assert_not_awaited()


PLANNED = File(
    id="F1",
    owner_id="U123",
    created_at=datetime(2024, 1, 1, 12, tzinfo=UTC),
    channel_ids=("C123",),
    deletable=True,
)


@pytest.mark.parametrize(
    "current",
    [
        file_row(channels=["C123", "C999"]),
        file_row(ims=["D999"], shares={}),
        file_row(has_more_shares=True),
        file_row(mode="external"),
    ],
)
async def test_a_file_that_changed_since_the_plan_is_not_deleted(current):
    client = mock_client()
    client.files_info.return_value = file_info(current)
    with pytest.raises(ProviderError, match="file_changed") as caught:
        await delete_file(client, PLANNED, check_owner=owned_by_identity)
    assert caught.value.outcome == "refused"  # nothing changed; the run continues
    client.files_info.assert_awaited_once_with(file="F1")
    client.files_delete.assert_not_awaited()


@pytest.mark.parametrize(
    "current",
    [file_row(user="U999"), file_row(created=1704067200), {"id": "F1"}],
)
async def test_a_re_read_that_disagrees_on_identity_stops(current):
    client = mock_client()
    client.files_info.return_value = file_info(current)
    with pytest.raises(ProviderError, match="invalid_file") as caught:
        await delete_file(client, PLANNED, check_owner=owned_by_identity)
    assert caught.value.outcome != "refused"
    client.files_delete.assert_not_awaited()


async def test_a_file_gone_before_deletion_is_already_gone_and_fewer_shares_are_fine():
    client = mock_client()
    client.files_info.side_effect = api_error("file_not_found")
    assert (
        await delete_file(client, PLANNED, check_owner=owned_by_identity)
        == "already_gone"
    )
    client.files_delete.assert_not_awaited()
    client.files_info.side_effect = None
    client.files_info.return_value = file_info(file_row(channels=[], shares={}))
    client.files_delete.return_value = sdk_response({"ok": True})
    assert (
        await delete_file(client, PLANNED, check_owner=owned_by_identity) == "deleted"
    )


async def test_a_failed_re_read_stops_before_deleting():
    client = mock_client()
    client.files_info.side_effect = RuntimeError("private detail")
    with pytest.raises(ProviderError, match="request_failed") as caught:
        await delete_file(client, PLANNED, check_owner=owned_by_identity)
    assert caught.value.outcome != "refused"
    assert_sanitized(caught.value)
    client.files_delete.assert_not_awaited()


async def test_the_provider_lists_files_in_resolved_channels_or_orphaned():
    client = mock_client()
    provider = SlackProvider(client)
    client.files_list.return_value = file_page([file_row()])
    [channel] = await provider.resolve_channels(["C123"])
    found = await provider.list_files(IDENTITY, [channel], files_scope="channels")
    assert [f.id for f in found] == ["F1"]
    client.files_list.return_value = file_page([file_row(channels=[], shares={})])
    assert [
        f.id for f in await provider.list_files(IDENTITY, [], files_scope="orphaned")
    ] == ["F1"]


@pytest.mark.parametrize(
    "row",
    [
        file_row(created=10**20),
        file_row(shares={"public": "C123"}),
        file_row(title=5),
        file_row(title="", name=["private-name.txt"]),
        file_row(mode=None),
        file_row(created=True),
        file_row(created="1704110400"),
        file_row(size=True),
        file_row(shares=None),
        file_row(channels=("C123",)),
        # A missing share list would read as "shared nowhere", the orphan signal.
        *(
            {key: value for key, value in file_row().items() if key != missing}
            for missing in ("channels", "groups", "ims")
        ),
    ],
)
async def test_further_malformed_rows_are_rejected(row):
    client = mock_client()
    client.files_list.return_value = file_page([row])
    with pytest.raises(ProviderError, match="invalid_file"):
        await list_files(client, "U123", [CONVERSATION], files_scope="channels")


async def test_runaway_or_understated_pagination_stops():
    client = mock_client()
    client.files_list.side_effect = [
        file_page([file_row(f"F{page}")], total=200, page=page, pages=200)
        for page in range(1, 102)
    ]
    with pytest.raises(ProviderError, match="pagination_limit"):
        await list_files(client, "U123", [CONVERSATION], files_scope="channels")
    client = mock_client()
    client.files_list.return_value = file_page(
        [file_row("F1"), file_row("F2")], total=1, page=1, pages=1
    )
    with pytest.raises(ProviderError, match="invalid_pagination"):
        await list_files(client, "U123", [CONVERSATION], files_scope="channels")


async def test_a_file_record_may_omit_the_shares_field():
    row = {key: value for key, value in file_row().items() if key != "shares"}
    client = mock_client()
    client.files_list.return_value = file_page([row])
    (found,) = await list_files(client, "U123", [CONVERSATION], files_scope="channels")
    assert found.channel_ids == ("C123",)


async def test_orphan_listing_errors_are_translated_and_sanitized():
    client = mock_client()
    client.files_list.side_effect = api_error("invalid_auth")
    with pytest.raises(ProviderError, match="invalid_auth") as caught:
        await list_files(client, "U123", [], files_scope="orphaned")
    assert_sanitized(caught.value)
    client.files_list.side_effect = api_error("missing_scope")
    with pytest.raises(ProviderError, match="files:read"):
        await list_files(client, "U123", [], files_scope="orphaned")


@pytest.mark.parametrize("flag", ["has_more_shares", "skipped_shares"])
async def test_omitted_shares_are_completed_through_files_info(flag):
    client = mock_client()
    client.files_list.return_value = file_page([file_row("F1", **{flag: True})])
    client.files_info.return_value = file_info(
        file_row(
            "F1",
            groups=["G456"],
            shares={"public": {"C123": []}, "private": {"G456": []}},
        )
    )
    [found] = await list_files(client, "U123", [CONVERSATION], files_scope="channels")
    assert found.channel_ids == ("C123", "G456")
    assert found.deletable is True
    client.files_info.assert_awaited_once_with(file="F1")
    # The orphan listing cannot trust an empty visible share list either.
    client.files_list.return_value = file_page(
        [file_row("F1", channels=[], shares={}, **{flag: True})]
    )
    assert await list_files(client, "U123", [], files_scope="orphaned") == []


@pytest.mark.parametrize("flag", ["has_more_shares", "skipped_shares"])
async def test_share_completion_never_drops_a_share_the_listing_showed(flag):
    # The listing saw a protected channel; the re-read no longer does (for
    # example after the user left it). The exclusion must survive.
    client = mock_client()
    client.files_list.return_value = file_page(
        [
            file_row(
                "F1",
                groups=["G999"],
                shares={"public": {"C123": []}, "private": {"G999": []}},
                **{flag: True},
            )
        ]
    )
    client.files_info.return_value = file_info(file_row("F1"))
    [found] = await list_files(client, "U123", [CONVERSATION], files_scope="channels")
    assert found.channel_ids == ("C123", "G999")
    # Nor does an empty re-read turn a shared file into an orphan.
    client.files_list.return_value = file_page(
        [file_row("F1", channels=["C999"], shares={}, **{flag: True})]
    )
    client.files_info.return_value = file_info(file_row("F1", channels=[], shares={}))
    assert await list_files(client, "U123", [], files_scope="orphaned") == []


@pytest.mark.parametrize("flag", ["has_more_shares", "skipped_shares"])
async def test_files_whose_complete_shares_are_unavailable_are_not_deletable(flag):
    client = mock_client()
    client.files_list.return_value = file_page([file_row("F1", **{flag: True})])
    client.files_info.return_value = file_info(file_row("F1", **{flag: True}))
    [found] = await list_files(client, "U123", [CONVERSATION], files_scope="channels")
    assert found.deletable is False
    assert found.ineligible_reason == SHARES_INCOMPLETE
    assert found.channel_ids == ("C123",)
    unshared = file_row("F1", channels=[], shares={}, **{flag: True})
    client.files_list.return_value = file_page([unshared])
    client.files_info.return_value = file_info(unshared)
    [orphan] = await list_files(client, "U123", [], files_scope="orphaned")
    assert orphan.deletable is False
    assert orphan.channel_ids == ()


@pytest.mark.parametrize(
    "detail",
    [
        {"id": "F999"},
        {"user": "U999"},
        # A different upload time could move the file inside the date range.
        {"created": 1704024000},
        {"has_more_shares": "yes"},
    ],
)
async def test_share_completion_must_describe_the_same_file(detail):
    client = mock_client()
    client.files_list.return_value = file_page([file_row("F1", has_more_shares=True)])
    client.files_info.return_value = file_info(file_row("F1", **detail))
    with pytest.raises(ProviderError, match="invalid_file"):
        await list_files(client, "U123", [CONVERSATION], files_scope="channels")
    client.files_list.return_value = file_page([file_row("F1", skipped_shares=None)])
    with pytest.raises(ProviderError, match="invalid_file"):
        await list_files(client, "U123", [CONVERSATION], files_scope="channels")


@pytest.mark.parametrize(
    ("pages_served", "code"),
    [
        # The total changes between pages.
        (
            [
                {"files": [file_row("F1")], "total": 2, "pages": 2, "count": 1},
                {"files": [file_row("F2")], "total": 3, "page": 2, "pages": 2},
            ],
            "listing_changed",
        ),
        # More rows than the page capacity.
        (
            [{"files": [file_row("F1"), file_row("F2")], "total": 2, "count": 1}],
            "invalid_pagination",
        ),
    ],
)
async def test_incomplete_or_changing_listings_stop_discovery(pages_served, code):
    client = mock_client()
    client.files_list.side_effect = [file_page(**page) for page in pages_served]
    with pytest.raises(ProviderError, match=code) as caught:
        await list_files(client, "U123", [CONVERSATION], files_scope="channels")
    # Search's index lag is no explanation for another listing.
    assert "search" not in str(caught.value)


async def test_the_total_only_bounds_the_listing():
    """files.list counts files it no longer returns and leaves their places
    empty, so its pages come back short; every page up to the last is read."""
    client = mock_client()
    client.files_list.side_effect = [
        file_page([file_row("F1")], total=160, page=1, pages=2),
        file_page([file_row("F2")], total=160, page=2, pages=2),
    ]
    found = await list_files(client, "U123", [CONVERSATION], files_scope="channels")
    assert [file.id for file in found] == ["F1", "F2"]
    assert client.files_list.await_count == 2


@pytest.mark.parametrize(
    ("start", "expected"),
    [
        # Before the epoch, the listing starts at the epoch.
        (datetime.min.replace(tzinfo=UTC), "0"),
        (datetime(1969, 12, 31, 23, 59, 59, tzinfo=UTC), "0"),
        (datetime(1970, 1, 1, 0, 0, 1, 1, tzinfo=UTC), "1"),
    ],
)
async def test_lower_limits_outside_the_epoch_are_clamped(start, expected):
    client = mock_client()
    client.files_list.return_value = file_page([])
    await list_files(
        client,
        "U123",
        [CONVERSATION],
        bounds=TimeBounds(start=start),
        files_scope="channels",
    )
    assert client.files_list.await_args.kwargs["ts_from"] == expected


def test_slack_declares_unreported_shares_as_a_files_limitation_shown_at_confirmation():
    # Slack drops shares in private conversations the user is not a member of,
    # such as one they left, without a sign, and files.delete still removes the
    # file there (safety contract 8).
    provider = SlackProvider(mock_client())
    assert UNREPORTED_SHARES in provider.limitations
    assert UNREPORTED_SHARES.subjects == frozenset({"files"})
    assert UNREPORTED_SHARES.at_confirmation
    assert "private conversations you are not a member of" in UNREPORTED_SHARES.message


def test_slack_declares_unsent_attachments_on_plans_of_orphaned_files():
    # A file attached in Slack's app to a scheduled message or a draft has no
    # share Slack reports, so it is listed as orphaned.
    provider = SlackProvider(mock_client())
    assert UNSENT_ATTACHMENTS in provider.limitations
    assert (
        UNSENT_ATTACHMENTS.subjects,
        UNSENT_ATTACHMENTS.condition,
        UNSENT_ATTACHMENTS.at_confirmation,
    ) == (frozenset({"files"}), "orphaned", True)
