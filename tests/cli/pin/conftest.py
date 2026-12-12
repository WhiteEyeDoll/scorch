import pytest

from tests.support.cli_cleanup import (
    PinningProvider,
    no_network,
    served,
    tty_errors,
    workspace_cli,
    workspace_provider,
)

# The fixtures the cleanup and pin suites share, which take ``provider``.
__all__ = ["no_network", "provider", "served", "tty_errors", "workspace_cli"]


@pytest.fixture
def provider() -> PinningProvider:
    """Alice's workspace, pinning references through ``RESOLUTION``."""
    return workspace_provider(PinningProvider)
