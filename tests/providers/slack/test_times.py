"""Time bounds as Slack's requests take them: search's widened days."""

from datetime import UTC, date, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from scorch.providers.models import TimeBounds
from scorch.providers.slack.times import SearchDays, widened

START = datetime(2025, 1, 2, tzinfo=UTC)
CUTOFF = datetime(2025, 1, 2, 12, 34, 56, 123456, tzinfo=UTC)
PLUS_TWO = timezone(timedelta(hours=2))


@pytest.mark.parametrize(
    ("limits", "days"),
    [
        # The day the end leaves out, one day later for time zones.
        pytest.param({"end": CUTOFF}, SearchDays(before=date(2025, 1, 4)), id="end"),
        pytest.param(
            {"end": START}, SearchDays(before=date(2025, 1, 3)), id="end-at-midnight"
        ),
        pytest.param(
            {"end": START + timedelta(microseconds=1)},
            SearchDays(before=date(2025, 1, 4)),
            id="end-just-after-midnight",
        ),
        # Rounding follows the UTC day and time, not the local calendar.
        pytest.param(
            {"end": datetime(2025, 1, 2, 0, 30, tzinfo=PLUS_TWO)},
            SearchDays(before=date(2025, 1, 3)),
            id="end-local-day-after",
        ),
        pytest.param(
            {"end": datetime(2025, 1, 2, 2, tzinfo=PLUS_TWO)},
            SearchDays(before=date(2025, 1, 3)),
            id="end-utc-midnight",
        ),
        pytest.param(
            {"end": datetime(2025, 12, 31, 23, 59, tzinfo=UTC)},
            SearchDays(before=date(2026, 1, 2)),
            id="end-year-end",
        ),
        # No later day exists: only an unbounded search is a safe superset.
        pytest.param(
            {"end": datetime(9999, 12, 31, tzinfo=UTC)}, SearchDays(), id="end-last-day"
        ),
        pytest.param(
            {"end": datetime.max.replace(tzinfo=UTC)}, SearchDays(), id="end-max"
        ),
        pytest.param(
            {"end": datetime.min.replace(tzinfo=UTC)},
            SearchDays(before=date.min + timedelta(days=1)),
            id="end-min",
        ),
        # The day before the start's own day ends at or before the start; two
        # more days cover time zones.
        pytest.param(
            {"start": START}, SearchDays(after=date(2024, 12, 30)), id="start-midnight"
        ),
        pytest.param(
            {"start": CUTOFF}, SearchDays(after=date(2024, 12, 30)), id="start-in-day"
        ),
        pytest.param(
            {"start": datetime(2025, 1, 2, 1, tzinfo=PLUS_TWO)},
            SearchDays(after=date(2024, 12, 29)),
            id="start-local-day-after",
        ),
        pytest.param(
            {"start": datetime(1, 1, 4, tzinfo=UTC)},
            SearchDays(after=date.min),
            id="start-fourth-day",
        ),
        # No earlier day exists: only an unbounded search is a safe superset.
        pytest.param(
            {"start": datetime(1, 1, 2, tzinfo=UTC)},
            SearchDays(),
            id="start-second-day",
        ),
        pytest.param(
            {"start": datetime.min.replace(tzinfo=UTC)}, SearchDays(), id="start-min"
        ),
        pytest.param({}, SearchDays(), id="all-dates"),
        pytest.param(
            {"start": START, "end": datetime(2025, 1, 3, tzinfo=UTC)},
            SearchDays(before=date(2025, 1, 4), after=date(2024, 12, 30)),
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
            SearchDays(before=date(2025, 1, 4), after=date(2024, 12, 30)),
            id="same-day",
        ),
    ],
)
def test_search_days_round_outwards_and_widen_for_time_zones(limits, days):
    assert widened(TimeBounds(**limits)) == days


class _Day(date):
    pass


@pytest.mark.parametrize(
    "value",
    [
        "2024-01-01 private-secret",
        datetime(2024, 1, 1),  # noqa: DTZ001 - naive on purpose
        _Day(2024, 1, 1),
        True,
        1,
    ],
)
@pytest.mark.parametrize("limit", ["before", "after"])
def test_search_days_take_only_plain_dates_and_hide_the_input(limit, value):
    with pytest.raises(ValidationError) as caught:
        SearchDays.model_validate({limit: value})
    assert "private-secret" not in str(caught.value)
