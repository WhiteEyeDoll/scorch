"""Zulip's live tests: the target for the run, and a fresh channel per test."""

from collections.abc import Iterator
from contextlib import closing

import pytest

from integration.support import LiveRun, channel_suffix, require_provider
from integration.zulip.target import ZulipTarget
from scorch.providers.models import Channel


@pytest.fixture(scope="session")
def live(live_run: LiveRun, live_provider: str | None) -> Iterator[ZulipTarget]:
    require_provider(live_provider, "zulip")
    with closing(ZulipTarget(live_run)) as target:
        yield target


@pytest.fixture
def channel(live: ZulipTarget, request: pytest.FixtureRequest) -> Channel:
    """A fresh public channel named after the test, with both members in it."""
    return live.create_channel(channel_suffix(request.node.name))
