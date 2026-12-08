"""Date hints, widened for search's day-granular filters, or as the exact
times a request takes."""

from datetime import date, datetime, timedelta

from scorch.providers.models import DateHints


def epoch_bound(instant: datetime | None, *, as_message_ts: bool = False) -> str | None:
    """A request's exact time bound: ``instant``, one of the hints' instants,
    in whole seconds since the epoch, never before it; None without one.

    ``as_message_ts`` writes it as a message timestamp (``1700000000.000000``),
    as history reads take it; otherwise it is whole seconds, as ``files.list``
    takes them.
    """
    if instant is None:
        return None
    seconds = max(0, int(instant.timestamp()))
    return f"{seconds}.000000" if as_message_ts else str(seconds)


def widened(hints: DateHints) -> DateHints:
    """The hints to send Slack's search, whose dates are day-granular,
    widened so the engine's exact bounds stay in charge.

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
