import pwd
from pathlib import Path

import pytest
from rich.console import Console

from tests.support.cli_harness import (
    ConfigDirCli,
    Terminal,
    forbid_provider_requests,
    patch_terminal,
    use_consoles,
)
from tests.support.cli_services import ServedSignIn, serve_sign_in
from tests.support.fake import FAKE


@pytest.fixture
def xterm_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setenv("COLUMNS", "80")


@pytest.fixture
def homeless(monkeypatch: pytest.MonkeyPatch) -> None:
    """An account with neither HOME nor a password entry, as in some containers."""

    def unknown(uid: int) -> pwd.struct_passwd:
        raise KeyError(uid)

    monkeypatch.delenv("HOME", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(pwd, "getpwuid", unknown)


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> Terminal:
    """Neither stream is a terminal until a test says so."""
    terminal = Terminal()
    patch_terminal(monkeypatch, terminal)
    return terminal


@pytest.fixture
def offline_registry(monkeypatch: pytest.MonkeyPatch, isolated_registry: None) -> None:
    """An isolated provider registry whose providers make no HTTP requests."""
    forbid_provider_requests(monkeypatch, "Setup tests must not make HTTP requests")


@pytest.fixture
def served(offline_registry: None, terminal: Terminal) -> ServedSignIn:
    """The ``fake`` provider: a token, an optional cookie, and no browser."""
    return serve_sign_in(FAKE)


@pytest.fixture
def cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ConfigDirCli:
    monkeypatch.setenv("COLUMNS", "80")
    errors = Console(stderr=True, width=80, force_terminal=False, color_system=None)
    use_consoles(monkeypatch, errors=errors)
    return ConfigDirCli(monkeypatch, config_dir=tmp_path / "nested", consoles=(errors,))
