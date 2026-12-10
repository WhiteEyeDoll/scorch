"""A cleanup command's final output: the plan of a preview, or a run's result."""

from collections import Counter
from collections.abc import Sequence

from rich.console import Console
from rich.padding import Padding
from rich.table import Table
from rich.text import Text

from scorch.cleanup import CleanupResult
from scorch.cleanup.models import AnyFailure
from scorch.cli.codes import ErrorCode
from scorch.cli.render.items import FailureRow, failure_row
from scorch.cli.render.plan import render_plan
from scorch.cli.render.widgets import (
    cell_text,
    outcome_text,
    print_command,
    print_panel,
    print_table,
)
from scorch.cli.reports import CleanupReport
from scorch.cli.subjects import subject_named
from scorch.cli.theme import palette
from scorch.cli.wording import word


def _failure_rows(failures: Sequence[AnyFailure]) -> list[FailureRow]:
    """The item's IDs, then what went wrong; every row has the same columns.

    The reason column appears when any failure has a reason, and the outcome
    column when some request may have changed its item; rows without one
    leave the cell empty.
    """
    any_reason = any(failure.reason for failure in failures)
    any_uncertain = any(failure.uncertain for failure in failures)
    return [
        failure_row(
            failure,
            reason=(failure.reason or "") if any_reason else None,
            outcome=("unknown" if failure.uncertain else "failed")
            if any_uncertain
            else None,
        )
        for failure in failures
    ]


def _reason_text(code: str, reason: str | None) -> Text:
    """A failure's reason: the provider's own words for its refusal followed
    by the code, or the code alone."""
    if not reason:
        return Text().append(code, style=palette().error)
    return cell_text(f"{reason} ").append(f"({code})", style=palette().muted)


def _reasons(result: CleanupResult) -> Counter[tuple[str, str | None]]:
    return Counter((failure.code, failure.reason) for failure in result.failures)


def _explained(result: CleanupResult) -> tuple[str, str | None] | None:
    """The one reason every failure shares when each has an unknown outcome:
    the warning names it, so no breakdown repeats it."""
    reasons = _reasons(result)
    if len(reasons) != 1 or not all(failure.uncertain for failure in result.failures):
        return None
    return next(iter(reasons))


def _failure_breakdown(result: CleanupResult) -> Table:
    """Why items failed: one row per reason, most frequent first."""
    breakdown = Table.grid(padding=(0, 1))
    breakdown.add_column(justify="right", style=f"bold {palette().error}")
    breakdown.add_column(style=palette().body, overflow="fold")
    for (code, reason), count in sorted(
        _reasons(result).items(), key=lambda entry: (-entry[1], entry[0][0])
    ):
        breakdown.add_row(f"{count:,}", _reason_text(code, reason))
    return breakdown


def _counts_text(report: CleanupReport, result: CleanupResult) -> Text:
    """Each outcome that happened, the items not attempted, and of how many."""
    subject = subject_named(report.subject)
    colours = palette()
    text = outcome_text(
        result,
        subject.words(report.action),
        deleted_label=subject.done_label,
        final=True,
    )
    tail = Text()
    if result.unattempted:
        tail.append("Not attempted ").append(
            f"{result.unattempted:,}", style=f"bold {colours.warning}"
        )
        tail.append(" · ", style=colours.muted)
    tail.append(f"of {result.eligible:,} eligible", style=colours.muted)
    if text:
        text.append(" · ", style=colours.muted)
    return text.append_text(tail)


def unprinted(report: CleanupReport, code: ErrorCode) -> str:
    """One plain line for a report that could not be printed, or whose
    printing was cancelled, under ``code``: the outcomes, exact as recorded,
    or that nothing changed."""
    result = report.result
    lead = (
        "Printing the report was cancelled"
        if code == "cancelled"
        else "The report could not be printed"
    )
    if result is None:
        return f"{lead} ({code}). Nothing was changed."
    line = (
        f"{lead} ({code}); the outcomes were recorded: "
        f"{_counts_text(report, result).plain}"
    )
    unknown = _unknown_outcomes(result)
    return line if unknown is None else f"{line}; {unknown}."


def _unknown_outcomes(result: CleanupResult) -> str | None:
    """How many failed requests may have changed their item, if any did."""
    uncertain = sum(failure.uncertain for failure in result.failures)
    if not uncertain:
        return None
    return (
        f"{uncertain:,} failed "
        f"{word(uncertain, 'request has', 'requests have')} an unknown outcome"
    )


def _warning(report: CleanupReport, result: CleanupResult) -> Text | None:
    """What the result cannot vouch for, each thing said once: the requests
    with an unknown outcome, that nothing was rolled back, what to do next,
    and a connection that failed to close."""
    subject = subject_named(report.subject)
    words = subject.words(report.action)
    text = Text(style=palette().warning)
    uncertain = sum(failure.uncertain for failure in result.failures)
    unknown = _unknown_outcomes(result)
    if unknown is not None:
        # An interrupted or unanswered request is counted as failed, but the
        # remote item may already have been changed.
        text.append(unknown)
        explained = _explained(result)
        if explained is not None:
            text.append(" (").append_text(_reason_text(*explained)).append(")")
        text.append(
            f": the {word(uncertain, subject.singular, subject.plural)} may "
            f"already have been {words.may_have_been}. "
        )
    unfinished = report.stopped or report.interrupted
    if unfinished:
        text.append("Nothing was rolled back. ")
    if uncertain or unfinished:
        text.append("Preview again before retrying. ")
    if report.error is not None:
        # Closing the connection, or the display, failed after the outcomes
        # were recorded.
        text.append(report.error.message)
    text.rstrip()
    return text or None


def _duration_text(report: CleanupReport) -> str | None:
    if report.duration_seconds is None:
        return None
    return f"Time taken: {report.duration_seconds:.2f} seconds"


def render_change_command(
    report: CleanupReport, command: Sequence[str], console: Console
) -> None:
    """After a preview with something to change, the command that changes it."""
    if report.mode != "preview" or not report.eligible or report.error is not None:
        return
    console.print(
        Text("To make this change, run it without --preview:", style=palette().muted)
    )
    print_command(console, command)


def _title(report: CleanupReport, result: CleanupResult) -> Text:
    """The result panel's title: only how the run ended, since the plan
    above it already carries the wordmark."""
    colours = palette()
    if report.interrupted:
        return Text("⚠ Interrupted before finishing", style=f"bold {colours.error}")
    if report.stopped:
        return Text("⚠ Stopped before finishing", style=f"bold {colours.error}")
    if result.failed:
        return Text("✗ Finished with failures", style=f"bold {colours.error}")
    return Text("✓ Finished", style=f"bold {colours.success}")


def _render_result(
    report: CleanupReport, result: CleanupResult, console: Console
) -> None:
    """The result panel: the counts, the warning, and why items failed unless
    the warning already says; the time taken in its bottom edge."""
    details = Table.grid()
    details.add_column(overflow="fold")
    details.add_row(_counts_text(report, result))
    warning = _warning(report, result)
    if warning is not None:
        details.add_row("")
        details.add_row(warning)
    if result.failures and _explained(result) is None:
        details.add_row("")
        details.add_row(Text("Why they failed:", style=palette().label))
        details.add_row(Padding(_failure_breakdown(result), (0, 0, 0, 2)))
    print_panel(
        console,
        details,
        title=_title(report, result),
        subtitle=_duration_text(report),
        subtitle_style=palette().muted,
    )


def _render_plan_only(
    report: CleanupReport, console: Console, *, verbose: bool, paging: bool
) -> None:
    """A preview, or a change that found nothing to change."""
    render_plan(report, console, verbose=verbose, paging=paging)
    if report.mode == "apply" and not report.eligible:
        plural = subject_named(report.subject).plural
        console.print()
        console.print(
            Text(f"Nothing to change: no {plural} qualify.", style=palette().preview)
        )
    duration = _duration_text(report)
    if duration is not None:
        console.print()
        console.print(Text(duration, style=palette().muted))


def render_cleanup(
    report: CleanupReport, console: Console, *, verbose: bool, paging: bool = False
) -> None:
    """A preview's plan, or a run's result; ``verbose`` adds items and failures.

    With ``paging``, a plan's long tables may be shown in the pager.
    """
    result = report.result
    if result is None:
        _render_plan_only(report, console, verbose=verbose, paging=paging)
        return
    _render_result(report, result, console)
    if verbose and result.failures:
        console.print()
        print_table(console, _failure_rows(result.failures))
