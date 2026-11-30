"""config --list: the saved workspaces, read-only and offline."""

import pytest

from tests.support.cli_harness import json_output
from tests.support.fake import FAKE
from tests.support.reports import unwrapped
from tests.support.secrets import assert_private
from tests.support.setup import (
    replace_config_with_workspace,
    saved_files,
    seed_workspace,
)

pytestmark = pytest.mark.usefixtures("offline_registry")


def _listed(result) -> list[tuple[str, str]]:
    return [
        (entry["provider"], entry["workspace"])
        for entry in json_output(result)["workspaces"]
    ]


def test_list_reports_every_saved_workspace_and_changes_nothing(cli, served):
    seed_workspace(cli.config_dir, multiple=True, exclude=("keep",))
    before = saved_files(cli.config_dir)
    result = cli.run("config", "--list", workspace=None, output_format="json")
    assert result.exit_code == 0, result.output
    document = json_output(result)
    assert document["directory"] == str(cli.config_dir)
    # File order; an uninstalled provider's workspace is listed too.
    assert _listed(result) == [
        (FAKE, "work"),
        (FAKE, "personal"),
        ("uninstalled", "archive"),
    ]
    assert document["workspaces"][0] == {
        "provider": FAKE,
        "workspace": "work",
        "include": ["old-channel"],
        "exclude": ["keep"],
        "credentials": {"location": "file"},
    }
    assert saved_files(cli.config_dir) == before
    assert served.calls == []
    assert_private(result)


def test_list_says_what_a_workspace_still_needs(cli, served):
    replace_config_with_workspace(cli.config_dir, FAKE)
    result = cli.run("config", "--list", workspace=None, output_format="json")
    assert result.exit_code == 0, result.output
    [entry] = json_output(result)["workspaces"]
    assert entry["credentials"] == {"location": None}
    assert entry["next_step"] == "auth"


@pytest.mark.parametrize(
    ("root", "expected"),
    [
        (["--provider", FAKE], [(FAKE, "work"), (FAKE, "personal")]),
        (["--workspace", "archive"], [("uninstalled", "archive")]),
        (["--provider", FAKE, "--workspace", "archive"], []),
    ],
)
def test_list_shows_only_the_workspaces_matching_provider_and_alias(
    *, cli, served, root, expected
):
    seed_workspace(cli.config_dir, multiple=True)
    result = cli.run(*root, "config", "--list", workspace=None, output_format="json")
    assert result.exit_code == 0, result.output
    assert _listed(result) == expected


def test_list_without_a_configuration_lists_none_and_creates_nothing(cli, served):
    result = cli.run("config", "--list", workspace=None, output_format="json")
    assert result.exit_code == 0, result.output
    assert json_output(result)["workspaces"] == []
    assert not cli.config_dir.exists() or not any(cli.config_dir.iterdir())


def test_list_table_names_every_workspace(cli, served):
    seed_workspace(cli.config_dir, multiple=True)
    result = cli.run("config", "--list", workspace=None, output_format="table")
    assert result.exit_code == 0, result.output
    table = unwrapped(result.stdout)
    for name in (f"{FAKE}/work", f"{FAKE}/personal", "uninstalled/archive"):
        assert name in table
    assert result.stderr == ""


def test_the_table_words_the_store_as_the_setup_panel_does(cli, served):
    seed_workspace(cli.config_dir)
    listed = unwrapped(
        cli.run("config", "--list", workspace=None, terminal_width=200).stdout
    )
    panel = unwrapped(
        cli.run("config", "--non-interactive", "--credential-store", "file").stdout
    )
    for shown in (listed, panel):
        assert "credentials.yaml in this directory" in shown
    # A workspace that was never signed in.
    replace_config_with_workspace(cli.config_dir, FAKE, "fresh")
    listed = unwrapped(
        cli.run("config", "--list", workspace=None, terminal_width=200).stdout
    )
    assert "Not signed in" in listed
