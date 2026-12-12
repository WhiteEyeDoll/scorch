"""Everything a cleanup command does after checking its own options."""

import asyncio
import sys
from contextlib import suppress
from time import perf_counter

import typer
from rich.text import Text

from scorch.application.config import ConfigError
from scorch.application.runs import (
    InclusionsRequiredError,
    PreparedRun,
    RunRequest,
    RunState,
    prepare_run,
    run_cleanup,
)
from scorch.cleanup import FilePlan, MessagePlan, ReactionPlan, TimeBounds
from scorch.cli import console as consoles
from scorch.cli.codes import EXIT_STATUS, ErrorCode
from scorch.cli.commands.cleanup.execution import CommandRun, paging, run_captured
from scorch.cli.commands.cleanup.request import (
    CleanupOptions,
    require_confirmable,
    time_bounds,
)
from scorch.cli.failures import (
    CANCELLATIONS,
    CONNECTION_CLOSE_FAILED,
    DISPLAY_CLOSE_FAILED,
    Activity,
    guarded,
    trace_if_unexpected,
)
from scorch.cli.invocation import CliOptions
from scorch.cli.output import emit
from scorch.cli.progress import RunStages
from scorch.cli.render.cleanup import render_change_command, unprinted
from scorch.cli.reports import CleanupReport, with_result
from scorch.cli.subjects import CleanupSubject, Subject
from scorch.cli.theme import palette


def _prepared(
    invocation: CliOptions,
    subject: Subject,
    options: CleanupOptions,
    *,
    bounds: TimeBounds,
) -> PreparedRun:
    """Select the workspace, assemble the scope, and sign in, in an event
    loop of its own; a run without inclusions is told how to name some."""
    request = RunRequest(
        mode=options.mode,
        channels=options.channels,
        bounds=bounds,
        own=options.own,
        labels=invocation.output_format != "json",
    )
    try:
        return asyncio.run(
            prepare_run(
                invocation.config_dir,
                invocation.workspace,
                request,
                timeout=invocation.request_timeout(),
            )
        )
    except InclusionsRequiredError as error:
        raise ConfigError(f"{error.refusal}{subject.scope_hint}.") from None


def _run[PlanT: (MessagePlan, FilePlan, ReactionPlan)](
    run: CommandRun[PlanT], state: RunState[PlanT], invocation: CliOptions
) -> CleanupReport:
    """Run the cleanup and return its report: the plan, any outcomes, and a
    failure closing the connection, or else the display, after them."""
    if invocation.output_format != "json":
        consoles.error_console.print(
            Text(run.subject.discovering, style=palette().muted)
        )
    run_captured(
        run_cleanup(run.subject.run, run.prepared, state, front=run.callbacks()),
        state,
    )
    report = run.report(state.discovered())
    if state.result is not None:
        report = with_result(report, state.result, interrupted=state.interrupted)
    if state.teardown_failed:
        report = report.model_copy(update={"error": CONNECTION_CLOSE_FAILED})
    elif state.display_failed:
        report = report.model_copy(update={"error": DISPLAY_CLOSE_FAILED})
    return report


def _print(
    report: CleanupReport, invocation: CliOptions, options: CleanupOptions
) -> None:
    """Print the report, and in a table a preview's change command; when
    printing fails, put its counts on standard error.

    The outcomes are known exactly, so a failure while printing them, such as
    a full disk, a closed pipe, an interrupt, or a defect, must not turn them
    into "unknown". A failure on standard error too leaves the exit status to
    say it. A report without outcomes leaves anything but a failed stream to
    the command's error boundary.
    """
    try:
        emit(
            report,
            invocation.output_format,
            verbose=options.verbose,
            paging=paging(invocation, options),
        )
        if invocation.output_format == "table" and options.change_command:
            render_change_command(report, options.change_command, consoles.console)
    # Output boundary: the recorded outcomes outlive any failure to print them.
    except BaseException as error:
        if isinstance(error, SystemExit) or (
            report.result is None and not isinstance(error, OSError)
        ):
            raise
        if not isinstance(error, OSError):
            trace_if_unexpected(error)
        code: ErrorCode = (
            "cancelled" if isinstance(error, CANCELLATIONS) else "output_failed"
        )
        with suppress(OSError):
            sys.stderr.write(f"{unprinted(report, code)}\n")
            sys.stderr.flush()
        raise typer.Exit(EXIT_STATUS[code]) from None


def run_cleanup_command[PlanT: (MessagePlan, FilePlan, ReactionPlan)](
    invocation: CliOptions, subject: CleanupSubject[PlanT], options: CleanupOptions
) -> None:
    """Check the dates and confirmation, sign in, run, and print the report.

    Both checks come before any credential work. Exits 1 when the run stopped,
    was interrupted, failed to close its connection, or recorded a failure.
    """
    started = perf_counter()
    words = subject.words(options.own.messages.action)
    activity = Activity(label=subject.label, cancelled_message=words.cancelled_message)
    bounds = guarded(
        invocation, activity, lambda: time_bounds(invocation, options.dates)
    )
    require_confirmable(invocation, subject, options)
    table = invocation.output_format == "table"
    # Created before the event loop, so outcomes recorded before a teardown
    # failure still reach the report.
    state = RunState[PlanT]()

    def changed_noun() -> str | None:
        return words.changed_noun if state.applying else None

    stages = RunStages(consoles.error_console if table else None)
    with stages.following():
        prepared = guarded(
            invocation,
            activity,
            lambda: _prepared(invocation, subject, options, bounds=bounds),
        )
        run = CommandRun(subject, prepared, options=options, invocation=invocation)
        report = guarded(
            invocation,
            activity,
            lambda: _run(run, state, invocation),
            changed_noun=changed_noun,
        )
    report = report.model_copy(
        update={"duration_seconds": round(perf_counter() - started, 3)}
    )
    # Printing is inside the boundary too: a report that cannot be shown
    # still ends as a coded error, never a traceback. Its outcomes, if any,
    # are recorded, so the failure never says they are unknown.
    guarded(invocation, activity, lambda: _print(report, invocation, options))
    if table and options.verbose:
        consoles.error_console.print(
            Text(f"Time by phase: {stages.phases()}", style=palette().muted)
        )
    if report.stopped or report.interrupted or report.error is not None:
        raise typer.Exit(1)
    if report.result is not None and report.result.failed:
        raise typer.Exit(1)
