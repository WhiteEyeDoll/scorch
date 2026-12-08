"""Date hints as the bounds of a narrow read."""

from datetime import UTC, date, datetime, time, timedelta

from scorch.models import Record
from scorch.providers.models import DateHints, UtcTimestamp


class ReadWindow(Record):
    """Where a narrow read starts and stops: from ``start``, or the oldest
    message, to the newest, or no further than the first page that reaches
    ``stop``. Messages past ``stop`` may be read too; the engine filters."""

    start: UtcTimestamp | None = None
    stop: UtcTimestamp | None = None


# A read of the whole narrow.
WHOLE = ReadWindow()


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time(), tzinfo=UTC)


def within(hints: DateHints) -> ReadWindow:
    """The window a narrow read takes for ``hints``; each hint excludes its
    own day, and reading more is fine, the engine filters."""
    return ReadWindow(
        start=None
        if hints.after is None
        else _midnight(hints.after) + timedelta(days=1),
        stop=None if hints.before is None else _midnight(hints.before),
    )
