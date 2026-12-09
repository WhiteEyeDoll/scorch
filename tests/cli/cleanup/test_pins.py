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
    COMMANDS,
    PINS_PATH,
    CleanupProvider,
    CommandSubject,
    ExpandingSelectors,
    PinningProvider,
    every_command,
    merge_workspace_settings,
    workspace_provider,
    write_pins,
)
from tests.support.cli_harness import json_output
from tests.support.providers import Resolution
from tests.support.reports import table_rows, unwrapped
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
    assert _lists(workspace_cli) == {
        "Include": "1 entry · 1 as written",
        "Exclude": "1 entry · 1 as written",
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


class _SelectingPins(ExpandingSelectors, PinningProvider):
    """The pinning fake, with sets and patterns that select channels."""


@every_command
@pytest.mark.parametrize("provider", [_SelectingPins], indirect=True)
def test_the_plan_counts_its_entries_and_names_what_selected_each_channel(
    workspace_cli, served, provider, command: CommandSubject
):
    provider.resolution["set:public_channels"] = None
    provider.channels += [
        Channel(id="C2", name="random"),
        Channel(id="C0123456789", name="announcements"),
        Channel(id="C5", name="project-x"),
        Channel(id="C6", name="lobby"),
        Channel(id="C8", name="eight"),
    ]
    provider.resolution["C8"] = provider.channels[-1]
    command.stock(
        provider,
        [
            command.item(f"K{index}", channel=channel)
            for index, channel in enumerate(("C1", "C2", "C0123456789", "C5", "C6"))
        ],
    )
    # The set selects every channel too; a channel an earlier entry selected
    # is named by that one.
    merge_workspace_settings(
        include=[
            "old-general",
            "random",
            "C0123456789",
            "project-*",
            "set:public_channels",
        ],
        exclude=["safe", "C8"],
    )
    write_pins({"old-general": "C1"}, {"safe": "C9"})
    result = workspace_cli.run(
        command.name, command.change, "--preview", output_format="json"
    )
    assert result.exit_code == 0, result.output
    assert {channel["id"] for channel in json_output(result)["channels"]} == {
        "C1",
        "C2",
        "C0123456789",
        "C5",
        "C6",
    }
    # JSON holds no selector as typed, nor what selected a channel.
    for planted in ("old-general", "project-*", "public_channels", "selected_by"):
        assert planted not in result.stdout
    assert _lists(workspace_cli, command=command) == {
        "Include": "5 entries · 1 pinned, 1 by name, 1 ID, 1 set, 1 pattern",
        "Exclude": "2 entries · 1 pinned, 1 ID",
    }
    plan = _plan(workspace_cli, command=command)
    assert _BY_NAME_HINT in unwrapped(plan)
    assert {row[0]: row[2] for row in table_rows(plan, "# Channels")[1:]} == {
        "general (pinned as old-general)": "pinned · old-general",
        "random": "by name",
        "announcements": "ID",
        "project-x": "pattern · project-*",
        "lobby": "set · set:public_channels",
    }
    assert "eight" not in plan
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
    ("include", "exclude", "lists"),
    [
        (["general"], [], {"Include": "1 entry · 1 by name"}),
        (
            ["C1"],
            ["protected"],
            {"Include": "1 entry · 1 ID", "Exclude": "1 entry · 1 by name"},
        ),
        (["C1", "set:archived"], [], {"Include": "2 entries · 1 ID, 1 set"}),
        (["C1", "project-*"], [], {"Include": "2 entries · 1 ID, 1 pattern"}),
        (["C1"], [], {"Include": "1 entry · 1 ID"}),
        (
            ["C1"],
            ["C9"],
            {"Include": "1 entry · 1 ID", "Exclude": "1 entry · 1 ID"},
        ),
    ],
    ids=["name", "excluded-name", "set", "pattern", "id", "excluded-id"],
)
def test_each_kind_of_entry_is_counted_and_only_a_name_calls_for_a_pin(
    workspace_cli, served, pinned, include, exclude, lists
):
    # Only a name is looked up as written and could be pinned; an ID, a set,
    # or a pattern needs no pin, whether or not a pins record (one written
    # before pins recorded sets and patterns) leaves it unpinned.
    merge_workspace_settings(include=include, exclude=exclude)
    if pinned:
        write_pins({}, {})
    result = workspace_cli.run("messages", "delete", "--preview", output_format="json")
    assert result.exit_code == 0, result.output
    looked_up = any("by name" in counts for counts in lists.values())
    assert json_output(result).get("unpinned", False) is looked_up
    assert _lists(workspace_cli) == lists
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


def _plan(workspace_cli, *args: str, command: CommandSubject = COMMANDS[0]) -> str:
    """The table plan of ``command``, messages unless given."""
    result = workspace_cli.run(
        command.name, command.change, "--preview", *args, terminal_width=200
    )
    assert result.exit_code == 0, result.output
    return result.stdout


def _plan_text(workspace_cli, *args: str) -> str:
    return unwrapped(_plan(workspace_cli, *args))


def _lists(
    workspace_cli, *args: str, command: CommandSubject = COMMANDS[0]
) -> dict[str, str]:
    """The plan's Include and Exclude rows: what each counts."""
    plan = _plan(workspace_cli, *args, command=command)
    return dict(re.findall(r"│\s+(Include|Exclude)\s+(.*?)\s+│", plan))


def _selected_by(workspace_cli, *args: str) -> dict[str, str]:
    """The channel table's Selected by column, by channel ID."""
    rows = table_rows(_plan(workspace_cli, *args), "# Channels")
    return {row[1]: row[2] for row in rows[1:]}


# What the lists count with "random" saved after pin, by the list it is in.
_SAVED_AFTER_PIN = {
    "Include": {
        "Include": "3 entries · 1 pinned, 1 by name, 1 pattern",
        "Exclude": "1 entry · 1 pinned",
    },
    "Exclude": {
        "Include": "2 entries · 1 pinned, 1 pattern",
        "Exclude": "2 entries · 1 pinned, 1 by name",
    },
}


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
    assert _lists(workspace_cli) == _SAVED_AFTER_PIN[added_to]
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
    assert _lists(workspace_cli, *override) == {
        "Include": "2 entries · 1 by name, 1 ID",
        "Exclude": "1 entry · 1 pinned",
    }
    # The saved "general" is pinned, but the override is looked up by name.
    assert _selected_by(workspace_cli, *override) == {"C1": "by name"}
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
    assert _lists(workspace_cli) == {
        "Include": "1 entry · 1 by name",
        "Exclude": "1 entry · 1 by name",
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
    assert _lists(workspace_cli, "--include", "C1") == {
        "Include": "1 entry · 1 ID",
        "Exclude": "1 entry · 1 pinned",
    }
    assert _selected_by(workspace_cli, "--include", "C1") == {"C1": "ID"}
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
