"""Labels of direct messages made from the other participants' names, and
labelling that ends quietly when the server refuses the names."""

import pytest

from scorch.providers.models import Channel
from tests.support.zulip import ORGANISATION, ZulipServer, error

USERS = "GET /api/v1/users"


@pytest.fixture
def zulip() -> ZulipServer:
    return ZulipServer(ORGANISATION)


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


async def test_a_refusal_of_the_names_costs_the_labels_never_the_run(provider, zulip):
    resolved = await provider.resolve_channels(["dm:10"])
    zulip.answers[USERS] = error("BAD_REQUEST")
    assert await provider.label_channels(resolved) == {}
