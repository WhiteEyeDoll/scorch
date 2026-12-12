import pytest

from tests.support.cli_cleanup import (
    CleanupProvider,
    Served,
    add_files,
    add_reactions,
    no_network,
    served,
    tty_errors,
    workspace_cli,
    workspace_provider,
)
from tests.support.cli_harness import CliHarness

# The suite's fixtures: those it shares with the pin suite, which take
# ``provider``, and its own.
__all__ = [
    "no_network",
    "provider",
    "served",
    "tty_errors",
    "with_files",
    "with_reactions",
    "workspace_cli",
]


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
