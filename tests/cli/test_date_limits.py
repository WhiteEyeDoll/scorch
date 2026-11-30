"""--before and --after values: a UTC date, or a time in UTC or at an offset.

A date excludes its whole UTC day and a time only its own instant, so
--before gives the instant the value names and --after the first one after
it. What the CLI does with an invalid value is in tests/cli/cleanup/test_errors.py.
"""

from datetime import UTC, datetime, timedelta

import pytest

from scorch.cli.parsers import parse_after, parse_instant

MICROSECOND = timedelta(microseconds=1)


@pytest.mark.parametrize(
    ("value", "instant"),
    [
        ("2026-03-15", datetime(2026, 3, 15, tzinfo=UTC)),
        ("2026-03-15T14:30", datetime(2026, 3, 15, 14, 30, tzinfo=UTC)),
        ("2026-03-15T14:30:45", datetime(2026, 3, 15, 14, 30, 45, tzinfo=UTC)),
        ("2026-03-15T14:30Z", datetime(2026, 3, 15, 14, 30, tzinfo=UTC)),
        ("2026-03-15T14:30+02:00", datetime(2026, 3, 15, 12, 30, tzinfo=UTC)),
        ("2026-03-15T14:30-00:00", datetime(2026, 3, 15, 14, 30, tzinfo=UTC)),
        # An offset can move the instant to another UTC date.
        ("2026-03-15T01:00+05:30", datetime(2026, 3, 14, 19, 30, tzinfo=UTC)),
        ("2026-03-15T23:00-02:00", datetime(2026, 3, 16, 1, tzinfo=UTC)),
        ("0001-01-01", datetime(1, 1, 1, tzinfo=UTC)),
        ("9999-12-31T23:59:59", datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC)),
    ],
)
def test_a_value_names_a_utc_instant(value, instant):
    parsed = parse_instant(value)
    assert parsed == instant
    assert parsed.tzinfo is UTC


@pytest.mark.parametrize(
    ("value", "start"),
    [
        ("2024-01-31", datetime(2024, 2, 1, tzinfo=UTC)),
        ("2024-02-28", datetime(2024, 2, 29, tzinfo=UTC)),
        ("2024-02-29", datetime(2024, 3, 1, tzinfo=UTC)),
        ("2023-02-28", datetime(2023, 3, 1, tzinfo=UTC)),
        ("2024-12-31", datetime(2025, 1, 1, tzinfo=UTC)),
    ],
)
def test_after_a_date_the_first_instant_is_the_next_midnight(value, start):
    assert parse_after(value) == start


@pytest.mark.parametrize(
    "value", ["2026-03-15T14:30", "2026-03-15T16:30+02:00", "2026-03-15T00:00Z"]
)
def test_after_a_time_the_first_instant_is_the_next_microsecond(value):
    assert parse_after(value) == parse_instant(value) + MICROSECOND
