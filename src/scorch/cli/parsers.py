import os
import re
from calendar import monthrange
from collections.abc import Mapping, Sequence
from datetime import MINYEAR, UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Literal, TypeAliasType

import typer
from pydantic import TypeAdapter

from scorch.application.config import CredentialStore, ThemeMode
from scorch.cli.codes import CliError
from scorch.cli.invocation import OutputMode
from scorch.models import STRICT_ADAPTER_CONFIG, Record
from scorch.providers.values import TIMEOUT_RULE, channel_references, validate_timeout
from scorch.values import Choice


class OptionError(typer.BadParameter):
    """An option value Scorch's own parser refused, described without the value.

    ``requirement`` completes "--flag ...", for example "must be a positive
    whole number." Click's own messages can quote what was typed (paths,
    tokens pasted into the wrong place), so only these reach a report.
    """

    def __init__(self, requirement: str) -> None:
        super().__init__(requirement)
        self.requirement = requirement


def option_references(
    values: Sequence[str], *, flag: str, advice: str | None = None
) -> tuple[str, ...]:
    """The channel references ``flag`` was given, stripped and without repeats.

    A blank one is refused as ``invalid_options``, then ``advice`` if any.
    """
    checked = channel_references(values)
    if checked is None:
        message = f"{flag} values must be nonempty references."
        raise CliError(
            f"{message} {advice}" if advice else message, code="invalid_options"
        )
    return tuple(checked)


def parse_timeout(value: str) -> float:
    try:
        return validate_timeout(float(value))
    except ValueError:
        raise OptionError(f"{TIMEOUT_RULE}.") from None


class OptionChoice[Member: str](Choice[Member]):
    """An option that takes one value of a ``Literal`` alias: its metavar and
    its refusal come from the alias too."""

    def __init__(self, members: TypeAliasType) -> None:
        super().__init__(members)
        # As --help shows it: auto|table|json.
        self.metavar = "|".join(self.values)

    def parse(self, value: str) -> Member:
        """``value`` as one of the values, or the option's refusal."""
        chosen = self.find(value)
        if chosen is None:
            raise OptionError(f"must be {self.listed}.")
        return chosen


CREDENTIAL_STORES = OptionChoice[CredentialStore](CredentialStore)
OUTPUT_MODES = OptionChoice[OutputMode](OutputMode)
THEME_MODES = OptionChoice[ThemeMode](ThemeMode)


def parse_count(value: str) -> int:
    """A positive whole number, as for the cleanup caps."""
    if not re.fullmatch(r"[0-9]{1,18}", value) or int(value) < 1:
        raise OptionError("must be a positive whole number.")
    return int(value)


def parse_config_dir(value: str | Path) -> Path:
    """A directory path; an existing one must be readable, as Click's Path checked."""
    path = Path(value)
    if path.exists() and not os.access(path, os.R_OK):
        raise OptionError(
            "must be a directory you can read; check its permissions (in a "
            "container, the mount's user mapping)."
        )
    return path


# h, d, w: hours, days, weeks; m, y: calendar months and years.
type DurationUnit = Literal["h", "d", "w", "m", "y"]
_DURATION = re.compile(r"([1-9][0-9]*)([hdwmy])")
_DURATION_MESSAGE = "must be a positive duration such as 24h, 30d, 4w, 6m, or 1y."
_HOURS: Mapping[DurationUnit, int] = MappingProxyType({"h": 1, "d": 24, "w": 7 * 24})
_MONTHS: Mapping[DurationUnit, int] = MappingProxyType({"m": 1, "y": 12})
_UNIT = TypeAdapter[DurationUnit](DurationUnit, config=STRICT_ADAPTER_CONFIG)


class Duration(Record):
    """An ``--older-than`` or ``--newer-than`` duration: as typed, for the
    report, and its parts.

    Its magnitude is checked only when the cutoff is computed, where a
    duration too long for the calendar is a date error, not a usage error.
    """

    text: str
    amount: int
    unit: DurationUnit

    def end_before(self, moment: datetime) -> datetime:
        """``moment`` moved back by this duration, as the excluded end
        ``--older-than`` sets: a month too short for the day of the month
        takes its last day, so 31 March less a month is the last day of
        February. That is earlier than running over into March would be, so
        a short month never selects more. Raises ``OverflowError`` outside
        the supported dates.
        """
        return self._back(moment, past_month_end="last_day")

    def start_before(self, moment: datetime) -> datetime:
        """``moment`` moved back by this duration, as the excluded start
        ``--newer-than`` sets: a month too short for the day of the month
        gives the start of the month after it, so 31 March less a month is
        midnight on 1 March. That is later than any day of February would be,
        so a short month never selects more here either. Raises
        ``OverflowError`` outside the supported dates.
        """
        return self._back(moment, past_month_end="next_month")

    def _back(
        self, moment: datetime, *, past_month_end: Literal["last_day", "next_month"]
    ) -> datetime:
        """``moment`` moved back by this duration. Hours, days, and weeks are
        fixed lengths. Months and years follow the calendar and keep the time
        of day and the day of the month; ``past_month_end`` says what a month
        too short for that day gives."""
        if self.unit in _HOURS:
            return moment - timedelta(hours=self.amount * _HOURS[self.unit])
        months = moment.year * 12 + moment.month - 1 - self.amount * _MONTHS[self.unit]
        year, month = divmod(months, 12)
        if year < MINYEAR:
            raise OverflowError
        last_day = monthrange(year, month + 1)[1]
        if moment.day <= last_day:
            return moment.replace(year=year, month=month + 1)
        if past_month_end == "last_day":
            return moment.replace(year=year, month=month + 1, day=last_day)
        next_year, next_month = divmod(months + 1, 12)
        return datetime(next_year, next_month + 1, 1, tzinfo=moment.tzinfo)


def parse_duration(value: str) -> Duration:
    match = _DURATION.fullmatch(value)
    if match is None:
        raise OptionError(_DURATION_MESSAGE)
    try:
        amount = int(match[1])
    except ValueError:
        # Longer than Python converts: no calendar reaches back that far either.
        raise OptionError(_DURATION_MESSAGE) from None
    # The pattern admits only the units, so this cannot fail.
    return Duration(text=value, amount=amount, unit=_UNIT.validate_python(match[2]))


# A date, or a date and time with optional seconds and UTC offset. Stricter
# than datetime.fromisoformat, which also takes week dates, compact forms, any
# separator character, and 24:00 as the next day's midnight.
_DATE_LIMIT = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
    r"(T([01][0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9])?"
    r"(Z|[+-]([01][0-9]|2[0-3]):[0-5][0-9])?)?"
)
_DATE_LIMIT_MESSAGE = (
    "must be a date (YYYY-MM-DD) or a time (YYYY-MM-DDTHH:MM, optionally with "
    ":SS and Z or an offset such as +02:00) that UTC can represent."
)
# Datetimes resolve microseconds, so one microsecond later is the first
# instant after a time.
_NEXT_INSTANT = timedelta(microseconds=1)
_NEXT_DAY = timedelta(days=1)


def parse_instant(value: str) -> datetime:
    """The UTC instant a date or time starts at: a date's is its midnight.

    As ``--before`` it is the excluded end.
    """
    if not _DATE_LIMIT.fullmatch(value):
        raise OptionError(_DATE_LIMIT_MESSAGE)
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
    except ValueError, OverflowError:
        raise OptionError(_DATE_LIMIT_MESSAGE) from None


def first_after(instant: datetime) -> datetime:
    """The first instant a limit that excludes ``instant`` leaves in."""
    return instant + _NEXT_INSTANT


def parse_after(value: str) -> datetime:
    """``--after``: the first instant it leaves in, after the date or time it names.

    A date excludes its whole UTC day, so the start is the next midnight; a
    time excludes only itself, so the start is the next microsecond.
    """
    instant = parse_instant(value)
    try:
        return first_after(instant) if "T" in value else instant + _NEXT_DAY
    except OverflowError:
        raise OptionError("must be earlier than the last supported date.") from None
