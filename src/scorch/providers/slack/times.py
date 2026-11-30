"""Date hints widened for Slack's filters, and the bounds that carry them."""

from datetime import UTC, date, datetime, time, timedelta

from scorch.providers.models import DateHints


def day_start(day: date | None, *, as_message_ts: bool = False) -> str | None:
    """A request's time bound: the start of ``day`` in seconds since the epoch,
    never before it; None without a day.

    ``as_message_ts`` writes it as a message timestamp (``1700000000.000000``), as
    history reads take it; otherwise it is whole seconds, as ``files.list``
    takes them.
    """
    if day is None:
        return None
    start = datetime.combine(day, time.min, tzinfo=UTC)
    seconds = max(0, int(start.timestamp()))
    return f"{seconds}.000000" if as_message_ts else str(seconds)


def widened(hints: DateHints) -> DateHints:
    """The hints to send Slack, widened so the engine's exact bounds stay in charge.

    ``before`` moves a day later and ``after`` two days earlier, which covers
    an excluded local day plus any timezone offset. A limit that cannot be
    widened (the last supported date, or the first two) is dropped: an
    unbounded request is the only safe superset there.
    """
    before, after = hints.before, hints.after
    return DateHints(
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
