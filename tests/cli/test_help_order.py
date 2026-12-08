"""The cleanup commands list their options in one shared order.

Help shows options in declaration order, so the order is part of the
interface: what to cover, when, the action, the safeguards, then output.
"""

import pytest

from tests.support.cli_harness import command_parameters

_ORDER = {
    "messages": [
        "--include",
        "--exclude",
        "--before",
        "--after",
        "--older-than",
        "--all-dates",
        "--delete",
        "--redact",
        "--redact-on-failure",
        "--delete-on-failure",
        "--max-messages",
        "--no-confirm",
        "--verbose",
    ],
    "files": [
        "--include",
        "--exclude",
        "--orphaned",
        "--with-orphaned",
        "--before",
        "--after",
        "--older-than",
        "--all-dates",
        "--delete",
        "--everywhere",
        "--max-files",
        "--no-confirm",
        "--verbose",
    ],
    "reactions": [
        "--include",
        "--exclude",
        "--scan",
        "--before",
        "--after",
        "--older-than",
        "--all-dates",
        "--remove",
        "--max-reactions",
        "--no-confirm",
        "--verbose",
    ],
}


@pytest.mark.parametrize("command", sorted(_ORDER))
def test_cleanup_options_follow_the_shared_order(command):
    options = [
        parameter.opts[0]
        for parameter in command_parameters(command)
        if parameter.opts[0].startswith("--") and parameter.opts[0] != "--help"
    ]
    assert options == _ORDER[command]


@pytest.mark.parametrize("command", sorted(_ORDER))
def test_values_name_what_to_type(command):
    metavars = {
        parameter.opts[0]: parameter.metavar
        for parameter in command_parameters(command)
    }
    assert metavars["--include"] == metavars["--exclude"] == "REFERENCE"
    assert metavars[f"--max-{command}"] == "COUNT"
