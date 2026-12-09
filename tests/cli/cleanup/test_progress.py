"""The progress line of a run: live on a terminal, absent elsewhere, never a result.

The progress display itself is tested in tests/cli/test_progress.py; these
tests run the commands and read what a terminal on standard error showed.
"""

import asyncio

import pytest
from rich.console import Console

from scorch.errors import ProviderError
from scorch.providers.models import DeleteOutcome
from tests.support.cli_cleanup import (
    CleanupProvider,
    CommandSubject,
    ReportingProvider,
    every_command,
    merge_workspace_settings,
    workspace_provider,
)
from tests.support.cli_harness import TtyStream, json_output, use_consoles
from tests.support.items import ME
from tests.support.providers import Item
from tests.support.secrets import (
    TOKEN,
    assert_private,
)

# What each subject's verbose plan and progress line show of an item.
SHOWN = {
    "messages": "BODY_{}_ONLY",
    "files": "NAME_{}_ONLY",
    "reactions": "TEXT_{}_ONLY",
}


def _stock_private(provider, command: CommandSubject) -> list[Item]:
    """Two items whose private content is unique to each."""
    items = []
    for index, key in enumerate(("K1", "K2"), 1):
        item = command.item(key)
        content = SHOWN[command.name].format(index)
        field = "name" if command.name == "files" else "text"
        items.append(item.model_copy(update={field: content}))
    command.stock(provider, items)
    return items


def _change(command: CommandSubject, *, verbose: bool) -> list[str]:
    return command.line(*(["--verbose"] * verbose), apply=True)


@pytest.fixture
def dumb_errors(workspace_cli, monkeypatch: pytest.MonkeyPatch) -> TtyStream:
    """Standard error as a terminal that cannot move its cursor."""
    monkeypatch.setenv("TERM", "dumb")
    stream = TtyStream()
    use_consoles(
        monkeypatch,
        errors=Console(file=stream, force_terminal=True, color_system=None, width=240),
    )
    return stream


@every_command
@pytest.mark.parametrize("verbose", [False, True])
@pytest.mark.parametrize("terminal", ["redirected", "dumb"])
def test_without_a_capable_terminal_there_is_no_progress_line(
    *,
    workspace_cli,
    served,
    provider,
    request,
    command: CommandSubject,
    verbose,
    terminal,
):
    errors = request.getfixturevalue("dumb_errors") if terminal == "dumb" else None
    _stock_private(provider, command)
    result = workspace_cli.run(*_change(command, verbose=verbose))
    assert result.exit_code == 0, result.output
    shown = errors.getvalue() if errors is not None else result.stderr
    assert "Cleaning up" not in shown
    assert "2/2" not in shown
    assert "✓ Finished" not in shown
    # Item content is in the verbose plan only, never on a progress line.
    for index in (1, 2):
        assert shown.count(SHOWN[command.name].format(index)) == int(verbose)
        assert SHOWN[command.name].format(index) not in result.stdout
    assert result.stdout.count("✓ Finished") == 1
    assert result.stdout.count(f"{command.done_label} 2") == 1
    assert result.stdout.count("· of 2 eligible") == 1
    assert len(provider.changes) == 2
    assert_private(result, verbose=verbose)


def _noting_change(terminal: TtyStream, screens: list[str]):
    async def change() -> DeleteOutcome:
        screens.append(terminal.screen())
        return "deleted"

    return change


@every_command
@pytest.mark.parametrize("verbose", [False, True])
def test_a_terminal_shows_the_line_while_changing_and_the_result_once(
    *, workspace_cli, served, provider, tty_errors, command: CommandSubject, verbose
):
    screens: list[str] = []
    for item in _stock_private(provider, command):
        provider.replies[command.change_of(item)] = _noting_change(tty_errors, screens)
    result = workspace_cli.run(*_change(command, verbose=verbose))
    assert result.exit_code == 0, result.output
    first, second = screens
    assert "▶ Cleaning up" in first
    assert "0/2" in first
    assert "1/2" in second
    # The item in flight, shown only with --verbose.
    assert (SHOWN[command.name].format(2) in second) == verbose
    assert "Finished" not in result.stderr
    assert "\x1b[2K" in tty_errors.getvalue()  # The line is erased at the end.
    assert "Cleaning up" not in result.stdout
    assert result.stdout.count("✓ Finished") == 1
    assert result.stdout.count(f"{command.done_label} 2") == 1
    assert_private(result, verbose=verbose)


STOPS = {
    "stopped": (ProviderError("request_failed", outcome="uncertain"), "Stopped"),
    "cancelled": (asyncio.CancelledError(), "Cancelled"),
}


def _stock_three(provider, command: CommandSubject, scenario: str) -> list[Item]:
    """Three items; in a stop scenario the second change ends the run."""
    items = command.stock_keys(provider, "K1", "K2", "K3")
    if scenario in STOPS:
        provider.replies[command.change_of(items[1])] = STOPS[scenario][0]
    return items


@every_command
@pytest.mark.parametrize("scenario", ["complete", "stopped", "cancelled"])
def test_the_line_follows_every_event_to_the_end_of_the_run(
    *, workspace_cli, served, provider, tty_errors, command: CommandSubject, scenario
):
    _stock_three(provider, command, scenario)
    result = workspace_cli.run(command.name, command.change, "--no-confirm")
    assert result.exit_code == int(scenario != "complete"), result.output
    attempted = 3 if scenario == "complete" else 2
    status = STOPS[scenario][1] if scenario in STOPS else "Complete"
    # The last frame drawn before the line was erased shows the final event.
    final = [frame for frame in tty_errors.frames() if "Cleaning up" in frame][-1]
    assert f"{attempted}/3" in final
    assert status in final
    heading = {
        "complete": "✓ Finished",
        "stopped": "⚠ Stopped before finishing",
        "cancelled": "⚠ Interrupted before finishing",
    }[scenario]
    assert result.stdout.count(heading) == 1
    assert served.opened == served.closed == 1
    assert_private(result)


@every_command
@pytest.mark.parametrize("scenario", ["complete", "stopped", "cancelled"])
def test_a_json_run_reports_the_events_without_a_line(
    *, workspace_cli, served, provider, tty_errors, command: CommandSubject, scenario
):
    items = _stock_three(provider, command, scenario)
    result = workspace_cli.run(
        command.name, command.change, "--no-confirm", output_format="json"
    )
    assert result.exit_code == int(scenario != "complete"), result.output
    data = json_output(result)
    assert tty_errors.getvalue() == ""
    stopped = scenario in STOPS
    assert bool(data.get("stopped")) == stopped
    assert len(provider.changes) == (2 if stopped else 3)
    if stopped:
        # The report names the item in flight when the run stopped.
        (failure,) = data["result"]["failures"]
        assert command.key(items[1]) in failure.values()
    assert_private(result)


@pytest.fixture
def reading() -> ReportingProvider:
    return workspace_provider(ReportingProvider)


def _drawn(terminal: TtyStream) -> str:
    return "\n".join(terminal.frames())


@pytest.mark.parametrize("provider", ["reading"], indirect=True)
def test_a_terminal_says_each_stage_the_scope_and_the_channel_being_read(
    *, workspace_cli, served, provider, tty_errors
):
    # A recorded account is checked before anything is read.
    merge_workspace_settings(
        credentials={"token": TOKEN},
        account={"user_id": ME.user_id, "workspace_id": ME.workspace_id},
    )
    result = workspace_cli.run("messages", "delete", "--no-confirm")
    assert result.exit_code == 0, result.output
    drawn = _drawn(tty_errors)
    for said in (
        "▶ Signing in…",
        "▶ Checking the account…",
        "▶ Resolving channels…",
        "▶ 1 channel (2 excluded) · reading…",
        "0 of 1 channels · general",
        "▶ Cleaning up",
    ):
        assert said in drawn
    # Every line is erased: the screen ends with the result's own output.
    assert "▶" not in tty_errors.screen()
    assert_private(result)


@pytest.fixture
def provider(request) -> CleanupProvider:
    """The suite's provider, or the one a test names by its fixture."""
    if hasattr(request, "param"):
        return request.getfixturevalue(request.param)
    return workspace_provider()


@every_command
def test_an_interrupted_run_says_it_is_stopping_until_it_has_ended(
    *, workspace_cli, served, provider, tty_errors, command: CommandSubject
):
    _stock_three(provider, command, "cancelled")
    result = workspace_cli.run(command.name, command.change, "--no-confirm")
    assert result.exit_code == 1, result.output
    assert "▶ Stopping; the outcomes so far are kept…" in _drawn(tty_errors)
    assert "▶" not in tty_errors.screen()
    assert result.stdout.count("⚠ Interrupted before finishing") == 1


@pytest.mark.parametrize(
    ("flags", "output_format", "shown"),
    [
        (["--verbose"], "table", True),
        ([], "table", False),
        (["--verbose"], "json", False),
    ],
    ids=["verbose", "lean", "json"],
)
def test_a_verbose_table_run_ends_with_the_time_each_phase_took(
    *, workspace_cli, served, provider, flags, output_format, shown
):
    result = workspace_cli.run(
        "messages",
        "delete",
        "--no-confirm",
        *flags,
        output_format=output_format,
        terminal_width=120,
    )
    assert result.exit_code == 0, result.output
    phases = [line for line in result.stderr.splitlines() if "Time by phase" in line]
    if not shown:
        assert phases == []
        return
    (line,) = phases
    assert [part.rsplit(" ", 2)[0] for part in line.split(": ", 1)[1].split(" · ")] == [
        "signing in",
        "finding",
        "waiting for you",
        "changing",
    ]


class _Clock:
    """A ``monotonic`` that jumps four minutes at each reading after the first."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        now = self.now
        self.now += 240.0
        return now


@pytest.mark.parametrize("late", [False, True], ids=["prompt-at-once", "prompt-late"])
def test_a_prompt_long_after_the_plan_says_how_old_the_plan_is(
    *, terminal, workspace_cli, served, provider, monkeypatch, late
):
    terminal.stdin = terminal.stdout = True
    if late:
        monkeypatch.setattr("scorch.cli.commands.cleanup.execution.monotonic", _Clock())
    result = workspace_cli.run("messages", "delete", input="DELETE\n")
    assert result.exit_code == 0, result.output
    assert ("Planned" in result.stderr) == late
    if late:
        assert "Planned 4 min ago; nothing has been found again. Type DELETE" in (
            result.stderr
        )
    assert len(provider.changes) == 2
