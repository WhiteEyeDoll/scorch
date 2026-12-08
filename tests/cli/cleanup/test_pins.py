"""Cleanup runs with pins: IDs reach the provider, references reach the report.

Pins that no longer match the saved lists, or that another workspace made,
stop a run before discovery.
"""

import pytest
import yaml

from tests.support.cli_cleanup import (
    PINS_PATH,
    CleanupProvider,
    CommandSubject,
    PinningProvider,
    every_command,
    merge_workspace_settings,
    workspace_provider,
    write_pins,
)
from tests.support.cli_harness import json_output
from tests.support.providers import Resolution
from tests.support.reports import unwrapped
from tests.support.secrets import (
    assert_private,
)


@pytest.fixture
def provider(request: pytest.FixtureRequest) -> CleanupProvider:
    """Alice's workspace; ``PinningProvider`` by indirect parametrization."""
    return workspace_provider(getattr(request, "param", CleanupProvider))


can_pin = pytest.mark.parametrize("provider", [PinningProvider], indirect=True)


@every_command
def test_pinned_ids_go_to_the_provider_and_references_to_the_report(
    workspace_cli, served, provider, command: CommandSubject
):
    command.stock_keys(provider, "K1", "K2")
    merge_workspace_settings(include=["old-general", "project-*"], exclude=["safe"])
    write_pins({"old-general": "C1"}, {"safe": "C9"})
    result = workspace_cli.run(
        command.name, command.change, "--preview", output_format="json"
    )
    assert result.exit_code == 0, result.output
    data = json_output(result)
    assert provider.resolutions == [
        Resolution(include=("C1", "project-*"), exclude=("C9",))
    ]
    # JSON names the channel by ID only; saved names and pins are for the table.
    assert not {"include", "exclude", "pins"} & set(data)
    assert data["channels"] == [{"id": "C1", "count": 2}]
    # The saved reference no longer names the channel: it stays in scope by ID
    # and the report asks for the reference to be corrected.
    assert data["renamed"] == [{"list": "include", "id": "C1"}]
    table = workspace_cli.run(command.name, command.change, "--preview")
    assert "Pinned channel old-general is now named general" in " ".join(
        table.stdout.split()
    )
    assert_private(result)


def test_without_a_pins_file_references_are_sent_as_written(
    workspace_cli, served, provider
):
    merge_workspace_settings(include=["general"], exclude=["protected"])
    assert not PINS_PATH.exists()
    result = workspace_cli.run("messages", "delete", "--preview", output_format="json")
    assert result.exit_code == 0, result.output
    assert provider.resolutions == [
        Resolution(include=("general",), exclude=("protected",))
    ]
    data = json_output(result)
    assert "pins" not in data
    # This provider cannot pin, so there is nothing to point at.
    assert "unpinned" not in data


def test_a_renamed_pin_asks_for_a_correction_in_a_table(workspace_cli, served):
    merge_workspace_settings(include=["old-general"])
    write_pins({"old-general": "C1"})
    result = workspace_cli.run("messages", "delete", "--preview", terminal_width=120)
    assert result.exit_code == 0, result.output
    assert "general (pinned as old-general)" in result.stdout
    assert (
        "Pinned channel old-general is now named general; run config add include "
        "general and config remove include old-general, then pin again"
    ) in unwrapped(result.stdout)
    assert_private(result)


@pytest.mark.parametrize("reference", ["general", "C1"])
def test_a_reference_that_still_names_its_channel_needs_nothing(
    workspace_cli, served, reference
):
    merge_workspace_settings(include=[reference])
    write_pins({reference: "C1"})
    result = workspace_cli.run("messages", "delete", "--preview", output_format="json")
    assert result.exit_code == 0, result.output
    assert "renamed" not in json_output(result)
    result = workspace_cli.run("messages", "delete", "--preview", terminal_width=120)
    assert result.exit_code == 0, result.output
    assert "pinned as" not in result.stdout
    assert "is now named" not in result.stdout


@every_command
def test_an_include_override_is_sent_as_typed_but_pinned_exclusions_stay(
    workspace_cli, served, provider, command: CommandSubject
):
    merge_workspace_settings(include=["old-general"], exclude=["safe"])
    write_pins({"old-general": "C1"}, {"safe": "C9"})
    result = workspace_cli.run(
        command.name,
        command.change,
        "--preview",
        "--include",
        "general",
        "--include",
        "old-general",
        output_format="json",
    )
    assert result.exit_code == 0, result.output
    assert provider.resolutions == [
        Resolution(include=("general", "old-general"), exclude=("C9",))
    ]
    assert "pinned_as" not in json_output(result)["channels"][0]


def test_pinned_references_show_in_the_plan_after_the_selectors(workspace_cli, served):
    merge_workspace_settings(
        include=["old-general", "set:public_channels", "proj*"], exclude=["safe"]
    )
    write_pins({"old-general": "C1"}, {"safe": "C9"})
    result = workspace_cli.run("messages", "delete", "--preview", terminal_width=120)
    assert result.exit_code == 0, result.output
    plan = unwrapped(result.stdout)
    # Selectors first, then pinned channels as reference · ID.
    assert (
        "Include set:public_channels proj* old-general · C1 Exclude safe · C9" in plan
    )
    assert_private(result)


# Saved lists and pins that do not match: the saved exclusion is no longer
# pinned, or the lists were renamed since, which the files alone show; or
# another workspace made the pins, which only the signed-in account shows.
STALE = [
    pytest.param(
        {"include": ["general"], "exclude": []},
        {"exclude": {"safe": "C9"}},
        0,
        id="unsaved-exclusion",
    ),
    pytest.param(
        {"include": ["old-general"], "exclude": ["general"]},
        {"exclude": {"safe": "C9"}},
        0,
        id="other-lists",
    ),
    pytest.param(
        {"include": ["general"]},
        {"include": {"general": "C1"}, "workspace_id": "T2"},
        1,
        id="another-workspace",
    ),
]


@every_command
@pytest.mark.parametrize(("configured", "pins", "opened"), STALE)
def test_stale_pins_stop_the_run(
    *,
    workspace_cli,
    served,
    provider,
    command: CommandSubject,
    configured,
    pins,
    opened,
):
    merge_workspace_settings(**configured)
    write_pins(**pins)
    result = workspace_cli.run(
        command.name, command.change, "--no-confirm", output_format="json"
    )
    assert result.exit_code == 2, result.output
    error = json_output(result)["error"]
    assert error["code"] == "stale_pins"
    assert "scorch pin" in error["message"]
    assert provider.resolutions == []
    assert provider.changes == []
    assert served.opened == served.closed == opened
    assert_private(result)


@can_pin
def test_a_run_without_pins_says_so_when_the_provider_can_pin(workspace_cli, served):
    merge_workspace_settings(include=["general"], exclude=["protected"])
    result = workspace_cli.run("messages", "delete", "--preview", output_format="json")
    assert result.exit_code == 0, result.output
    assert json_output(result)["unpinned"] is True
    result = workspace_cli.run("messages", "delete", "--preview", terminal_width=120)
    assert result.exit_code == 0, result.output
    assert "No pins are saved for this workspace" in " ".join(result.stdout.split())
    assert_private(result)


def test_runs_go_on_after_config_removes_a_pinned_entry(
    workspace_cli, served, provider
):
    merge_workspace_settings(include=["general", "C0123456789"], exclude=["C9"])
    write_pins({"general": "C1"}, {"C9": "C9"})
    configured = workspace_cli.run(
        "config", "remove", "exclude", "C9", output_format="json"
    )
    assert configured.exit_code == 0, configured.output
    result = workspace_cli.run("messages", "delete", "--preview", output_format="json")
    assert result.exit_code == 0, result.output
    assert provider.resolutions == [
        Resolution(include=("C1", "C0123456789"), exclude=())
    ]


def _plan_notes(workspace_cli, *args: str) -> str:
    result = workspace_cli.run(
        "messages", "delete", "--preview", *args, terminal_width=200
    )
    assert result.exit_code == 0, result.output
    return " ".join(result.stdout.split())


@can_pin
@pytest.mark.parametrize("added_to", ["include", "exclude"])
def test_a_name_saved_after_pin_is_named_as_looked_up_by_name(
    workspace_cli, served, added_to
):
    # pin ran before "random" was saved; it recorded the pattern as dynamic.
    include = ["general", "project-*"]
    exclude = ["safe"]
    (include if added_to == "include" else exclude).append("random")
    merge_workspace_settings(include=include, exclude=exclude)
    write_pins({"general": "C1"}, {"safe": "C9"}, dynamic={"include": ["project-*"]})
    result = workspace_cli.run("messages", "delete", "--preview", output_format="json")
    assert result.exit_code == 0, result.output
    # JSON says so, without the selectors as typed.
    assert json_output(result)["unpinned"] is True
    assert "random" not in result.stdout
    notes = _plan_notes(workspace_cli)
    assert "Looked up by name, not pinned: random (saved after scorch pin" in notes
    assert "No pins are saved" not in notes


@can_pin
def test_an_include_override_is_named_as_looked_up_as_written(workspace_cli, served):
    merge_workspace_settings(include=["general"], exclude=["safe"])
    write_pins({"general": "C1"}, {"safe": "C9"}, dynamic={})
    result = workspace_cli.run(
        "messages", "delete", "--preview", "--include", "general", output_format="json"
    )
    assert result.exit_code == 0, result.output
    assert json_output(result)["unpinned"] is True
    notes = _plan_notes(workspace_cli, "--include", "general")
    assert "--include entries are looked up as written, not pinned: general" in notes
    assert "Looked up by name" not in notes


@can_pin
def test_an_older_pins_record_notes_every_reference_without_a_pin(
    workspace_cli, served
):
    # Written before pins recorded sets and patterns, so they cannot be told
    # apart from names saved later, until pin runs again.
    merge_workspace_settings(include=["general", "project-*"], exclude=["safe"])
    write_pins({"general": "C1"}, {"safe": "C9"})
    notes = _plan_notes(workspace_cli)
    assert "Looked up by name, not pinned: project-*" in notes


def test_config_forgets_a_recorded_pattern_it_removes(workspace_cli, served):
    merge_workspace_settings(include=["general", "project-*"], exclude=["set:x"])
    write_pins(
        {"general": "C1"},
        dynamic={"include": ["project-*"], "exclude": ["set:x"]},
    )
    configured = workspace_cli.run(
        "config", "remove", "include", "project-*", output_format="json"
    )
    assert configured.exit_code == 0, configured.output
    recorded = yaml.safe_load(PINS_PATH.read_text(encoding="utf-8"))
    dynamic = recorded["workspaces"]["fake"]["work"]["dynamic"]
    assert dynamic == {"include": [], "exclude": ["set:x"]}
