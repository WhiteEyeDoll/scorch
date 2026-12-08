"""The other participants' names that label direct messages, only
for conversations the provider resolved, and labelling that ends quietly
when the server refuses the names."""

import pytest

from scorch.providers.models import Channel
from tests.support.zulip import ORGANISATION, ZulipServer, error

USERS = "GET /api/v1/users"


@pytest.fixture
def zulip() -> ZulipServer:
    return ZulipServer(ORGANISATION)


async def test_direct_messages_are_labelled_by_the_other_people(provider):
    resolved = await provider.resolve_channels(["set:all", "dm:9"])
    labels = await provider.name_participants(resolved)
    assert labels == {
        "dm:8,9,10": ("Test Owner", "Test Other"),
        "dm:9,10": ("Test Other",),
        "dm:9": ("Test Me",),
    }


@pytest.mark.parametrize(
    "channel",
    [
        Channel(id="dm:9,10", name="dm:9,10"),
        # Not an ID Zulip's provider gives: never parsed as one.
        Channel(id="dm:abc", name="dm:abc"),
    ],
    ids=["unresolved", "malformed"],
)
async def test_only_channels_the_latest_resolution_returned_are_labelled(
    provider, zulip, channel
):
    # Before anything is resolved, no account is bound: nothing is asked.
    assert await provider.name_participants([channel]) == {}
    assert USERS not in zulip.routes()
    await provider.resolve_channels(["general"])
    assert await provider.name_participants([channel]) == {}


async def test_a_refusal_of_the_names_costs_the_labels_never_the_run(provider, zulip):
    resolved = await provider.resolve_channels(["dm:10"])
    zulip.answers[USERS] = error("BAD_REQUEST")
    assert await provider.name_participants(resolved) == {}
