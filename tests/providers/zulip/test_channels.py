"""Channel resolution through ``ZulipProvider``: what each form selects,
exclusions subtracted by ID, the listings a selection needs and no others,
literals for pins, direct message labels, and one bound account."""

from collections.abc import AsyncGenerator, Iterator

import pytest

from scorch.errors import ProviderError, RefusedInputError
from scorch.providers.models import Channel
from scorch.providers.zulip.provider import ZulipProvider
from scorch.providers.zulip.session import open_client
from tests.support.wire import local_server
from tests.support.zulip import (
    ZulipServer,
    credentials,
    dm_row,
    members,
    own_user,
    pages,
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
    return ZulipServer(
        {
            STREAMS: streams(
                stream(3, "general"),
                stream(4, "Project-One"),
                stream(5, "project-two", private=True),
                stream(7, "project-old", archived=True),
            ),
            USERS: members({8: "Test Owner", 9: "Test Me", 10: "Test Other"}),
            MESSAGES: pages(
                [dm_row(11, 9, 10), dm_row(12, 8, 9, 10), dm_row(13, 9, 10)], size=2
            ),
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


async def ids(provider: ZulipProvider, include: list[str], exclude=()) -> list[str]:
    return [c.id for c in await provider.resolve_channels(include, exclude=exclude)]


@pytest.mark.parametrize(
    ("include", "exclude", "expected"),
    [
        (["set:all"], [], ["dm:8,9,10", "dm:9,10", "3", "7", "4", "5"]),
        (["set:public_channels"], [], ["3", "7", "4"]),
        (["set:private_channels"], [], ["5"]),
        (["set:direct_messages"], [], ["dm:9,10"]),
        (["set:group_direct_messages"], [], ["dm:8,9,10"]),
        (["set:archived"], [], ["7"]),
        (["project-*"], [], ["7", "4", "5"]),
        (["PROJECT-*"], ["set:archived"], ["4", "5"]),
        (["#GENERAL", "id:5"], [], ["3", "5"]),
        (["dm:10", "dm:8,10"], [], ["dm:8,9,10", "dm:9,10"]),
        (["set:all"], EXCLUSIONS, ["7", "4"]),
    ],
)
async def test_each_form_selects_its_conversations(
    provider, include, exclude, expected
):
    assert await ids(provider, include, exclude) == expected


async def test_the_identity_is_the_signed_in_account(provider):
    identity = await provider.get_identity()
    assert (identity.user_id, identity.workspace) == ("9", "Scorch Test")


async def test_a_conversation_is_typed_and_named(provider):
    resolved = await provider.resolve_channels(["general", "id:5", "dm:8,10"])
    assert resolved == [
        Channel(id="dm:8,9,10", name="dm:8,9,10", kind="group_direct"),
        Channel(id="3", name="general", kind="public"),
        Channel(id="5", name="project-two", kind="private"),
    ]


@pytest.mark.parametrize(
    ("include", "code"),
    [
        (["random"], "channel_not_found"),
        (["id:99"], "channel_not_found"),
        (["dm:99"], "channel_not_found"),
        (["nothing-*"], "selector_no_matches"),
    ],
)
async def test_what_names_nothing_is_refused(provider, include, code):
    with pytest.raises(ProviderError) as caught:
        await provider.resolve_channels(include)
    assert caught.value.code == code


async def test_an_exclusion_may_name_nothing_but_may_not_empty_the_scope(provider):
    assert await ids(provider, ["general"], ["nothing-*"]) == ["3"]
    with pytest.raises(RefusedInputError, match="empty"):
        await provider.resolve_channels(["general"], exclude=["GENERAL"])


async def test_two_channels_a_name_could_mean_are_ambiguous(provider, zulip):
    zulip.answers[STREAMS] = streams(stream(3, "general"), stream(6, "General"))
    with pytest.raises(ProviderError, match="ambiguous_channel"):
        await provider.resolve_channels(["general"])


@pytest.mark.parametrize(
    ("answers", "code"),
    [
        ({STREAMS: streams(stream(3, "a"), stream(3, "b"))}, "listing_changed"),
        ({MESSAGES: only(dm_row(1, 8, 10))}, "invalid_response"),
        ({MESSAGES: only(CHANNEL_ROW)}, "invalid_response"),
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
        (["set:direct_messages"], {MESSAGES}),
    ],
)
async def test_only_the_listings_a_selection_needs_are_read(
    provider, zulip, include, read
):
    await provider.resolve_channels(include)
    assert set(zulip.routes()) & {STREAMS, MESSAGES, USERS} == read


async def test_literals_resolve_for_pins_and_dynamic_references_stay_none(provider):
    resolved = await provider.resolve_literals(["General", "set:all", "dm:10", "x-*"])
    assert [channel.id if channel else None for channel in resolved] == [
        "3",
        None,
        "dm:9,10",
        None,
    ]
    with pytest.raises(ProviderError, match="channel_not_found"):
        await provider.resolve_literals(["random"])


async def test_direct_messages_are_labelled_by_the_other_people(provider):
    resolved = await provider.resolve_channels(["set:all"])
    labels = await provider.label_channels(
        [*resolved, Channel(id="dm:9", name="dm:9"), Channel(id="dm:9,99", name="x")]
    )
    assert labels == {
        "dm:8,9,10": "Test Owner, Test Other",
        "dm:9,10": "Test Other",
        "dm:9": "Test Me",
    }
    assert await provider.label_channels([Channel(id="3", name="general")]) == {}


async def test_another_account_is_refused_before_anything_is_listed(provider, zulip):
    await provider.resolve_channels(["general"])
    zulip.answers["GET /api/v1/users/me"] = own_user(user_id=10)
    before = len(zulip.sent)
    with pytest.raises(ProviderError, match="channel_identity_mismatch"):
        await provider.resolve_channels(["general"])
    assert STREAMS not in zulip.routes()[before:]
