"""Message discovery through ``ZulipProvider``: one ``sender`` narrow per
conversation, every row checked, eligibility from the settings, time bounds
as anchors, and progress per conversation."""

import json
from datetime import UTC, datetime

import pytest

from scorch.errors import ProviderError
from scorch.providers.events import (
    DiscoveryNote,
    DiscoveryProgress,
    observe_discovery_notes,
    observe_discovery_progress,
)
from scorch.providers.models import Identity, TimeBounds
from scorch.providers.zulip.messages import UPLOADS_FOLLOW
from scorch.providers.zulip.provider import ZulipProvider
from scorch.providers.zulip.settings import ARCHIVED, EDITING_OFF
from tests.support.zulip import (
    REALM_UUID,
    SENT,
    USER_ID,
    ZulipServer,
    by_narrow,
    members,
    message_row,
    registered,
    stream,
    streams,
    success,
)

MESSAGES = "GET /api/v1/messages"
ME = Identity(user_id=str(USER_ID), workspace_id=REALM_UUID)
ROWS = {
    "3": [message_row(1), message_row(2, content="")],
    "7": [message_row(3, stream_id=7)],
    "[10]": [message_row(4, participants=(9, 10))],
}


@pytest.fixture
def zulip() -> ZulipServer:
    return ZulipServer(
        {
            "GET /api/v1/streams": streams(
                stream(3, "general"), stream(7, "old", archived=True)
            ),
            "GET /api/v1/users": members({9: "Test Me", 10: "Test Other"}),
            MESSAGES: by_narrow(ROWS),
        }
    )


async def listed(provider: ZulipProvider, include: list[str], **limits):
    channels = await provider.resolve_channels(include)
    return await provider.list_messages(ME, channels, bounds=TimeBounds(**limits))


async def test_each_conversations_messages_are_found_with_their_verdicts(provider):
    found = await listed(provider, ["general", "old", "dm:10"])
    assert [(m.id, m.channel_id, m.deletable, m.editable) for m in found] == [
        ("4", "dm:9,10", True, True),
        ("1", "id:3", True, True),
        ("2", "id:3", True, True),
        ("3", "id:7", False, False),
    ]
    assert found[1].text == "private message text"
    assert found[1].author_id == str(USER_ID)
    assert found[1].created_at == datetime.fromtimestamp(SENT + 1, UTC)
    assert found[3].ineligible_reason == ARCHIVED


async def test_hidden_history_is_noted_for_its_conversation(provider, zulip):
    zulip.answers[MESSAGES] = success(
        messages=ROWS["3"], found_newest=True, history_limited=True
    )
    notes: list[DiscoveryNote] = []
    with observe_discovery_notes(notes.append):
        found = await listed(provider, ["general"])
    assert [message.id for message in found] == ["1", "2"]
    assert notes == [DiscoveryNote(kind="history_limited", channel_id="id:3")]


async def test_the_narrows_ask_for_the_users_messages_in_each_conversation(
    provider, zulip
):
    await listed(provider, ["general", "dm:10", "dm:9"])
    narrows = [
        json.loads(sent.params["narrow"])
        for sent in zulip.sent
        if sent.route == MESSAGES
    ]
    sender = {"operator": "sender", "operand": USER_ID}
    assert narrows == [
        [sender, {"operator": "dm", "operand": [9]}],
        [sender, {"operator": "dm", "operand": [10]}],
        [sender, {"operator": "channel", "operand": 3}],
    ]


async def test_time_bounds_start_and_stop_the_reading(provider, zulip):
    await listed(
        provider,
        ["general"],
        start=datetime(2023, 11, 14, 9, 30, 0, 1, tzinfo=UTC),
        end=datetime(2023, 11, 20, tzinfo=UTC),
    )
    [sent] = [sent for sent in zulip.sent if sent.route == MESSAGES]
    # The reading starts at the exact limit, not at the midnight before it.
    assert (sent.params["anchor"], sent.params["anchor_date"]) == (
        "date",
        "2023-11-14T09:30:00.000001+00:00",
    )


async def test_the_organisations_settings_decide_eligibility(provider, zulip):
    zulip.answers["POST /api/v1/register"] = registered(
        realm_message_content_delete_limit_seconds=600,
        realm_allow_message_editing=False,
    )
    found = await listed(provider, ["general"])
    assert {m.ineligible_reason.code for m in found if m.ineligible_reason} == {
        "delete_time_limit"
    }
    assert not any(m.editable for m in found)
    assert {m.not_editable_reason for m in found} == {EDITING_OFF}


@pytest.mark.parametrize(
    "setting",
    [
        "realm_message_content_delete_limit_seconds",
        "realm_message_content_edit_limit_seconds",
    ],
)
@pytest.mark.parametrize("seconds", [-1, 10**15], ids=["negative", "too-long"])
async def test_a_time_limit_no_organisation_can_have_is_refused(
    provider, zulip, setting, seconds
):
    zulip.answers["POST /api/v1/register"] = registered(**{setting: seconds})
    with pytest.raises(ProviderError) as caught:
        await listed(provider, ["general"])
    assert caught.value.code == "invalid_response"


@pytest.mark.parametrize(
    "row",
    [
        message_row(1, sender=10),
        message_row(1, stream_id=7),
        message_row(1, participants=(9, 10)),
    ],
    ids=["another-sender", "another-channel", "a-direct-message"],
)
async def test_a_row_outside_the_narrow_stops_discovery(provider, zulip, row):
    zulip.answers[MESSAGES] = by_narrow({"3": [row]})
    with pytest.raises(ProviderError) as caught:
        await listed(provider, ["general"])
    assert caught.value.code == "invalid_message"


async def test_each_conversation_read_is_reported_as_progress(provider):
    events: list[DiscoveryProgress] = []
    with observe_discovery_progress(events.append):
        await listed(provider, ["general", "dm:10"])
    assert [(e.step, e.unit, e.done, e.total, e.channel_id) for e in events] == [
        ("read", "channels", 0, 2, "dm:9,10"),
        ("read", "channels", 1, 2, "id:3"),
        ("read", "channels", 2, 2, None),
    ]


@pytest.mark.parametrize(
    ("content", "marked"),
    [
        ("see [notes.pdf](/user_uploads/2/ab/notes.pdf)", True),
        ("![](https://chat.example.com/user_uploads/2/ab/photo.png)", True),
        ("no upload here", False),
        ("", False),
    ],
    ids=["link", "image-with-address", "text", "empty"],
)
async def test_a_message_that_links_an_upload_is_marked_for_its_deletion(
    provider, zulip, content, marked
):
    # Deleting the last message that links an upload deletes the upload too,
    # so the plan states it only where a message to delete links one.
    zulip.answers[MESSAGES] = success(
        messages=[message_row(1, content=content)], found_newest=True
    )
    (found,) = await listed(provider, ["general"])
    assert found.marks == (frozenset({UPLOADS_FOLLOW.code}) if marked else frozenset())
