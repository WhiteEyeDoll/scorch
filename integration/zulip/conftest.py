"""Zulip's live tests, which run only for a Zulip alias, and the other
member some of them need."""

import pytest

from integration.support import require_provider
from integration.zulip.target import ZulipTarget


@pytest.fixture(autouse=True)
def zulip_only(live_provider: str | None) -> None:
    require_provider(live_provider, "zulip")


@pytest.fixture
def other_id(live: ZulipTarget) -> int:
    """The other member's user ID; a test that needs one skips without."""
    if live.other_id is None:
        pytest.skip("this organisation has no second member for the suite")
    return live.other_id
