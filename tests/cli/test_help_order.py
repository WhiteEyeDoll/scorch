"""The cleanup subcommands list their options in one shared order.

Help shows options in declaration order, so the order is part of the
interface: what to cover, when, what the plan does, the safeguards, then
output.
"""

import pytest

from tests.support.cli_harness import command_parameters

_DATES = ["--before", "--after", "--older-than", "--all-dates"]
_SCOPE = ["--include", "--exclude"]
_SAFEGUARDS = ["--preview", "--max-{}", "--no-confirm", "--verbose"]
_ORDER = {
    ("messages", "delete"): [*_SCOPE, *_DATES, "--redact-on-failure", *_SAFEGUARDS],
    ("messages", "redact"): [*_SCOPE, *_DATES, "--delete-on-failure", *_SAFEGUARDS],
    ("files", "delete"): [
        *_SCOPE,
        "--orphaned",
        *_DATES,
        "--everywhere",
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
