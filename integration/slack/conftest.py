"""Slack's live tests: the target for the run, and a fresh channel per test."""

from collections.abc import Iterator
from contextlib import closing

import pytest

from integration.slack.target import SlackTarget
from integration.support import LiveRun, channel_suffix, require_provider


@pytest.fixture(scope="session")
def live(live_run: LiveRun, live_provider: str | None) -> Iterator[SlackTarget]:
    require_provider(live_provider, "slack")
    with closing(SlackTarget(live_run)) as target:
        yield target


@pytest.fixture
def channel(live: SlackTarget, request: pytest.FixtureRequest) -> str:
    """A fresh public channel named after the test."""
    return live.create_channel(channel_suffix(request.node.name))
