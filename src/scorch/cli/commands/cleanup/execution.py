"""One cleanup run as the command line drives it: what it shows while the
application runs it, how a change is confirmed, and the event loop.

The application fixes the order of the steps (``scorch.application.runs``);
this module gives it the progress lines, the plan, and the typed
confirmation, and runs it in an event loop whose shutdown cannot lose the
outcomes it recorded.
"""

from collections.abc import Coroutine
from contextlib import AbstractContextManager, nullcontext
from functools import partial
from time import monotonic

from scorch.application.runs import (
    ChangeObserver,
    Discovery,
    PreparedRun,
    RunCallbacks,
    RunState,
)
from scorch.cleanup import FilePlan, MessagePlan, ReactionPlan
from scorch.cli import console as consoles
from scorch.cli.codes import CliError
from scorch.cli.commands.cleanup.request import CleanupOptions
from scorch.cli.console import read_confirmation, run_terminable
from scorch.cli.failures import trace_if_unexpected
from scorch.cli.invocation import CliOptions
from scorch.cli.parsers import Duration
from scorch.cli.progress import (
    ChangeDisplay,
    LiveNotes,
    discovery_label,
    discovery_shown,
)
from scorch.cli.render.plan import confirmation_prompt, render_plan
from scorch.cli.reports import CleanupReport, PlanContext
from scorch.cli.subjects import CleanupSubject


def _typed(duration: Duration | None) -> str | None:
    """A rolling limit as typed, which the report keeps beside its instant."""
    return None if duration is None else duration.text


def paging(invocation: CliOptions, options: CleanupOptions) -> bool:
    """Whether a long plan's tables may wait at the pause before the pager.

    Never with ``--no-confirm``: a run that asks nothing waits for nothing,
    so its tables print straight through.
    """
    return invocation.paging and not options.skip_confirmation


class CommandRun[PlanT: (MessagePlan, FilePlan, ReactionPlan)]:
    """One cleanup command's run: its subject, its options, and how it is
    shown, which the application's callbacks reach.

    An ordinary class: it holds the prepared run, whose provider context is
    a live resource.
    """

    def __init__(
        self,
        subject: CleanupSubject[PlanT],
        prepared: PreparedRun,
        *,
        options: CleanupOptions,
        invocation: CliOptions,
    ) -> None:
        self.subject = subject
        self.prepared = prepared
        self.options = options
        self._machine = invocation.output_format == "json"
        self._paging = paging(invocation, options)

    def report(self, discovery: Discovery[PlanT]) -> CleanupReport:
        """The report of the plan ``discovery`` found."""
        return self.subject.report(
            discovery.plan, self._context(discovery), verbose=self.options.verbose
        )

    def _context(self, discovery: Discovery[PlanT]) -> PlanContext:
        """What the run adds to its discovered plan in its report."""
        options = self.options
        scope = self.prepared.discovery
        return PlanContext(
            subject=self.subject.name,
            mode=options.mode,
            workspace=self.prepared.selection.workspace,
            # A run without inclusions, of orphaned files, is not scoped by
            # channels.
            include=scope.include or None,
            exclude=scope.exclude if scope.include and scope.exclude else None,
            sent=self.prepared.sent,
            reference_kinds=discovery.reference_kinds,
            newer_than=_typed(options.dates.newer_than),
            older_than=_typed(options.dates.older_than),
            cap=options.cap,
            participants=discovery.participants,
            selected_by=discovery.selected_by,
        )

    def callbacks(self) -> RunCallbacks[PlanT]:
        """What the run shows, and how its change is confirmed."""
        console = None if self._machine else consoles.error_console
        return RunCallbacks[PlanT](
            showing_discovery=partial(
                discovery_shown,
                partial(discovery_label, self.subject),
                console,
                waiting="Resolving channels",
            ),
            on_note=LiveNotes(console),
            authorize=self._authorize,
            showing_changes=self._showing_changes,
            on_teardown_failure=trace_if_unexpected,
        )

    def _authorize(self, discovery: Discovery[PlanT]) -> bool:
        """Refuse an oversized plan, show it, and confirm, all before any change."""
        planned = monotonic()
        options = self.options
        subject = self.subject
        report = self.report(discovery)
        console = consoles.error_console
        if options.cap is not None and report.eligible > options.cap:
            # Refuse before any prompt or mutation; the cap is a blast-radius guard.
            raise CliError(
                f"The plan has {report.eligible:,} {subject.capped}, more "
                f"than {subject.cap_flag} {options.cap:,}; no changes were made.",
                code="plan_too_large",
            )
        if not self._machine:
            # Ctrl-C or the end of input at the pause before the pager, or
            # Ctrl-C in the pager, raises KeyboardInterrupt here, which
            # cancels the run before any change.
            render_plan(report, console, verbose=options.verbose, paging=self._paging)
        if not options.skip_confirmation:
            # require_confirmable has made sure a terminal can answer. Only the
            # exact word confirms; anything else, or Ctrl-C, cancels.
            console.print()
            words = subject.words(options.own.messages.action)
            prompt = confirmation_prompt(
                report,
                words.confirmation(report.configuration),
                planned_seconds_ago=monotonic() - planned,
            )
            if read_confirmation(prompt) != words.confirm:
                console.print()
                return False
        if not self._machine:
            console.print()
        return True

    def _showing_changes(
        self, size: int
    ) -> AbstractContextManager[ChangeObserver | None]:
        """The progress line apply is watched by, in a table only."""
        if self._machine:
            return nullcontext(None)
        return ChangeDisplay(
            size,
            subject=self.subject,
            words=self.subject.words(self.options.own.messages.action),
            console=consoles.error_console,
            verbose=self.options.verbose,
        )


def run_captured(operation: Coroutine[object, object, None], state: RunState) -> None:
    """Run the command body; a captured result survives runner finalization.

    The runner finalizes the loop after the body returns. A second Ctrl-C often
    arrives while the loop waits: it escapes here, and the runner's shutdown
    cancels the run, which the engine records as interrupted. That is not a
    teardown failure. Anything else arriving here with outcomes recorded is.
    """
    try:
        run_terminable(operation)
    # Uncertain-outcome boundary, as in the application's run_cleanup.
    except BaseException as error:
        if isinstance(error, SystemExit) or state.result is None:
            raise
        if not state.interrupted or isinstance(error, Exception):
            trace_if_unexpected(error)
            state.mark_teardown_failed()
