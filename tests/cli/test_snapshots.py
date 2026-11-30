"""Golden output of ``config`` and ``auth``, and the config.yaml they leave.

See ``tests/support/snapshots`` for how to accept an intended change.
"""

from pathlib import Path

import pytest
from syrupy.assertion import SnapshotAssertion

from scorch.cli.config import config_file
from tests.support.fake import FAKE
from tests.support.secrets import (
    COOKIE,
    TOKEN,
    assert_private,
)
from tests.support.setup import (
    bind,
    seed_workspace,
)
from tests.support.snapshots import render_result

pytestmark = pytest.mark.usefixtures("offline_registry")

SELECTED = ["--provider", FAKE, "--workspace", "work"]
JSON = ["--output-format", "json"]
CHANNELS = ["--include", "general", "--include", "random", "--exclude", "protected"]
CONFIG_COMMAND = ["config", "--non-interactive", "--timeout", "12", *CHANNELS]


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Setup panels show where files are, with the home directory as ~; a
    # temporary home keeps those paths the same on every machine.
    monkeypatch.setenv("HOME", str(tmp_path))


def _rendered(cli, tmp_path: Path, args: list[str], **invoke) -> str:
    result = cli.invoke(args, **invoke)
    assert_private(result)
    rendered = render_result(result, replacements={str(tmp_path): "<tmp>"})
    config = config_file(cli.config_dir)
    if config.exists():
        rendered += f"--- config.yaml ---\n{config.read_text(encoding='utf-8')}"
    return rendered


@pytest.mark.parametrize(
    ("args", "configured"),
    [
        pytest.param([*SELECTED, *CONFIG_COMMAND], False, id="config-new"),
        pytest.param([*SELECTED, *JSON, *CONFIG_COMMAND], False, id="config-new-json"),
        pytest.param(
            [*SELECTED, "config", "--non-interactive", "--clear-exclude"],
            True,
            id="config-clear-exclude",
        ),
    ],
)
def test_config_output(
    *,
    cli,
    served,
    tmp_path,
    snapshot: SnapshotAssertion,
    args: list[str],
    configured: bool,
) -> None:
    if configured:
        cli.invoke([*SELECTED, *CONFIG_COMMAND])
    assert _rendered(cli, tmp_path, args) == snapshot


@pytest.mark.parametrize(
    "args",
    [
        pytest.param([*SELECTED, "auth", "--check"], id="auth-check"),
        pytest.param([*SELECTED, *JSON, "auth", "--check"], id="auth-check-json"),
        pytest.param([*SELECTED, "auth"], id="auth-without-terminal"),
    ],
)
def test_auth_output(
    *, cli, served, tmp_path, snapshot: SnapshotAssertion, args: list[str]
) -> None:
    seed_workspace(cli.config_dir)
    bind(cli.config_dir)
    assert _rendered(cli, tmp_path, args) == snapshot


def test_auth_sign_in_output(
    *, terminal, cli, served, tmp_path, snapshot: SnapshotAssertion
) -> None:
    seed_workspace(cli.config_dir)
    terminal.stdin = True
    rendered = _rendered(
        cli, tmp_path, [*SELECTED, "auth"], input=f"{TOKEN}\n{COOKIE}\n"
    )
    assert rendered == snapshot


def test_auth_new_workspace_output(
    *, terminal, cli, served, tmp_path, snapshot: SnapshotAssertion
) -> None:
    terminal.stdin = True
    assert (
        _rendered(cli, tmp_path, [*SELECTED, "auth"], input=f"{TOKEN}\n\n") == snapshot
    )


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(["config", "--list"], id="config-list"),
        pytest.param([*JSON, "config", "--list"], id="config-list-json"),
    ],
)
def test_config_list_output(
    *, cli, served, tmp_path, snapshot: SnapshotAssertion, args: list[str]
) -> None:
    seed_workspace(cli.config_dir, multiple=True, exclude=("protected",))
    assert _rendered(cli, tmp_path, args) == snapshot
