"""config's keys: one setting read with get, values set checks, and shell
completion of the keys and of the saved entries."""

import pytest
from typer.testing import CliRunner

from scorch.cli import main as cli_main
from tests.support.cli_harness import json_output
from tests.support.setup import saved_files, seed_workspace

pytestmark = pytest.mark.usefixtures("offline_registry")


@pytest.mark.parametrize(
    ("key", "value", "lines"),
    [
        ("include", ["old-channel"], ["old-channel"]),
        ("exclude", ["protected", "!opaque:keep"], ["protected", "!opaque:keep"]),
        ("credential-store", "file", ["file"]),
    ],
)
def test_get_prints_one_setting(*, cli, served, key, value, lines):
    seed_workspace(cli.config_dir, exclude=("protected", "!opaque:keep"))
    before = saved_files(cli.config_dir)
    document = json_output(cli.run("config", "get", key, output_format="json"))
    assert document == {"version": 1, "key": key, "value": value}
    table = cli.run("config", "get", key, output_format="table")
    # One entry per line and nothing else, for a script to read.
    assert table.stdout.splitlines() == lines
    assert saved_files(cli.config_dir) == before
    assert served.calls == []


def test_get_timeout_needs_no_workspace_and_marks_the_default(cli, served):
    document = json_output(
        cli.run("config", "get", "timeout", workspace=None, output_format="json")
    )
    assert document == {"version": 1, "key": "timeout", "value": 30, "default": True}
    assert not cli.config_file.exists()


@pytest.mark.parametrize("values", [["9", "10"], []], ids=["two-values", "no-value"])
def test_set_timeout_takes_exactly_one_value(*, cli, served, values):
    seed_workspace(cli.config_dir)
    before = saved_files(cli.config_dir)
    result = cli.run(
        "config", "set", "timeout", *values, workspace=None, output_format="json"
    )
    assert result.exit_code == 2, result.output
    assert json_output(result)["error"]["code"] == "usage_error"
    assert saved_files(cli.config_dir) == before


def _completed(cli, words: list[str]) -> list[str]:
    """What bash completion offers after ``words``."""
    line = ["scorch", "--config-dir", str(cli.config_dir), *words]
    result = CliRunner().invoke(
        cli_main.app,
        [],
        prog_name="scorch",
        env={
            "_SCORCH_COMPLETE": "complete_bash",
            "COMP_WORDS": " ".join(line),
            "COMP_CWORD": str(len(line) - 1),
        },
    )
    return result.stdout.split()


def test_completion_offers_the_keys_and_the_saved_entries(cli, served):
    seed_workspace(cli.config_dir, exclude=("protected", "public-*"))
    assert _completed(cli, ["config", "set", ""]) == [
        "include",
        "exclude",
        "credential-store",
        "timeout",
        "default",
    ]
    assert _completed(cli, ["config", "add", "ex"]) == ["exclude"]
    assert _completed(
        cli, ["--workspace", "work", "config", "remove", "exclude", "p"]
    ) == [
        "protected",
        "public-*",
    ]
    # Without a workspace config.yaml names, there is nothing to offer.
    assert (
        _completed(cli, ["--workspace", "nowhere", "config", "remove", "exclude", ""])
        == []
    )
