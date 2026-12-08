"""The scripted Zulip server on a local server, and a client and a provider
the real SDK runs through to it; a module scripts its own server by
replacing ``zulip``."""

from collections.abc import AsyncGenerator, Iterator

import pytest

from scorch.providers.zulip.provider import ZulipProvider
from scorch.providers.zulip.session import ZulipClient, open_client
from tests.support.wire import RecordedWaits, local_server
from tests.support.zulip import ZulipServer, credentials


@pytest.fixture
def zulip() -> ZulipServer:
    return ZulipServer()


@pytest.fixture
def waits() -> RecordedWaits:
    return RecordedWaits()


@pytest.fixture
def url(zulip: ZulipServer) -> Iterator[str]:
    with local_server(zulip) as address:
        yield address


@pytest.fixture
async def client(url: str, waits: RecordedWaits) -> AsyncGenerator[ZulipClient]:
    async with open_client(credentials(url), timeout=5, wait=waits) as opened:
        yield opened


@pytest.fixture
def provider(client: ZulipClient) -> ZulipProvider:
    return ZulipProvider(client)
