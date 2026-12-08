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
    """A fresh public channel named after the test, with the run's members."""
    return live.create_channel(channel_suffix(request.node.name))


@pytest.fixture
def other_id(live: ZulipTarget) -> int:
    """The other member's user ID; a test that needs one skips without."""
    if live.other_id is None:
        pytest.skip("this organisation has no second member for the suite")
    return live.other_id
