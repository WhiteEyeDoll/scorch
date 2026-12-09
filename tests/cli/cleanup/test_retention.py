"""--older-than and --newer-than: one UTC cutoff each, fixed before signing
in, for every subject.

The tests read the real clock around a run and check that the cutoff the
report states lies between those readings; the exclusive boundary itself is
the engine's, tested in tests/cleanup/test_retention.py.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from scorch.cleanup import TimeBounds
from scorch.cli.commands.cleanup import request
from scorch.cli.parsers import parse_duration
from scorch.errors import ProviderError
from tests.support.cli_cleanup import (
    CommandSubject,
    RedactingCleanupProvider,
    every_command,
    message,
    workspace_provider,
)
from tests.support.cli_harness import json_output
from tests.support.providers import deletion

DURATIONS = [
    ("24h", timedelta(hours=24)),
    ("30d", timedelta(days=30)),
    ("4w", timedelta(weeks=4)),
    # Calendar units: tests/cli/test_older_than.py checks the calendar rules.
    ("6m", None),
    ("1y", None),
]
# Far enough after the earliest possible cutoff for any test run to finish.
MARGIN = timedelta(hours=1)


@pytest.fixture
def provider() -> RedactingCleanupProvider:
    return workspace_provider(RedactingCleanupProvider)


def _back(duration: str, delta: timedelta | None) -> Callable[[datetime], datetime]:
    """How far back ``duration`` reaches from a moment: ``delta``, or the calendar."""
    if delta is not None:
        return lambda moment: moment - delta
    return parse_duration(duration).before


def _assert_cutoff(
    data: dict,
    *,
    earliest: datetime,
    back: Callable[[datetime], datetime],
    key: str = "end",
) -> datetime:
    """The cutoff behind the report's ``key`` limit: aware, and between the
    clock readings moved back. A start is the first instant after its cutoff.

    The report gives it to the second, so the earlier reading is too.
    """
    limit = datetime.fromisoformat(data[key])
    cutoff = limit if key == "end" else limit - timedelta(microseconds=1)
    assert limit.utcoffset() == timedelta(0)
    assert earliest.replace(microsecond=0) <= cutoff <= back(datetime.now(UTC))
    return cutoff


# Each rolling limit: the report key it sets, the item it keeps, and the
# limits discovery receives from its cutoff, which the limit itself excludes.
SIDES = {
    "--older-than": ("end", "older", lambda cutoff: TimeBounds(end=cutoff)),
    "--newer-than": (
        "start",
        "newer",
        lambda cutoff: TimeBounds(start=cutoff + timedelta(microseconds=1)),
    ),
}


@every_command
@pytest.mark.parametrize(("duration", "delta"), DURATIONS)
@pytest.mark.parametrize("apply", [False, True])
@pytest.mark.parametrize("flag", SIDES)
def test_rolling_limits_use_one_utc_cutoff(
    *,
    workspace_cli,
    served,
    provider,
    command: CommandSubject,
    duration,
    delta,
    apply,
    flag,
):
    key, kept, bounds = SIDES[flag]
    back = _back(duration, delta)
    earliest = back(datetime.now(UTC))
    # Both sides of the cutoff, each farther than a run takes.
    items = {
        "older": command.item("older", earliest - MARGIN),
        "newer": command.item("newer", earliest + MARGIN),
    }
    command.stock(provider, list(items.values()))
    result = workspace_cli.run(
        *command.line(flag, duration, "--verbose", apply=apply),
        output_format="json",
    )
    assert result.exit_code == 0, result.output
    data = json_output(result)
    cutoff = _assert_cutoff(data, earliest=earliest, back=back, key=key)
    assert data[flag.removeprefix("--").replace("-", "_")] == duration
    assert ({"start", "end"} - {key}).isdisjoint(data)
    assert data["eligible"] == 1
    assert command.planned_ids(data) == [command.key(items[kept])]
    # Discovery receives the limit the cutoff sets.
    assert provider.listings[0].bounds == bounds(cutoff)
    if apply:
        assert data["result"]["deleted"] == 1
        assert provider.changes == [command.change_of(items[kept])]
    else:
        assert "result" not in data
        assert provider.changes == []


@pytest.mark.parametrize(
    "flags",
    [
        ["redact", "--no-confirm"],
        ["delete", "--redact-on-failure", "--no-confirm"],
    ],
)
def test_message_policies_use_the_same_cutoff(
    *, workspace_cli, served, provider, flags
):
    delta = timedelta(hours=24)
    earliest = datetime.now(UTC) - delta
    older = message("older", created_at=earliest - timedelta(microseconds=1))
    provider.messages = [older, message("newer", created_at=earliest + MARGIN)]
    provider.replies[deletion(older.id)] = ProviderError(
        "delete_refused", outcome="refused", fallback="redact"
    )
    result = workspace_cli.run(
        "messages", *flags, "--older-than", "24h", output_format="json"
    )
    assert result.exit_code == 0, result.output
    data = json_output(result)
    _assert_cutoff(data, earliest=earliest, back=_back("24h", delta))
    assert data["eligible"] == 1
    # Each policy ends in redacting the older message, and only that one.
    assert (data["result"]["deleted"], data["result"]["redacted"]) == (0, 1)


@every_command
@pytest.mark.parametrize(
    ("duration", "code"),
    [
        # Malformed syntax is a usage error like any other option value.
        *[
            (value, "usage_error")
            for value in [
                "",
                "0d",
                "0y",
                "-1d",
                "1.5d",
                "1.5y",
                "30",
                "1mo",
                "1M",
                "30D",
                "1Y",
                " 1d",
            ]
        ],
        # Well-formed durations outside the supported range are date errors.
        ("999999999999999d", "invalid_dates"),
        ("999999d", "invalid_dates"),
        ("10000y", "invalid_dates"),
        ("999999999999999m", "invalid_dates"),
    ],
)
@pytest.mark.parametrize("flag", SIDES)
def test_an_invalid_duration_fails_before_signing_in(
    *, workspace_cli, served, provider, command: CommandSubject, duration, code, flag
):
    result = workspace_cli.run(*command.line(flag, duration), output_format="json")
    assert result.exit_code == 2, result.output
    assert json_output(result)["error"]["code"] == code
    assert not served.calls
    assert provider.log == []


NOW = datetime(2026, 3, 31, 12, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)


class _FrozenClock(datetime):
    """``datetime`` whose ``now`` is always ``NOW``, so a cutoff is exact."""

    @classmethod
    def now(cls, tz=None):
        return NOW if tz is None else NOW.astimezone(tz)


@every_command
@pytest.mark.parametrize(
    ("flag", "inside", "outside"),
    [
        ("--older-than", NOW - HOUR - timedelta(microseconds=1), NOW - HOUR),
        ("--newer-than", NOW - HOUR + timedelta(microseconds=1), NOW - HOUR),
    ],
)
def test_a_rolling_limit_excludes_its_cutoff(
    *,
    workspace_cli,
    served,
    provider,
    monkeypatch,
    command: CommandSubject,
    flag,
    inside,
    outside,
):
    monkeypatch.setattr(request, "datetime", _FrozenClock)
    kept = command.item("inside", inside)
    command.stock(provider, [kept, command.item("outside", outside)])
    result = workspace_cli.run(
        *command.line(flag, "1h", "--verbose"), output_format="json"
    )
    assert result.exit_code == 0, result.output
    assert command.planned_ids(json_output(result)) == [command.key(kept)]
