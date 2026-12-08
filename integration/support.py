"""Helpers the integration modules and their runner share."""

import time
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest

from scorch.models import Record

# The variable a run must set to confirm that its workspace is disposable.
ACKNOWLEDGEMENT = "SCORCH_INTEGRATION_DISPOSABLE"


class LiveRun(Record):
    """What one live run tests, and where."""

    alias: str
    # Names this run's channels or other containers, such as Slack's
    # scorch-it-<tag>-....
    tag: str
    # The suite's own configuration directory, which the CLI runs against.
    config_dir: Path
    # Leave what the run created in place for inspection.
    keep: bool = False
    # An alias of the same person that makes the suite's own provider calls.
    setup_alias: str | None = None
    # The alias's provider, when several have one of that name.
    provider: str | None = None


def scorch_variables(environment: Mapping[str, str]) -> frozenset[str]:
    """The names of Scorch's own variables in ``environment``, such as
    SCORCH_WORKSPACE.

    A developer's settings would steer the commands a live run starts, such as
    a saved timeout or a debug file, so the runner and every CLI call clear
    them.
    """
    return frozenset(name for name in environment if name.startswith("SCORCH_"))


def eventually[T](
    probe: Callable[[], T], accept: Callable[[T], bool], *, timeout: float = 120.0
) -> T:
    """Poll a read-only probe until ``accept`` holds; platform indexes lag by ~30 s.

    Returns the last probed value so a failing assertion shows what was seen.
    """
    deadline = time.monotonic() + timeout
    value = probe()
    while not accept(value) and time.monotonic() < deadline:
        time.sleep(5)
        value = probe()
    return value


def require_provider(provider: str | None, expected: str) -> None:
    """Skip a provider's live tests for another provider's alias."""
    if provider != expected:
        pytest.skip(f"the tested alias is not a {expected} workspace")


def channel_suffix(test_name: str) -> str:
    """The suffix of a channel named after a test, short enough for any
    provider's channel names."""
    return test_name.replace("test_", "").replace("_", "-")[:30]
