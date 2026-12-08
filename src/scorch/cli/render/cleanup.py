"""A cleanup command's final output: the plan of a preview, or a run's result."""

import shlex
from collections import Counter
from collections.abc import Sequence

from rich.console import Console
from rich.padding import Padding
from rich.table import Table
from rich.text import Text

from scorch.cleanup import CleanupResult
from scorch.cleanup.models import AnyFailure
from scorch.cli.console import escape_controls
from scorch.cli.render.items import FailureRow, failure_row
from scorch.cli.render.plan import render_plan
from scorch.cli.render.widgets import outcome_text, print_table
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


def _failure_breakdown(result: CleanupResult) -> Table | None:
    """Why items failed: one row per reason, most frequent first.

    A reason is the provider's own words for its refusal, followed by the
    code; a failure without words shows its code alone.
    """
    reasons = Counter((failure.code, failure.reason) for failure in result.failures)
    if not reasons:
        return None
    breakdown = Table.grid(padding=(0, 1))
    breakdown.add_column(justify="right", style=f"bold {palette().error}")
    breakdown.add_column(style=palette().body, overflow="fold")
    for (code, reason), count in sorted(
        reasons.items(), key=lambda entry: (-entry[1], entry[0][0])
    ):
        if reason:
            text = Text(f"{reason} ").append(f"({code})", style=palette().muted)
        else:
            text = Text().append(code, style=palette().error)
        breakdown.add_row(f"{count:,}", text)
    return breakdown


def unprinted(report: CleanupReport) -> str:
    """One plain line for a report that could not be printed: the outcomes,
    exact as recorded, or that nothing changed."""
    result = report.result
    lead = "The report could not be printed (output_failed)."
    if result is None:
        return f"{lead} Nothing was changed."
    subject = subject_named(report.subject)
    outcomes = outcome_text(
        result,
        subject.words(report.action),
        deleted_label=subject.done_label,
        final=True,
    ).plain
    return f"{lead} {outcomes} · {result.unattempted:,} not attempted"


def _render_result(
    report: CleanupReport, result: CleanupResult, console: Console
) -> None:
    subject = subject_named(report.subject)
    colours = palette()
    console.print()
    words = subject.words(report.action)
    console.print(
        outcome_text(result, words, deleted_label=subject.done_label, final=True)
    )
    totals = Text(
        f"Processed {result.processed:,} of {result.eligible:,} eligible",
        style=colours.muted,
    )
    if result.unattempted:
        totals.append(f" · {result.unattempted:,} not attempted", style=colours.warning)
    console.print(totals)
    breakdown = _failure_breakdown(result)
    if breakdown is not None:
        console.print(Text("Why they failed:", style=colours.label))
        console.print(Padding(breakdown, (0, 0, 0, 2)))


def _warnings(report: CleanupReport, result: CleanupResult) -> list[str]:
    """What the result cannot vouch for, in the action's own words."""
    subject = subject_named(report.subject)
    words = subject.words(report.action)
    warnings: list[str] = []
    uncertain = sum(failure.uncertain for failure in result.failures)
    if uncertain:
        # An interrupted or unanswered request is counted as failed, but the
        # remote item may already have been changed.
        warnings.append(
            f"{uncertain:,} failed "
            f"{word(uncertain, 'request has', 'requests have')} an unknown "
            f"outcome: the {word(uncertain, subject.singular, subject.plural)}"
            f" may already have been {words.may_have_been}. Preview again before "
            "retrying."
        )
    if report.stopped:
        warnings.append(
            f"Remaining {subject.plural} were not attempted. A failed or "
            f"interrupted request may already have {words.may_have} a "
            f"{subject.singular}; there is no rollback."
        )
    if report.error is not None:
        # Closing the connection failed after the outcomes were recorded.
        warnings.append(report.error.message)
    return warnings


def _duration(report: CleanupReport, console: Console) -> None:
    if report.duration_seconds is not None:
        console.print(
            Text(
                f"Time taken: {report.duration_seconds:.2f} seconds",
                style=palette().muted,
            )
        )


def render_change_command(
    report: CleanupReport, command: Sequence[str], console: Console
) -> None:
    """After a preview with something to change, the command that changes it."""
    if report.mode != "preview" or not report.eligible or report.error is not None:
        return
    console.print(
        Text("To make this change, run it without --preview:", style=palette().muted)
    )
    # On a line of its own and never wrapped, so it can be copied whole.
    console.print(
        Text(escape_controls(shlex.join(command)), style=palette().emphasis),
        soft_wrap=True,
    )


def _heading(report: CleanupReport, result: CleanupResult) -> Text:
    colours = palette()
    if report.interrupted:
        return Text("⚠ Cleanup interrupted (known partial counts)", style=colours.error)
    if report.stopped:
        return Text(
            "⚠ Cleanup stopped early (known partial counts)", style=colours.error
        )
    if result.failed:
        return Text("✗ Cleanup result", style=colours.error)
    return Text("✓ Cleanup result", style=colours.success)


def _render_plan_only(
    report: CleanupReport, console: Console, *, verbose: bool
) -> None:
    """A preview, or a change that found nothing to change."""
    render_plan(report, console, verbose=verbose)
    if report.mode == "apply" and not report.eligible:
        plural = subject_named(report.subject).plural
        console.print()
        console.print(
            Text(f"Nothing to change: no {plural} qualify.", style=palette().preview)
        )
    if report.duration_seconds is not None:
        console.print()
    _duration(report, console)


def render_cleanup(report: CleanupReport, console: Console, *, verbose: bool) -> None:
    """A preview's plan, or a run's result; ``verbose`` adds items and failures.

    A result's warnings come after its counts, and the time taken after them.
    """
    result = report.result
    if result is None:
        _render_plan_only(report, console, verbose=verbose)
        return
    console.print()
    console.rule(_heading(report, result), style=palette().border, align="left")
    _render_result(report, result, console)
    for warning in _warnings(report, result):
        console.print(Text(warning, style=palette().warning))
    _duration(report, console)
    if verbose and result.failures:
        console.print()
        print_table(console, _failure_rows(result.failures))
