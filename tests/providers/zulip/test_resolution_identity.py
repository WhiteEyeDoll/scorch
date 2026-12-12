"""One bound account: a resolution or a listing for another is refused
before anything is listed, every check asks who the credentials act as while
the organisation is read once, and a listing reads only the latest
resolution's conversations."""

import pytest

from scorch.errors import ProviderError
from scorch.providers.models import Identity
from tests.support.zulip import (
    ORGANISATION,
    REALM_UUID,
    USER_ID,
    ZulipServer,
    own_user,
)

ME = Identity(user_id=str(USER_ID), workspace_id=REALM_UUID)
STREAMS = "GET /api/v1/streams"


@pytest.fixture
def zulip() -> ZulipServer:
    return ZulipServer(ORGANISATION)


async def test_another_account_is_refused_before_anything_is_listed(provider, zulip):
    await provider.resolve_channels(["general"])
    zulip.answers["GET /api/v1/users/me"] = own_user(user_id=10)
    before = len(zulip.sent)
    with pytest.raises(ProviderError, match="channel_identity_mismatch"):
        await provider.resolve_channels(["general"])
    assert STREAMS not in zulip.routes()[before:]


async def test_only_the_latest_resolutions_conversations_are_listed(provider):
    earlier = await provider.resolve_channels(["general"])
    latest = await provider.resolve_channels(["project-old"])
    with pytest.raises(ProviderError, match="channel_not_resolved"):
        await provider.list_messages(ME, earlier)
    # A resolution that fails leaves nothing listable either.
    with pytest.raises(ProviderError, match="channel_not_found"):
        await provider.resolve_channels(["random"])
    with pytest.raises(ProviderError, match="channel_not_resolved"):
        await provider.list_messages(ME, latest)


async def test_a_listing_for_another_account_is_refused(provider, zulip):
    channels = await provider.resolve_channels(["general"])
    other = Identity(user_id="10", workspace_id=REALM_UUID)
    with pytest.raises(ProviderError, match="channel_identity_mismatch"):
        await provider.list_messages(other, channels)
    zulip.answers["GET /api/v1/users/me"] = own_user(user_id=10)
    with pytest.raises(ProviderError, match="channel_identity_mismatch"):
        await provider.list_messages(ME, channels)


async def test_every_check_asks_who_signs_in_and_reads_the_organisation_once(
    provider, zulip
):
    await provider.resolve_channels(["general"])
    await provider.resolve_exclusions(["general"])
    assert (await provider.get_identity()).same_account(ME)
    routes = zulip.routes()
    assert [
        routes.count(route)
        for route in (
            "GET /api/v1/users/me",
            "POST /api/v1/register",
            "DELETE /api/v1/events",
        )
    ] == [3, 1, 1]
