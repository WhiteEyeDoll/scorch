"""--older-than and --newer-than durations: fixed hours, days, and weeks;
calendar months and years."""

from datetime import UTC, datetime

import pytest

from scorch.cli.parsers import parse_duration


def _at(year: int, month: int, day: int) -> datetime:
    return datetime(year, month, day, 13, 45, 30, 123, tzinfo=UTC)


@pytest.mark.parametrize(
    ("duration", "moment", "cutoff"),
    [
        ("24h", _at(2027, 3, 1), _at(2027, 2, 28)),
        # Hours, days, and weeks are fixed lengths, whatever the calendar.
        ("2d", _at(2028, 3, 1), _at(2028, 2, 28)),
        ("3d", _at(2028, 3, 1), _at(2028, 2, 27)),
        ("2w", _at(2028, 3, 1), _at(2028, 2, 16)),
        ("1w", _at(2027, 1, 3), _at(2026, 12, 27)),
        # Months keep the day and the time of day.
        ("1m", _at(2027, 6, 15), _at(2027, 5, 15)),
        ("1m", _at(2027, 1, 15), _at(2026, 12, 15)),
        ("18m", _at(2027, 6, 15), _at(2025, 12, 15)),
        # A shorter month takes its last day, reaching further back.
        ("1m", _at(2027, 3, 31), _at(2027, 2, 28)),
        ("1m", _at(2028, 3, 31), _at(2028, 2, 29)),
        ("1m", _at(2027, 5, 31), _at(2027, 4, 30)),
        # The earliest month is reachable; one more overflows (see below).
        ("1m", _at(1, 2, 28), _at(1, 1, 28)),
        # Years are twelve months, so a leap day becomes 28 February.
        ("1y", _at(2027, 6, 15), _at(2026, 6, 15)),
        ("1y", _at(2028, 2, 29), _at(2027, 2, 28)),
        ("4y", _at(2028, 2, 29), _at(2024, 2, 29)),
        ("12m", _at(2028, 2, 29), _at(2027, 2, 28)),
    ],
)
def test_a_duration_moves_a_moment_back(duration, moment, cutoff):
    assert parse_duration(duration).end_before(moment) == cutoff
    # A start moves back alike wherever the earlier month has the day.
    if moment.day == cutoff.day:
        assert parse_duration(duration).start_before(moment) == cutoff


def _midnight(year: int, month: int, day: int) -> datetime:
    return datetime(year, month, day, tzinfo=UTC)


@pytest.mark.parametrize(
    ("duration", "moment", "cutoff"),
    [
        # A shorter month gives the start of the next one, reaching less far.
        ("1m", _at(2027, 3, 31), _midnight(2027, 3, 1)),
        ("1m", _at(2028, 3, 31), _midnight(2028, 3, 1)),
        ("1m", _at(2027, 5, 31), _midnight(2027, 5, 1)),
        ("1y", _at(2028, 2, 29), _midnight(2027, 3, 1)),
        ("12m", _at(2028, 2, 29), _midnight(2027, 3, 1)),
    ],
)
def test_a_start_past_a_short_months_end_moves_forward(duration, moment, cutoff):
    assert parse_duration(duration).start_before(moment) == cutoff


@pytest.mark.parametrize(
    ("duration", "moment"),
    [
        ("1m", _at(1, 1, 31)),
        ("1y", _at(1, 12, 31)),
        ("2026y", _at(2026, 1, 1)),
        ("99999999999999999999m", _at(2026, 1, 1)),
    ],
)
def test_a_calendar_duration_before_year_one_overflows(duration, moment):
    with pytest.raises(OverflowError):
        parse_duration(duration).end_before(moment)
    with pytest.raises(OverflowError):
        parse_duration(duration).start_before(moment)
