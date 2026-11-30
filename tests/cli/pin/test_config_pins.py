"""`config` drops the pins of the entries it removes, and only those."""

import pytest

from scorch.cli.pins import WorkspacePins
from tests.support.cli_cleanup import (
    PINS_PATH,
    merge_workspace_settings,
    saved_pins,
    write_pins,
)
from tests.support.cli_harness import json_output
from tests.support.items import LABELLED_ME

ALL = {"general": "C1", "C0123456789": "C0123456789"}


@pytest.mark.parametrize(
    ("arguments", "include", "exclude", "dropped"),
    [
        (
            ("--remove-include", "general", "--include", "C0123456789"),
            {"C0123456789": "C0123456789"},
            {"C9": "C9"},
            1,
        ),
        (("--clear-exclude",), ALL, {}, 1),
        (("--remove-include", "general", "--include", "general"), ALL, {"C9": "C9"}, 0),
        (("--timeout", "45"), ALL, {"C9": "C9"}, 0),
    ],
)
def test_config_drops_the_pins_of_entries_it_removes(
    *, workspace_cli, served, arguments, include, exclude, dropped
):
    merge_workspace_settings(include=["general", "C0123456789"], exclude=["C9"])
    write_pins(ALL, {"C9": "C9"})
    result = workspace_cli.run("config", *arguments, output_format="json")
    assert result.exit_code == 0, result.output
    assert json_output(result).get("dropped_pins", 0) == dropped
    assert saved_pins() == WorkspacePins(
        workspace_id=LABELLED_ME.workspace_id, include=include, exclude=exclude
    )


def test_config_without_pins_writes_no_pins_file(workspace_cli, served):
    merge_workspace_settings(include=["general"])
    result = workspace_cli.run("config", "--include", "C9", output_format="json")
    assert result.exit_code == 0, result.output
    assert not PINS_PATH.exists()


def test_human_config_reports_the_dropped_pins(workspace_cli, served):
    merge_workspace_settings(include=["general", "C9"])
    write_pins({"general": "C1", "C9": "C9"})
    result = workspace_cli.run(
        "config", "--non-interactive", "--clear-include", "--include", "C1"
    )
    assert result.exit_code == 0, result.output
    assert "2 pins removed with the entries they pinned" in " ".join(
        result.output.split()
    )
