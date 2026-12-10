"""Uploads through ``ZulipProvider``: each with every share its messages
show, links the user cannot see counted as hidden shares, the scopes, and
deleting one after reading it again right before."""

import json
from datetime import UTC, datetime

import pytest

from scorch.errors import ProviderError
from scorch.providers.models import File, Identity, TimeBounds
from scorch.providers.zulip.files import LISTING_LIFETIME, Uploads
from scorch.providers.zulip.provider import ZulipProvider
from tests.support.zulip import (
    REALM_UUID,
    SENT,
    USER_ID,
    ZulipServer,
    attachment,
    attachments,
    by_ids,
    error,
    members,
    message_row,
    registered,
    scheduled,
    scheduled_row,
    stream,
    streams,
    success,
)

ME = Identity(user_id=str(USER_ID), workspace_id=REALM_UUID)
ATTACHMENTS = "GET /api/v1/attachments"
MESSAGES = "GET /api/v1/messages"
DELETE = "DELETE /api/v1/attachments/1"
SCHEDULED = "GET /api/v1/scheduled_messages"
DRAFTS = "GET /api/v1/drafts"
# Messages that link uploads: in general (3), random (4), a direct message,
# and one the user cannot see (99).
ROWS = [
    message_row(11),
    message_row(12, stream_id=4),
    message_row(13, participants=(9, 10)),
]
LISTED = [
    attachment(1, 11, name="report.PDF"),
    attachment(2, 11, 12),
    attachment(3, 13),
    attachment(4, 11, 99),
    attachment(5),
]


@pytest.fixture
def zulip() -> ZulipServer:
    return ZulipServer(
        {
            "GET /api/v1/streams": streams(stream(3, "general"), stream(4, "random")),
            "GET /api/v1/users": members({9: "Test Me", 10: "Test Other"}),
            ATTACHMENTS: attachments(*LISTED),
            MESSAGES: by_ids(ROWS),
        }
    )


async def listed(provider: ZulipProvider, include: list[str], scope="channels"):
    channels = await provider.resolve_channels(include) if include else []
    return await provider.list_files(ME, channels, files_scope=scope)


async def test_each_upload_has_every_share_its_messages_show(provider):
    files = {f.id: f for f in await listed(provider, ["general"], "channels")}
    assert {key: f.channel_ids for key, f in files.items()} == {
        "1": ("id:3",),
        "2": ("id:3", "id:4"),
        "4": ("id:3",),
    }
    first = files["1"]
    assert (
        first.deletable,
        first.hidden_shares,
        first.file_type,
        first.size,
        first.name,
    ) == (True, 0, "pdf", 35, "report.PDF")
    assert (first.owner_id, first.created_at) == (
        str(USER_ID),
        datetime.fromtimestamp(SENT, UTC),
    )


async def test_links_the_user_cannot_see_are_counted_as_hidden_shares(provider, zulip):
    zulip.answers[ATTACHMENTS] = attachments(attachment(4, 11, 98, 99))
    [linked] = await listed(provider, ["general"])
    assert (linked.channel_ids, linked.hidden_shares, linked.deletable) == (
        ("id:3",),
        2,
        True,
    )


@pytest.mark.parametrize(
    ("include", "scope", "expected"),
    [
        (["random"], "channels", ["2"]),
        (["dm:10"], "channels", ["3"]),
        ([], "orphaned", ["5"]),
        (["random"], "channels_and_orphaned", ["2", "5"]),
    ],
)
async def test_the_scope_decides_which_uploads_are_listed(
    provider, include, scope, expected
):
    assert [f.id for f in await listed(provider, include, scope)] == expected


async def test_a_creation_time_in_milliseconds_is_read_too(provider, zulip):
    zulip.answers[ATTACHMENTS] = attachments(attachment(5, create_time=SENT * 1000))
    [orphan] = await listed(provider, [], "orphaned")
    assert orphan.created_at == datetime.fromtimestamp(SENT, UTC)


async def test_the_messages_are_read_back_a_hundred_at_a_time(provider, zulip):
    many = list(range(1000, 1150))
    zulip.answers[ATTACHMENTS] = attachments(attachment(5, *many))
    zulip.answers[MESSAGES] = by_ids([message_row(n) for n in many])
    [shared] = await listed(provider, ["general"])
    assert shared.deletable
    reads = [
        json.loads(s.params["message_ids"]) for s in zulip.sent if s.route == MESSAGES
    ]
    assert [len(ids) for ids in reads] == [100, 50]


@pytest.mark.parametrize(
    ("answers", "code"),
    [
        (
            {ATTACHMENTS: attachments(attachment(1, 11), attachment(1, 11))},
            "repeated_file",
        ),
        (
            {MESSAGES: lambda sent: success(messages=[message_row(77)])},
            "invalid_message",
        ),
        ({MESSAGES: lambda sent: success(messages=[{"id": 11}])}, "invalid_response"),
        (
            {MESSAGES: by_ids([{**message_row(11), "type": "private"}])},
            "invalid_response",
        ),
        (
            {MESSAGES: by_ids([{**message_row(11), "stream_id": None}])},
            "invalid_response",
        ),
        (
            {MESSAGES: by_ids([{**ROWS[2], "id": 11, "type": "stream"}])},
            "invalid_response",
        ),
    ],
    ids=[
        "file-twice",
        "unasked-row",
        "bad-row",
        "dm-type-mismatch",
        "no-channel",
        "recipients-type-mismatch",
    ],
)
async def test_a_listing_scorch_cannot_trust_stops(provider, zulip, answers, code):
    zulip.answers.update(answers)
    with pytest.raises(ProviderError) as caught:
        await listed(provider, ["general"])
    assert caught.value.code == code


async def planned(provider: ZulipProvider) -> File:
    [file] = [f for f in await listed(provider, ["general"]) if f.id == "1"]
    return file


@pytest.mark.parametrize(
    ("planned_id", "now"),
    [("1", attachment(1, 11)), ("4", attachment(4, 11, 99))],
    ids=["no-hidden-shares", "as-many-hidden-shares"],
)
async def test_an_upload_unchanged_since_the_plan_is_deleted(
    provider, zulip, planned_id, now
):
    [file] = [f for f in await listed(provider, ["general"]) if f.id == planned_id]
    # Found again among the others, wherever it is listed.
    zulip.answers[ATTACHMENTS] = attachments(attachment(5), now)
    route = f"DELETE /api/v1/attachments/{planned_id}"
    zulip.answers[route] = success()
    assert await provider.delete_file(file) == "deleted"
    assert zulip.routes().count(route) == 1


@pytest.mark.parametrize(
    "now",
    [
        [attachment(1, 11, 12)],
        [attachment(1, 11, 99)],
    ],
    ids=["shared-elsewhere-now", "more-hidden-shares-now"],
)
async def test_an_upload_changed_since_the_plan_is_refused_unsent(provider, zulip, now):
    file = await planned(provider)
    zulip.answers[ATTACHMENTS] = attachments(*now)
    with pytest.raises(ProviderError) as caught:
        await provider.delete_file(file)
    assert (caught.value.code, caught.value.outcome) == ("file_changed", "refused")
    assert DELETE not in zulip.routes()


async def test_an_upload_gone_before_the_request_is_already_gone(provider, zulip):
    file = await planned(provider)
    zulip.answers[ATTACHMENTS] = attachments()
    assert await provider.delete_file(file) == "already_gone"
    assert DELETE not in zulip.routes()


async def test_another_upload_under_the_same_id_stops_the_run(provider, zulip):
    file = await planned(provider)
    zulip.answers[ATTACHMENTS] = attachments(attachment(1, 11, create_time=SENT + 5))
    with pytest.raises(ProviderError) as caught:
        await provider.delete_file(file)
    assert (caught.value.code, caught.value.outcome) == ("invalid_file", "stopped")


async def planned_pair(provider: ZulipProvider, zulip: ZulipServer) -> list[File]:
    """Uploads 1 and 4 as planned, with the server ready to delete both."""
    files = [f for f in await listed(provider, ["general"]) if f.id in {"1", "4"}]
    zulip.answers[DELETE] = success()
    zulip.answers["DELETE /api/v1/attachments/4"] = success()
    return files


async def test_deletions_close_together_share_a_listing_but_not_message_reads(
    provider, zulip
):
    first, second = await planned_pair(provider, zulip)
    before = len(zulip.sent)
    assert [await provider.delete_file(f) for f in (first, second)] == [
        "deleted",
        "deleted",
    ]
    routes = zulip.routes()[before:]
    assert (routes.count(ATTACHMENTS), routes.count(MESSAGES)) == (1, 2)


@pytest.mark.parametrize(
    "linking_now",
    [[message_row(11, stream_id=4)], []],
    ids=["moved-to-another-channel", "no-longer-visible"],
)
async def test_linking_messages_are_read_again_right_before_each_deletion(
    provider, zulip, linking_now
):
    first, second = await planned_pair(provider, zulip)
    await provider.delete_file(first)
    # The listing is still recent; message 11, which links upload 4, is not
    # where it was.
    zulip.answers[MESSAGES] = by_ids(linking_now)
    with pytest.raises(ProviderError) as caught:
        await provider.delete_file(second)
    assert caught.value.code == "file_changed"
    assert "DELETE /api/v1/attachments/4" not in zulip.routes()


async def test_a_refused_deletion_is_judged_from_a_fresh_listing(provider, zulip):
    first, second = await planned_pair(provider, zulip)
    await provider.delete_file(first)
    # Upload 4 went after the recent listing, so the deletion is refused.
    zulip.answers[ATTACHMENTS] = attachments(attachment(1, 11))
    zulip.answers["DELETE /api/v1/attachments/4"] = error("BAD_REQUEST")
    assert await provider.delete_file(second) == "already_gone"


async def _synced() -> bool:
    return True


async def test_a_listing_serves_deletions_for_its_lifetime_only(client, zulip):
    now = [0.0]
    uploads = Uploads(client, drafts_synced=_synced, clock=lambda: now[0])
    for seconds in (0.0, LISTING_LIFETIME - 0.1, LISTING_LIFETIME, 15.0):
        now[0] = seconds
        await uploads.recent()
    # Listed at 0 and at 10 seconds, which serves 15 too.
    assert zulip.routes().count(ATTACHMENTS) == 2


async def test_an_upload_made_outside_the_dates_is_left_out_unread(provider, zulip):
    zulip.answers[ATTACHMENTS] = attachments(
        attachment(1, 11, create_time=SENT - 1), attachment(2, 12, create_time=SENT)
    )
    channels = await provider.resolve_channels(["general", "random"])
    found = await provider.list_files(
        ME,
        channels,
        files_scope="channels",
        bounds=TimeBounds(start=datetime.fromtimestamp(SENT, UTC)),
    )
    assert [file.id for file in found] == ["2"]
    asked = [
        json.loads(s.params["message_ids"]) for s in zulip.sent if s.route == MESSAGES
    ]
    assert asked == [[12]]


def linking(attachment_id: int) -> str:
    """A link to upload ``attachment_id`` of LISTED."""
    [listed] = [entry for entry in LISTED if entry["id"] == attachment_id]
    return f"[file](/user_uploads/{listed['path_id']})"


def drafts(
    *contents: str, to: tuple[str, list[int]] = ("stream", [3])
) -> dict[str, object]:
    """``GET /drafts``: the user's synced drafts holding ``contents``, each
    of the type and to the recipients ``to`` gives, by default to general."""
    kind, recipients = to
    return success(
        count=len(contents),
        drafts=[
            {
                "id": index,
                "type": kind,
                "to": recipients,
                "topic": "private topic",
                "content": content,
                "timestamp": SENT,
            }
            for index, content in enumerate(contents, 1)
        ],
    )


# A draft without a recipient, as Zulip lists one.
UNADDRESSED = ("", [])


@pytest.mark.parametrize(
    ("to", "destinations"),
    [(("stream", [4]), ["id:4"]), (UNADDRESSED, [])],
    ids=["draft-to-random", "draft-to-nobody"],
)
async def test_links_in_scheduled_messages_and_drafts_are_unsent_shares(
    provider, zulip, to, destinations
):
    zulip.answers[SCHEDULED] = scheduled(
        scheduled_row(1, content=linking(1)),
        scheduled_row(2, [10], content=linking(5)),
        scheduled_row(3, [10], content=linking(2)),
    )
    zulip.answers[DRAFTS] = drafts(linking(1), "no link", to=to)
    files = {
        f.id: f for f in await listed(provider, ["general"], "channels_and_orphaned")
    }
    # Upload 5 is linked only from a scheduled message: not orphaned, and
    # nowhere in the selected channels either. Each unsent share says where
    # it is to be sent, but a draft without a recipient.
    assert {
        key: (f.unsent_shares, list(f.unsent_channel_ids)) for key, f in files.items()
    } == {
        "1": (2, ["id:3", *destinations]),
        "2": (1, ["dm:9,10"]),
        "4": (0, []),
    }


@pytest.mark.parametrize("count", [0, 2], ids=["fewer", "more"])
async def test_drafts_that_differ_from_their_count_stop_the_listing(
    provider, zulip, count
):
    # A draft counted but left out could link an upload, which would then
    # be judged orphaned.
    zulip.answers[DRAFTS] = {**drafts(linking(1)), "count": count}
    with pytest.raises(ProviderError) as caught:
        await listed(provider, [], "orphaned")
    assert (caught.value.code, caught.value.outcome) == ("invalid_response", "stopped")


async def test_drafts_the_server_does_not_keep_are_not_read(provider, zulip):
    zulip.answers["POST /api/v1/register"] = registered(
        user_settings={"enable_drafts_synchronization": False}
    )
    zulip.answers[DRAFTS] = error("BAD_REQUEST", "drafts are not synced")
    [orphan] = await listed(provider, [], "orphaned")
    assert (orphan.id, orphan.unsent_shares) == ("5", 0)
    assert DRAFTS not in zulip.routes()


async def test_an_upload_linked_from_a_message_scheduled_since_the_plan_is_kept(
    provider, zulip
):
    file = await planned(provider)
    zulip.answers[SCHEDULED] = scheduled(scheduled_row(1, content=linking(1)))
    with pytest.raises(ProviderError) as caught:
        await provider.delete_file(file)
    assert (caught.value.code, caught.value.outcome) == ("file_changed", "refused")
    assert DELETE not in zulip.routes()


async def test_an_unsent_link_now_to_be_sent_where_the_plan_did_not_show_is_kept(
    provider, zulip
):
    # The plan saw a draft without a recipient link the upload; the draft is
    # now addressed to random.
    zulip.answers[DRAFTS] = drafts(linking(1), to=UNADDRESSED)
    file = await planned(provider)
    zulip.answers[DRAFTS] = drafts(linking(1), to=("stream", [4]))
    with pytest.raises(ProviderError) as caught:
        await provider.delete_file(file)
    assert (caught.value.code, caught.value.outcome) == ("file_changed", "refused")
    assert DELETE not in zulip.routes()


@pytest.mark.parametrize(
    "to",
    [("stream", [3, 4]), ("stream", []), ("private", []), ("direct", [10])],
    ids=["two-channels", "no-channel", "no-recipient", "unknown-type"],
)
async def test_a_draft_addressed_as_zulip_never_lists_one_stops_the_listing(
    provider, zulip, to
):
    zulip.answers[DRAFTS] = drafts("no link", to=to)
    with pytest.raises(ProviderError) as caught:
        await listed(provider, ["general"])
    assert (caught.value.code, caught.value.outcome) == ("invalid_response", "stopped")
