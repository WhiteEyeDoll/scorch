"""Time bounds, widened for search's day-granular filters, or as the exact
times a request takes."""

from datetime import UTC, date, datetime, time, timedelta

from scorch.models import Record
from scorch.providers.models import Day, TimeBounds

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_SECOND = timedelta(seconds=1)


def _since_epoch(instant: datetime) -> timedelta:
    """How long after the epoch ``instant`` is, never before it."""
    return max(instant - _EPOCH, timedelta())


def epoch_seconds(instant: datetime | None, *, rounded_up: bool = False) -> str | None:
    """``instant``, one of the bounds' exact limits, in whole seconds since
    the epoch, as ``files.list`` takes a bound: rounded down for a start, and
    up for an end (``rounded_up``), so that no instant inside the limits is
    left out; None without one."""
    if instant is None:
        return None
    seconds, rest = divmod(_since_epoch(instant), _SECOND)
    return str(seconds + 1 if rounded_up and rest else seconds)


def message_ts(instant: datetime | None) -> str | None:
    """``instant``, one of the bounds' exact limits, as the message timestamp
    a history read takes as a bound (``1700000000.123456``), to the
    microsecond; None without one."""
    if instant is None:
        return None
    seconds, rest = divmod(_since_epoch(instant), _SECOND)
    return f"{seconds}.{rest.microseconds:06d}"


class SearchDays(Record):
    """The days a search's ``before:`` and ``after:`` filters name, each
    excluded; None leaves that side open."""

    before: Day | None = None
    after: Day | None = None


def _first_day_after(end: datetime | None) -> date | None:
    """The first UTC day the bounds leave out entirely: the day of ``end``,
    or the day after it when ``end`` is not midnight, so that no instant
    before ``end`` is on it. None without ``end``, or when no later day
    exists, where only an unbounded read is safe."""
    if end is None:
        return None
    day = end.date()
    if end.time() == time.min:
        return day
    return day + timedelta(days=1) if day < date.max else None


def _last_day_before(start: datetime | None) -> date | None:
    """The last UTC day before the bounds: the day before ``start``'s own,
    which ends at or before it. None without ``start``, or when no earlier
    day exists."""
    if start is None or start.date() == date.min:
        return None
    return start.date() - timedelta(days=1)


def widened(bounds: TimeBounds) -> SearchDays:
    """The days to send Slack's search, whose dates are day-granular,
    widened so the engine's exact bounds stay in charge.

    The bounds first round outwards to the whole UTC days they leave out.
    Then ``before`` moves a day later and ``after`` two days earlier, which
    covers an excluded local day plus any timezone offset. A limit that
    cannot be widened (the last supported date, or the first two) is
    dropped: an unbounded request is the only safe superset there.
    """
    before, after = _first_day_after(bounds.end), _last_day_before(bounds.start)
    return SearchDays(
        before=(
            before + timedelta(days=1)
            if before is not None and before < date.max
            else None
        ),
        after=(
            after - timedelta(days=2)
            if after is not None and after >= date.min + timedelta(days=2)
            else None
        ),
    )
