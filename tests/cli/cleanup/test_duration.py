"""Every report states how long its command took.

A stopped run's time is checked with its outcomes, in test_subjects.
"""

import re
from time import perf_counter

import pytest

from tests.support.cli_cleanup import CommandSubject, every_command
from tests.support.cli_harness import json_output


@every_command
@pytest.mark.parametrize("apply", [False, True])
def test_a_json_report_states_the_command_time(
    *, workspace_cli, served, provider, command: CommandSubject, apply
):
    command.stock_keys(provider, "K1", "K2")
    flags = [command.change_flag, "--no-confirm"] if apply else []
    started = perf_counter()
    result = workspace_cli.run(command.name, *flags, output_format="json")
    elapsed = perf_counter() - started
    assert result.exit_code == 0, result.output
    duration = json_output(result)["duration_seconds"]
    # Rounded to milliseconds, and measured inside the invocation.
    assert isinstance(duration, float)
    assert 0 <= duration <= round(elapsed, 3) + 0.001


@every_command
@pytest.mark.parametrize("apply", [False, True])
def test_a_table_report_states_the_command_time_once(
    *, workspace_cli, served, provider, command: CommandSubject, apply
):
    command.stock_keys(provider, "K1", "K2")
    flags = [command.change_flag, "--no-confirm"] if apply else []
    result = workspace_cli.run(command.name, *flags)
    assert result.exit_code == 0, result.output
    times = re.findall(r"Time taken: \d+\.\d\d seconds", result.stdout)
    assert len(times) == 1, result.stdout
