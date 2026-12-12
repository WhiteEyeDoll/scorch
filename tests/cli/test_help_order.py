"""The cleanup subcommands list their options in one shared order.

Help shows options in declaration order, so the order is part of the
interface: what to cover, when, what the plan does, the safeguards, then
output.
"""

import re

import pytest

from tests.support.cli_harness import command_parameters

_DATES = ["--before", "--after", "--older-than", "--newer-than", "--all-dates"]
_SCOPE = ["--include", "--exclude"]
_SAFEGUARDS = ["--preview", "--max-{}", "--no-confirm", "--verbose"]
_ORDER = {
    ("messages", "delete"): [
        *_SCOPE,
        "--scheduled",
        *_DATES,
        "--redact-on-failure",
        *_SAFEGUARDS,
    ],
    ("messages", "redact"): [*_SCOPE, *_DATES, "--delete-on-failure", *_SAFEGUARDS],
    ("files", "delete"): [
        *_SCOPE,
        "--orphaned",
        *_DATES,
        "--whole-files",
        *_SAFEGUARDS,
    ],
    ("reactions", "remove"): [*_SCOPE, "--scan", *_DATES, *_SAFEGUARDS],
}
_SUBCOMMANDS = pytest.mark.parametrize("command", sorted(_ORDER), ids=" ".join)


@_SUBCOMMANDS
def test_cleanup_options_follow_the_shared_order(command):
    options = [
        parameter.opts[0]
        for parameter in command_parameters(*command)
        if parameter.opts[0].startswith("--") and parameter.opts[0] != "--help"
    ]
    assert options == [option.format(command[0]) for option in _ORDER[command]]


@_SUBCOMMANDS
def test_values_name_what_to_type(command):
    metavars = {
        parameter.opts[0]: parameter.metavar
        for parameter in command_parameters(*command)
    }
    assert metavars["--include"] == metavars["--exclude"] == "REFERENCE"
    assert metavars[f"--max-{command[0]}"] == "COUNT"


def test_root_help_lists_setup_before_cleanup(cli):
    # Typer would list pin, the one command without subcommands, first.
    result = cli.invoke(["--help"])
    assert result.exit_code == 0, result.output
    listed = [
        line.split()[1]
        for line in result.stdout.splitlines()
        if line.startswith("│ ") and len(line.split()) > 1
    ]
    names = ["auth", "config", "pin", "messages", "files", "reactions"]
    assert [name for name in listed if name in names] == names


@pytest.mark.parametrize(
    "command",
    [[], ["pin"], ["auth", "check"], ["messages", "delete"], ["files", "delete"]],
    ids=lambda command: " ".join(command) or "root",
)
def test_flags_show_no_type(cli, command):
    # Typer labels a flag <bool>, which says nothing its name does not.
    result = cli.invoke([*command, "--help"])
    assert result.exit_code == 0, result.output
    assert "<bool>" not in result.stdout


@pytest.mark.parametrize(
    "command",
    [
        ["providers"],
        ["config", "add"],
        ["config", "remove"],
        ["config", "set"],
        ["config", "get"],
        ["config", "unset"],
    ],
    ids=" ".join,
)
def test_arguments_show_no_type(cli, command):
    # Typer labels an argument by its annotation, such as <list[str]>, which
    # says less than its name.
    result = cli.invoke([*command, "--help"], terminal_width=80)
    assert result.exit_code == 0, result.output
    assert not re.search(r"<[A-Za-z][^>]*>", result.stdout)
    # The usage line keeps every name whole.
    usage = result.stdout.split("Usage:", 1)[1].split("\n\n", 1)[0]
    assert not re.search(r"-\s*\n", usage)
