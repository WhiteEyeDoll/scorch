"""One cleanup run, from the saved workspace to the outcomes: the scope it
sends, signing in, discovery, the front end's authorization, and apply.

The order of steps is fixed here for every subject. What a front end decides,
showing progress and authorizing the change, reaches the run as callbacks
(``RunCallbacks``). The outcomes are kept in a caller-owned ``RunState``, so
that provider teardown and the event loop's shutdown cannot discard what
apply already produced; the front end builds its report from it.
"""

import asyncio
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import (
    AbstractAsyncContextManager,
    AbstractContextManager,
    contextmanager,
)
from pathlib import Path
from typing import Literal, Protocol

from pydantic import Field, TypeAdapter, ValidationError

from scorch.application.authentication import signed_in_provider
from scorch.application.config import ConfigError, WorkspaceSelection, saved_workspace
from scorch.application.errors import Declined, add_inclusions
from scorch.application.events import notify_stage
from scorch.application.pins import SentReferences, apply_pins, load_pins
from scorch.application.subjects import (
    DiscoveryRequest,
    NoteHandler,
    SubjectOptions,
    SubjectRun,
)
from scorch.cleanup import (
    CleanupCancelledError,
    CleanupInterruptedError,
    CleanupProgress,
    CleanupResult,
    CleanupStoppedError,
    FilePlan,
    MessagePlan,
    ReactionPlan,
    TimeBounds,
)
from scorch.errors import ChatError
from scorch.models import STRICT_ADAPTER_CONFIG, ReadOnlyMap, Record, empty_map
from scorch.providers.base import ChatProvider
from scorch.providers.capabilities import (
    InclusionMatcher,
    LiteralResolver,
    ParticipantNamer,
)
from scorch.providers.conformance import conforms
from scorch.providers.events import RateLimitWait, observe_rate_limits
from scorch.providers.models import (
    Channel,
    ChannelReference,
    OpaqueId,
    ReferenceKind,
)
from scorch.providers.values import channel_references
from scorch.values import Choice, DisplayText, readable, unique

# Whether a run only previews its plan or applies it.
type RunMode = Literal["preview", "apply"]

# What apply raises when it was cancelled or interrupted.
_INTERRUPTIONS = (CleanupCancelledError, CleanupInterruptedError)
# What apply raises once it has recorded the known outcomes on the error.
_STOPS = (CleanupStoppedError, *_INTERRUPTIONS)
# What cancels a run before its first change: a cancelled task, an
# interrupt, or a person who declined the change.
_CANCELLATIONS = (asyncio.CancelledError, KeyboardInterrupt, Declined)


class RunChannels(Record):
    """The channels one run names itself: an inclusion list that replaces the
    saved one, and exclusions added to the saved ones, which no run removes.
    Each as checked: stripped, nonblank, without repeats."""

    include: tuple[ChannelReference, ...] | None = None
    exclude: tuple[ChannelReference, ...] = ()


class RunRequest(Record):
    """What a front end asks one cleanup run for, before the workspace's
    saved lists and pins apply. ``labels`` looks up what a person reads in
    place of channel names, for a view that shows them."""

    mode: RunMode = "preview"
    channels: RunChannels = RunChannels()
    bounds: TimeBounds
    own: SubjectOptions = SubjectOptions()
    labels: bool = False


class PreparedRun:
    """A run's request, its workspace and the references it sends there, and
    its provider, signed in but not yet opened."""

    def __init__(
        self,
        request: RunRequest,
        *,
        selection: WorkspaceSelection,
        sent: SentReferences,
        provider_context: AbstractAsyncContextManager[ChatProvider],
    ) -> None:
        self.request = request
        self.selection = selection
        self.sent = sent
        self.provider_context = provider_context

    @property
    def discovery(self) -> DiscoveryRequest:
        """What discovery is asked for: the inclusions as sent, the saved
        exclusions as sent with the run's own added, and the run's dates and
        options."""
        request = self.request
        return DiscoveryRequest(
            include=self.sent.include,
            exclude=unique([*self.sent.exclude, *request.channels.exclude]),
            bounds=request.bounds,
            own=request.own,
        )


class InclusionsRequiredError(ConfigError):
    """A run scoped by channels names no inclusions, and its workspace saves
    none; refused before any credential work.

    ``refusal`` is the message without its full stop, which a front end may
    complete with how to name some for one run.
    """

    def __init__(self, alias: str) -> None:
        self.refusal = f"Explicit inclusions are required; {add_inclusions(alias)}"
        super().__init__(f"{self.refusal}.")


async def prepare_run(
    config_dir: Path, workspace: str | None, request: RunRequest, *, timeout: float
) -> PreparedRun:
    """Select the workspace, assemble the scope with its pins, and sign in.

    When this returns, nothing has touched the service beyond a credential
    refresh.
    """
    selection = saved_workspace(config_dir, workspace)
    # Orphaned files have no channel to scope them, so the saved inclusions
    # do not apply; the engine refuses any inclusion.
    orphaned = request.own.files.files_scope == "orphaned"
    # Pinned references go to the provider as their IDs; saved exclusions
    # are always pinned, an inclusion list the run names is sent as given.
    sent = apply_pins(
        load_pins(config_dir, selection),
        selection.settings,
        include=() if orphaned else request.channels.include,
    )
    # The engine checks the inclusions and exclusions again and stays
    # authoritative; this earlier check refuses them as configuration, with
    # its advice, before any credential work.
    if not orphaned and (not sent.include or channel_references(sent.include) is None):
        raise InclusionsRequiredError(selection.workspace)
    notify_stage("signing_in")
    provider_context = await signed_in_provider(
        selection, config_dir, timeout, pinned_workspace=sent.workspace_id
    )
    return PreparedRun(
        request, selection=selection, sent=sent, provider_context=provider_context
    )


class PlanLabels(Record):
    """What a front end shows beside a discovered plan: the names of the
    other participants of the direct messages its items are in, which label
    them, by channel ID; the inclusion, as sent, that selected each of its
    channels, the first in list order when several did, none when the
    provider does not say; and how the provider reads each reference the
    run sent, none when it cannot pin."""

    participants: ReadOnlyMap[OpaqueId, tuple[DisplayText, ...]] = Field(
        default_factory=empty_map
    )
    selected_by: ReadOnlyMap[OpaqueId, ChannelReference] = Field(
        default_factory=empty_map
    )
    reference_kinds: ReadOnlyMap[ChannelReference, ReferenceKind] = Field(
        default_factory=empty_map
    )


class Discovery[PlanT: (MessagePlan, FilePlan, ReactionPlan)](PlanLabels):
    """A discovered plan, with its labels."""

    plan: PlanT


class ChangeObserver(Protocol):
    """What watches apply: each progress snapshot and each rate-limit wait."""

    def update(self, event: CleanupProgress) -> None: ...

    def rate_limited(self, wait: RateLimitWait) -> None: ...


class RunCallbacks[PlanT: (MessagePlan, FilePlan, ReactionPlan)](Record):
    """What a front end decides during a run.

    ``showing_discovery`` is the scope in which discovery runs, which shows
    its progress and rate-limit waits, and ``on_note`` receives discovery's
    notes as they happen. ``authorize`` sees the plan of a change before
    anything is changed: it returns whether the person confirmed it, and
    raises to refuse it. ``showing_changes`` is the scope in which the changes
    run, given how many there are; the observer it gives, if any, sees each
    one. ``on_teardown_failure`` is told of a failure the run records instead
    of raising: closing the scope of the changes, or the provider, after the
    outcomes were recorded.
    """

    showing_discovery: Callable[[], AbstractContextManager[object]]
    on_note: NoteHandler | None = None
    authorize: Callable[[Discovery[PlanT]], bool]
    showing_changes: Callable[[int], AbstractContextManager[ChangeObserver | None]]
    on_teardown_failure: Callable[[BaseException], None]


class RunState[PlanT: (MessagePlan, FilePlan, ReactionPlan)]:
    """The caller-owned record of one cleanup run, filled in as it goes.

    The front end creates it before entering the event loop and reads it
    afterwards, so the plan, and any outcomes already recorded, survive
    provider-context teardown and the loop's shutdown. ``applying`` is set
    once the engine starts its first change: a failure that escapes after
    that without recorded outcomes cannot say that nothing changed.
    ``cancellation`` is the cancellation that passed through the run, if
    any, kept so that a front end's scope or the provider failing to close
    after it cannot replace it.
    ``teardown_failed`` says that closing the provider failed or was
    interrupted after the outcomes were recorded, and ``display_failed``
    that closing the front end's scope of the changes did; the outcomes stay
    as they are.
    """

    def __init__(self) -> None:
        self.discovery: Discovery[PlanT] | None = None
        self.result: CleanupResult | None = None
        self.interrupted = False
        self.applying = False
        self.cancellation: BaseException | None = None
        self.teardown_failed = False
        self.display_failed = False

    def discovered(self) -> Discovery[PlanT]:
        """The plan of a run that returned; a run returns only after discovery."""
        if self.discovery is None:
            raise RuntimeError("The run returned without a plan.")
        return self.discovery

    def record(self, result: CleanupResult, *, interrupted: bool = False) -> None:
        """Record apply's outcomes, and whether it was interrupted."""
        self.result = result
        self.interrupted = interrupted

    def mark_teardown_failed(self) -> None:
        """Mark recorded outcomes as followed by a failed or interrupted
        teardown; before any outcome there is nothing to mark."""
        if self.result is not None:
            self.teardown_failed = True


@contextmanager
def _recording_cancellation(state: RunState) -> Generator[None]:
    """Record in ``state`` a cancellation that passes through this scope.

    Recorded where it passes, inside each of the front end's scopes too, so
    that neither a front end's scope nor the provider failing to close
    afterwards can replace it. An error that only carries one in its
    context, such as a request timeout, is no cancellation.
    """
    try:
        yield
    except _CANCELLATIONS as cancellation:
        state.cancellation = cancellation
        raise


async def _apply[PlanT: (MessagePlan, FilePlan, ReactionPlan)](
    subject: SubjectRun[PlanT],
    provider: ChatProvider,
    plan: PlanT,
    *,
    state: RunState[PlanT],
    front: RunCallbacks[PlanT],
) -> None:
    """Apply the plan in the front end's scope of the changes; once that
    scope has closed, an interrupted run reaches the ``stopping`` stage while
    it ends."""
    notify_stage("applying")
    try:
        await _apply_shown(subject, provider, plan, state=state, front=front)
    except _INTERRUPTIONS:
        notify_stage("stopping")
        raise


async def _apply_shown[PlanT: (MessagePlan, FilePlan, ReactionPlan)](
    subject: SubjectRun[PlanT],
    provider: ChatProvider,
    plan: PlanT,
    *,
    state: RunState[PlanT],
    front: RunCallbacks[PlanT],
) -> None:
    """Apply the plan with the front end's observer, if any, watching it.

    The outcomes are recorded in ``state`` before the front end's scope
    closes, and closing it has a boundary of its own: once they are
    recorded, its failure is the front end's, recorded in ``state`` and told,
    never taken for how apply ended or for a failure to close the provider.
    """
    stop: BaseException | None = None
    try:
        with (
            front.showing_changes(subject.size(plan)) as progress,
            observe_rate_limits(None if progress is None else progress.rate_limited),
            _recording_cancellation(state),
        ):

            def observe(event: CleanupProgress) -> None:
                # The engine reports "starting" after its checks, right before
                # its first change.
                state.applying = True
                if progress is not None:
                    progress.update(event)

            try:
                result = await subject.apply(provider, plan, observe)
            except _STOPS as error:
                state.record(
                    error.result, interrupted=isinstance(error, _INTERRUPTIONS)
                )
                stop = error
                raise
            state.record(result)
    # Output boundary: the front end's scope failed or was interrupted as it
    # closed. Before any outcome there is nothing to keep, and how apply
    # ended still ends it.
    except BaseException as failure:
        if failure is stop or state.result is None or isinstance(failure, SystemExit):
            raise
        state.display_failed = True
        front.on_teardown_failure(failure)
        if stop is not None:
            raise stop from None


async def _discover_and_apply[PlanT: (MessagePlan, FilePlan, ReactionPlan)](
    subject: SubjectRun[PlanT],
    prepared: PreparedRun,
    state: RunState[PlanT],
    *,
    front: RunCallbacks[PlanT],
) -> None:
    """Fill ``state`` with the plan, then, when asked, the outcomes; a
    cancellation is recorded as it passes, before the provider closes."""
    async with prepared.provider_context as provider:
        with _recording_cancellation(state):
            await _steps(subject, provider, prepared, state=state, front=front)


async def _steps[PlanT: (MessagePlan, FilePlan, ReactionPlan)](
    subject: SubjectRun[PlanT],
    provider: ChatProvider,
    prepared: PreparedRun,
    *,
    state: RunState[PlanT],
    front: RunCallbacks[PlanT],
) -> None:
    """Discover, authorize, and apply on the opened ``provider``."""
    request = prepared.request
    discovery = prepared.discovery
    if request.mode == "apply":
        # A provider that cannot make this change is refused before
        # discovery and the front end's authorization; apply() checks
        # again.
        subject.check_changes(provider, discovery)
    notify_stage("discovering")
    with front.showing_discovery(), _recording_cancellation(state):
        plan = await subject.discover(provider, discovery, front.on_note)
        # Labels are for people to read, and only the channels with an
        # item to change are labelled.
        item_channel_ids = set(subject.item_channel_ids(plan))
        participants = (
            await _participants(
                provider,
                [
                    channel
                    for channel in plan.channels
                    if channel.id in item_channel_ids
                ],
            )
            if request.labels
            else {}
        )
    state.discovery = Discovery[PlanT](
        plan=plan,
        participants=participants,
        selected_by=await _selected_by(provider, discovery.include, plan.channels),
        reference_kinds=await _reference_kinds(
            provider, unique([*discovery.include, *discovery.exclude])
        ),
    )
    # With nothing to change there is nothing to authorize or apply: the
    # plan is the whole outcome.
    if request.mode == "preview" or not subject.size(plan):
        return
    notify_stage("confirming")
    # Only True confirms: anything else a front end returns declines.
    if front.authorize(state.discovery) is not True:
        raise Declined
    # Outcomes are captured in the caller's state before any teardown.
    await _apply(subject, provider, plan, state=state, front=front)


_CHANNEL_ID = TypeAdapter[str](OpaqueId, config=STRICT_ADAPTER_CONFIG)


def _readable_names(names: object) -> tuple[str, ...] | None:
    """``names``, when it is a sequence of names a person can read, at
    least one; None otherwise."""
    if not isinstance(names, (list, tuple)) or not names:
        return None
    shown = tuple(text for name in names if (text := readable(name)) is not None)
    return shown if len(shown) == len(names) else None


def readable_participants(participants: object) -> dict[OpaqueId, tuple[str, ...]]:
    """The participants' names a provider gave that a person can read, by
    channel ID.

    Labels are display only, so anything else, such as a result that is not
    a mapping, a key that is no channel ID, or names that are not a sequence
    or hold one that is blank or has control characters, is left out instead
    of failing the run.
    """
    if not isinstance(participants, Mapping):
        return {}
    names_by_id: dict[OpaqueId, tuple[str, ...]] = {}
    for channel_id, names in participants.items():
        shown = _readable_names(names)
        try:
            if shown is not None:
                names_by_id[_CHANNEL_ID.validate_python(channel_id)] = shown
        except ValidationError:
            continue
    return names_by_id


async def _participants(
    provider: ChatProvider, channels: Sequence[Channel]
) -> dict[OpaqueId, tuple[str, ...]]:
    """The provider's readable participants' names for ``channels``; none
    if it has none.

    Labels are display only: a provider that fails to give them costs the
    labels, never the discovery that already finished.
    """
    if not conforms(provider, ParticipantNamer):
        return {}
    try:
        participants = await provider.name_participants(channels)
    except ChatError:
        return {}
    return readable_participants(participants)


async def _selected_by(
    provider: ChatProvider,
    include: Sequence[ChannelReference],
    channels: Sequence[Channel],
) -> dict[OpaqueId, ChannelReference]:
    """The inclusion of ``include``, which discovery sent, that selected each
    of ``channels``, by channel ID; none when the provider does not say.

    It is display only, so anything else, such as a failure, an answer that
    is not a mapping, a channel not among ``channels``, or a position that
    is not one of ``include``, is left out instead of failing the run.
    """
    if not channels or not conforms(provider, InclusionMatcher):
        return {}
    try:
        answer = await provider.first_inclusions(channels)
    except ChatError:
        return {}
    if not isinstance(answer, Mapping):
        return {}
    known = {channel.id for channel in channels}
    return {
        channel_id: include[position]
        for channel_id, position in answer.items()
        if channel_id in known
        and type(position) is int
        and 0 <= position < len(include)
    }


# How a provider's answer reads each reference.
_REFERENCE_KINDS = Choice[ReferenceKind](ReferenceKind)


async def _reference_kinds(
    provider: ChatProvider, references: Sequence[ChannelReference]
) -> dict[ChannelReference, ReferenceKind]:
    """How the provider reads each of ``references``; none when it cannot pin.

    They only decide how a plan lists them and whether it says a pin could
    hold one, so an answer that cannot be read counts as a name: the plan
    then says too much, never too little.
    """
    if not conforms(provider, LiteralResolver):
        return {}
    try:
        answers = await provider.reference_kinds(references)
    except ChatError:
        answers = None
    if not isinstance(answers, list) or len(answers) != len(references):
        answers = [None] * len(references)
    return {
        reference: _REFERENCE_KINDS.find(answer) or "name"
        for reference, answer in zip(references, answers, strict=True)
    }


async def _settled(state: RunState, *, teardown_failed: bool) -> None:
    """Deliver a cancellation requested by a context exit; record teardown failures.

    A context exit can request cancellation without suspending; it must arrive
    here, before the run returns.
    """
    try:
        await asyncio.sleep(0)
    except asyncio.CancelledError, KeyboardInterrupt:
        teardown_failed = True
    if teardown_failed:
        state.mark_teardown_failed()


async def run_cleanup[PlanT: (MessagePlan, FilePlan, ReactionPlan)](
    subject: SubjectRun[PlanT],
    prepared: PreparedRun,
    state: RunState[PlanT],
    *,
    front: RunCallbacks[PlanT],
) -> None:
    """Discover, authorize, and apply; fill the caller-owned state as it goes.

    Once apply has recorded outcomes, a later failure can only come from
    provider-context teardown, which is recorded in the state instead of
    raised: raw teardown failures can contain credentials or response data.
    A change the person declines raises ``Declined``.
    """
    teardown_failed = False
    try:
        await _discover_and_apply(subject, prepared, state, front=front)
    # Uncertain-outcome boundary: once outcomes are recorded, whatever arrives
    # is a teardown failure, recorded in the state instead of raised.
    except BaseException as error:
        if isinstance(error, SystemExit):
            raise
        if state.result is None:
            if state.cancellation is not None and not state.applying:
                # A teardown failing after the run was cancelled would replace
                # the cancellation; before any change, the cancellation is the
                # outcome. Once a change began, the failure says so instead.
                raise state.cancellation from None
            raise
        # Only apply raises a stop, and it is recorded; anything else arriving
        # with outcomes recorded came from the context's teardown.
        teardown_failed = not isinstance(error, _STOPS)
        if teardown_failed:
            front.on_teardown_failure(error)
    await _settled(state, teardown_failed=teardown_failed)
