import pytest
from rich.console import Console

from tests.support import cli_cleanup
from tests.support.cli_cleanup import (
    CleanupProvider,
    Served,
    add_files,
    add_reactions,
    workspace_provider,
)
from tests.support.cli_harness import CliHarness, TtyStream, use_consoles

workspace_cli = cli_cleanup.workspace_cli
no_network = cli_cleanup.no_network
served = cli_cleanup.served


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


@pytest.fixture
def tty_errors(
    workspace_cli: CliHarness, xterm_environment: None, monkeypatch: pytest.MonkeyPatch
) -> TtyStream:
    """Standard error as a 120-column terminal, where the progress line is drawn.

    The plan and the prompt go there too; read it with ``Text.from_ansi``.
    """
    stream = TtyStream()
    errors = Console(file=stream, force_terminal=True, color_system=None, width=120)
    use_consoles(monkeypatch, errors=errors)
    return stream
