"""Reactions through ``ZulipProvider``: always found by a ``has:reaction``
scan of each conversation, the user's own told apart by emoji type and code,
not deletable in an archived channel, and removed with the name, code, and
type together."""

import json

import pytest

from scorch.errors import ProviderError
from scorch.providers.events import (
    DiscoveryNote,
    DiscoveryProgress,
    observe_discovery_notes,
    observe_discovery_progress,
)
from scorch.providers.models import Identity
from scorch.providers.zulip.provider import ZulipProvider
from scorch.providers.zulip.settings import ARCHIVED
from tests.support.zulip import (
    REACTION,
    REALM_UUID,
    USER_ID,
    ZulipServer,
    by_ids,
    by_narrow,
    emoji,
    error,
    members,
    message_row,
    reacted_row,
    stream,
    streams,
    success,
)

ME = Identity(user_id=str(USER_ID), workspace_id=REALM_UUID)
MESSAGES = "GET /api/v1/messages"
REMOVE = "DELETE /api/v1/messages/11/reactions"
# The user's Unicode thumbs up and their custom emoji of the same name, and
# someone else's reaction, on one message in general (3); one more in random.
ROWS = {
    "3": [
        reacted_row(
            11,
            emoji(),
            emoji(code="42", kind="realm_emoji"),
            emoji("tada", "1f389", user=10),
        )
    ],
    "4": [reacted_row(12, emoji("tada", "1f389"), stream_id=4)],
}


@pytest.fixture
def zulip() -> ZulipServer:
    return ZulipServer(
        {
            "GET /api/v1/streams": streams(stream(3, "general"), stream(4, "random")),
            "GET /api/v1/users": members({9: "Test Me", 10: "Test Other"}),
            MESSAGES: by_narrow(ROWS),
            REMOVE: success(),
        }
    )


async def listed(provider: ZulipProvider, include=("general", "random")):
    channels = await provider.resolve_channels(list(include))
    return await provider.list_reactions(ME, channels)


async def test_each_conversation_is_scanned_for_the_users_own_reactions(
    provider, zulip
):
    notes: list[DiscoveryNote] = []
    with observe_discovery_notes(notes.append):
        found = await listed(provider)
    assert [(r.channel_id, r.message_id, r.emoji_id, r.name) for r in found] == [
        ("id:3", "11", "unicode_emoji:1f44d", "thumbs_up"),
        ("id:3", "11", "realm_emoji:42", "thumbs_up"),
        ("id:4", "12", "unicode_emoji:1f389", "tada"),
    ]
    assert found[0].created_at == REACTION.created_at
    assert found[0].text == "private message text"
    assert [(note.kind, note.channel_id) for note in notes] == [
        ("reaction_scan", "id:3"),
        ("reaction_scan", "id:4"),
    ]
    narrows = [
        json.loads(s.params["narrow"]) for s in zulip.sent if s.route == MESSAGES
    ]
    assert narrows[0] == [
        {"operator": "has", "operand": "reaction"},
        {"operator": "channel", "operand": 3},
    ]


async def test_each_conversation_scanned_is_announced_then_reported_as_progress(
    provider,
):
    events: list[DiscoveryNote | DiscoveryProgress] = []
    with (
        observe_discovery_notes(events.append),
        observe_discovery_progress(events.append),
    ):
        await listed(provider)
    assert events == [
        DiscoveryProgress(
            step="scan",
            unit="channels",
            done=0,
            total=2,
            channel_id="id:3",
            channel_name="general",
        ),
        DiscoveryNote(kind="reaction_scan", channel_id="id:3"),
        DiscoveryProgress(
            step="scan",
            unit="channels",
            done=1,
            total=2,
            channel_id="id:4",
            channel_name="random",
        ),
        DiscoveryNote(kind="reaction_scan", channel_id="id:4"),
        DiscoveryProgress(step="scan", unit="channels", done=2, total=2),
    ]


async def test_a_reaction_in_an_archived_channel_is_not_deletable(provider, zulip):
    # Zulip refuses to remove it, owners included.
    zulip.answers["GET /api/v1/streams"] = streams(
        stream(3, "general"), stream(4, "random", archived=True)
    )
    found = await listed(provider)
    assert [(r.channel_id, r.deletable, r.ineligible_reason) for r in found] == [
        ("id:3", True, None),
        ("id:3", True, None),
        ("id:4", False, ARCHIVED),
    ]


@pytest.mark.parametrize(
    ("rows", "code"),
    [
        # A message of another channel than the one scanned.
        ({"3": [reacted_row(11, emoji(), stream_id=4)]}, "invalid_message"),
        # An emoji of a kind Scorch does not know.
        ({"3": [reacted_row(11, emoji(kind="new_emoji"))]}, "invalid_response"),
        # An emoji code no reaction can be removed by.
        ({"3": [reacted_row(11, emoji(code="1f\x00"))]}, "invalid_response"),
    ],
    ids=["other-channel", "unknown-kind", "unusable-code"],
)
async def test_a_scan_scorch_cannot_trust_stops(provider, zulip, rows, code):
    zulip.answers[MESSAGES] = by_narrow(rows)
    with pytest.raises(ProviderError) as caught:
        await listed(provider, ["general"])
    assert caught.value.code == code


@pytest.fixture
def removing(zulip: ZulipServer) -> ZulipServer:
    """Reads the reaction's message, 11 in general, by its ID."""
    zulip.answers[MESSAGES] = by_ids([message_row(11)])
    return zulip


async def test_a_reaction_is_removed_by_name_code_and_type(provider, removing):
    assert await provider.delete_reaction(REACTION) == "deleted"
    [sent] = [s for s in removing.sent if s.route == REMOVE]
    assert sent.params == {
        "emoji_name": "thumbs_up",
        "emoji_code": "1f44d",
        "reaction_type": "unicode_emoji",
    }


async def test_a_reaction_already_removed_is_already_gone(provider, removing):
    removing.answers[REMOVE] = error("REACTION_DOES_NOT_EXIST")
    assert await provider.delete_reaction(REACTION) == "already_gone"
    # Nothing is read back after the answer.
    assert removing.routes()[-1] == REMOVE
