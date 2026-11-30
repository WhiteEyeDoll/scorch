"""Slack's live tests: the target for the run, and a fresh channel per test."""

from collections.abc import Iterator

import pytest

from integration.slack.target import SlackTarget
from integration.support import LiveRun


@pytest.fixture(scope="session")
def live(live_run: LiveRun) -> Iterator[SlackTarget]:
    target = SlackTarget(live_run)
    try:
        yield target
    finally:
        target.close()


@pytest.fixture
def channel(live: SlackTarget, request: pytest.FixtureRequest) -> str:
    """A fresh public channel named after the test."""
    suffix = request.node.name.replace("test_", "").replace("_", "-")[:30]
    return live.create_channel(suffix)
