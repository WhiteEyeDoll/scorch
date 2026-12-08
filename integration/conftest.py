"""Integration tests run against a real, disposable environment on explicit request.

They are never part of ``uv run pytest``: ``testpaths`` excludes this directory
and the socket guard is lifted only by ``scripts/integration_tests.py``. The
tests every provider runs alike are here, and each provider's own live tests
in its package beside its target, such as Slack's in ``integration/slack/``.
Every test works in channels it creates itself under a per-run tag. The CLI
runs against the suite's own configuration directory, never the user's (see
``integration/directory.py``).
"""

import importlib
import os
import uuid
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from integration.directory import TAG, default_directory
from integration.support import ACKNOWLEDGEMENT, LiveRun, channel_suffix
from integration.target import LiveTarget
from scorch.application.config import config_file, load_config
from scorch.providers.models import Channel


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("integration")
    group.addoption("--integration-workspace", help="Scorch workspace alias to test.")
    group.addoption("--integration-tag", default=None, help="Channel name tag.")
    group.addoption(
        "--integration-config-dir",
        default=None,
        help="The suite's own configuration directory (see --init).",
    )
    group.addoption(
        "--integration-setup-workspace",
        default=None,
        help="Alias of the same person that makes the suite's own provider calls.",
    )
    group.addoption(
        "--integration-keep",
        action="store_true",
        help="Leave what the run created in place for inspection.",
    )


@pytest.fixture(scope="session")
def live_run(request: pytest.FixtureRequest) -> LiveRun:
    """The run the options describe, once its workspace is acknowledged disposable."""
    alias = request.config.getoption("--integration-workspace")
    if not alias:
        pytest.skip("integration tests need --integration-workspace ALIAS")
    if os.environ.get(ACKNOWLEDGEMENT) != "1":
        pytest.fail(
            f"Set {ACKNOWLEDGEMENT}=1 to confirm that the workspace behind "
            f"{alias!r} is disposable; these tests create, edit and delete data."
        )
    tag = request.config.getoption("--integration-tag") or uuid.uuid4().hex[:6]
    if not TAG.fullmatch(tag):
        pytest.fail("--integration-tag must be 1-20 lowercase letters, digits, or '-'.")
    setup = request.config.getoption("--integration-setup-workspace")
    chosen = request.config.getoption("--integration-config-dir")
    return LiveRun(
        alias=alias,
        tag=tag,
        config_dir=Path(chosen) if chosen else default_directory(),
        keep=request.config.getoption("--integration-keep"),
        setup_alias=setup or None,
    )


@pytest.fixture(scope="session")
def live_provider(live_run: LiveRun) -> str | None:
    """The provider the tested alias is saved under in the suite's directory:
    the one the run names, or else the only one; None when it is under none,
    or several and the run names none. Each provider's live tests run only
    for an alias of their own."""
    config = load_config(config_file(live_run.config_dir), missing_ok=True)
    owners = [
        name
        for name, provider in config.providers.items()
        if live_run.alias in provider.workspaces
    ]
    return owners[0] if owners else None


@pytest.fixture(scope="session")
def live(live_run: LiveRun, live_provider: str | None) -> Iterator[LiveTarget[Any]]:
    """The run's target: ``TARGET`` of ``integration.<provider>.target`` for
    the tested alias's provider, closed at the end of the run."""
    if live_provider is None:
        pytest.skip("the tested alias is not saved in the suite's directory")
    target: Callable[[LiveRun], LiveTarget[Any]] = importlib.import_module(
        f"integration.{live_provider}.target"
    ).TARGET
    with closing(target(live_run)) as opened:
        yield opened


@pytest.fixture
def channel(live: LiveTarget[Any], request: pytest.FixtureRequest) -> Channel:
    """A fresh public channel of the run, named after the test."""
    return live.create_channel(channel_suffix(request.node.name))
