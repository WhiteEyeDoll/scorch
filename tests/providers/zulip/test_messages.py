"""Message discovery through ``ZulipProvider``: one ``sender`` narrow per
conversation, every row checked, eligibility from the settings, date hints
as anchors, and only conversations the latest resolution returned."""

import json
from collections.abc import AsyncGenerator, Iterator
from datetime import UTC, date, datetime

import pytest

from scorch.errors import ProviderError
from scorch.providers.events import DiscoveryProgress, observe_discovery_progress
from scorch.providers.models import Channel, DateHints, Identity
from scorch.providers.zulip.provider import ZulipProvider
from scorch.providers.zulip.session import open_client
from scorch.providers.zulip.settings import ARCHIVED
from tests.support.wire import local_server
from tests.support.zulip import (
    REALM_UUID,
    SENT,
    USER_ID,
    ZulipServer,
    by_narrow,
    credentials,
    members,
    message_row,
    own_user,
    registered,
    stream,
    streams,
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


@pytest.fixture
def url(zulip: ZulipServer) -> Iterator[str]:
    with local_server(zulip) as address:
        yield address


@pytest.fixture
async def provider(url: str) -> AsyncGenerator[ZulipProvider]:
    async with open_client(credentials(url), timeout=5) as client:
        yield ZulipProvider(client)


async def listed(provider: ZulipProvider, include: list[str], **hints):
    channels = await provider.resolve_channels(include)
    return await provider.list_messages(ME, channels, hints=DateHints(**hints))


async def test_each_conversations_messages_are_found_with_their_verdicts(provider):
    found = await listed(provider, ["general", "old", "dm:10"])
    assert [(m.id, m.channel_id, m.deletable, m.editable) for m in found] == [
        ("4", "dm:9,10", True, True),
        ("1", "3", True, True),
        ("2", "3", True, True),
        ("3", "7", False, False),
    ]
    assert found[1].text == "private message text"
    assert found[1].author_id == str(USER_ID)
    assert found[1].created_at == datetime.fromtimestamp(SENT + 1, UTC)
    assert found[3].ineligible_reason == ARCHIVED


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


async def test_date_hints_start_and_stop_the_reading(provider, zulip):
    await listed(
        provider, ["general"], after=date(2023, 11, 13), before=date(2023, 11, 20)
    )
    [sent] = [sent for sent in zulip.sent if sent.route == MESSAGES]
    assert (sent.params["anchor"], sent.params["anchor_date"]) == (
        "date",
        "2023-11-14T00:00:00+00:00",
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
    with pytest.raises(ProviderError, match="invalid_response"):
        await listed(provider, ["general"])


async def test_only_the_latest_resolutions_conversations_are_listed(provider):
    channels = await provider.resolve_channels(["general"])
    await provider.resolve_channels(["old"])
    with pytest.raises(ProviderError, match="channel_not_found"):
        await provider.list_messages(ME, channels)
    renamed = Channel(id="7", name="renamed", kind="public")
    with pytest.raises(ProviderError, match="channel_not_found"):
        await provider.list_messages(ME, [renamed])


async def test_a_listing_for_another_account_is_refused(provider, zulip):
    channels = await provider.resolve_channels(["general"])
    other = Identity(user_id="10", workspace_id=REALM_UUID)
    with pytest.raises(ProviderError, match="channel_identity_mismatch"):
        await provider.list_messages(other, channels)
    zulip.answers["GET /api/v1/users/me"] = own_user(user_id=10)
    with pytest.raises(ProviderError, match="channel_identity_mismatch"):
        await provider.list_messages(ME, channels)


async def test_each_conversation_read_is_reported_as_progress(provider):
    events: list[DiscoveryProgress] = []
    with observe_discovery_progress(events.append):
        await listed(provider, ["general", "dm:10"])
    assert [(e.step, e.unit, e.done, e.total) for e in events] == [
        ("search", "channels", 1, 2),
        ("search", "channels", 2, 2),
    ]
