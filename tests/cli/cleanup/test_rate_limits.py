"""Rate-limit waits reach the progress line of a human run, and nothing else."""

import pytest

from scorch.providers.events import (
    RateLimitWait,
    notify_rate_limit,
    observe_rate_limits,
)
from scorch.providers.models import DeleteOutcome
from tests.support.cli_cleanup import (
    CommandSubject,
    every_command,
)
from tests.support.cli_harness import TtyStream, json_output
from tests.support.secrets import (
    assert_private,
)


def _waiting_change(terminal: TtyStream, screens: list[str]):
    """A change that waits on a rate limit, noting the screen while it waits."""

    async def change() -> DeleteOutcome:
        notify_rate_limit(RateLimitWait(seconds=3))
        screens.append(terminal.screen())
        notify_rate_limit(RateLimitWait())
        screens.append(terminal.screen())
        return "deleted"

    return change


def _run_observed(workspace_cli, command: CommandSubject, output_format: str):
    """Run the change inside a caller's own rate-limit observer."""
    inherited: list[RateLimitWait] = []
    with observe_rate_limits(inherited.append):
        result = workspace_cli.run(
            command.name,
            command.change_flag,
            "--no-confirm",
            output_format=output_format,
        )
        notify_rate_limit(RateLimitWait(seconds=7))
    # The run's waits went to its own observer; the caller's is back afterwards.
    assert inherited == [RateLimitWait(seconds=7)]
    return result


@every_command
def test_a_wait_shows_on_the_progress_line_without_counting_as_progress(
    *, workspace_cli, served, provider, tty_errors, command: CommandSubject
):
    first, _ = command.stock_keys(provider, "K1", "K2")
    screens: list[str] = []
    provider.replies[command.change_of(first)] = _waiting_change(tty_errors, screens)
    result = _run_observed(workspace_cli, command, "table")
    assert result.exit_code == 0, result.output
    waiting, resumed = screens
    assert "Too many requests · waiting 3s" in waiting
    # Waiting is not progress: nothing had been processed yet.
    assert "0/2" in waiting
    assert "Too many requests" not in resumed
    assert result.stdout.count(f"{command.done_label} 2") == 1
    assert "Too many requests" not in result.stdout
    assert_private(result)


@every_command
def test_a_json_run_shows_no_wait(
    *, workspace_cli, served, provider, tty_errors, command: CommandSubject
):
    first, _ = command.stock_keys(provider, "K1", "K2")
    screens: list[str] = []
    provider.replies[command.change_of(first)] = _waiting_change(tty_errors, screens)
    result = _run_observed(workspace_cli, command, "json")
    assert result.exit_code == 0, result.output
    assert json_output(result)["result"]["deleted"] == 2
    assert tty_errors.getvalue() == ""
    assert_private(result)


@pytest.mark.usefixtures("served")
@every_command
def test_waits_with_a_redirected_terminal_print_nothing(
    workspace_cli, provider, command: CommandSubject
):
    first, _ = command.stock_keys(provider, "K1", "K2")
    provider.replies[command.change_of(first)] = _waiting_change(TtyStream(), [])
    result = _run_observed(workspace_cli, command, "table")
    assert result.exit_code == 0, result.output
    assert "Too many requests" not in result.output
    assert result.stdout.count(f"{command.done_label} 2") == 1
