"""Everything a cleanup command does after checking its own options."""

import sys
from contextlib import suppress
from time import perf_counter

import typer

from scorch.cleanup import FilePlan, MessagePlan, ReactionPlan
from scorch.cli import console as consoles
from scorch.cli.codes import EXIT_STATUS
from scorch.cli.commands.cleanup.execution import RunState, run_captured, run_cleanup
from scorch.cli.commands.cleanup.prepare import prepare
from scorch.cli.commands.cleanup.request import (
    CleanupOptions,
    require_confirmable,
    time_bounds,
)
from scorch.cli.failures import Activity, guarded
from scorch.cli.invocation import CliOptions
from scorch.cli.output import emit
from scorch.cli.render.cleanup import render_change_command, unprinted
from scorch.cli.reports import CleanupReport
from scorch.cli.subjects import CleanupSubject


def _print(
    report: CleanupReport, invocation: CliOptions, options: CleanupOptions
) -> None:
    """Print the report, and in a table a preview's change command; when the
    stream fails, put its counts on standard error.

    The outcomes are known exactly, so a full disk or a closed pipe must not
    turn them into "unknown". A failure on standard error too leaves the exit
    status to say it.
    """
    try:
        emit(report, invocation.output_format, verbose=options.verbose)
        if invocation.output_format == "table" and options.change_command:
            render_change_command(report, options.change_command, consoles.console)
    except OSError:
        with suppress(OSError):
            sys.stderr.write(f"{unprinted(report)}\n")
            sys.stderr.flush()
        raise typer.Exit(EXIT_STATUS["output_failed"]) from None


def run_cleanup_command[PlanT: (MessagePlan, FilePlan, ReactionPlan)](
    invocation: CliOptions, subject: CleanupSubject[PlanT], options: CleanupOptions
) -> None:
    """Check the dates and confirmation, sign in, run, and print the report.

    Both checks come before any credential work. Exits 1 when the run stopped,
    was interrupted, failed to close its connection, or recorded a failure.
    """
    started = perf_counter()
    words = subject.words(options.own.action)
    activity = Activity(label=subject.label, cancelled_message=words.cancelled_message)
    bounds = guarded(
        invocation, activity, lambda: time_bounds(invocation, options.dates)
    )
    require_confirmable(invocation, subject, options)
    prepared = guarded(
        invocation,
        activity,
        lambda: prepare(invocation, subject, options, bounds=bounds),
    )
    # Created before the event loop, so outcomes recorded before a teardown
    # failure still reach the report.
    state = RunState()

    def changed_noun() -> str | None:
        return words.changed_noun if state.applying else None

    report = guarded(
        invocation,
        activity,
        lambda: run_captured(run_cleanup(subject, prepared, state), state),
        changed_noun=changed_noun,
    )
    report = report.model_copy(
        update={"duration_seconds": round(perf_counter() - started, 3)}
    )
    # Printing is inside the boundary too: a report that cannot be shown
    # still ends as a coded error, never a traceback.
    guarded(
        invocation,
        activity,
        lambda: _print(report, invocation, options),
        changed_noun=changed_noun,
    )
    if report.stopped or report.interrupted or report.error is not None:
        raise typer.Exit(1)
    if report.result is not None and report.result.failed:
        raise typer.Exit(1)
