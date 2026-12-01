"""config --show: the saved settings, read-only and offline; and what both
read-only views, --show and --list, refuse."""

import re

import pytest

from tests.support.cli_harness import json_output
from tests.support.fake import FAKE
from tests.support.reports import unwrapped
from tests.support.secrets import (
    assert_private,
)
from tests.support.setup import (
    SETUP_REPORT,
    replace_config_with_workspace,
    saved_files,
    seed_workspace,
)

pytestmark = pytest.mark.usefixtures("offline_registry")


def test_show_reports_the_saved_settings_and_changes_nothing(cli, served):
    seed_workspace(cli.config_dir)
    before = saved_files(cli.config_dir)
    result = cli.run("config", "--show", output_format="json")
    assert result.exit_code == 0, result.output
    assert json_output(result) == {
        **SETUP_REPORT,
        "status": "shown",
        "include": ["old-channel"],
        "timeout": 14.0,
        "credential_store": "file",
        "directory": str(cli.config_dir),
    }
    assert saved_files(cli.config_dir) == before
    assert served.calls == []
    assert_private(result)


def test_show_needs_no_terminal_and_renders_a_read_only_panel(cli, served):
    seed_workspace(cli.config_dir)
    result = cli.run("config", "--show", output_format="table")
    assert result.exit_code == 0, result.output
    panel = unwrapped(result.stdout)
    assert "Workspace configuration" in panel
    assert "Include old-channel" in panel
    assert "Timeout 14 seconds" in panel
    assert "Read-only · nothing changed" in panel
    assert result.stderr == ""


def test_show_suggests_signing_in_a_workspace_without_credentials(cli, served):
    replace_config_with_workspace(cli.config_dir, FAKE, include=("a",))
    result = cli.run("config", "--show", output_format="json")
    assert result.exit_code == 0, result.output
    assert json_output(result)["next_step"] == "auth"


@pytest.mark.parametrize("view", ["--show", "--list"])
@pytest.mark.parametrize(
    "edit",
    [
        ("--include", "new"),
        ("--exclude", "new"),
        ("--remove-include", "old-channel"),
        ("--remove-exclude", "x"),
        ("--clear-include",),
        ("--clear-exclude",),
        ("--timeout", "5"),
        ("--credential-store", "file"),
        # The two views exclude each other too.
        ("--show", "--list"),
    ],
)
def test_views_refuse_options_that_change_the_configuration(*, cli, served, view, edit):
    seed_workspace(cli.config_dir)
    before = saved_files(cli.config_dir)
    result = cli.run("config", view, *edit, output_format="json")
    assert result.exit_code == 2, result.output
    assert json_output(result)["error"]["code"] == "invalid_options"
    assert saved_files(cli.config_dir) == before


def test_show_never_creates_a_workspace(cli, served):
    result = cli.run("config", "--show", output_format="json")
    assert result.exit_code == 2, result.output
    assert "scorch auth" in json_output(result)["error"]["message"]
    assert not cli.config_dir.exists() or not any(cli.config_dir.iterdir())


@pytest.mark.parametrize("inside_home", [True, False, None])
def test_show_names_the_directory_with_home_shortened(
    *, cli, served, monkeypatch, tmp_path, inside_home, request
):
    seed_workspace(cli.config_dir)
    if inside_home is None:
        # Without a home directory the whole path is shown.
        request.getfixturevalue("homeless")
    else:
        home = cli.config_dir.parent if inside_home else tmp_path / "elsewhere"
        monkeypatch.setenv("HOME", str(home))
    result = cli.run("config", "--show", output_format="table")
    assert result.exit_code == 0, result.output
    shown = f"~/{cli.config_dir.name}" if inside_home else str(cli.config_dir)
    # Long paths wrap inside the panel; compare without borders and spacing.
    compact = re.sub(r"[│\s]", "", result.stdout)
    assert f"Directory{shown}" in compact
    # Where the credentials are is auth's to report.
    assert "Credentials" not in result.stdout
