"""Time bounds: the model's rules, the provider's date hints, exact limits.

test_subjects.py checks that apply refuses narrowed bounds and items outside
them. Here: what the model refuses, the hints a provider gets, limits exact to
the microsecond, and bounds a caller changed after validation, once per
subject. How the CLI's dates and times become bounds is in
tests/cli/test_date_limits.py.
"""

from datetime import UTC, date, datetime, timedelta, timezone, tzinfo

import pytest
from pydantic import ValidationError

from scorch.cleanup import CleanupProgress, TimeBounds
from scorch.errors import ChatError
from scorch.providers.models import DateHints, File, Message, Reaction
from tests.support.items import noon
from tests.support.providers import Bypass, bypass_validation
from tests.support.subjects import Plan, Subject, changes, planned, subjects

CUTOFF = datetime(2025, 1, 2, 12, 34, 56, 123456, tzinfo=UTC)
MICROSECOND = timedelta(microseconds=1)
START = datetime(2025, 1, 2, tzinfo=UTC)
PLUS_TWO = timezone(timedelta(hours=2))


class UnawareTimezone(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return None


INVALID_INSTANTS = [
    datetime(2025, 1, 1),  # noqa: DTZ001 - naive on purpose
    datetime(2025, 1, 1, tzinfo=UnawareTimezone()),
    date(2025, 1, 1),
    "2025-01-01T00:00:00Z",
    1735689600,
    True,
]
INVALID_RANGES = [
    {"start": START, "end": START},
    {"start": START, "end": START - MICROSECOND},
    {"start": START, "end": START - timedelta(days=1)},
    # The same instants, written in another time zone.
    {"start": START, "end": datetime(2025, 1, 2, 2, tzinfo=PLUS_TWO)},
    {"start": START, "end": datetime(2025, 1, 2, 0, 30, tzinfo=PLUS_TWO)},
]
INVALID_LIMITS = [
    {field: instant} for field in ("start", "end") for instant in INVALID_INSTANTS
]
INVALID_BOUNDS = [*INVALID_LIMITS, *INVALID_RANGES]


def at(subject: Subject, key: int, instant: datetime) -> Message | File | Reaction:
    """The subject's item with key ``key``, created at the UTC ``instant``."""
    return subject.item(key, "me").model_copy(update={"created_at": instant})


def shifted(instant: datetime | None, delta: timedelta) -> datetime | None:
    """``instant`` moved by ``delta``, or None outside the representable range."""
    if instant is None:
        return None
    try:
        return instant + delta
    except OverflowError:
        return None


def rebound(plan: Plan, bypass: Bypass, **limits: object) -> Plan:
    """``plan`` with changed bounds, skipping their validation."""
    bounds = bypass_validation(plan.bounds, limits, bypass)
    return plan.model_copy(update={"bounds": bounds})


@pytest.mark.parametrize("limits", INVALID_LIMITS)
def test_bounds_refuse_limits_that_are_not_aware_datetimes(limits):
    (field,) = limits
    with pytest.raises(ValidationError, match=field):
        TimeBounds.model_validate(limits)


@pytest.mark.parametrize("limits", INVALID_RANGES)
def test_bounds_that_leave_no_time_between_their_limits_are_refused(limits):
    with pytest.raises(ValidationError, match="start must") as caught:
        TimeBounds(**limits)
    assert caught.value.errors()[0]["type"] == "no_time_between"


@pytest.mark.parametrize(
    "start", [START, START.astimezone(timezone(timedelta(hours=-11)))]
)
def test_the_start_is_included_and_the_end_excluded(start):
    bounds = TimeBounds(start=start, end=START + timedelta(hours=1))
    assert not bounds.contains(START - MICROSECOND)
    assert bounds.contains(START)
    assert bounds.contains(START + timedelta(hours=1) - MICROSECOND)
    assert not bounds.contains(START + timedelta(hours=1))


@pytest.mark.parametrize("limits", INVALID_BOUNDS)
@subjects
async def test_discovery_refuses_invalid_bounds_before_any_provider_call(
    subject, limits
):
    provider = subject.provider([1, 2, 3])
    with pytest.raises(ChatError):
        await subject.engine(provider).discover(
            ["C1"], bounds=TimeBounds.model_construct(**limits)
        )
    assert provider.log == []


@pytest.mark.parametrize("bypass", ["copy", "construct"])
@pytest.mark.parametrize("limits", INVALID_BOUNDS)
@subjects
async def test_apply_refuses_bounds_changed_without_validation_before_any_call(
    subject, limits, bypass
):
    _, plan = await planned(subject)
    provider = subject.provider([1, 2, 3])
    events: list[CleanupProgress] = []
    with pytest.raises(ChatError, match=f"^Invalid {subject.label}\\.$"):
        await subject.engine(provider).apply(
            rebound(plan, bypass, **({"end": None} | limits)),
            on_progress=events.append,
        )
    assert provider.log == events == []


@subjects
async def test_apply_accepts_an_exact_cutoff_given_in_another_time_zone(subject):
    provider, plan = await planned(subject)
    # Just after the last item, as a local time on another calendar date.
    local = (noon(3) + MICROSECOND).astimezone(timezone(timedelta(hours=-14)))
    await subject.engine(provider).apply(rebound(plan, "copy", end=local))
    assert provider.changes == changes(subject, "1", "2", "3")


@pytest.mark.parametrize("filter_dates", [False, True])
@pytest.mark.parametrize(
    ("limits", "hints"),
    [
        pytest.param({"end": CUTOFF}, DateHints(before=date(2025, 1, 3)), id="end"),
        pytest.param(
            {"end": START}, DateHints(before=date(2025, 1, 2)), id="end-at-midnight"
        ),
        pytest.param(
            {"end": START + MICROSECOND},
            DateHints(before=date(2025, 1, 3)),
            id="end-just-after-midnight",
        ),
        # Rounding follows the UTC day and time, not the local calendar.
        pytest.param(
            {"end": datetime(2025, 1, 2, 0, 30, tzinfo=PLUS_TWO)},
            DateHints(before=date(2025, 1, 2)),
            id="end-local-day-after",
        ),
        pytest.param(
            {"end": datetime(2025, 1, 2, 2, tzinfo=PLUS_TWO)},
            DateHints(before=date(2025, 1, 2)),
            id="end-utc-midnight",
        ),
        pytest.param(
            {"end": datetime(2025, 12, 31, 23, 59, tzinfo=UTC)},
            DateHints(before=date(2026, 1, 1)),
            id="end-year-end",
        ),
        pytest.param(
            {"end": datetime(9999, 12, 31, tzinfo=UTC)},
            DateHints(before=date.max),
            id="end-last-day",
        ),
        # No later day exists: only an unbounded request is a safe superset.
        pytest.param(
            {"end": datetime.max.replace(tzinfo=UTC)}, DateHints(), id="end-max"
        ),
        pytest.param(
            {"end": datetime.min.replace(tzinfo=UTC)},
            DateHints(before=date.min),
            id="end-min",
        ),
        # The day before the start's own day ends at or before the start.
        pytest.param(
            {"start": START}, DateHints(after=date(2025, 1, 1)), id="start-midnight"
        ),
        pytest.param(
            {"start": CUTOFF}, DateHints(after=date(2025, 1, 1)), id="start-in-day"
        ),
        pytest.param(
            {"start": datetime(2025, 1, 2, 1, tzinfo=PLUS_TWO)},
            DateHints(after=date(2024, 12, 31)),
            id="start-local-day-after",
        ),
        pytest.param(
            {"start": datetime(1, 1, 2, tzinfo=UTC)},
            DateHints(after=date.min),
            id="start-second-day",
        ),
        # No earlier day exists: only an unbounded request is a safe superset.
        pytest.param(
            {"start": datetime.min.replace(tzinfo=UTC)}, DateHints(), id="start-min"
        ),
        pytest.param(
            {"start": START, "end": datetime(2025, 1, 3, tzinfo=UTC)},
            DateHints(before=date(2025, 1, 3), after=date(2025, 1, 1)),
            id="start-end",
        ),
        # Both limits may fall on the same UTC date.
        pytest.param(
            {
                "start": datetime(2025, 1, 2, 0, 0, 1, tzinfo=UTC),
                "end": datetime(
                    2025, 1, 2, 6, 30, tzinfo=timezone(timedelta(hours=5, minutes=30))
                ),
            },
            DateHints(before=date(2025, 1, 3), after=date(2025, 1, 1)),
            id="same-day",
        ),
    ],
)
@subjects
async def test_limits_are_exact_and_the_provider_hints_never_narrower(
    subject, limits, hints, filter_dates
):
    bounds = TimeBounds(**limits)
    # Either side of each limit: the lower one is included, the upper excluded.
    points = [
        (shifted(bounds.start, -MICROSECOND), False),
        (bounds.start, True),
        (shifted(bounds.start, MICROSECOND), True),
        (shifted(bounds.end, -MICROSECOND), True),
        (bounds.end, False),
        (shifted(bounds.end, MICROSECOND), False),
    ]
    present = [
        (instant, included) for instant, included in points if instant is not None
    ]
    provider = subject.provider([])
    getattr(provider, subject.items_field).extend(
        at(subject, key, instant) for key, (instant, _) in enumerate(present, 1)
    )
    expected = [str(key) for key, (_, included) in enumerate(present, 1) if included]
    # A provider that filters by the hints must still return every candidate.
    provider.honour_hints = filter_dates
    engine = subject.engine(provider)
    plan = await engine.discover(["C1"], bounds=bounds)
    assert [listing.hints for listing in provider.listings] == [hints]
    assert [
        subject.key(item) for item in getattr(plan, subject.items_field)
    ] == expected
    await engine.apply(plan)
    assert provider.changes == changes(subject, *expected)


@subjects
async def test_a_range_of_one_microsecond_admits_neither_neighbour(subject):
    provider = subject.provider([])
    end = START + MICROSECOND
    getattr(provider, subject.items_field).extend(
        [at(subject, 1, START - MICROSECOND), at(subject, 2, end)]
    )
    plan = await subject.engine(provider).discover(
        ["C1"], bounds=TimeBounds(start=START, end=end)
    )
    assert getattr(plan, subject.items_field) == ()
