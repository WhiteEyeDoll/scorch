"""Reactions through ``ZulipProvider``: always found by a ``has:reaction``
scan of each conversation, the user's own told apart by emoji type and code,
and removed with the name, code, and type together."""

import json
from collections.abc import AsyncGenerator, Iterator

import pytest

from scorch.errors import AuthenticationError, ProviderError
from scorch.providers.events import DiscoveryNote, observe_discovery_notes
from scorch.providers.models import Identity
from scorch.providers.zulip.provider import ZulipProvider
from scorch.providers.zulip.session import open_client
from tests.support.wire import local_server
from tests.support.zulip import (
    REACTION,
    REALM_UUID,
    USER_ID,
    ZulipServer,
    by_ids,
    by_narrow,
    credentials,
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


@pytest.fixture
def url(zulip: ZulipServer) -> Iterator[str]:
    with local_server(zulip) as address:
        yield address


@pytest.fixture
async def provider(url: str) -> AsyncGenerator[ZulipProvider]:
    async with open_client(credentials(url), timeout=5) as client:
        yield ZulipProvider(client)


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
        ("3", "11", "unicode_emoji:1f44d", "thumbs_up"),
        ("3", "11", "realm_emoji:42", "thumbs_up"),
        ("4", "12", "unicode_emoji:1f389", "tada"),
    ]
    assert found[0].created_at == REACTION.created_at
    assert found[0].text == "private message text"
    assert [(note.kind, note.channel_id) for note in notes] == [
        ("reaction_scan", "3"),
        ("reaction_scan", "4"),
    ]
    narrows = [
        json.loads(s.params["narrow"]) for s in zulip.sent if s.route == MESSAGES
    ]
    assert narrows[0] == [
        {"operator": "has", "operand": "reaction"},
        {"operator": "channel", "operand": 3},
    ]


@pytest.mark.parametrize(
    "rows",
    [
        # A message of another channel than the one scanned.
        {"3": [reacted_row(11, emoji(), stream_id=4)]},
        # An emoji of a kind Scorch does not know.
        {"3": [reacted_row(11, emoji(kind="new_emoji"))]},
    ],
    ids=["other-channel", "unknown-kind"],
)
async def test_a_scan_scorch_cannot_trust_stops(provider, zulip, rows):
    zulip.answers[MESSAGES] = by_narrow(rows)
    with pytest.raises(ProviderError) as caught:
        await listed(provider, ["general"])
    assert caught.value.code == "invalid_response"


async def test_a_reaction_is_removed_by_name_code_and_type(provider, zulip):
    assert await provider.delete_reaction(REACTION) == "deleted"
    [sent] = [s for s in zulip.sent if s.route == REMOVE]
    assert sent.params == {
        "emoji_name": "thumbs_up",
        "emoji_code": "1f44d",
        "reaction_type": "unicode_emoji",
    }


@pytest.mark.parametrize(
    ("answer", "read_back", "outcome"),
    [
        (error("REACTION_DOES_NOT_EXIST"), None, "already_gone"),
        (error("BAD_REQUEST"), [], "already_gone"),
        (error("BAD_REQUEST"), [message_row(11)], "change_refused"),
    ],
    ids=["reaction-gone", "message-gone", "refused"],
)
async def test_what_a_refusal_means(provider, zulip, answer, read_back, outcome):
    zulip.answers[REMOVE] = answer
    if read_back is not None:
        zulip.answers[MESSAGES] = by_ids(read_back)
    if outcome == "already_gone":
        assert await provider.delete_reaction(REACTION) == outcome
        return
    with pytest.raises(ProviderError) as caught:
        await provider.delete_reaction(REACTION)
    assert (caught.value.code, caught.value.outcome) == (outcome, "refused")


@pytest.mark.parametrize(
    ("answer", "kind", "outcome"),
    [
        (error("UNAUTHORIZED"), AuthenticationError, "stopped"),
        (error("SOMETHING_NEW"), ProviderError, "uncertain"),
    ],
)
async def test_other_answers_stop_the_run(provider, zulip, answer, kind, outcome):
    zulip.answers[REMOVE] = answer
    with pytest.raises(kind) as caught:
        await provider.delete_reaction(REACTION)
    assert caught.value.outcome == outcome


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"emoji_id": "thumbs_up"}, "message_not_changeable"),
        ({"emoji_id": "new_emoji:1f44d"}, "message_not_changeable"),
        ({"message_id": "0"}, "message_not_changeable"),
        ({"user_id": "10"}, "item_owner_mismatch"),
    ],
    ids=["no-type", "unknown-type", "bad-message", "someone-elses"],
)
async def test_a_reaction_scorch_could_not_have_found_is_never_sent(
    provider, zulip, changes, code
):
    with pytest.raises(ProviderError) as caught:
        await provider.delete_reaction(REACTION.model_copy(update=changes))
    assert caught.value.code == code
    assert REMOVE not in zulip.routes()
