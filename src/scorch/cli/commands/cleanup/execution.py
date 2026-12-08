"""One cleanup run inside the event loop: discover, report, authorize, apply.

The order of steps is fixed here for every subject, and outcomes are kept in
a caller-owned ``RunState`` so that provider teardown and runner finalization
cannot discard what apply already produced.
"""

import asyncio
from collections.abc import Coroutine, Mapping, Sequence
from contextlib import nullcontext
from functools import partial

import typer
from rich.text import Text

from scorch.cleanup import (
    CleanupCancelledError,
    CleanupInterruptedError,
    CleanupProgress,
    CleanupResult,
    CleanupStoppedError,
    FilePlan,
    MessagePlan,
    ReactionPlan,
)
from scorch.cli import console as consoles
from scorch.cli.codes import CliError
from scorch.cli.commands.cleanup.prepare import PreparedRun
from scorch.cli.commands.cleanup.request import RunRequest
from scorch.cli.console import read_confirmation, terminations_cancel
from scorch.cli.failures import (
    CANCELLATIONS,
    CONNECTION_CLOSE_FAILED,
    trace_if_unexpected,
)
from scorch.cli.progress import (
    ChangeDisplay,
    LiveNotes,
    discovery_label,
    discovery_shown,
)
from scorch.cli.render.plan import confirmation_warnings, render_plan
from scorch.cli.reports import (
    CleanupReport,
    PlanContext,
    plan_report,
    readable_labels,
)
from scorch.cli.subjects import CleanupSubject, Subject, with_limitations
from scorch.cli.theme import palette
from scorch.errors import ChatError
from scorch.providers.base import ChatProvider
from scorch.providers.capabilities import ChannelLabeler, LiteralResolver
from scorch.providers.conformance import conforms
from scorch.providers.events import observe_rate_limits
from scorch.providers.models import Channel, OpaqueId

# What apply raises once it has recorded the known outcomes on the error.
_STOPS = (CleanupStoppedError, CleanupCancelledError, CleanupInterruptedError)


class RunState:
    """The caller-owned record of one cleanup run, filled in as it goes.

    The command creates it before entering asyncio and reads it afterwards, so
    the report, and any outcomes already recorded in it, survive provider-context
    teardown and runner finalization. ``applying`` is set once the engine
    starts its first change: a failure that escapes after that without
    recorded outcomes cannot say that nothing changed. It is run state, not
    report content, so no report ever contains it.
    """

    def __init__(self) -> None:
        self.report: CleanupReport | None = None
        self.applying = False

    def recorded(self) -> CleanupReport | None:
        """The report once apply has recorded outcomes in it; None before."""
        if self.report is None or self.report.result is None:
            return None
        return self.report

    def report_of_run(self) -> CleanupReport:
        """The report of a run that returned; a run returns only after discovery."""
        if self.report is None:
            raise RuntimeError("The run returned without a plan report.")
        return self.report

    def record(self, result: CleanupResult, *, interrupted: bool = False) -> None:
        """Record apply's outcomes, and whether it was interrupted.

        The run stopped early exactly when it left items unattempted.
        """
        self.report = self.report_of_run().model_copy(
            update={
                "result": result,
                "stopped": result.unattempted > 0,
                "interrupted": interrupted,
            }
        )

    def mark_teardown_failed(self) -> None:
        """Mark recorded outcomes as followed by a failed or interrupted teardown.

        The outcomes stay as recorded: a run that reached every item did not
        stop early.
        """
        report = self.recorded()
        if report is not None:
            self.report = report.model_copy(update={"error": CONNECTION_CLOSE_FAILED})


def _context(
    subject: Subject,
    request: RunRequest,
    provider: ChatProvider,
    *,
    labels: Mapping[str, str],
) -> PlanContext:
    options = request.options
    discovery = request.discovery
    return PlanContext(
        subject=subject.name,
        mode=options.mode,
        workspace=request.workspace,
        # A run without inclusions, of orphaned files, is not scoped by channels.
        include=discovery.include or None,
        exclude=discovery.exclude if discovery.include and discovery.exclude else None,
        pinned_by=request.pinned_by,
        pinned=request.pinned,
        unpinned=request.unpinned,
        typed=request.typed,
        can_pin=conforms(provider, LiteralResolver),
        older_than=(
            None if options.dates.older_than is None else options.dates.older_than.text
        ),
        cap=options.cap,
        labels=labels,
    )


def _authorize(subject: Subject, request: RunRequest, report: CleanupReport) -> None:
    """Refuse an oversized plan, show it, and confirm, all before any change."""
    options = request.options
    machine = request.output_format == "json"
    console = consoles.error_console
    if options.cap is not None and report.eligible > options.cap:
        # Refuse before any prompt or mutation; the cap is a blast-radius guard.
        raise CliError(
            f"The plan has {report.eligible:,} eligible {subject.plural}, more than "
            f"{subject.cap_flag} {options.cap:,}; no changes were made.",
            code="plan_too_large",
        )
    if not machine:
        render_plan(report, console, verbose=options.verbose)
    if not options.skip_confirmation:
        # require_confirmable has made sure a terminal can answer. Only the
        # exact word confirms; anything else, or Ctrl-C, cancels.
        console.print()
        words = subject.words(options.own.action)
        prompt = with_limitations(
            words.confirmation(report.configuration), confirmation_warnings(report)
        )
        if read_confirmation(prompt) != words.confirm:
            console.print()
            raise typer.Abort
    if not machine:
        console.print()


async def _apply[PlanT: (MessagePlan, FilePlan, ReactionPlan)](
    subject: CleanupSubject[PlanT],
    provider: ChatProvider,
    plan: PlanT,
    *,
    request: RunRequest,
    state: RunState,
) -> None:
    """Apply the plan with the progress line, if any, watching it.

    The outcomes are recorded in ``state`` before the progress line closes, so
    a failure to close it cannot lose them.
    """
    options = request.options
    display = (
        nullcontext(None)
        if request.output_format == "json"
        else ChangeDisplay(
            subject.size(plan),
            subject=subject,
            words=subject.words(options.own.action),
            console=consoles.error_console,
            verbose=options.verbose,
        )
    )
    with (
        display as progress,
        observe_rate_limits(None if progress is None else progress.rate_limited),
    ):

        def observe(event: CleanupProgress) -> None:
            # The engine reports "starting" after its checks, right before its
            # first change.
            state.applying = True
            if progress is not None:
                progress.update(event)

        try:
            result = await subject.apply(provider, plan, observe)
        except _STOPS as error:
            state.record(
                error.result,
                interrupted=isinstance(
                    error, (CleanupCancelledError, CleanupInterruptedError)
                ),
            )
            raise
        state.record(result)


async def _discover_and_apply[PlanT: (MessagePlan, FilePlan, ReactionPlan)](
    subject: CleanupSubject[PlanT], prepared: PreparedRun, state: RunState
) -> None:
    """Fill ``state`` with the plan report, then, when asked, the outcomes."""
    request = prepared.request
    machine = request.output_format == "json"
    console = consoles.error_console
    async with prepared.provider_context as provider:
        if request.options.mode == "apply":
            # A provider that cannot make this change is refused before
            # discovery and the confirmation prompt; apply() checks again.
            subject.check_changes(provider, request.discovery)
        with discovery_shown(
            partial(discovery_label, subject), None if machine else console
        ):
            plan = await subject.discover(
                provider,
                request.discovery,
                None if machine else LiveNotes(console),
            )
            findings = subject.findings(plan, request.options.verbose)
            # Labels are for the table only, so JSON runs never look them up,
            # and only the channels the table lists are labelled.
            item_channel_ids = set(findings.item_channel_ids)
            labels = (
                {}
                if machine
                else await _labels(
                    provider,
                    [
                        channel
                        for channel in plan.channels
                        if channel.id in item_channel_ids
                    ],
                )
            )
        report = plan_report(
            plan, findings, _context(subject, request, provider, labels=labels)
        )
        state.report = report
        # With nothing to change there is nothing to confirm or apply: the
        # plan is the whole report.
        if request.options.mode == "preview" or not report.eligible:
            return
        _authorize(subject, request, report)
        # Outcomes are captured in the caller's state before any teardown.
        await _apply(subject, provider, plan, request=request, state=state)


async def _labels(
    provider: ChatProvider, channels: Sequence[Channel]
) -> dict[OpaqueId, str]:
    """The provider's readable labels for ``channels``; none if it has none.

    Labels are display only: a provider that fails to give them costs the
    labels, never the discovery that already finished.
    """
    if not conforms(provider, ChannelLabeler):
        return {}
    try:
        labels = await provider.label_channels(channels)
    except ChatError:
        return {}
    return readable_labels(labels)


async def _settled(state: RunState, *, teardown_failed: bool) -> None:
    """Deliver a cancellation requested by a context exit; record teardown failures.

    A context exit can request cancellation without suspending; it must arrive
    here, before the known execution report is returned.
    """
    try:
        await asyncio.sleep(0)
    except CANCELLATIONS:
        teardown_failed = True
    if teardown_failed:
        state.mark_teardown_failed()


def _cancellation_behind(error: BaseException) -> BaseException | None:
    """The cancellation ``error`` was raised while handling, if any."""
    cause = error.__context__
    while cause is not None:
        if isinstance(cause, CANCELLATIONS):
            return cause
        cause = cause.__context__
    return None


async def run_cleanup[PlanT: (MessagePlan, FilePlan, ReactionPlan)](
    subject: CleanupSubject[PlanT], prepared: PreparedRun, state: RunState
) -> None:
    """Discover, report, confirm, and apply; fill the caller-owned state as it goes.

    Once apply has recorded outcomes, a later failure can only come from
    provider-context teardown, which is recorded on the report instead of
    raised: raw teardown failures can contain credentials or response data.
    """
    if prepared.request.output_format != "json":
        consoles.error_console.print(Text(subject.discovering, style=palette().muted))
    teardown_failed = False
    try:
        await _discover_and_apply(subject, prepared, state)
    # Uncertain-outcome boundary: once outcomes are recorded, whatever arrives
    # is a teardown failure, recorded on the report instead of raised.
    except BaseException as error:
        if isinstance(error, SystemExit):
            raise
        if state.recorded() is None:
            cancellation = None if state.applying else _cancellation_behind(error)
            if cancellation is not None:
                # A teardown failing after the run was cancelled replaces the
                # cancellation; before any change, the cancellation is the outcome.
                raise cancellation from None
            raise
        # Only apply raises a stop, and it is recorded; anything else arriving
        # with outcomes recorded came from the context's teardown.
        teardown_failed = not isinstance(error, _STOPS)
        if teardown_failed:
            trace_if_unexpected(error)
    await _settled(state, teardown_failed=teardown_failed)


async def _terminable(operation: Coroutine[object, object, None]) -> None:
    """``operation``, cancelled by SIGTERM or SIGHUP as by Ctrl-C, so a run
    that is stopped keeps its known outcomes and reports them."""
    with terminations_cancel():
        await operation


def run_captured(
    operation: Coroutine[object, object, None], state: RunState
) -> CleanupReport:
    """Run the command body; a captured result survives runner finalization.

    asyncio.run finalizes the loop after the body returns. A second Ctrl-C often
    arrives while the loop waits: it escapes here, and the runner's shutdown
    cancels the run, which the engine records as interrupted. That is not a
    teardown failure. Anything else arriving here with outcomes recorded is.
    """
    try:
        asyncio.run(_terminable(operation))
    # Uncertain-outcome boundary, as in run_cleanup.
    except BaseException as error:
        recorded = state.recorded()
        if isinstance(error, SystemExit) or recorded is None:
            raise
        if not recorded.interrupted or isinstance(error, Exception):
            trace_if_unexpected(error)
            state.mark_teardown_failed()
    return state.report_of_run()
