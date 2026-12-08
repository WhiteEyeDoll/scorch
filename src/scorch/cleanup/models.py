from datetime import date, datetime, time, timedelta
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator
from pydantic_core import PydanticCustomError

from scorch.errors import SafeCode
from scorch.models import OMIT_FALSY, OMIT_NONE, Record
from scorch.providers.models import (
    DateHints,
    File,
    FileShare,
    Identity,
    Ineligibility,
    Limitation,
    Message,
    OpaqueId,
    ProviderName,
    Reaction,
    UtcTimestamp,
)
from scorch.values import DisplayText, unique_by


class TimeBounds(Record):
    """When an item may have been created, in UTC; no limit means all dates.

    Items from ``start``, included, up to ``end``, excluded, qualify. Limits
    that leave no time between them are refused with the error type
    ``no_time_between``, so a caller can word it for its own options.
    """

    start: UtcTimestamp | None = None
    end: UtcTimestamp | None = None

    @property
    def hints(self) -> DateHints:
        """The days a provider may filter by, never narrower than these bounds."""
        return DateHints(before=self._provider_before, after=self._provider_after)

    @property
    def _provider_before(self) -> date | None:
        if self.end is None:
            return None
        day = self.end.date()
        if self.end.time() == time.min:
            return day
        # Providers accept excluded dates, so round up to keep same-day
        # candidates. At date.max an unbounded request is the only safe superset.
        return day + timedelta(days=1) if day < date.max else None

    @property
    def _provider_after(self) -> date | None:
        # The day before start's own day ends at or before start, so nothing
        # from start onwards is filtered out. At date.min no such day exists.
        if self.start is None or self.start.date() == date.min:
            return None
        return self.start.date() - timedelta(days=1)

    def contains(self, instant: datetime) -> bool:
        return (self.start is None or instant >= self.start) and (
            self.end is None or instant < self.end
        )

    @model_validator(mode="after")
    def _leave_time(self) -> Self:
        if self.start is not None and self.end is not None and self.start >= self.end:
            raise PydanticCustomError(
                "no_time_between", "Cleanup start must be earlier than its end."
            )
        return self


# One item of a subject, as refusals and failure records name it.
type ItemNoun = Literal["message", "file", "reaction"]
# What a failure is of: an item of a subject, or a share of a file, which a
# file plan removes as an item of its own.
type FailureKind = Literal["message", "file", "file_share", "reaction"]


# How a message cleanup changes each message: delete it; redact its content;
# delete it, redacting it when the platform definitively refuses deletion; or
# redact it, deleting it when the platform definitively refuses the edit.
type MessageAction = Literal["delete", "redact", "delete_or_redact", "redact_or_delete"]


# No limits: every date.
ALL_DATES = TimeBounds()


class IneligibleCount(Record):
    """How many of a plan's ineligible items the provider gave one reason for."""

    reason: Ineligibility
    count: int = Field(ge=1)


class Plan(Record):
    """What every plan shares: its provider, identity, time bounds, and the
    provider's limitations for its subject.

    ``ineligible`` counts the user's own items in scope and inside the bounds
    that cannot be changed: the provider marked them not deletable, or their
    listed versions disagreed. ``ineligible_reasons`` counts those the
    provider said why for, by reason; the rest it did not explain.
    """

    provider: ProviderName
    identity: Identity
    bounds: TimeBounds = ALL_DATES
    ineligible: int = Field(default=0, ge=0)
    ineligible_reasons: Annotated[
        tuple[IneligibleCount, ...],
        unique_by(lambda entry: entry.reason, "Each reason is counted once."),
    ] = ()
    # What the provider declared it cannot check or do for this subject.
    limitations: tuple[Limitation, ...] = ()

    @model_validator(mode="after")
    def _reasons_are_counted(self) -> Self:
        if sum(entry.count for entry in self.ineligible_reasons) > self.ineligible:
            raise ValueError("A plan explains no more items than it counts ineligible.")
        return self


class FailureCause(Record):
    """Why one item failed: what every failure record holds besides the item.

    ``uncertain`` and ``reason`` are serialized only when set.
    """

    # Anything that is not a short code-shaped string becomes unknown_error,
    # so every failure is safe to print.
    code: SafeCode
    # The request was sent but never confirmed or refused: the item may have
    # changed. Such a request is never sent again.
    uncertain: Annotated[bool, OMIT_FALSY] = False
    # The provider's own words for the refusal, safe to show, when it gave any.
    reason: Annotated[DisplayText | None, OMIT_NONE] = None


class ItemFailure(FailureCause):
    """A failed item: a ``FailureCause`` and the item's own identifiers.

    Construct one of the kinds below with ``of``; ``kind`` tells them apart,
    and each kind carries only its own item's identifiers. Each kind fixes
    ``kind`` to its own ``FailureKind``.
    """

    kind: FailureKind

    @classmethod
    def of(cls, cause: FailureCause, **identifiers: str) -> Self:
        """This kind of failure for the item ``identifiers`` name, from ``cause``."""
        return cls(
            # The kind's own noun, passed by name so no identifier stands in
            # for it.
            kind=cls.model_fields["kind"].default,
            code=cause.code,
            uncertain=cause.uncertain,
            reason=cause.reason,
            **identifiers,
        )


class MessageFailure(ItemFailure):
    """A message that could not be deleted or redacted."""

    kind: Literal["message"] = "message"
    channel_id: OpaqueId
    message_id: OpaqueId


class FileFailure(ItemFailure):
    """A file that could not be deleted; files belong to no single channel."""

    kind: Literal["file"] = "file"
    file_id: OpaqueId


class FileShareFailure(ItemFailure):
    """A share of a file that could not be removed: the file, and the channel
    and message that hold it there."""

    kind: Literal["file_share"] = "file_share"
    file_id: OpaqueId
    channel_id: OpaqueId
    message_id: OpaqueId


class ReactionFailure(ItemFailure):
    """A reaction that could not be removed: its message and emoji name.

    The emoji's name is content, so serialization leaves it out; the channel
    and message identify where the reaction was.
    """

    kind: Literal["reaction"] = "reaction"
    channel_id: OpaqueId
    message_id: OpaqueId
    name: Annotated[str | None, Field(exclude=True, repr=False)] = None


type AnyFailure = MessageFailure | FileFailure | FileShareFailure | ReactionFailure


# How a run counts one item's change: deleted (for a reaction, removed),
# redacted, removed (a file share taken out of a channel), already gone, or
# failed. A result and every progress snapshot have a count of each.
type Outcome = Literal["deleted", "redacted", "removed", "already_gone", "failed"]

# What a run reports at each step: that it starts, the change it is making,
# an item's outcome, and how it ended.
type CleanupProgressStatus = (
    Literal[
        "starting",
        "deleting",
        "redacting",
        "removing",
        "stopped",
        "cancelled",
        "complete",
    ]
    | Outcome
)


class CleanupProgress(Record):
    """Immutable known-outcome counts; processed excludes unattempted items.

    ``item`` is the item being changed; None at ``starting`` and ``complete``.
    It holds a ``CleanupResult``'s counts, with ``processed`` as a field, and
    adds the status and item but leaves out the failure records, which only
    the result collects.
    """

    eligible: int = Field(ge=0)
    processed: int = Field(ge=0)
    deleted: int = Field(ge=0)
    redacted: int = Field(ge=0)
    removed: int = Field(ge=0)
    already_gone: int = Field(ge=0)
    failed: int = Field(ge=0)
    status: CleanupProgressStatus
    item: Message | File | FileShare | Reaction | None = None


class CleanupResult(Record):
    """The outcome counts of one run, or of the part a stopped run finished.

    Unlike ``CleanupProgress``, which the engine builds from these counts, it
    holds the failure records and no status or item: one for each failure
    counted.
    """

    eligible: int = Field(ge=0)
    deleted: int = Field(default=0, ge=0)
    redacted: int = Field(default=0, ge=0)
    # Shares of files removed from a channel, the files kept elsewhere; left
    # out of a document while none were.
    removed: Annotated[int, OMIT_FALSY] = Field(default=0, ge=0)
    already_gone: int = Field(default=0, ge=0)
    failed: int = Field(default=0, ge=0)
    # Each failure is exactly one of the kinds, chosen by ``kind``.
    failures: tuple[Annotated[AnyFailure, Field(discriminator="kind")], ...] = ()

    @property
    def processed(self) -> int:
        """Items with a known outcome, failures included."""
        return (
            self.deleted
            + self.redacted
            + self.removed
            + self.already_gone
            + self.failed
        )

    @property
    def unattempted(self) -> int:
        """Items never tried because the run stopped first; not failures."""
        return self.eligible - self.processed

    @model_validator(mode="after")
    def _a_record_per_failure(self) -> Self:
        if self.failed != len(self.failures):
            raise ValueError("A cleanup result records each failure it counts.")
        if self.processed > self.eligible:
            raise ValueError("A cleanup result counts no more outcomes than items.")
        return self
