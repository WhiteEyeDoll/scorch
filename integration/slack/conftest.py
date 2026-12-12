"""Slack's live tests, which run only for a Slack alias."""

import pytest

from integration.support import require_provider


@pytest.fixture(autouse=True)
def slack_only(live_provider: str | None) -> None:
    require_provider(live_provider, "slack")
