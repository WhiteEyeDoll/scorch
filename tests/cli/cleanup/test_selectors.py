"""Selectors and exclusions, as every cleanup command takes them.

Saved exclusions survive an --include override and per-run exclusions only
add to them; a scope without inclusions never means every channel; the
selectors are recorded as given, apart from the channels they resolved to;
and nothing is resolved again once a run is authorized.
"""

from collections.abc import Sequence

import pytest

from scorch.errors import RefusedInputError
from scorch.providers.models import Channel, DeleteOutcome
from tests.support.cli_cleanup import (
    CONFIG_PATH,
    CleanupProvider,
    CommandSubject,
    ExpandingSelectors,
    every_command,
    merge_workspace_settings,
    serve_as,
    workspace_provider,
)
from tests.support.cli_harness import json_output
from tests.support.providers import Resolution
from tests.support.reports import table_rows, unwrapped
from tests.support.secrets import (
    MESSAGE_TEXT,
    TOKEN,
    assert_private,
)


class SelectingProvider(ExpandingSelectors, CleanupProvider):
    """Alice's workspace with platform-like selectors."""


@pytest.fixture
def provider() -> SelectingProvider:
    provider = workspace_provider(SelectingProvider)
    provider.channels += [
        Channel(id="C2", name="saved-exclusion"),
        Channel(id="C3", name="runtime-exclusion"),
    ]
    return provider


def _stock_everywhere(provider, command: CommandSubject) -> list:
    """Two items in C1 and one in each of C2 and C3."""
    items = [
        command.item("K1"),
        command.item("K2"),
        command.item("K3", channel="C2"),
        command.item("K4", channel="C3"),
    ]
    command.stock(provider, items)
    return items


def _listed_channels(provider) -> set[str]:
    return {channel for listing in provider.listings for channel in listing.channel_ids}


@every_command
@pytest.mark.parametrize("override", [False, True])
@pytest.mark.parametrize("apply", [False, True])
def test_per_run_exclusions_add_to_saved_ones_even_with_an_include_override(
    *, workspace_cli, served, provider, command: CommandSubject, override, apply
):
    merge_workspace_settings(include=["set:public_channels"], exclude=["C2"])
    original = CONFIG_PATH.read_bytes()
    items = _stock_everywhere(provider, command)
    include = ["gen*"] if override else ["set:public_channels"]
    result = workspace_cli.run(
        *command.line(
            *(["--include", "gen*"] if override else []),
            *("--exclude", " C3 ", "--exclude", "C3"),
            apply=apply,
        ),
        output_format="json",
    )
    assert result.exit_code == 0, result.output
    data = json_output(result)
    assert data["mode"] == ("apply" if apply else "preview")
    assert ("result" in data) == apply
    # The selectors as typed are for the table; JSON names channels by ID.
    assert "include" not in data
    assert "exclude" not in data
    assert data["channels"] == [{"id": "C1", "count": 2}]
    assert provider.resolutions == [
        Resolution(include=tuple(include), exclude=("C2", "C3"))
    ]
    assert _listed_channels(provider) == {"C1"}
    changes = [command.change_of(item) for item in items[:2]] if apply else []
    assert provider.changes == changes
    assert CONFIG_PATH.read_bytes() == original
    assert served.opened == served.closed == 1
    assert_private(result)


class _MutatesArguments(CleanupProvider):
    """Changes the lists it is given, which must not change the report."""

    async def resolve_channels(
        self, include: Sequence[str], *, exclude: Sequence[str]
    ) -> list[Channel]:
        resolved = await super().resolve_channels(include, exclude=exclude)
        # A misbehaving provider rewrites the lists it was given. The engine
        # passes lists today; if it ever passes something else, this test
        # must be rewritten rather than pass without misbehaving.
        assert isinstance(include, list)
        assert isinstance(exclude, list)
        include[:] = ["C1"]
        exclude.clear()
        return resolved


@every_command
def test_the_report_keeps_the_selectors_as_given_to_the_provider(
    *, workspace_cli, isolated_registry, command: CommandSubject
):
    mutating = serve_as("custom", workspace_provider(_MutatesArguments))
    command.stock_keys(mutating.provider, "K1")
    merge_workspace_settings(
        provider="custom",
        workspace="remote",
        credentials={"api_key": TOKEN},
        include=["general"],
        exclude=["protected"],
    )
    result = workspace_cli.run(
        command.name, command.change, "--preview", workspace="remote"
    )
    assert result.exit_code == 0, result.output
    plain = unwrapped(result.stdout)
    # The plan counts the lists, and names the inclusion that selected the
    # channel, as typed, whatever the provider did to them.
    assert "Include 1 entry · 1 as written Exclude 1 entry · 1 as written" in plain
    assert table_rows(result.stdout, "# Channels")[1] == [
        "general",
        "C1",
        "general",
        "1",
    ]
    assert_private(result)


@pytest.mark.parametrize("override", [False, True])
def test_references_stay_opaque_to_the_cli(workspace_cli, isolated_registry, override):
    opaque = serve_as("opaque", workspace_provider())
    opaque.provider.channels = [
        Channel(id="!room:example.org", name="room"),
        Channel(id="!replacement:example.org", name="replacement"),
    ]
    merge_workspace_settings(
        provider="opaque",
        workspace="remote",
        credentials={"api_key": TOKEN},
        include=["!room:example.org"],
        exclude=["!protected:example.org"],
    )
    include = (
        ["!replacement:example.org", "one,two", " one,two "]
        if override
        else ["!room:example.org"]
    )
    flags = [flag for reference in include for flag in ("--include", reference)]
    result = workspace_cli.run(
        "messages",
        "delete",
        "--preview",
        *(flags if override else []),
        "--exclude",
        "!runtime:example.org",
        "--exclude",
        "first,second",
        workspace="remote",
        output_format="json",
    )
    assert result.exit_code == 0, result.output
    exclude = ["!protected:example.org", "!runtime:example.org", "first,second"]
    # The references reach the provider unsplit and unparsed, only stripped
    # and without repeats.
    sent = ("!replacement:example.org", "one,two") if override else tuple(include)
    assert opaque.provider.resolutions == [
        Resolution(include=sent, exclude=tuple(exclude))
    ]
    assert opaque.provider.changes == []
    assert_private(result)


@every_command
@pytest.mark.parametrize(
    ("include", "code"),
    [([], "invalid_configuration"), (["--include", " "], "invalid_options")],
)
def test_exclusions_never_stand_in_for_a_missing_scope(
    *, workspace_cli, served, provider, command: CommandSubject, include, code
):
    merge_workspace_settings(include=[], exclude=["C2"])
    _stock_everywhere(provider, command)
    result = workspace_cli.run(
        command.name,
        command.change,
        *include,
        "--exclude",
        "C3",
        "--no-confirm",
        output_format="json",
    )
    assert result.exit_code == 2, result.output
    assert json_output(result)["error"]["code"] == code
    assert not served.calls
    assert provider.log == []
    assert_private(result)


@every_command
@pytest.mark.parametrize("reference", ["", "   "])
def test_a_blank_exclusion_is_refused_not_read_as_clearing_them(
    *, workspace_cli, served, provider, command: CommandSubject, reference
):
    merge_workspace_settings(exclude=["C2"])
    original = CONFIG_PATH.read_bytes()
    result = workspace_cli.run(
        command.name,
        command.change,
        "--preview",
        "--exclude",
        reference,
        output_format="json",
    )
    assert result.exit_code == 2, result.output
    assert json_output(result)["error"]["code"] == "invalid_options"
    assert not served.calls
    assert provider.log == []
    assert CONFIG_PATH.read_bytes() == original
    assert_private(result)


@every_command
def test_a_run_cannot_clear_the_saved_exclusions(
    workspace_cli, served, provider, command: CommandSubject
):
    merge_workspace_settings(exclude=["C2"])
    original = CONFIG_PATH.read_bytes()
    result = workspace_cli.run(
        command.name,
        command.change,
        "--preview",
        "--clear-exclude",
        output_format="json",
    )
    assert result.exit_code == 2, result.output
    assert json_output(result)["error"]["code"] == "usage_error"
    assert CONFIG_PATH.read_bytes() == original
    assert not served.calls
    assert_private(result)


@every_command
@pytest.mark.parametrize(
    "error",
    [
        RefusedInputError("Invalid target expression."),
        RuntimeError(TOKEN + MESSAGE_TEXT),
    ],
)
def test_a_failed_resolution_is_an_error_and_changes_nothing(
    *, workspace_cli, served, provider, command: CommandSubject, error
):
    _stock_everywhere(provider, command)
    provider.resolution_error = error
    result = workspace_cli.run(
        command.name,
        command.change,
        "--include",
        "gen*",
        "--exclude",
        "saved*",
        "--no-confirm",
        output_format="json",
    )
    assert result.exit_code != 0, result.output
    assert set(json_output(result)) == {"version", "error"}
    assert provider.resolutions == [Resolution(include=("gen*",), exclude=("saved*",))]
    assert provider.listings == []
    assert provider.changes == []
    assert served.opened == served.closed == 1
    assert_private(result)


@every_command
def test_exclusions_that_remove_the_whole_scope_stop_the_run(
    workspace_cli, served, provider, command: CommandSubject
):
    merge_workspace_settings(include=["set:public_channels"], exclude=["C1", "C3"])
    _stock_everywhere(provider, command)
    result = workspace_cli.run(
        command.name,
        command.change,
        "--exclude",
        "C2",
        "--no-confirm",
        output_format="json",
    )
    assert result.exit_code == 2, result.output
    assert set(json_output(result)) == {"version", "error"}
    assert provider.resolutions == [
        Resolution(include=("set:public_channels",), exclude=("C1", "C3", "C2"))
    ]
    assert provider.listings == []
    assert provider.changes == []
    assert served.opened == served.closed == 1
    assert_private(result)


def _widen_scope(provider, command: CommandSubject):
    """A first change that widens the saved scope and the workspace meanwhile."""

    async def change() -> DeleteOutcome:
        provider.channels.append(Channel(id="C99", name="new-match"))
        command.stock(provider, [*_items(provider, command), command.item("K9")])
        merge_workspace_settings(include=["set:public_channels"], exclude=["C1"])
        return "deleted"

    return change


def _items(provider, command: CommandSubject) -> list:
    return {
        "messages": provider.messages,
        "files": provider.files,
        "reactions": provider.reactions,
    }[command.name]


@every_command
def test_the_scope_is_fixed_once_the_run_is_confirmed(
    *, terminal, workspace_cli, served, provider, command: CommandSubject
):
    terminal.stdin = True
    merge_workspace_settings(include=["gen*"], exclude=["C2"])
    first, second = command.stock_keys(provider, "K1", "K2")
    provider.replies[command.change_of(first)] = _widen_scope(provider, command)
    result = workspace_cli.run(
        command.name, command.change, input=f"{command.confirm}\n"
    )
    assert result.exit_code == 0, result.output
    plan = unwrapped(result.stderr)
    assert "Include 1 entry · 1 as written Exclude 1 entry · 1 as written" in plan
    assert table_rows(result.stderr, "# Channels")[1] == ["general", "C1", "gen*", "2"]
    assert f"2 eligible {command.name}" in plan
    assert "C99" not in result.output
    assert provider.changes == [command.change_of(first), command.change_of(second)]
    assert provider.resolutions == [Resolution(include=("gen*",), exclude=("C2",))]
    assert _listed_channels(provider) == {"C1"}
    assert_private(result)
