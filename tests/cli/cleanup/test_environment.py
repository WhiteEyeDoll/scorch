"""SCORCH_* variables set the root options and run limits, never the actions.

A timer can keep where and how to run in its environment. Whether a run
changes anything stays on the command line: no variable can turn a preview
into a change or skip the DELETE confirmation.
"""

import pytest
import typer

from scorch.cli.main import app
from tests.support.cli_cleanup import (
    CommandSubject,
    every_command,
)
from tests.support.cli_harness import CliHarness, command_parameters, json_output
from tests.support.secrets import (
    TOKEN,
    assert_private,
)

# The options that choose or confirm a change; the subcommand itself, such
# as delete, is never read from the environment either.
_ACTIONS = {
    "--preview",
    "--redact-on-failure",
    "--delete-on-failure",
    "--no-confirm",
}
_SUBCOMMANDS = [
    ("messages", "delete"),
    ("messages", "redact"),
    ("files", "delete"),
    ("reactions", "remove"),
    ("pin",),
]


def test_root_variables_select_the_workspace_and_the_output(
    workspace_cli, served, monkeypatch
):
    # The workspace_cli fixture adds --output-format table; this harness leaves the
    # format to the variable.
    plain = CliHarness(monkeypatch, default_output_format=None)
    result = plain.invoke(
        ["messages", "delete", "--preview"],
        env={"SCORCH_WORKSPACE": "work", "SCORCH_OUTPUT_FORMAT": "json"},
    )
    assert result.exit_code == 0, result.output
    assert json_output(result)["mode"] == "preview"
    assert [call.credentials["token"] for call in served.calls] == [TOKEN]


def test_a_flag_overrides_its_variable(workspace_cli, served):
    result = workspace_cli.run(
        "messages",
        "delete",
        "--preview",
        output_format="json",
        env={"SCORCH_WORKSPACE": "missing-alias"},
    )
    assert result.exit_code == 0, result.output
    assert [call.credentials["token"] for call in served.calls] == [TOKEN]


@every_command
def test_run_limit_variables_apply_like_their_flags(
    workspace_cli, served, command: CommandSubject
):
    result = workspace_cli.run(
        *command.line(apply=True),
        output_format="json",
        env={"SCORCH_BEFORE": "2030-01-01", command.cap_envvar: "7"},
    )
    assert result.exit_code == 0, result.output
    data = json_output(result)
    assert data["end"] == "2030-01-01T00:00:00+00:00"
    assert data["cap"] == 7


@pytest.mark.parametrize(
    "variable",
    [
        "SCORCH_DELETE",
        "SCORCH_REDACT",
        "SCORCH_PREVIEW",
        "SCORCH_REMOVE",
        "SCORCH_REDACT_ON_FAILURE",
        "SCORCH_DELETE_ON_FAILURE",
        "SCORCH_NO_CONFIRM",
        "SCORCH_YES",
    ],
)
@every_command
def test_no_variable_turns_a_preview_into_a_change(
    *, workspace_cli, served, provider, command: CommandSubject, variable
):
    command.stock_keys(provider, "K1")
    result = workspace_cli.run(
        command.name,
        command.change,
        "--preview",
        output_format="json",
        env={variable: "1"},
    )
    assert result.exit_code == 0, result.output
    assert json_output(result)["mode"] == "preview"
    assert provider.changes == []


@pytest.mark.parametrize("command", _SUBCOMMANDS, ids=" ".join)
def test_action_and_confirmation_flags_read_no_variable(command):
    for parameter in command_parameters(*command):
        if set(parameter.opts) & _ACTIONS:
            assert not parameter.envvar, parameter.opts
    group = typer.main.get_command(app)
    assert group.context_settings.get("auto_envvar_prefix") is None


@pytest.mark.parametrize(
    ("variable", "flag"),
    [
        ("SCORCH_TIMEOUT", "--timeout"),
        ("SCORCH_THEME", "--theme"),
        ("SCORCH_OLDER_THAN", "--older-than"),
        ("SCORCH_NEWER_THAN", "--newer-than"),
        ("SCORCH_MAX_MESSAGES", "--max-messages"),
        # A flag Click itself reads as a boolean.
        ("SCORCH_VERBOSE", "--verbose"),
    ],
)
def test_an_invalid_variable_is_refused_by_name_without_echoing_its_value(
    workspace_cli, served, variable, flag
):
    result = workspace_cli.run(
        "messages",
        "delete",
        "--no-confirm",
        output_format="json",
        env={variable: TOKEN},
    )
    assert result.exit_code == 2, result.output
    error = json_output(result)["error"]
    assert error["code"] == "usage_error"
    assert error["message"].startswith(f"{flag} from {variable} ")
    assert_private(result)
    assert not served.calls


def test_an_invalid_flag_is_not_blamed_on_its_variable(workspace_cli, served):
    result = workspace_cli.run(
        "--timeout",
        "0",
        "messages",
        "delete",
        "--preview",
        output_format="json",
        env={"SCORCH_TIMEOUT": "5"},
    )
    assert result.exit_code == 2, result.output
    assert json_output(result)["error"]["message"].startswith("--timeout must be")


@pytest.mark.parametrize(
    "variable",
    [
        "SCORCH_BEFORE",
        "SCORCH_AFTER",
        "SCORCH_OLDER_THAN",
        "SCORCH_NEWER_THAN",
        "cap",
        "SCORCH_VERBOSE",
        "SCORCH_CONFIG_DIR",
        "SCORCH_WORKSPACE",
        "SCORCH_TIMEOUT",
        "SCORCH_OUTPUT_FORMAT",
    ],
)
@every_command
def test_an_empty_variable_is_refused_before_sign_in(
    *, workspace_cli, served, provider, command: CommandSubject, variable
):
    # SCORCH_OLDER_THAN="$RETENTION" with RETENTION unset must not run unlimited.
    command.stock_keys(provider, "K1")
    name = command.cap_envvar if variable == "cap" else variable
    result = workspace_cli.run(
        command.name,
        command.change,
        "--no-confirm",
        output_format="json",
        env={name: ""},
    )
    assert result.exit_code == 2, result.output
    error = json_output(result)["error"]
    assert error["code"] == "usage_error"
    assert name in error["message"]
    assert not served.calls
    assert provider.changes == []


@pytest.mark.parametrize(
    ("args", "variables"),
    [
        (
            ("messages", "delete", "--preview"),
            ("SCORCH_MAX_FILES", "SCORCH_MAX_REACTIONS"),
        ),
        (("reactions", "remove", "--preview"), ("SCORCH_MAX_MESSAGES",)),
        (
            ("config", "list"),
            ("SCORCH_OLDER_THAN", "SCORCH_MAX_MESSAGES", "SCORCH_VERBOSE"),
        ),
        (("providers",), ("SCORCH_BEFORE", "SCORCH_AFTER")),
    ],
    ids=["other-caps", "messages-cap", "config-list", "providers"],
)
def test_an_empty_variable_of_an_option_the_command_does_not_take_is_ignored(
    *, workspace_cli, served, args, variables
):
    # As a variable with a value is: only the invoked command reads it.
    result = workspace_cli.run(
        *args, output_format="json", env=dict.fromkeys(variables, "")
    )
    assert result.exit_code == 0, result.output
