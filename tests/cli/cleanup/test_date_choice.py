"""Every cleanup run names its dates: a limit, or --all-dates.

An unattended run that takes its limit from a variable must not cover every
date when the variable goes missing, so no date limit is never the default,
and the explicit choice has no variable of its own.
"""

import pytest

from tests.support.cli_cleanup import CommandSubject, every_command
from tests.support.cli_harness import json_output

# The ways a run can leave its dates unnamed: a preview, an unattended change,
# and a variable that looks like the choice but is none.
UNNAMED = {
    "preview": (("CHANGE", "--preview"), {}),
    "unattended-change": (("CHANGE", "--no-confirm"), {}),
    "lookalike-variable": (("CHANGE", "--preview"), {"SCORCH_ALL_DATES": "1"}),
}


@pytest.mark.parametrize(("flags", "env"), UNNAMED.values(), ids=UNNAMED)
@every_command
def test_a_run_without_dates_is_refused_before_sign_in(
    *, workspace_cli, served, provider, command: CommandSubject, flags, env
):
    command.stock_keys(provider, "K1")
    given = [command.change if flag == "CHANGE" else flag for flag in flags]
    result = workspace_cli.run(
        command.name, *given, output_format="json", env=env, all_dates=False
    )
    assert result.exit_code == 2, result.output
    error = json_output(result)["error"]
    assert error["code"] == "invalid_dates"
    assert "--all-dates" in error["message"]
    assert not served.calls
    assert provider.changes == []


@pytest.mark.parametrize(
    "limit",
    [
        ("--older-than", "30d"),
        ("--newer-than", "30d"),
        ("--before", "2030-01-01"),
        ("--after", "2020-01-01"),
    ],
    ids=lambda limit: limit[0],
)
@every_command
def test_all_dates_cannot_be_combined_with_a_limit(
    *, workspace_cli, served, command: CommandSubject, limit
):
    result = workspace_cli.run(
        command.name,
        command.change,
        "--preview",
        "--all-dates",
        *limit,
        output_format="json",
    )
    assert result.exit_code == 2, result.output
    assert json_output(result)["error"]["code"] == "invalid_dates"
    assert not served.calls


@every_command
def test_all_dates_runs_without_limits(
    *, workspace_cli, served, command: CommandSubject
):
    result = workspace_cli.run(
        command.name, command.change, "--preview", "--all-dates", output_format="json"
    )
    assert result.exit_code == 0, result.output
    data = json_output(result)
    assert "start" not in data
    assert "end" not in data
