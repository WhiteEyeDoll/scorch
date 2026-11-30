import pytest

from tests.support import cli_cleanup
from tests.support.cli_cleanup import PinningProvider, workspace_provider

workspace_cli = cli_cleanup.workspace_cli
no_network = cli_cleanup.no_network
served = cli_cleanup.served
tty_errors = cli_cleanup.tty_errors


@pytest.fixture
def provider() -> PinningProvider:
    """Alice's workspace, pinning references through ``RESOLUTION``."""
    return workspace_provider(PinningProvider)
