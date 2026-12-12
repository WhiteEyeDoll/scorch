"""The user's scheduled messages through ``ZulipProvider``: listed by the
conversation each is to be sent to and its send time, and deleted after
the list is read again right before.

What every change shares with them, such as reading a refusal back, is
tested in test_changes.py."""

from datetime import UTC, datetime

import pytest

from scorch.errors import ProviderError
from scorch.providers.models import Identity, TimeBounds
from scorch.providers.zulip.provider import ZulipProvider
from tests.support.zulip import (
    REALM_UUID,
    SCHEDULED,
    SENT,
    USER_ID,
    ZulipServer,
    members,
    scheduled,
    scheduled_row,
    stream,
    streams,
)

ME = Identity(user_id=str(USER_ID), workspace_id=REALM_UUID)
LIST = "GET /api/v1/scheduled_messages"
DELETE = "DELETE /api/v1/scheduled_messages/5"
# To be sent: 5 in general (3) now, 6 in random (4), 7 to user 10 an hour
# later, and 8 to the user themselves.
ROWS = [
    scheduled_row(5),
    scheduled_row(6, 4),
    scheduled_row(7, [10], at=SENT + 3600),
    scheduled_row(8, [USER_ID]),
]


@pytest.fixture
def zulip() -> ZulipServer:
    return ZulipServer(
        {
            "GET /api/v1/streams": streams(stream(3, "general"), stream(4, "random")),
            "GET /api/v1/users": members({9: "Test Me", 10: "Test Other"}),
            LIST: scheduled(*ROWS),
        }
    )


async def listed(
    provider: ZulipProvider, include: list[str], bounds: TimeBounds | None = None
) -> list[tuple[str, str]]:
    channels = await provider.resolve_channels(include)
    found = await provider.list_scheduled_messages(
        ME, channels, **({"bounds": bounds} if bounds else {})
    )
    assert all(message.scheduled and message.deletable for message in found)
    return [(message.channel_id, message.id) for message in found]


async def test_each_is_listed_in_the_conversation_it_is_to_be_sent_to(provider):
    assert await listed(provider, ["general", "dm:10", "dm:9"]) == [
        ("id:3", "5"),
        ("dm:9,10", "7"),
        ("dm:9", "8"),
    ]


async def test_the_time_limits_apply_to_the_send_time(provider):
    later = TimeBounds(start=datetime.fromtimestamp(SENT + 1, UTC))
    assert await listed(provider, ["general", "dm:10"], later) == [("dm:9,10", "7")]


@pytest.mark.parametrize(
    ("rows", "code"),
    [
        ([scheduled_row(5), scheduled_row(5, 4)], "repeated_message"),
        ([{**scheduled_row(5), "type": "private"}], "invalid_response"),
        ([{**scheduled_row(5, [10]), "to": []}], "invalid_response"),
    ],
    ids=["listed-twice", "type-mismatch", "no-recipients"],
)
async def test_a_list_scorch_cannot_trust_stops(provider, zulip, rows, code):
    zulip.answers[LIST] = scheduled(*rows)
    with pytest.raises(ProviderError) as caught:
        await listed(provider, ["general"])
    assert caught.value.code == code


@pytest.mark.parametrize(
    ("now", "code"),
    [
        # Sent, or deleted, since the plan: the list cannot tell which.
        (scheduled(*ROWS[1:]), "item_unverifiable"),
        (scheduled(scheduled_row(5, 4)), "message_moved"),
        (scheduled(scheduled_row(5, [10])), "message_moved"),
        # Rescheduled, perhaps outside the plan's date limits.
        (scheduled(scheduled_row(5, at=SENT + 3600)), "message_changed"),
    ],
    ids=["no-longer-listed", "another-channel", "a-direct-message", "rescheduled"],
)
async def test_one_not_as_the_plan_found_it_is_left_as_it_is(
    provider, zulip, now, code
):
    zulip.answers[LIST] = now
    with pytest.raises(ProviderError) as caught:
        await provider.delete_scheduled_message(SCHEDULED)
    assert (caught.value.code, caught.value.outcome) == (code, "refused")
    assert caught.value.fallback is None
    assert DELETE not in zulip.routes()
