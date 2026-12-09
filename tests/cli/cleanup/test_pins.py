"""Cleanup runs with pins: IDs reach the provider, references reach the report.

Pins that no longer match the saved lists, or that another workspace made,
stop a run before discovery.
"""

import re

import pytest
import yaml

from scorch.errors import ProviderError
from scorch.providers.models import Channel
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
    # This provider cannot pin, so there is nothing to point at, and it does
    # not say how it reads a reference.
    assert "unpinned" not in data
    assert _listed(workspace_cli) == {
        ("Include", "As written"): "general",
        ("Exclude", "As written"): "protected",
    }
    assert _BY_NAME_HINT not in _plan_text(workspace_cli)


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


@can_pin
def test_the_plan_lists_each_entry_under_how_it_selects(
    workspace_cli, served, provider
):
    announcements = provider.resolution["C0123456789"]
    assert announcements is not None
    provider.channels.append(announcements)
    # A channel the run excludes is not in the plan, so its name is unknown.
    provider.channels.append(Channel(id="C8", name="eight"))
    provider.resolution["C8"] = provider.channels[-1]
    merge_workspace_settings(
        include=["old-general", "random", "C0123456789", "set:archived", "project-*"],
        exclude=["safe", "C8"],
    )
    write_pins({"old-general": "C1"}, {"safe": "C9"})
    result = workspace_cli.run("messages", "delete", "--preview", terminal_width=100)
    assert result.exit_code == 0, result.output
    assert (
        "Include Pinned old-general → C1 By name random "
        "By ID C0123456789 announcements Sets set:archived Patterns project-* "
        "Exclude Pinned safe → C9 By ID C8 " + _BY_NAME_HINT + " Scope"
    ) in unwrapped(result.stdout)
    assert "eight" not in result.stdout
    # Both lists' entries start in one column.
    lines = result.stdout.splitlines()
    starts = {
        line.index(entry)
        for entry in ("old-general →", "safe →")
        for line in lines
        if entry in line
    }
    assert len(starts) == 1
    assert "looked up" not in result.stdout.lower()
    assert all(len(line) <= 100 for line in result.stdout.splitlines())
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
@pytest.mark.parametrize("pinned", [False, True], ids=["no-pins", "older-pins"])
@pytest.mark.parametrize(
    ("include", "exclude", "listed"),
    [
        (["general"], [], {("Include", "By name"): "general"}),
        (
            ["C1"],
            ["protected"],
            {("Include", "By ID"): "C1 general", ("Exclude", "By name"): "protected"},
        ),
        (
            ["C1", "set:archived"],
            [],
            {("Include", "By ID"): "C1 general", ("Include", "Sets"): "set:archived"},
        ),
        (
            ["C1", "project-*"],
            [],
            {("Include", "By ID"): "C1 general", ("Include", "Patterns"): "project-*"},
        ),
        (["C1"], [], {("Include", "By ID"): "C1 general"}),
        (
            ["C1"],
            ["C9"],
            {("Include", "By ID"): "C1 general", ("Exclude", "By ID"): "C9"},
        ),
    ],
    ids=["name", "excluded-name", "set", "pattern", "id", "excluded-id"],
)
def test_each_kind_of_entry_is_listed_and_only_a_name_calls_for_a_pin(
    workspace_cli, served, pinned, include, exclude, listed
):
    # Only a name is looked up as written and could be pinned; an ID, a set,
    # or a pattern needs no pin, whether or not a pins record (one written
    # before pins recorded sets and patterns) leaves it unpinned.
    merge_workspace_settings(include=include, exclude=exclude)
    if pinned:
        write_pins({}, {})
    result = workspace_cli.run("messages", "delete", "--preview", output_format="json")
    assert result.exit_code == 0, result.output
    looked_up = any(heading == "By name" for _, heading in listed)
    assert json_output(result).get("unpinned", False) is looked_up
    assert _listed(workspace_cli) == listed
    plan = _plan_text(workspace_cli)
    assert (_BY_NAME_HINT in plan) is looked_up
    assert "looked up" not in plan.lower()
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


_BY_NAME_HINT = "By name entries follow renames · scorch pin keeps them"
_LISTS = ("Include", "Exclude")
_HEADINGS = ("Pinned", "By name", "By ID", "Sets", "Patterns", "As written")


def _plan(workspace_cli, *args: str) -> str:
    result = workspace_cli.run(
        "messages", "delete", "--preview", *args, terminal_width=200
    )
    assert result.exit_code == 0, result.output
    return result.stdout


def _plan_text(workspace_cli, *args: str) -> str:
    return unwrapped(_plan(workspace_cli, *args))


def _listed(workspace_cli, *args: str) -> dict[tuple[str, str], str]:
    """The plan's sub-rows of inclusions and exclusions: (list, heading) ->
    the entries, as one line."""
    listed: dict[tuple[str, str], str] = {}
    current = None
    for line in _plan(workspace_cli, *args).splitlines():
        cells = re.split(r"\s{2,}", line.strip("│ "))
        if cells[0] in _LISTS:
            current = cells.pop(0)
        if current is None or cells[0] not in _HEADINGS:
            current = None
            continue
        listed[current, cells[0]] = cells[1]
    return listed


@can_pin
@pytest.mark.parametrize(
    "dynamic", [None, {"include": ["project-*"]}], ids=["pins", "older-pins"]
)
@pytest.mark.parametrize("added_to", ["Include", "Exclude"])
def test_a_name_saved_after_pin_is_listed_by_name(
    workspace_cli, served, added_to, dynamic
):
    # pin ran before "random" was saved; whether or not an older pin
    # recorded the pattern, the provider tells the pattern from the name.
    include = ["general", "project-*"]
    exclude = ["safe"]
    (include if added_to == "Include" else exclude).append("random")
    merge_workspace_settings(include=include, exclude=exclude)
    write_pins({"general": "C1"}, {"safe": "C9"}, dynamic=dynamic)
    result = workspace_cli.run("messages", "delete", "--preview", output_format="json")
    assert result.exit_code == 0, result.output
    # JSON says so, without the selectors as typed.
    assert json_output(result)["unpinned"] is True
    assert "random" not in result.stdout
    listed = _listed(workspace_cli)
    assert listed[added_to, "By name"] == "random"
    assert listed["Include", "Pinned"] == "general → C1"
    assert listed["Include", "Patterns"] == "project-*"
    assert _BY_NAME_HINT in _plan_text(workspace_cli)


@can_pin
def test_an_include_override_is_never_pinned(workspace_cli, served):
    # C9 is pinned only as the saved exclusion "safe"; included by its ID,
    # it is listed by ID, not as that pin.
    merge_workspace_settings(include=["general"], exclude=["safe"])
    write_pins({"general": "C1"}, {"safe": "C9"})
    override = ("--include", "general", "--include", "C9")
    result = workspace_cli.run(
        "messages", "delete", "--preview", *override, output_format="json"
    )
    assert result.exit_code == 0, result.output
    assert json_output(result)["unpinned"] is True
    assert _listed(workspace_cli, *override) == {
        ("Include", "By name"): "general",
        ("Include", "By ID"): "C9",
        ("Exclude", "Pinned"): "safe → C9",
    }
    assert _BY_NAME_HINT in _plan_text(workspace_cli, *override)


class _UnclearKinds(PinningProvider):
    """Answers how it reads references with a kind Scorch does not know."""

    async def reference_kinds(self, references):
        return ["channel" for _ in references]


class _FailingKinds(PinningProvider):
    """Fails to say how it reads references."""

    async def reference_kinds(self, references):
        raise ProviderError("internal_error")


@pytest.mark.parametrize("provider", [_UnclearKinds, _FailingKinds], indirect=True)
def test_an_unreadable_kind_is_listed_as_a_name(workspace_cli, served, provider):
    # The plan then says too much, never too little.
    merge_workspace_settings(include=["C1"], exclude=["set:archived"])
    result = workspace_cli.run("messages", "delete", "--preview", output_format="json")
    assert result.exit_code == 0, result.output
    assert json_output(result)["unpinned"] is True
    assert _listed(workspace_cli) == {
        ("Include", "By name"): "C1",
        ("Exclude", "By name"): "set:archived",
    }


@can_pin
def test_an_include_override_by_id_needs_no_pin(workspace_cli, served):
    merge_workspace_settings(include=["general"], exclude=["safe"])
    write_pins({"general": "C1"}, {"safe": "C9"})
    result = workspace_cli.run(
        "messages", "delete", "--preview", "--include", "C1", output_format="json"
    )
    assert result.exit_code == 0, result.output
    assert "unpinned" not in json_output(result)
    assert _listed(workspace_cli, "--include", "C1")["Include", "By ID"] == "C1 general"
    assert _BY_NAME_HINT not in _plan_text(workspace_cli, "--include", "C1")


def test_config_drops_the_sets_and_patterns_an_older_pin_recorded(
    workspace_cli, served
):
    merge_workspace_settings(include=["general", "random"], exclude=["set:x"])
    write_pins(
        {"general": "C1", "random": "C2"},
        dynamic={"include": [], "exclude": ["set:x"]},
    )
    configured = workspace_cli.run(
        "config", "remove", "include", "random", output_format="json"
    )
    assert configured.exit_code == 0, configured.output
    recorded = yaml.safe_load(PINS_PATH.read_text(encoding="utf-8"))
    record = recorded["workspaces"]["fake"]["work"]
    assert record["include"] == {"general": "C1"}
    assert "dynamic" not in record
