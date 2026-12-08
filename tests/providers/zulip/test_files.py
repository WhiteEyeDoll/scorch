"""Uploads through ``ZulipProvider``: each with every share its messages
show, links the user cannot see counted as hidden shares, the scopes, and
deleting one after reading it again right before."""

import json
from collections.abc import AsyncGenerator, Iterator
from datetime import UTC, datetime

import pytest

from scorch.errors import AuthenticationError, ProviderError
from scorch.providers.models import File, Identity
from scorch.providers.zulip.provider import ZulipProvider
from scorch.providers.zulip.session import open_client
from tests.support.wire import Answer, local_server
from tests.support.zulip import (
    REALM_UUID,
    SENT,
    USER_ID,
    ZulipServer,
    attachment,
    attachments,
    by_ids,
    credentials,
    error,
    members,
    message_row,
    stream,
    streams,
    success,
)

ME = Identity(user_id=str(USER_ID), workspace_id=REALM_UUID)
ATTACHMENTS = "GET /api/v1/attachments"
MESSAGES = "GET /api/v1/messages"
DELETE = "DELETE /api/v1/attachments/1"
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


@pytest.fixture
def url(zulip: ZulipServer) -> Iterator[str]:
    with local_server(zulip) as address:
        yield address


@pytest.fixture
async def provider(url: str) -> AsyncGenerator[ZulipProvider]:
    async with open_client(credentials(url), timeout=5) as client:
        yield ZulipProvider(client)


async def listed(provider: ZulipProvider, include: list[str], scope="channels"):
    channels = await provider.resolve_channels(include) if include else []
    return await provider.list_files(ME, channels, files_scope=scope)


async def test_each_upload_has_every_share_its_messages_show(provider):
    files = {f.id: f for f in await listed(provider, ["general"], "channels")}
    assert {key: f.channel_ids for key, f in files.items()} == {
        "1": ("3",),
        "2": ("3", "4"),
        "4": ("3",),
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
        ("3",),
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
            "invalid_response",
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
    assert (caught.value.code, caught.value.outcome) == ("invalid_response", "stopped")


@pytest.mark.parametrize(
    ("after", "outcome"),
    [([], "already_gone"), ([attachment(1, 11)], "refused"), (None, "refused")],
    ids=["gone", "still-there", "cannot-tell"],
)
async def test_a_refused_deletion_is_read_back(provider, zulip, after, outcome):
    file = await planned(provider)
    calls = iter([attachments(attachment(1, 11))])

    def listing(sent: object) -> object:
        first = next(calls, None)
        if first is not None:
            return first
        return (
            attachments(*after) if after is not None else Answer(status=200, body=b"x")
        )

    zulip.answers[ATTACHMENTS] = listing
    zulip.answers[DELETE] = error("BAD_REQUEST")
    if outcome == "already_gone":
        assert await provider.delete_file(file) == "already_gone"
        return
    with pytest.raises(ProviderError) as caught:
        await provider.delete_file(file)
    assert (caught.value.code, caught.value.outcome) == ("change_refused", "refused")


@pytest.mark.parametrize(
    ("answer", "kind", "outcome"),
    [
        (error("UNAUTHORIZED"), AuthenticationError, "stopped"),
        (error("SOMETHING_NEW"), ProviderError, "uncertain"),
    ],
)
async def test_other_answers_stop_the_run(provider, zulip, answer, kind, outcome):
    file = await planned(provider)
    zulip.answers[DELETE] = answer
    with pytest.raises(kind) as caught:
        await provider.delete_file(file)
    assert caught.value.outcome == outcome


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"deletable": False}, "file_not_deletable"),
        ({"id": "x1"}, "file_not_deletable"),
        ({"id": "01"}, "file_not_deletable"),
        ({"owner_id": "10"}, "item_owner_mismatch"),
    ],
)
async def test_an_upload_scorch_could_not_have_listed_is_never_read_or_sent(
    provider, zulip, changes, code
):
    file = (await planned(provider)).model_copy(update=changes)
    reads = zulip.routes().count(ATTACHMENTS)
    with pytest.raises(ProviderError) as caught:
        await provider.delete_file(file)
    assert caught.value.code == code
    assert zulip.routes().count(ATTACHMENTS) == reads
    assert DELETE not in zulip.routes()
