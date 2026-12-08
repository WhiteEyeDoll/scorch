"""Integration tests run against a real, disposable environment on explicit request.

They are never part of ``uv run pytest``: ``testpaths`` excludes this directory
and the socket guard is lifted only by ``scripts/integration_tests.py``. Each
provider's live tests live in its own package beside its target, such as
Slack's in ``integration/slack/``, and build their target from ``live_run``.
Every test works in channels it creates itself under a per-run tag. The CLI
runs against the suite's own configuration directory, never the user's (see
``integration/directory.py``).
"""

import os
import uuid
from pathlib import Path

import pytest

from integration.directory import TAG, default_directory
from integration.support import ACKNOWLEDGEMENT, LiveRun
from scorch.cli.config import config_file, load_config


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("integration")
    group.addoption("--integration-workspace", help="Scorch workspace alias to test.")
    group.addoption(
        "--integration-provider",
        default=None,
        help="The alias's provider, when several have one of that name.",
    )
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
        provider=request.config.getoption("--integration-provider") or None,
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
    if live_run.provider is not None:
        return live_run.provider if live_run.provider in owners else None
    return owners[0] if len(owners) == 1 else None
