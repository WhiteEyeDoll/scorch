"""--older-than: one UTC cutoff, fixed before signing in, for every subject.

The tests read the real clock around a run and check that the cutoff the
report states lies between those readings; the exclusive boundary itself is
the engine's, tested in tests/cleanup/test_retention.py.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from scorch.cli.parsers import parse_older_than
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
    return parse_older_than(duration).before


def _assert_cutoff(
    data: dict, *, earliest: datetime, back: Callable[[datetime], datetime]
) -> datetime:
    """The report's cutoff: aware, and between the clock readings moved back.

    The report gives it to the second, so the earlier reading is too.
    """
    cutoff = datetime.fromisoformat(data["end"])
    assert cutoff.utcoffset() == timedelta(0)
    assert earliest.replace(microsecond=0) <= cutoff <= back(datetime.now(UTC))
    return cutoff


@every_command
@pytest.mark.parametrize(("duration", "delta"), DURATIONS)
@pytest.mark.parametrize("apply", [False, True])
def test_rolling_retention_uses_one_utc_cutoff(
    *, workspace_cli, served, provider, command: CommandSubject, duration, delta, apply
):
    back = _back(duration, delta)
    earliest = back(datetime.now(UTC))
    older = command.item("older", earliest - timedelta(microseconds=1))
    newer = command.item("newer", earliest + MARGIN)
    command.stock(provider, [older, newer])
    flags = [command.change_flag, "--no-confirm"] if apply else []
    result = workspace_cli.run(
        command.name,
        "--older-than",
        duration,
        "--verbose",
        *flags,
        output_format="json",
    )
    assert result.exit_code == 0, result.output
    data = json_output(result)
    cutoff = _assert_cutoff(data, earliest=earliest, back=back)
    assert data["older_than"] == duration
    assert "start" not in data
    assert data["eligible"] == 1
    assert command.planned_ids(data) == [command.key(older)]
    # Discovery may list whole days; the cutoff's own day is the last one.
    assert provider.listings[0].hints.before == cutoff.date() + timedelta(days=1)
    if apply:
        assert data["result"]["deleted"] == 1
        assert provider.changes == [command.change_of(older)]
    else:
        assert "result" not in data
        assert provider.changes == []


@pytest.mark.parametrize(
    "flags",
    [
        ["--redact", "--no-confirm"],
        ["--delete", "--redact-on-failure", "--no-confirm"],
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
        "messages", "--older-than", "24h", *flags, output_format="json"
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
def test_an_invalid_duration_fails_before_signing_in(
    *, workspace_cli, served, provider, command: CommandSubject, duration, code
):
    result = workspace_cli.run(
        command.name, "--older-than", duration, output_format="json"
    )
    assert result.exit_code == 2, result.output
    assert json_output(result)["error"]["code"] == code
    assert not served.calls
    assert provider.log == []
