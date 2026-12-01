"""Context-local synchronous observers for rate-limit waits, discovery notes
and progress, and the requests a provider sends.

Each kind of event is one record and has one observer slot: ``observe_*``
scopes a callback (or disables it with None) and restores the previous one on
exit; ``notify_*`` calls the current callback synchronously with the record.
Async tasks inherit the current observer, but changes stay task-local.

A callback's exception is the caller's, not the platform's. ``notify_*``
carries it as ``ObserverFailure``, past every provider's error translation,
and the observer's scope re-raises the original exception.
"""

from collections.abc import Callable, Generator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from scorch.models import Record
from scorch.providers.models import OpaqueId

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


class DiscoveryNote(Record):
    """One thing a provider noticed during discovery, informational.

    ``channel_id`` is the channel it concerns, or None for a search that
    covers every selected channel at once.
    """

    kind: DiscoveryNoteKind
    channel_id: OpaqueId | None = None


class RateLimitWait(Record):
    """A wait the platform's rate limit imposes before a request is sent again.

    ``seconds`` is the wait about to start; None once it has ended, right
    before the request is sent again.
    """

    seconds: int | None = Field(default=None, ge=0)


# What a discovery is doing: listing the workspace's channels to find the
# selected ones, searching or listing for candidates, confirming candidates by
# authoritative reads, or scanning channel history because no search or index
# can find the items.
type DiscoveryStep = Literal["channels", "search", "confirm", "scan"]
# What it counts: the pages of one listing or search that covers every
# selected channel at once, channels, candidates, or the messages a scan has
# read.
type DiscoveryUnit = Literal["pages", "channels", "candidates", "messages"]


class DiscoveryProgress(Record):
    """How far a provider's discovery has come: ``done`` of ``total`` units of
    one step. A provider may report a step more than once as it goes.

    ``total`` is None when the platform does not say how many there are, as
    for a listing that only names its next page.
    """

    step: DiscoveryStep
    unit: DiscoveryUnit
    done: int = Field(ge=0)
    total: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _within_total(self) -> Self:
        if self.total is not None and self.done > self.total:
            raise ValueError("Discovery progress cannot pass its total.")
        return self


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


class _Observer[**Event]:
    """One context-local observer slot."""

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


_rate_limits = _Observer[[RateLimitWait]]("rate_limit_observer")
_discovery_notes = _Observer[[DiscoveryNote]]("discovery_observer")
_progress = _Observer[[DiscoveryProgress]]("discovery_progress_observer")
_requests = _Observer[[RequestTrace]]("request_observer")

# Rate-limit waits: the callback receives a ``RateLimitWait`` with the seconds
# before a wait and one without them when it ends. A provider notifies before
# it waits and before it sends the request again, never after sending: the
# cleanup engine counts an observer failure during a change as "not
# attempted", which is true only if the request was not sent. A provider
# must also preserve an already-unwinding failure or cancellation if the end
# notification fails, rather than masking the original error.
observe_rate_limits = _rate_limits.observe
notify_rate_limit = _rate_limits.notify

# Discovery notes, informational: the callback receives each
# ``DiscoveryNote`` as it happens.
observe_discovery_notes = _discovery_notes.observe
notify_discovery_note = _discovery_notes.notify

# Discovery progress, informational: the callback receives a
# ``DiscoveryProgress`` after each page or channel a provider has finished.
observe_discovery_progress = _progress.observe
notify_discovery_progress = _progress.notify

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
