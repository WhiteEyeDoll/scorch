"""Everything a cleanup command does after checking its own options."""

from time import perf_counter

import typer

from scorch.cleanup import FilePlan, MessagePlan, ReactionPlan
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
from scorch.cli.subjects import CleanupSubject


def run_cleanup_command[PlanT: (MessagePlan, FilePlan, ReactionPlan)](
    invocation: CliOptions, subject: CleanupSubject[PlanT], options: CleanupOptions
) -> None:
    """Check the dates and confirmation, sign in, run, and print the report.

    Both checks come before any credential work. Exits 1 when the run stopped,
    was interrupted, failed to close its connection, or recorded a failure.
    """
    started = perf_counter()
    words = subject.words(options.action)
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
        lambda: emit(report, invocation.output_format, verbose=options.verbose),
        changed_noun=changed_noun,
    )
    if report.stopped or report.interrupted or report.error is not None:
        raise typer.Exit(1)
    if report.result is not None and report.result.failed:
        raise typer.Exit(1)
