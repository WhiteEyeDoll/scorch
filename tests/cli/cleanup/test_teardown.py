"""Known outcomes survive provider, progress-line, and event-loop teardown failures.

Once apply has recorded outcomes, a failure while closing the provider
context, the progress line, or the event loop is reported as
``connection_close_failed`` on the result, never instead of it, and a run
that reached every item still did not stop early; a second
Ctrl-C after an interrupted apply is the same interruption. Before apply, no
result is invented: the failure is reported as itself.
"""

import asyncio
import os
import signal
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Literal

import pytest

from scorch.cli.commands.cleanup import execution
from scorch.cli.failures import CONNECTION_CLOSE_FAILED, DISPLAY_CLOSE_FAILED
from scorch.cli.failures import Failure as CliFailure
from scorch.cli.progress import ChangeDisplay
from scorch.cli.subjects import subject_named
from scorch.errors import ChatError, ProviderError
from scorch.providers.models import DeleteOutcome, Identity
from tests.support.cli_cleanup import (
    CleanupProvider,
    CommandSubject,
    Item,
    Served,
    apply_change,
    assert_unexpected_error,
    changed,
    every_command,
    observer_failed,
)
from tests.support.cli_harness import assert_error, json_output
from tests.support.providers import cancel_in_flight
from tests.support.reports import failure_reasons, unwrapped
from tests.support.secrets import (
    COOKIE,
    MESSAGE_TEXT,
    TOKEN,
    assert_private,
)

type Failure = Literal[
    "cancelled", "task_cancelled", "pending_cancel", "sigint", "keyboard", "chat", "raw"
]
# How a run ends before teardown: every item changed, a stop on the first
# item, or a cancellation while the first item's request was in flight.
type Execution = Literal["complete", "stopped", "cancelled"]

CLOSE_ERROR = CONNECTION_CLOSE_FAILED.model_dump(mode="json")


def fail(failure: Failure) -> None:
    match failure:
        case "cancelled":
            raise asyncio.CancelledError
        case "keyboard":
            raise KeyboardInterrupt
        case "chat":
            raise ChatError("Safe session failure.")
        case "raw":
            raise RuntimeError(f"{TOKEN} {COOKIE} {MESSAGE_TEXT}")


async def fail_async(failure: Failure) -> None:
    """Fail as ``failure`` does inside a coroutine, as a context exit may."""
    if failure in {"task_cancelled", "pending_cancel"}:
        task = asyncio.current_task()
        assert task is not None
        task.cancel()
        if failure == "task_cancelled":
            await asyncio.sleep(0)
    elif failure == "sigint":
        signal.raise_signal(signal.SIGINT)
    fail(failure)


def _failing(failure: Failure) -> Callable[[], Awaitable[None]]:
    async def on_exit() -> None:
        await fail_async(failure)

    return on_exit


@pytest.fixture
def items(
    served: Served, provider: CleanupProvider, command: CommandSubject
) -> list[Item]:
    """Three eligible items of the command's subject in general."""
    return command.stock_keys(provider, "K1", "K2", "K3")


def _end(
    execution: Execution, provider: CleanupProvider, command: CommandSubject, item: Item
) -> None:
    """Make the run end as ``execution`` says, at ``item``."""
    if execution == "stopped":
        provider.replies[command.change_of(item)] = ProviderError("original_failure")
    elif execution == "cancelled":
        provider.replies[command.change_of(item)] = cancel_in_flight


def _expected(execution: Execution) -> dict[str, object]:
    """The result of three items when the first one stops or cancels the run."""
    if execution == "complete":
        return {"deleted": 3, "failed": 0, "failures": 0}
    return {"deleted": 0, "failed": 1, "failures": 1}


def _close_note(result, error: CliFailure = CONNECTION_CLOSE_FAILED) -> bool:
    return error.message in unwrapped(result.stdout)


# Provider-context teardown.


@every_command
@pytest.mark.parametrize("output_format", ["table", "json"])
@pytest.mark.parametrize("discovery_failed", [False, True])
def test_a_preview_teardown_failure_is_sanitized_without_inventing_results(
    *,
    workspace_cli,
    served: Served,
    provider: CleanupProvider,
    items,
    command: CommandSubject,
    output_format: str,
    discovery_failed: bool,
):
    served.on_exit = _failing("raw")
    if discovery_failed:
        provider.listing_error = ProviderError("discovery_failed")
    result = workspace_cli.run(*command.line(), output_format=output_format)
    assert result.exit_code == 1, result.output
    assert served.opened == served.closed == 1
    assert_unexpected_error(
        result, output_format, command=command, error_type="RuntimeError"
    )


@every_command
@pytest.mark.parametrize("failure", ["cancelled", "task_cancelled", "keyboard"])
def test_a_cancelled_preview_teardown_is_a_cancellation(
    *, workspace_cli, served: Served, items, command: CommandSubject, failure: Failure
):
    served.on_exit = _failing(failure)
    result = workspace_cli.run(*command.line(), output_format="json")
    assert result.exit_code == 1, result.output
    assert json_output(result)["error"] == {
        "code": "cancelled",
        "message": subject_named(command.name).words(None).cancelled_message,
    }
    assert served.opened == served.closed == 1


@every_command
def test_a_refused_confirmation_with_a_failed_teardown_changes_nothing(
    *,
    terminal,
    workspace_cli,
    served: Served,
    provider: CleanupProvider,
    items,
    command: CommandSubject,
):
    terminal.stdin = True
    served.on_exit = _failing("raw")
    result = workspace_cli.run(command.name, command.change, input="")
    assert result.exit_code == 1, result.output
    assert result.stdout == ""
    # The refusal is the outcome; the teardown failure after it changes nothing.
    assert subject_named(command.name).words(None).cancelled_message in result.stderr
    assert "unexpected error" not in result.stderr
    assert "may already have completed" not in result.stderr
    assert provider.changes == []
    assert served.opened == served.closed == 1
    assert_private(result)


@every_command
@pytest.mark.parametrize(
    "failure",
    ["cancelled", "task_cancelled", "pending_cancel", "keyboard", "chat", "raw"],
)
@pytest.mark.parametrize("execution", ["complete", "stopped", "cancelled"])
def test_a_provider_teardown_failure_keeps_every_known_outcome(
    *,
    workspace_cli,
    served: Served,
    provider: CleanupProvider,
    items,
    command: CommandSubject,
    failure: Failure,
    execution: Execution,
):
    served.on_exit = _failing(failure)
    _end(execution, provider, command, items[0])
    result = apply_change(workspace_cli, command, output_format="json")
    assert result.exit_code == 1, result.output
    report = json_output(result)
    assert report["mode"] == "apply"
    # Stopped only when items were left unattempted, not by the teardown.
    assert report.get("stopped", False) == (execution != "complete")
    assert report["error"] == CLOSE_ERROR
    expected = _expected(execution)
    assert report["result"]["eligible"] == 3
    assert report["result"]["deleted"] == expected["deleted"]
    assert report["result"]["failed"] == expected["failed"]
    assert len(report["result"]["failures"]) == expected["failures"]
    assert report.get("interrupted", False) == (execution == "cancelled")
    assert "duration_seconds" in report
    assert len(provider.changes) == (3 if execution == "complete" else 1)
    assert served.opened == served.closed == 1
    assert_private(result)


@every_command
@pytest.mark.parametrize("execution", ["complete", "stopped"])
def test_a_provider_teardown_failure_is_shown_with_the_result(
    *,
    workspace_cli,
    served: Served,
    provider: CleanupProvider,
    items,
    command: CommandSubject,
    execution: Execution,
):
    served.on_exit = _failing("raw")
    _end(execution, provider, command, items[0])
    result = apply_change(workspace_cli, command)
    assert result.exit_code == 1, result.output
    title = "⚠ Stopped before finishing" if execution == "stopped" else "✓ Finished"
    assert result.stdout.count(title) == 1
    deleted = _expected(execution)["deleted"]
    # A count of zero is left out.
    assert (f"{command.done_label} {deleted}" in result.stdout) == bool(deleted)
    assert ("Not attempted 2" in result.stdout) == (execution == "stopped")
    assert _close_note(result)
    # The run reports the failure on its result; it does not fail as a whole.
    assert "failed:" not in result.stderr
    assert "unexpected error" not in result.output
    assert_private(result)


@every_command
def test_an_empty_change_with_a_failed_teardown_fails_like_a_preview(
    workspace_cli, served: Served, provider: CleanupProvider, command: CommandSubject
):
    # Nothing qualifies, so nothing is applied and no outcome is recorded.
    command.stock_keys(provider)
    served.on_exit = _failing("raw")
    result = apply_change(workspace_cli, command, output_format="json")
    assert result.exit_code == 1, result.output
    assert_error(result, "json", code="unexpected_error")
    assert provider.changes == []
    assert_private(result)


# The event loop's own finalization, after the command's body returned.


# How the event loop's shutdown fails: an interrupt, Ctrl-C's or a stop's,
# or a defect.
type ShutdownFailure = Literal["sigint", "sigterm", "sighup", "raw"]
_SIGNALS = {
    "sigint": signal.SIGINT,
    "sigterm": signal.SIGTERM,
    "sighup": signal.SIGHUP,
}


class _Runner:
    """Fails the event loop's executor shutdown, after the run, as told.

    ``shutdowns`` records the changes made and the contexts closed by then.
    """

    def __init__(
        self,
        served: Served,
        provider: CleanupProvider,
        failure: ShutdownFailure,
    ) -> None:
        self.shutdowns: list[tuple[int, int]] = []
        runner = self

        class Executor(ThreadPoolExecutor):
            def shutdown(self, wait: bool = True, *, cancel_futures: bool = False):
                super().shutdown(wait=wait, cancel_futures=cancel_futures)
                if wait:
                    runner.shutdowns.append((len(provider.changes), served.closed))
                    if failure == "raw":
                        fail("raw")
                    else:
                        # asyncio.run has restored the default SIGINT handler,
                        # which a stop is handed to as well.
                        sent = _SIGNALS[failure]
                        # Unhandled, a stop would end the test run.
                        assert signal.getsignal(sent) != signal.SIG_DFL
                        os.kill(os.getpid(), sent)

        async def on_exit() -> None:
            # The loop shuts down its default executor as it finalizes.
            loop = asyncio.get_running_loop()
            loop.set_default_executor(Executor(max_workers=1))
            await loop.run_in_executor(None, lambda: None)

        served.on_exit = on_exit


@every_command
@pytest.mark.parametrize("failure", ["sigint", "sigterm", "sighup", "raw"])
@pytest.mark.parametrize("execution", ["complete", "stopped", "cancelled"])
def test_runner_finalization_keeps_every_known_outcome(
    *,
    workspace_cli,
    served: Served,
    provider: CleanupProvider,
    items,
    command: CommandSubject,
    failure: ShutdownFailure,
    execution: Execution,
):
    runner = _Runner(served, provider, failure)
    _end(execution, provider, command, items[0])
    result = apply_change(workspace_cli, command, output_format="json")
    attempted = 3 if execution == "complete" else 1
    assert runner.shutdowns == [(attempted, 1)]
    assert result.exit_code == 1, result.output
    report = json_output(result)
    # A second Ctrl-C or stop after an interrupted apply is the same
    # interruption, not a teardown failure: the report keeps "interrupted"
    # and adds no error.
    same_interruption = execution == "cancelled" and failure != "raw"
    assert report.get("error") == (None if same_interruption else CLOSE_ERROR)
    assert report.get("stopped", False) == (execution != "complete")
    assert report.get("interrupted", False) == (execution == "cancelled")
    assert report["result"]["deleted"] == _expected(execution)["deleted"]
    assert served.opened == served.closed == 1
    assert_private(result)


@every_command
@pytest.mark.parametrize("output_format", ["table", "json"])
def test_a_clean_runner_finalization_adds_nothing(
    *,
    workspace_cli,
    served: Served,
    provider: CleanupProvider,
    items,
    command: CommandSubject,
    output_format: str,
):
    result = apply_change(workspace_cli, command, output_format=output_format)
    assert result.exit_code == 0, result.output
    if output_format == "json":
        report = json_output(result)
        assert "stopped" not in report
        assert "error" not in report
    else:
        assert result.stdout.count("✓ Finished") == 1
        assert not _close_note(result)
    assert len(provider.changes) == 3


@every_command
def test_a_runner_finalization_failure_is_shown_with_the_result(
    workspace_cli,
    served: Served,
    provider: CleanupProvider,
    items,
    command: CommandSubject,
):
    _Runner(served, provider, "raw")
    result = apply_change(workspace_cli, command)
    assert result.exit_code == 1, result.output
    # Every item was reached: the normal result, and the teardown's warning.
    assert result.stdout.count("✓ Finished") == 1
    assert f"{command.done_label} 3" in result.stdout
    assert _close_note(result)
    assert_private(result)


def _identity_fails_on(call: int, failure: Failure) -> Callable[[], None]:
    """An identity check that fails on its ``call``-th use (1: discovery)."""
    calls = 0

    def check() -> None:
        nonlocal calls
        calls += 1
        if calls == call:
            fail(failure)

    return check


@every_command
@pytest.mark.parametrize("failure", ["sigint", "raw"])
@pytest.mark.parametrize("phase", ["preview", "discovery", "verification"])
def test_runner_finalization_before_apply_invents_no_result(
    *,
    workspace_cli,
    served: Served,
    provider: CleanupProvider,
    items,
    command: CommandSubject,
    failure: ShutdownFailure,
    phase: str,
):
    runner = _Runner(served, provider, failure)
    if phase == "discovery":
        provider.listing_error = ProviderError("discovery_failed")
    elif phase == "verification":
        # The engine checks the account again right before its first change.
        provider.on_identity = _identity_fails_on(2, "cancelled")
    result = workspace_cli.run(
        *command.line(apply=phase != "preview"), output_format="json"
    )
    assert result.exit_code == 1, result.output
    assert runner.shutdowns == [(0, 1)]
    assert served.opened == served.closed == 1
    report = json_output(result)
    assert set(report) == {"version", "error"}
    assert report["error"]["code"] != "connection_close_failed"
    assert "may already have completed" not in report["error"]["message"]
    assert provider.changes == []
    assert_private(result)


# The progress line, closed before the provider context.


class _ProgressClose:
    """Makes closing the progress line fail as ``failure``; counts the closes."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, failure: Failure) -> None:
        self.closed = 0
        record = self

        class Progress(ChangeDisplay):
            def __exit__(self, exc_type, exc_value, traceback) -> None:
                super().__exit__(exc_type, exc_value, traceback)
                record.closed += 1
                fail(failure)

        # Closing the progress line has no failure of its own that a test can
        # cause; the run's module is given a line whose close fails.
        monkeypatch.setattr(execution, "ChangeDisplay", Progress)


@every_command
@pytest.mark.parametrize("failure", ["cancelled", "keyboard", "chat", "raw"])
@pytest.mark.parametrize("provider_failure", [None, "raw", "task_cancelled"])
def test_a_progress_teardown_failure_keeps_results_before_the_provider_closes(
    *,
    workspace_cli,
    served: Served,
    provider: CleanupProvider,
    items,
    command: CommandSubject,
    monkeypatch: pytest.MonkeyPatch,
    failure: Failure,
    provider_failure: Failure | None,
):
    progress = _ProgressClose(monkeypatch, failure)
    if provider_failure is not None:
        served.on_exit = _failing(provider_failure)
    result = apply_change(workspace_cli, command)
    assert result.exit_code == 1, result.output
    assert served.opened == served.closed == progress.closed == 1
    assert len(provider.changes) == 3
    assert result.stdout.count("✓ Finished") == 1
    assert f"{command.done_label} 3" in result.stdout
    # The display's failure is an output failure; a failure closing the
    # connection is still told as that.
    assert _close_note(
        result,
        DISPLAY_CLOSE_FAILED if provider_failure is None else CONNECTION_CLOSE_FAILED,
    )
    assert_private(result)


@every_command
def test_a_stopped_run_keeps_its_failures_through_a_progress_teardown_failure(
    *,
    workspace_cli,
    served: Served,
    provider: CleanupProvider,
    items,
    command: CommandSubject,
    monkeypatch: pytest.MonkeyPatch,
):
    _ProgressClose(monkeypatch, "raw")
    _end("stopped", provider, command, items[0])
    result = apply_change(workspace_cli, command)
    assert result.exit_code == 1, result.output
    assert "Failed 1" in result.stdout
    assert failure_reasons(result.stdout) == ["1 original_failure"]
    assert _close_note(result, DISPLAY_CLOSE_FAILED)
    assert_private(result)


@every_command
@pytest.mark.parametrize("failure", ["raw", "task_cancelled"])
def test_a_stop_without_failures_survives_a_teardown_failure(
    *,
    workspace_cli,
    served: Served,
    provider: CleanupProvider,
    items,
    command: CommandSubject,
    failure: Failure,
):
    served.on_exit = _failing(failure)
    provider.replies[command.change_of(items[1])] = observer_failed
    result = apply_change(workspace_cli, command)
    assert result.exit_code == 1, result.output
    assert served.opened == served.closed == 1
    assert f"{command.done_label} 1" in result.stdout
    assert "Failed" not in result.stdout
    assert "Not attempted 2" in result.stdout
    assert _close_note(result)
    assert_private(result)


# Cancellation before and during apply.


@every_command
@pytest.mark.parametrize("phase", ["discovery", "verification"])
@pytest.mark.parametrize("failure", ["cancelled", "keyboard"])
def test_a_cancellation_before_any_change_says_nothing_changed(
    *,
    workspace_cli,
    served: Served,
    provider: CleanupProvider,
    items,
    command: CommandSubject,
    phase: str,
    failure: Failure,
):
    provider.on_identity = _identity_fails_on(1 if phase == "discovery" else 2, failure)
    result = apply_change(workspace_cli, command, output_format="json")
    assert result.exit_code == 1, result.output
    assert json_output(result) == {
        "version": 1,
        "error": {
            "code": "cancelled",
            "message": subject_named(command.name).words(None).cancelled_message,
        },
    }
    assert provider.changes == []
    assert served.opened == served.closed == 1
    assert_private(result)


# Ctrl-C, and what a service manager's stop or a closed terminal sends.
INTERRUPTING = pytest.mark.parametrize(
    "sent",
    [signal.SIGINT, signal.SIGTERM, signal.SIGHUP],
    ids=lambda sent: signal.Signals(sent).name,
)


async def _send(sent: signal.Signals) -> None:
    """Send a real signal and wait as a request would, so the cancellation its
    handler asks for arrives here. asyncio runs a SIGTERM or SIGHUP handler
    on the loop's next iteration, so this waits a few."""
    # Unhandled, a stop would end the test run.
    assert signal.getsignal(sent) not in (signal.SIG_DFL, signal.SIG_IGN)
    signal.raise_signal(sent)
    for _ in range(3):
        await asyncio.sleep(0)


def _signalling(sent: signal.Signals) -> Callable[[], Awaitable[DeleteOutcome]]:
    async def send() -> DeleteOutcome:
        await _send(sent)
        return "deleted"

    return send


@INTERRUPTING
@every_command
@pytest.mark.parametrize("output_format", ["table", "json"])
def test_an_interrupting_signal_during_apply_keeps_the_known_outcomes(
    *,
    workspace_cli,
    served: Served,
    provider: CleanupProvider,
    items,
    command: CommandSubject,
    output_format: str,
    sent: signal.Signals,
):
    provider.replies[command.change_of(items[1])] = _signalling(sent)
    result = apply_change(workspace_cli, command, output_format=output_format)
    # The run's handlers are gone once it ends.
    assert signal.getsignal(sent) == (
        signal.default_int_handler if sent == signal.SIGINT else signal.SIG_DFL
    )
    assert result.exit_code == 1, result.output
    assert served.opened == served.closed == 1
    assert changed(provider) == [command.key(item) for item in items[:2]]
    assert "connection_close_failed" not in result.output
    if output_format == "json":
        report = json_output(result)
        assert report["stopped"] is True
        assert report["interrupted"] is True
        assert "error" not in report
        failure = report["result"]["failures"][0]
        assert (failure["code"], failure["uncertain"]) == ("interrupted", True)
    else:
        assert result.stdout.count("⚠ Interrupted before finishing") == 1
        assert not _close_note(result)
    assert_private(result)


@INTERRUPTING
@every_command
def test_an_interrupting_signal_before_apply_cancels_without_a_change(
    *,
    workspace_cli,
    served: Served,
    provider: CleanupProvider,
    items,
    command: CommandSubject,
    sent: signal.Signals,
    monkeypatch,
):
    del items
    signed_in = provider.get_identity

    async def signalled() -> Identity:
        # Discovery's identity read.
        await _send(sent)
        return await signed_in()

    monkeypatch.setattr(provider, "get_identity", signalled)
    result = apply_change(workspace_cli, command, output_format="json")
    assert result.exit_code == 1, result.output
    assert json_output(result)["error"]["code"] == "cancelled"
    assert provider.changes == []
    assert served.opened == served.closed == 1
