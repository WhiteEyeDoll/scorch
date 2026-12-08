"""One apply loop for every subject: progress, cancellation, and outcomes.

Messages, files, and reactions differ in what they validate before the first
change and in which provider operation changes an item. How a run reports
progress, treats an interrupt, counts outcomes, and stops is the same for all
of them, so it lives here once.
"""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from typing import Literal, assert_never

from scorch.cleanup.models import (
    AnyFailure,
    CleanupProgress,
    CleanupProgressStatus,
    CleanupResult,
    FailureCause,
)
from scorch.errors import (
    ChatError,
    Classification,
    CommonCode,
    ProviderError,
    classification,
)
from scorch.models import Record
from scorch.providers.base import ChatProvider
from scorch.providers.capabilities import ProviderCapability
from scorch.providers.conformance import (
    INVALID_CAPABILITIES,
    declared_capabilities,
    implements,
)
from scorch.providers.events import ObserverFailure
from scorch.providers.models import (
    DeleteOutcome,
    File,
    FileShare,
    Message,
    Reaction,
    RedactionOutcome,
    RemovalOutcome,
)
from scorch.values import Choice

# The failure codes the engine records itself, not a provider: a change in
# flight that a cancellation or an interrupt cut short, and an outcome a
# provider returned that is neither of its operation's outcomes. Either may
# have changed the item.
type EngineCode = Literal[
    "interrupted",
    "invalid_delete_outcome",
    "invalid_redaction_outcome",
    "invalid_removal_outcome",
]
_INTERRUPTED: EngineCode = "interrupted"
# A change that failed in a way no provider classified, including a
# ``ProviderError`` whose classification cannot be read.
_UNCLASSIFIED: CommonCode = "request_failed"


class CleanupStoppedError(ChatError):
    """Execution stopped early; result records known outcomes, not unattempted items."""

    def __init__(self, result: CleanupResult):
        self.result = result
        super().__init__(
            "Cleanup stopped; "
            f"{result.deleted} deleted, {result.redacted} redacted, "
            + (f"{result.removed} removed, " if result.removed else "")
            + f"{result.already_gone} already gone, "
            f"{result.failed} failed. Some items may not have been attempted."
        )


class CleanupCancelledError(asyncio.CancelledError):
    """The run's task was cancelled; the known results, including any
    uncertain outcome, are in ``result``.

    It keeps asyncio's cancellation semantics, so a timeout or a task group
    that cancelled the task handles it as its own.
    """

    def __init__(self, result: CleanupResult):
        self.result = result
        super().__init__("Cleanup cancelled; reporting known partial results.")


class CleanupInterruptedError(KeyboardInterrupt):
    """A ``KeyboardInterrupt``, such as Ctrl-C, stopped the run; the known
    results, including any uncertain outcome, are in ``result``.

    It stays a ``KeyboardInterrupt``, not a cancellation: nothing cancelled
    the task, so a task group must not take it for one of its own and end
    as if the run had finished.
    """

    def __init__(self, result: CleanupResult):
        self.result = result
        super().__init__("Cleanup interrupted; reporting known partial results.")


type Interruption = CleanupCancelledError | CleanupInterruptedError


def _stopped_by(cause: BaseException, result: CleanupResult) -> Interruption:
    """The error that ends a run ``cause`` stopped: a cancellation stays a
    cancellation, and anything else, a ``KeyboardInterrupt``, an interrupt."""
    if isinstance(cause, asyncio.CancelledError):
        return CleanupCancelledError(result)
    return CleanupInterruptedError(result)


type ChangeOutcome = DeleteOutcome | RedactionOutcome | RemovalOutcome
# What a step does to an item: delete it, redact it, or remove one share of
# a file from its channel. Only a deletion or a redaction is ever a fallback.
type StepKind = Literal["delete", "redact", "remove"]
# Records the failure of one item with its sanitized code, and whether the
# request may have changed the item anyway (uncertain).
type FailureBuilder[Item] = Callable[[Item, FailureCause], AnyFailure]


class Operation[Item](Record):
    """A provider operation that changes items, and the refusal when it is missing.

    Not yet checked against a provider: ``first_step`` binds it as a ``Step``.
    ``find`` returns the provider's method when the provider implements the
    operation's protocol, or None.
    """

    capability: ProviderCapability
    find: Callable[[ChatProvider], Callable[[Item], Awaitable[ChangeOutcome]] | None]
    refusal: str
    # What the operation does; a refusal names a fallback in these words.
    kind: StepKind


class ChangeOperations[Item](Record):
    """How a plan changes each item: one operation, and optionally the one a
    definitive refusal of it permits."""

    first: Operation[Item]
    fallback: Operation[Item] | None = None


def _provider_operation[Item](
    provider: ChatProvider,
    capabilities: frozenset[ProviderCapability],
    operation: Operation[Item],
) -> Callable[[Item], Awaitable[ChangeOutcome]]:
    """A declared, implemented, callable provider operation, or ``ChatError``.

    Checked before the first change, so an operation that cannot even be called
    is refused up front instead of being reported as an uncertain change.
    Runtime protocols check member presence, not callability.
    """
    refusal = operation.refusal
    if operation.capability not in capabilities or not implements(
        provider, operation.capability
    ):
        raise ChatError(refusal)
    try:
        method = operation.find(provider)
    except Exception:  # noqa: BLE001 - Sanitization boundary: provider descriptors may raise private errors.
        raise ChatError(refusal) from None
    if method is None or not callable(method):
        raise ChatError(refusal)
    return method


def first_step[Item](
    provider: ChatProvider, change: ChangeOperations[Item]
) -> Step[Item]:
    """The first step of ``change``, bound to ``provider``, with its fallback,
    refused up front if the provider lacks either; they are checked in the
    order a run uses them."""
    capabilities = declared_capabilities(provider)
    if capabilities is None:
        raise ChatError(INVALID_CAPABILITIES)
    first = _provider_operation(provider, capabilities, change.first)
    fallback = None
    if change.fallback is not None:
        fallback = Step(
            call=_provider_operation(provider, capabilities, change.fallback),
            kind=change.fallback.kind,
        )
    return Step(call=first, kind=change.first.kind, fallback=fallback)


_DELETE_OUTCOMES = Choice[DeleteOutcome](DeleteOutcome)
_REDACTION_OUTCOMES = Choice[RedactionOutcome](RedactionOutcome)
_REMOVAL_OUTCOMES = Choice[RemovalOutcome](RemovalOutcome)


class Step[Item](Record):
    """One way to change an item, delete it or redact it, checked and bound to
    the provider: ``call`` is the provider's method for an ``Operation``.

    ``fallback`` is taken only after a definitive refusal the provider marks
    for it (``ProviderError.fallback``); nothing else ever leads to a second
    operation on an item.
    """

    call: Callable[[Item], Awaitable[ChangeOutcome]]
    kind: StepKind
    fallback: Step[Item] | None = None

    @property
    def status(self) -> CleanupProgressStatus:
        match self.kind:
            case "delete":
                return "deleting"
            case "redact":
                return "redacting"
            case "remove":
                return "removing"

    def permits(self, failure: Classification) -> bool:
        """Whether ``failure`` lets this step run as a fallback: only a
        definitive refusal the provider marked for this kind of step, which
        is the only kind of failure a classification gives a fallback."""
        return failure.fallback == self.kind

    async def attempt(self, item: Item) -> ChangeOutcome:
        answer = await self.call(item)
        # Only one of the operation's outcomes is one; anything else from a
        # broken provider may hide a change.
        outcome: ChangeOutcome | None
        match self.kind:
            case "delete":
                outcome, code = _DELETE_OUTCOMES.find(answer), "invalid_delete_outcome"
            case "redact":
                outcome = _REDACTION_OUTCOMES.find(answer)
                code = "invalid_redaction_outcome"
            case "remove":
                outcome = _REMOVAL_OUTCOMES.find(answer)
                code = "invalid_removal_outcome"
        if outcome is None:
            raise ProviderError(code, outcome="uncertain")
        return outcome


class _Run[Item: (Message, File | FileShare, Reaction)]:
    """One apply run: the outcomes so far, and the progress it reports.

    Mutable on purpose: each outcome replaces the run's frozen result as it
    happens, so a stopped or cancelled run still reports everything known.
    Every exception boundary here converts to ``CleanupStoppedError`` or
    ``CleanupCancelledError`` or ``CleanupInterruptedError`` carrying that
    result.
    """

    def __init__(
        self,
        eligible: int,
        *,
        failure: FailureBuilder[Item],
        on_progress: Callable[[CleanupProgress], None] | None,
    ) -> None:
        self._failure = failure
        self._on_progress = on_progress
        # The counts, failed included; the failure records grow in a list,
        # so recording one costs the same however many came before.
        self._result = CleanupResult(eligible=eligible)
        self._failures: list[AnyFailure] = []

    def result(self) -> CleanupResult:
        # Validated values only: the counts, and records built as validated.
        return self._result.model_copy(update={"failures": tuple(self._failures)})

    def record_failure(
        self, item: Item, code: str, *, uncertain: bool, reason: str | None = None
    ) -> None:
        cause = FailureCause(code=code, uncertain=uncertain, reason=reason)
        self._failures.append(self._failure(item, cause))
        # A count one higher needs no validation.
        self._result = self._result.model_copy(
            update={"failed": self._result.failed + 1}
        )

    async def emit(
        self, status: CleanupProgressStatus, item: Item | None = None
    ) -> None:
        try:
            try:
                if self._on_progress is not None:
                    self._on_progress(self._progress(status, item))
            finally:
                # Provider awaits may finish synchronously. Deliver pending
                # cancellation even if an observer also raised, before another
                # mutation or return, outside the mutation exception boundary.
                await asyncio.sleep(0)
        except (asyncio.CancelledError, KeyboardInterrupt) as cause:
            raise _stopped_by(cause, self.result()) from None
        except Exception:  # noqa: BLE001 - Sanitization boundary: observers may raise private errors.
            # Observer failures are not failed requests, and their potentially
            # sensitive details must not escape as chat errors.
            raise CleanupStoppedError(self.result()) from None

    def _progress(
        self, status: CleanupProgressStatus, item: Item | None
    ) -> CleanupProgress:
        known = self._result
        return CleanupProgress(
            eligible=known.eligible,
            processed=known.processed,
            deleted=known.deleted,
            redacted=known.redacted,
            removed=known.removed,
            already_gone=known.already_gone,
            failed=known.failed,
            status=status,
            item=item,
        )

    async def change(self, item: Item, first: Step[Item]) -> None:
        """Change one item, taking its step's fallback only after a refusal that
        permits it.

        Returns once the outcome is counted; raises to stop or cancel the run.
        """
        step = first
        await self.emit(step.status, item)
        while True:
            try:
                outcome = await step.attempt(item)
            except ProviderError as error:
                failure = classification(error)
                if failure is None:
                    await self._unclassified(item)
                elif step.fallback is not None and step.fallback.permits(failure):
                    # Emit outside the provider await's exception boundary:
                    # an observer abort here must not become an uncertain edit.
                    step = step.fallback
                    await self.emit(step.status, item)
                    continue
                else:
                    await self._provider_failed(item, failure)
            except ObserverFailure:
                # A rate-limit observer failed during a wait, before the
                # request was sent again: nothing changed, and an observer
                # failure is not a failed request.
                raise CleanupStoppedError(self.result()) from None
            except (asyncio.CancelledError, KeyboardInterrupt) as cause:
                await self._interrupted(item, cause)
            except Exception:  # noqa: BLE001 - Uncertain-outcome boundary: an unknown failure may hide a change.
                await self._unclassified(item)
            else:
                await self._count(item, outcome)
            return

    async def _unclassified(self, item: Item) -> None:
        # Nothing says what happened, so the change may have happened.
        self.record_failure(item, _UNCLASSIFIED, uncertain=True)
        await self.emit("stopped", item)
        raise CleanupStoppedError(self.result()) from None

    async def _provider_failed(self, item: Item, failure: Classification) -> None:
        # Only a definitive refusal continues; an uncertain outcome is a
        # change that may have happened.
        self.record_failure(
            item,
            failure.code,
            uncertain=failure.outcome == "uncertain",
            reason=failure.reason,
        )
        if failure.outcome != "refused":
            await self.emit("stopped", item)
            raise CleanupStoppedError(self.result()) from None
        await self.emit("failed", item)

    async def _interrupted(self, item: Item, cause: BaseException) -> None:
        # The request was in flight: the item may already have changed.
        self.record_failure(item, _INTERRUPTED, uncertain=True)
        # A broken observer must not turn provider cancellation into an
        # ordinary exception and lose its BaseException cancellation semantics.
        with suppress(CleanupStoppedError):
            await self.emit("cancelled", item)
        raise _stopped_by(cause, self.result()) from None

    async def _count(self, item: Item, outcome: ChangeOutcome) -> None:
        # Step.attempt is the one check of a provider's answer, so only its
        # outcomes arrive here; each names its own count and status.
        known = self._result
        match outcome:
            case "deleted":
                update = {"deleted": known.deleted + 1}
            case "redacted":
                update = {"redacted": known.redacted + 1}
            case "removed":
                update = {"removed": known.removed + 1}
            case "already_gone":
                update = {"already_gone": known.already_gone + 1}
            case _:
                assert_never(outcome)
        # Each count is one higher, so the copy needs no validation.
        self._result = known.model_copy(update=update)
        await self.emit(outcome, item)


async def execute[Item: (Message, File | FileShare, Reaction)](
    items: Sequence[Item],
    first: Callable[[Item], Step[Item]],
    *,
    failure: FailureBuilder[Item],
    on_progress: Callable[[CleanupProgress], None] | None,
) -> CleanupResult:
    """Change each item in order, starting with the step ``first`` gives
    it, and account for every outcome, with the observer and cancellation
    behaviour ``Cleanup.apply`` describes.

    A cancellation or an interrupt during a provider await records that item
    as ``interrupted``: its outcome is unknown, and it is never retried.
    """
    run = _Run(len(items), failure=failure, on_progress=on_progress)
    try:
        await run.emit("starting")
        for item in items:
            await run.change(item, first(item))
        await run.emit("complete")
    except CleanupInterruptedError:
        # Already carries the outcomes known when it was raised.
        raise
    except KeyboardInterrupt:
        # A second Ctrl-C raises in whatever frame runs; it ends the run,
        # keeping every outcome already known.
        raise CleanupInterruptedError(run.result()) from None
    return run.result()
