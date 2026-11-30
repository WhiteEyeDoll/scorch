import pytest

from tests.support import cli_cleanup
from tests.support.cli_cleanup import (
    CleanupProvider,
    Served,
    add_files,
    add_reactions,
    workspace_provider,
)
from tests.support.cli_harness import CliHarness

workspace_cli = cli_cleanup.workspace_cli
no_network = cli_cleanup.no_network
served = cli_cleanup.served
tty_errors = cli_cleanup.tty_errors


@pytest.fixture
def provider() -> CleanupProvider:
    """Alice's workspace; a module that needs another fake overrides this."""
    return workspace_provider()


@pytest.fixture
def with_files(
    workspace_cli: CliHarness, served: Served, provider: CleanupProvider
) -> CleanupProvider:
    """``add_files``: four files in scope C1, with C9 protected.

    It saves the workspace's scope, so it needs the workspace's files.
    """
    add_files(provider)
    return provider


@pytest.fixture
def with_reactions(
    workspace_cli: CliHarness, served: Served, provider: CleanupProvider
) -> CleanupProvider:
    """``add_reactions``: two reactions in scope C1, one in protected C9.

    It saves the workspace's scope, so it needs the workspace's files.
    """
    add_reactions(provider)
    return provider
