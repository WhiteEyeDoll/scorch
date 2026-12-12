"""Context-local synchronous observers for rate-limit waits, discovery notes
and progress, the scope a resolution selected, and the requests a provider
sends.

Each kind of event is one record and has one observer slot (``Observer``):
``observe_*`` scopes a callback (or disables it with None) and restores the
previous one on exit; ``notify_*`` calls the current callback synchronously
with the record. Async tasks inherit the current observer, but changes stay
task-local. Every record holds counts, kinds, codes, and IDs, never anything
anyone wrote, except the name of the channel a discovery event concerns: it is
for a terminal's transient display only, left out of the record's repr, and
never traced, logged, or written to a file.

A callback's exception is the caller's, not the platform's. ``notify_*``
carries it as ``ObserverFailure``, past every provider's error translation,
and the observer's scope re-raises the original exception.

Beside them are the ways every provider reports alike: ``wait_out`` around a
rate-limit wait, within the bounds ``RateLimits`` sets, ``per_channel`` around
a discovery that reads one channel at a time, and ``trace_request`` for a
request that has ended.
"""

import math
import re
from collections.abc import Awaitable, Callable, Generator, Iterable, Sequence
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from functools import partial
from typing import Annotated, Literal, Protocol, Self

from pydantic import Field, TypeAdapter, ValidationError, model_validator

from scorch.models import Record
from scorch.providers.models import OpaqueId
from scorch.values import DisplayText, readable

# What a discovery note says: ``stale_candidate`` when authoritative reads
# show a search hit no longer exists or is not the user's,
# ``history_limited`` when the platform reports that older history is hidden,
# ``search_retry`` when a provider restarts an inconsistent read-only search
# while the platform's index settles, and ``reaction_scan`` when reactions are
# discovered by scanning channel history because the credentials cannot use
# the platform's reaction index.
type DiscoveryNoteKind = Literal[
    "stale_candidate", "history_limited", "search_retry", "reaction_scan"
]


# The name of the channel a discovery event concerns, which only a display
# shows: names are what people call things, so the repr leaves it out.
_ShownName = Annotated[DisplayText | None, Field(repr=False)]


class DiscoveryNote(Record):
    """One thing a provider noticed during discovery, informational.

    ``channel_id`` is the channel it concerns, or None for a search that
    covers every selected channel at once. ``channel_name`` is that channel's
    name, for a display to show in place of its ID, when the provider has a
    readable one at hand.
    """

    kind: DiscoveryNoteKind
    channel_id: OpaqueId | None = None
    channel_name: _ShownName = None


class RateLimitWait(Record):
    """A wait the platform's rate limit imposes before a request is sent again.

    ``seconds`` is the wait about to start; None once it has ended, right
    before the request is sent again.
    """

    seconds: int | None = Field(default=None, ge=0)


# What a discovery is doing: listing the workspace's channels to find the
# selected ones, searching or listing for candidates, confirming candidates by
# authoritative reads, reading the user's own items directly, by a query whose
# answer is itself authoritative, so nothing is left to confirm, or scanning
# channel history because no search or index can find the items.
type DiscoveryStep = Literal["channels", "search", "confirm", "read", "scan"]
# What it counts: the pages of one listing or search that covers every
# selected channel at once, channels, candidates, or the messages a scan has
# read.
type DiscoveryUnit = Literal["pages", "channels", "candidates", "messages"]


class DiscoveryProgress(Record):
    """How far a provider's discovery has come: ``done`` of ``total`` units of
    one step. A provider reports a step as it starts, before its first
    request, and may report it again as it goes.

    ``total`` is None when the platform does not say how many there are, as
    for a listing that only names its next page. ``channel_id`` is the
    channel a step that reads one channel at a time is reading now, None
    once it has read them all, and ``channel_name`` its name, as for a
    ``DiscoveryNote``.
    """

    step: DiscoveryStep
    unit: DiscoveryUnit
    done: int = Field(ge=0)
    total: int | None = Field(default=None, ge=1)
    channel_id: OpaqueId | None = None
    channel_name: _ShownName = None

    @model_validator(mode="after")
    def _within_total(self) -> Self:
        if self.total is not None and self.done > self.total:
            raise ValueError("Discovery progress cannot pass its total.")
        return self


class ResolvedScope(Record):
    """The channels a resolution selected: ``channels`` after exclusions, and
    ``excluded``, those the inclusions matched that exclusions then took out.
    """

    channels: int = Field(ge=1)
    excluded: int = Field(ge=0)


class ApprovalWait(Record):
    """A sign-in waiting for someone to approve it in a browser.

    ``seconds`` is how long it waits before it gives up, as the wait
    starts; None once the wait has ended, approved or not.
    """

    seconds: int | None = Field(default=None, ge=0)


# How a provider names a request it sends, such as Slack's "search.messages".
RequestOperation = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_.]{0,63}$")]
# The name of an exception's type, never its text.
ExceptionName = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")]


class RequestTrace(Record):
    """One request a provider sent, as a debug trace shows it.

    It names the request and says how it ended, nothing more: never its URL,
    parameters, headers, or body, nor anything the answer said. ``status`` is
    the HTTP status, or None when no answer came, and ``failure`` then names
    the exception's type. ``retry_after`` is the wait in seconds that a
    rate-limited answer asked for.
    """

    operation: RequestOperation
    seconds: float = Field(ge=0)
    status: int | None = Field(default=None, ge=100, le=599)
    failure: ExceptionName | None = None
    retry_after: int | None = Field(default=None, ge=0)


class ObserverFailure(BaseException):
    """Carries an observer's own exception past providers.

    Providers translate every ``Exception`` from their requests into sanitized
    errors. An observer's exception is the caller's, not the platform's, so it
    travels as a ``BaseException``: the observer's scope re-raises the
    original, and the cleanup engine stops without counting a failed request.
    """

    def __init__(self, error: Exception) -> None:
        super().__init__()
        self.error = error


class Observer[**Event]:
    """One context-local observer slot, of one kind of event.

    The application layer keeps its own events in slots of this kind too.
    """

    def __init__(self, name: str) -> None:
        self._current: ContextVar[Callable[Event, None] | None] = ContextVar(
            name, default=None
        )

    @contextmanager
    def observe(self, callback: Callable[Event, None] | None) -> Generator[None]:
        token = self._current.set(callback)
        try:
            yield
        except ObserverFailure as failure:
            raise failure.error from None
        finally:
            self._current.reset(token)

    def observed(self) -> bool:
        """Whether a callback is installed, so a caller can skip building events."""
        return self._current.get() is not None

    def notify(self, *args: Event.args, **kwargs: Event.kwargs) -> None:
        callback = self._current.get()
        if callback is None:
            return
        try:
            callback(*args, **kwargs)
        except Exception as error:  # noqa: BLE001 - Observer boundary: the caller's own error, carried unchanged.
            raise ObserverFailure(error) from None


_rate_limits = Observer[[RateLimitWait]]("rate_limit_observer")
_discovery_notes = Observer[[DiscoveryNote]]("discovery_observer")
_progress = Observer[[DiscoveryProgress]]("discovery_progress_observer")
_scopes = Observer[[ResolvedScope]]("scope_observer")
_approvals = Observer[[ApprovalWait]]("approval_observer")
_requests = Observer[[RequestTrace]]("request_observer")

# Rate-limit waits: the callback receives a ``RateLimitWait`` with the seconds
# before a wait and one without them when it ends. A provider notifies before
# it waits and before it sends the request again, never after sending: the
# cleanup engine counts an observer failure during a change as "not
# attempted", which is true only if the request was not sent. A read after a
# change was sent drops an observer failure during its wait instead, as
# ``notify_request`` does, and counts as a read that failed. ``wait_out``
# does both notifications around a wait.
observe_rate_limits = _rate_limits.observe
notify_rate_limit = _rate_limits.notify

# Discovery notes, informational: the callback receives each
# ``DiscoveryNote`` as it happens.
observe_discovery_notes = _discovery_notes.observe
notify_discovery_note = _discovery_notes.notify

# Discovery progress, informational: the callback receives a
# ``DiscoveryProgress`` after each page or channel a provider has finished,
# and before each channel a step reads one at a time.
observe_discovery_progress = _progress.observe
notify_discovery_progress = _progress.notify

# The scope a resolution selected, informational: the callback receives a
# ``ResolvedScope`` once the channels are known, before anything is listed
# in them.
observe_scope = _scopes.observe
notify_scope = _scopes.notify


# A wait for an approval in the browser, informational: the callback
# receives an ``ApprovalWait`` as the wait starts and once it has ended.
observe_approvals = _approvals.observe


def notify_approval(wait: ApprovalWait) -> None:
    """Pass ``wait`` to the approval observer, dropping the observer's
    failure: showing a wait never changes the sign-in it is part of."""
    with suppress(ObserverFailure):
        _approvals.notify(wait)


class Conversation(Protocol):
    """A provider's record of one channel it reads, which names its ID and
    the name a person knows it by."""

    @property
    def id(self) -> OpaqueId: ...

    @property
    def name(self) -> str: ...


def shown_name(channel: Conversation) -> DisplayText | None:
    """``channel``'s name for a discovery event, or None when it is not
    readable text."""
    return readable(channel.name)


async def per_channel[Place: Conversation, Item](
    channels: Sequence[Place],
    read: Callable[[Place], Awaitable[Iterable[Item]]],
    *,
    step: DiscoveryStep,
) -> list[Item]:
    """What ``read`` finds in each channel, in order; each channel is
    reported as discovery progress of ``step``, counted in channels, as its
    read starts, naming it by ID and name, and the step's end once every
    read has ended. Progress ``read`` reports in between, of steps counted
    in anything else, is that channel's read, which a display may show
    beneath the channel."""
    found: list[Item] = []
    total = len(channels)
    counted = partial(DiscoveryProgress, step=step, unit="channels", total=total)
    for done, channel in enumerate(channels):
        notify_discovery_progress(
            counted(done=done, channel_id=channel.id, channel_name=shown_name(channel))
        )
        found.extend(await read(channel))
    if total:
        notify_discovery_progress(counted(done=total))
    return found


# Requests, for a debug trace: the callback receives a ``RequestTrace`` once
# each request the provider sent has ended, retries included.
observe_requests = _requests.observe
requests_observed = _requests.observed


def notify_request(trace: RequestTrace) -> None:
    """Pass ``trace`` to the request observer, dropping the observer's failure.

    Unlike the other events, a request is notified after it was sent: an
    observer failure carried past the provider would count a change that may
    have happened as one that was not attempted.
    """
    with suppress(ObserverFailure):
        _requests.notify(trace)


# How a provider waits out a delay the platform asked for, in seconds; tests
# pass one that records the delay and returns at once.
type Wait = Callable[[float], Awaitable[None]]


# A wait written as text: digits, and an optional fraction.
_SECONDS = re.compile(r"[0-9]+(?:\.[0-9]+)?")


class RateLimits(Record):
    """How far a provider waits out a platform's rate limit: at most
    ``waits`` waits for one request, each of at most ``longest`` seconds.

    A provider sets its own; ``RATE_LIMITS`` are the shared ones, which
    every built-in provider uses. A wait the platform asks for is never
    shortened to fit, so a request is never sent again before the platform
    allows: one longer than ``longest``, or one that cannot be read, stops
    the request instead.
    """

    waits: int = Field(ge=0)
    longest: int = Field(ge=0)

    def seconds(self, value: object) -> int | None:
        """``value``, a number of seconds or its text, rounded up to whole
        seconds, as a platform that states fractions of a second asks for a
        wait; None when it is not a number from 0 to ``longest``, or text
        other than its digits with an optional fraction."""
        match value:
            case bool():
                return None
            # An integer is compared as it is: one too large for a float
            # would not convert.
            case int() | float():
                seconds = value
            case str() if _SECONDS.fullmatch(value):
                seconds = float(value)
            case _:
                return None
        if not 0 <= seconds <= self.longest:
            return None
        return math.ceil(seconds)

    def header(self, values: Sequence[str]) -> int | None:
        """The wait the one ``Retry-After`` header among ``values`` asks for,
        written as HTTP's whole seconds; None for no header or several, which
        could disagree, a date, or anything but the digits of a wait from 0
        to ``longest``."""
        if len(values) != 1:
            return None
        (value,) = values
        # No more digits than the longest wait has, so a long run of them is
        # refused before it is read as a number.
        if len(value) > len(str(self.longest)) or not re.fullmatch(r"[0-9]+", value):
            return None
        return self.seconds(int(value))


# The rate-limit bounds every built-in provider uses: three waits for one
# request, of at most a minute each.
RATE_LIMITS = RateLimits(waits=3, longest=60)


async def wait_out(seconds: int, wait: Wait) -> None:
    """Wait out a rate limit of ``seconds`` with ``wait``, telling the
    rate-limit observer before the wait starts and once it has ended.

    Call it before sending the request again, never after a request: an
    observer failure then leaves the request unsent. The end is told even
    when the wait, or the start's notification, fails or is cancelled, so a
    countdown never outlives its wait, and a failure to tell it never
    replaces the original exception.
    """
    try:
        notify_rate_limit(RateLimitWait(seconds=seconds))
        await wait(seconds)
    except BaseException:
        # Cancellation boundary: ending the countdown must not replace the
        # original failure, a cancellation included.
        with suppress(BaseException):
            notify_rate_limit(RateLimitWait())
        raise
    notify_rate_limit(RateLimitWait())


_OPERATION = TypeAdapter[str](RequestOperation)
_FAILURE = TypeAdapter[str](ExceptionName)
# The status codes HTTP defines; anything else is not traced as one.
_STATUS_CODES = range(100, 600)


def _named(names: TypeAdapter[str], value: str) -> str:
    """``value`` if it is one of ``names``, else "unknown"."""
    try:
        return names.validate_python(value)
    except ValidationError:
        return "unknown"


def trace_request(
    operation: str,
    *,
    seconds: float,
    status: int | None = None,
    failure: BaseException | None = None,
    retry_after: int | None = None,
) -> None:
    """Tell the request observer, when one is installed, of one request that
    has ended: ``status`` its answer's HTTP status, or ``failure`` what
    ended it without one, named by its type only.

    It builds nothing while nobody observes requests, and never raises: a
    provider may trace inside the request itself, where an exception would
    become the request's own and turn a confirmed change into an unknown
    one. A value a trace cannot hold is traced as unknown instead: an
    operation or a failure's type it cannot name as "unknown", a status HTTP
    does not define and a negative wait as None, and a negative time as 0.
    """
    if not requests_observed():
        return
    try:
        trace = RequestTrace(
            operation=_named(_OPERATION, operation),
            seconds=max(0.0, seconds),
            status=status if type(status) is int and status in _STATUS_CODES else None,
            failure=(
                None if failure is None else _named(_FAILURE, type(failure).__name__)
            ),
            retry_after=(
                retry_after if type(retry_after) is int and retry_after >= 0 else None
            ),
        )
    except ValidationError:
        # Trace boundary: a record that still cannot be built is left out,
        # never raised into the request it describes.
        return
    notify_request(trace)
