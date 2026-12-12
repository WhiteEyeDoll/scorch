"""Channel resolution through ``ZulipProvider``: what each form selects,
exclusions subtracted by ID, and the listings a selection needs and no
others."""

import pytest

from scorch.errors import ProviderError, RefusedInputError
from scorch.providers.models import Channel
from scorch.providers.zulip.provider import ZulipProvider
from tests.support.zulip import (
    ORGANISATION,
    ZulipServer,
    dm_row,
    stream,
    streams,
    success,
)

STREAMS = "GET /api/v1/streams"
MESSAGES = "GET /api/v1/messages"
USERS = "GET /api/v1/users"
EXCLUSIONS = ["set:direct_messages", "general", "id:5", "dm:8,10"]
CHANNEL_ROW: dict[str, object] = {
    "id": 1,
    "type": "stream",
    "timestamp": 1700000001,
    "display_recipient": "general",
}


def only(row: dict[str, object]) -> dict[str, object]:
    """A message listing of one page holding ``row``."""
    return success(messages=[row], found_newest=True)


@pytest.fixture
def zulip() -> ZulipServer:
    return ZulipServer(ORGANISATION)


async def ids(provider: ZulipProvider, include: list[str], exclude=()) -> list[str]:
    return [c.id for c in await provider.resolve_channels(include, exclude=exclude)]


@pytest.mark.parametrize(
    ("include", "exclude", "expected"),
    [
        (
            ["set:all"],
            [],
            ["dm:8,9,10", "dm:9,10", "dm:9,20", "id:3", "id:7", "id:4", "id:5"],
        ),
        (["set:public_channels"], [], ["id:3", "id:7", "id:4"]),
        (["set:private_channels"], [], ["id:5"]),
        (["set:direct_messages"], [], ["dm:9,10", "dm:9,20"]),
        (["set:group_direct_messages"], [], ["dm:8,9,10"]),
        (["set:archived"], [], ["id:7"]),
        (["project-*"], [], ["id:7", "id:4", "id:5"]),
        (["PROJECT-*"], ["set:archived"], ["id:4", "id:5"]),
        (["#GENERAL", "id:5"], [], ["id:3", "id:5"]),
        (["dm:10", "dm:8,10"], [], ["dm:8,9,10", "dm:9,10"]),
        # A user the organisation does not list, such as a system bot: only
        # the conversation in the user's history, which its ID names too.
        (["dm:20"], [], ["dm:9,20"]),
        (["dm:9,20"], [], ["dm:9,20"]),
        (["set:all"], EXCLUSIONS, ["id:7", "id:4"]),
    ],
)
async def test_each_form_selects_its_conversations(
    provider, include, exclude, expected
):
    assert await ids(provider, include, exclude) == expected


async def test_only_an_asterisk_is_a_wildcard(provider, zulip):
    zulip.answers[STREAMS] = streams(
        stream(3, "general"),
        stream(4, "[legal] contracts"),
        stream(5, "l notes"),
        stream(6, "help? desk"),
        stream(7, "helpers lounge"),
    )
    # The exclusion protects the channel it names, and no other.
    assert await ids(provider, ["set:public_channels"], ["[legal] *"]) == [
        "id:3",
        "id:6",
        "id:7",
        "id:5",
    ]
    assert await ids(provider, ["[legal] *"]) == ["id:4"]
    assert await ids(provider, ["help?*"]) == ["id:6"]


async def test_a_conversation_is_typed_and_named(provider):
    resolved = await provider.resolve_channels(["general", "id:5", "dm:8,10"])
    assert resolved == [
        Channel(id="dm:8,9,10", name="dm:8,9,10", kind="group_direct"),
        Channel(id="id:3", name="general", kind="public"),
        Channel(id="id:5", name="project-two", kind="private"),
    ]


@pytest.mark.parametrize(
    ("include", "code"),
    [
        (["random"], "channel_not_found"),
        (["id:99"], "channel_not_found"),
        (["dm:99"], "channel_not_found"),
        # Not listed, and no such conversation in the user's history.
        (["dm:10,20"], "channel_not_found"),
        (["nothing-*"], "selector_no_matches"),
    ],
)
async def test_what_names_nothing_is_refused(provider, include, code):
    with pytest.raises(ProviderError) as caught:
        await provider.resolve_channels(include)
    assert caught.value.code == code


async def test_an_exclusion_may_name_nothing_but_may_not_empty_the_scope(provider):
    assert await ids(provider, ["general"], ["nothing-*"]) == ["id:3"]
    with pytest.raises(RefusedInputError, match="empty"):
        await provider.resolve_channels(["general"], exclude=["GENERAL"])


async def test_two_channels_a_name_could_mean_are_ambiguous(provider, zulip):
    zulip.answers[STREAMS] = streams(stream(3, "general"), stream(6, "General"))
    with pytest.raises(ProviderError, match="ambiguous_channel"):
        await provider.resolve_channels(["general"])


@pytest.mark.parametrize(
    ("answers", "code"),
    [
        ({STREAMS: streams(stream(3, "a"), stream(3, "b"))}, "repeated_channel"),
        ({MESSAGES: only(dm_row(1, 8, 10))}, "invalid_message"),
        ({MESSAGES: only(CHANNEL_ROW)}, "invalid_message"),
    ],
    ids=["channel-twice", "dm-without-me", "channel-row"],
)
async def test_a_listing_scorch_cannot_trust_stops_resolution(
    provider, zulip, answers, code
):
    zulip.answers.update(answers)
    with pytest.raises(ProviderError) as caught:
        await provider.resolve_channels(["set:all"])
    assert caught.value.code == code


@pytest.mark.parametrize(
    ("include", "read"),
    [
        (["general"], {STREAMS}),
        (["dm:10"], {USERS}),
        (["dm:20"], {USERS, MESSAGES}),
        (["set:direct_messages"], {MESSAGES}),
    ],
)
async def test_only_the_listings_a_selection_needs_are_read(
    provider, zulip, include, read
):
    await provider.resolve_channels(include)
    assert set(zulip.routes()) & {STREAMS, MESSAGES, USERS} == read
