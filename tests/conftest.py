"""Suite-wide isolation from environment-dependent third-party globals."""

import os
import webbrowser
from collections.abc import Callable, Iterator
from typing import Never

import keyring
import keyring.core
import pytest
import typer.rich_utils
from syrupy.assertion import SnapshotAssertion

from scorch.application import credentials
from tests.support import registry
from tests.support.keychain import FakeKeychain
from tests.support.snapshots import TextSnapshot

# Every suite that registers or replaces a provider asks for this by name.
isolated_registry = registry.isolated_registry


def pytest_configure(config: pytest.Config) -> None:
    # Rewriting makes every snapshot test pass; CI must compare instead.
    if config.option.update_snapshots and os.environ.get("CI"):
        raise pytest.UsageError("--snapshot-update rewrites snapshots; never in CI.")


@pytest.fixture
def snapshot(snapshot: SnapshotAssertion) -> SnapshotAssertion:
    """syrupy's snapshot, kept as one text file per assertion."""
    return snapshot.use_extension(TextSnapshot)


@pytest.fixture(autouse=True)
def deterministic_terminal_detection() -> Iterator[None]:
    """Pin Typer/Rich colour detection so results never depend on import order or CI.

    Typer reads GITHUB_ACTIONS, FORCE_COLOR, and PY_COLORS once, at its first
    import, to decide whether help output is forced to a terminal. Importing it
    here, at fixture time, and resetting that global keeps every test's
    rendering the same whether it runs alone, after a colour test, or on CI.
    Rich's own terminal variables, and the palette's, are cleared too, so a
    developer's terminal settings never reach a snapshot; a test that wants a
    width sets COLUMNS through ``monkeypatch``. A private MonkeyPatch keeps
    this fixture out of the shared ``monkeypatch`` fixture's teardown order,
    which registry-restoration tests depend on.
    """

    with pytest.MonkeyPatch.context() as patch:
        for name in (
            "FORCE_COLOR",
            "GITHUB_ACTIONS",
            "PY_COLORS",
            "NO_COLOR",
            "TERMINAL_WIDTH",
            # Rich reads these when it builds a console: they force or deny a
            # terminal and fix its size, whatever the test's own console says.
            "TTY_COMPATIBLE",
            "TTY_INTERACTIVE",
            "COLUMNS",
            "LINES",
            # The palette: every test draws in auto's neutral one unless it
            # chooses another.
            "SCORCH_THEME",
            "COLORFGBG",
        ):
            patch.delenv(name, raising=False)
        patch.setattr(typer.rich_utils, "FORCE_TERMINAL", None)
        patch.setattr(typer.rich_utils, "MAX_WIDTH", None)
        yield


@pytest.fixture(autouse=True)
def no_scorch_variables() -> Iterator[None]:
    """Keep the developer's own SCORCH_* settings out of every test."""
    with pytest.MonkeyPatch.context() as patch:
        for name in [name for name in os.environ if name.startswith("SCORCH_")]:
            patch.delenv(name)
        yield


@pytest.fixture(autouse=True)
def no_proxy_variables() -> Iterator[None]:
    """Keep the developer's proxy settings out of every test.

    The local-server tests talk to loopback addresses, which a proxy the
    environment names would otherwise be asked to reach; a test of proxies
    sets its own. A private MonkeyPatch keeps this out of the shared
    fixture's teardown order, like the terminal fixture above.
    """
    with pytest.MonkeyPatch.context() as patch:
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
            patch.delenv(name, raising=False)
            patch.delenv(name.lower(), raising=False)
        yield


def _never(reason: str) -> Callable[..., Never]:
    def forbidden(*args: object, **kwargs: object) -> Never:
        pytest.fail(reason)

    return forbidden


@pytest.fixture(autouse=True)
def no_pager() -> Iterator[None]:
    """Start no pager: ``cat`` names none, so long tables print straight
    through instead of reaching the developer's pager after a key read. A test
    of paging sets its own ``PAGER``.
    """
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("PAGER", "cat")
        yield


@pytest.fixture(autouse=True)
def fake_keychain() -> Iterator[FakeKeychain]:
    """Replace OS keychain discovery with an in-memory store for every test.

    Tests that need the file fallback set ``available = False``; none may reach
    a developer's real keychain: keyring's own discovery fails the test, and a
    test of discovery replaces it with a backend of its own. A private
    MonkeyPatch keeps this out of the shared fixture's teardown order, like the
    terminal fixture above.
    """

    chain = FakeKeychain()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            credentials,
            "keychain_backend",
            lambda: chain if chain.available else None,
        )
        reach = _never("Tests must not reach the OS keychain")
        # keyring's functions look the backend up through keyring.core.
        patch.setattr(keyring, "get_keyring", reach)
        patch.setattr(keyring.core, "get_keyring", reach)
        yield chain


@pytest.fixture(autouse=True)
def no_browser() -> Iterator[None]:
    """No test opens a real browser; a sign-in test passes an opener of its own."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(webbrowser, "open", _never("Tests must not open a browser"))
        yield


@pytest.fixture(autouse=True)
def private_home(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Point HOME and XDG_CONFIG_HOME away from the developer's own files.

    The CLI's default configuration directory comes from them; a test that
    forgets --config-dir or the cli fixture then writes into a temporary
    directory, never into the real ~/.config/scorch. Tests may still set
    either variable themselves.
    """
    home = tmp_path_factory.mktemp("home")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("HOME", str(home))
        patch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
        yield
