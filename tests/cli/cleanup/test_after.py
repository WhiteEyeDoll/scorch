"""--after: the lower bound, early range checks, and exact UTC boundaries."""

from datetime import UTC, date, datetime, time, timedelta, timezone

import pytest

from scorch.errors import ProviderError
from tests.support.cli_cleanup import (
    CONFIG_PATH,
    CommandSubject,
    RedactingCleanupProvider,
    every_command,
    message,
    workspace_provider,
)
from tests.support.cli_harness import json_output
from tests.support.providers import deletion
from tests.support.reports import unwrapped
from tests.support.secrets import (
    assert_private,
)

LOWER = datetime(2024, 2, 29, tzinfo=UTC)
UPPER = datetime(2024, 3, 1, tzinfo=UTC)
EAST = timezone(timedelta(hours=5, minutes=30))
WEST = timezone(-timedelta(hours=5))
MICROSECOND = timedelta(microseconds=1)
# --after 2024-02-28 --before 2024-03-01, given in several time zones: "lower"
# is the first included instant, "last" the last one.
WINDOW = (
    ("old", LOWER - MICROSECOND),
    ("lower", LOWER.astimezone(EAST)),
    ("first", (LOWER + MICROSECOND).astimezone(WEST)),
    ("last", (UPPER - MICROSECOND).astimezone(EAST)),
    ("upper", UPPER.astimezone(WEST)),
    ("new", UPPER + MICROSECOND),
)
INSIDE = ["lower", "first", "last"]
WINDOW_FLAGS = ["--after", "2024-02-28", "--before", "2024-03-01", "--verbose"]

# --after 2024-02-29T09:30+02:00 --before 2024-02-29T17:00:30: the window is
# from just after 07:30 UTC up to 17:00:30 UTC, both times excluded.
TIME_START = datetime(2024, 2, 29, 7, 30, tzinfo=UTC)
TIME_END = datetime(2024, 2, 29, 17, 0, 30, tzinfo=UTC)
TIME_WINDOW = (
    ("old", TIME_START),
    ("first", (TIME_START + MICROSECOND).astimezone(EAST)),
    ("last", (TIME_END - MICROSECOND).astimezone(WEST)),
    ("new", TIME_END),
)
TIME_FLAGS = [
    "--after",
    "2024-02-29T09:30+02:00",
    "--before",
    "2024-02-29T17:00:30",
    "--verbose",
]

# Each window: its flags, its items, the keys inside it, and its UTC limits.
WINDOWS = [
    pytest.param(
        WINDOW_FLAGS,
        WINDOW,
        INSIDE,
        ("2024-02-29T00:00:00+00:00", "2024-03-01T00:00:00+00:00"),
        id="dates",
    ),
    pytest.param(
        TIME_FLAGS,
        TIME_WINDOW,
        ["first", "last"],
        # Exactly: the start is the first instant after TIME_START, which
        # is itself excluded.
        ("2024-02-29T07:30:00.000001+00:00", "2024-02-29T17:00:30+00:00"),
        id="times",
    ),
]


@pytest.fixture
def provider() -> RedactingCleanupProvider:
    return workspace_provider(RedactingCleanupProvider)


def _error_message(result, output_format: str) -> str:
    if output_format == "json":
        return json_output(result)["error"]["message"]
    assert result.stdout == ""
    return " ".join(result.stderr.split())


@every_command
@pytest.mark.parametrize("output_format", ["table", "json"])
@pytest.mark.parametrize(
    ("after", "upper"),
    [
        ("2024-03-01", ["--before", "2024-03-01"]),
        ("2024-03-02", ["--before", "2024-03-01"]),
        # Adjacent days leave nothing: both named days are excluded.
        ("2024-02-29", ["--before", "2024-03-01"]),
        ("2999-01-01", ["--older-than", "24h"]),
        # A time excludes only itself, so the same instant leaves nothing.
        ("2024-03-01T00:00", ["--before", "2024-03-01T00:00"]),
        ("2024-03-01T02:00+02:00", ["--before", "2024-03-01"]),
        ("2024-02-29T12:00Z", ["--before", "2024-02-29T13:00+01:00"]),
        ("2999-01-01T00:00", ["--older-than", "24h"]),
    ],
)
def test_an_empty_range_fails_before_reading_the_configuration(
    *,
    workspace_cli,
    served,
    provider,
    command: CommandSubject,
    output_format,
    after,
    upper,
):
    # Without a configuration, any later step would fail differently.
    CONFIG_PATH.unlink()
    result = workspace_cli.run(
        command.name,
        command.change,
        "--preview",
        "--after",
        after,
        *upper,
        output_format=output_format,
    )
    assert result.exit_code == 2, result.output
    if output_format == "json":
        assert json_output(result)["error"]["code"] == "invalid_dates"
    assert "leave no time" in _error_message(result, output_format)
    assert not served.calls
    assert served.opened == 0
    assert provider.log == []
    assert_private(result)


@every_command
@pytest.mark.parametrize("apply", [False, True])
@pytest.mark.parametrize(("window_flags", "window", "inside", "limits"), WINDOWS)
def test_the_window_excludes_exactly_the_days_and_times_it_names(
    *,
    workspace_cli,
    served,
    provider,
    command: CommandSubject,
    apply,
    window_flags,
    window,
    inside,
    limits,
):
    items = {key: command.item(key, created_at) for key, created_at in window}
    command.stock(provider, items.values())
    result = workspace_cli.run(
        *command.line(*window_flags, apply=apply), output_format="json"
    )
    assert result.exit_code == 0, result.output
    data = json_output(result)
    assert (data["start"], data["end"]) == limits
    assert data["eligible"] == len(inside)
    assert command.planned_ids(data) == [command.key(items[key]) for key in inside]
    # Providers still filter by whole days, never narrower than the window.
    (listing,) = provider.listings
    assert (listing.hints.after, listing.hints.before) == (
        date(2024, 2, 28),
        date(2024, 3, 1),
    )
    changes = [command.change_of(items[key]) for key in inside] if apply else []
    assert provider.changes == changes
    assert ("result" in data) == apply
    assert served.opened == served.closed == 1
    assert_private(result, verbose=True)


@pytest.mark.parametrize(
    ("flags", "redacted"),
    [
        (["redact", "--no-confirm"], INSIDE),
        (["delete", "--redact-on-failure", "--no-confirm"], ["first"]),
    ],
)
def test_message_policies_change_only_the_window(
    *, workspace_cli, served, provider, flags, redacted
):
    provider.messages = [message(key, created_at=at) for key, at in WINDOW]
    provider.replies[deletion(message("first").id)] = ProviderError(
        "delete_refused", outcome="refused", fallback="redact"
    )
    result = workspace_cli.run("messages", *flags, *WINDOW_FLAGS, output_format="json")
    assert result.exit_code == 0, result.output
    data = json_output(result)
    assert data["result"]["redacted"] == len(redacted)
    assert data["result"]["deleted"] == 3 - len(redacted)
    assert [item.id for item in provider.received("redact_message")] == [
        message(key).id for key in redacted
    ]


@every_command
def test_after_and_rolling_retention_use_the_exact_cutoff_as_the_end(
    workspace_cli, served, provider, command: CommandSubject
):
    earliest = datetime.now(UTC) - timedelta(hours=24)
    rounded = datetime.combine(earliest.date() + timedelta(days=1), time.min, UTC)
    items = {
        key: command.item(key, created_at)
        for key, created_at in (
            ("old", LOWER - MICROSECOND),
            ("lower", LOWER),
            ("last", earliest - MICROSECOND),
            ("new", earliest + timedelta(hours=1)),
            # A calendar upper bound would let this one in.
            ("rounded-upper", max(rounded, earliest + timedelta(hours=1))),
        )
    }
    command.stock(provider, items.values())
    result = workspace_cli.run(
        command.name,
        command.change,
        "--preview",
        "--after",
        "2024-02-28",
        "--older-than",
        "24h",
        "--verbose",
        output_format="json",
    )
    assert result.exit_code == 0, result.output
    data = json_output(result)
    end = datetime.fromisoformat(data["end"])
    # The report gives the end to the second.
    assert earliest.replace(microsecond=0) <= end
    assert end <= datetime.now(UTC) - timedelta(hours=24)
    assert data["start"] == "2024-02-29T00:00:00+00:00"
    assert command.planned_ids(data) == [
        command.key(items[key]) for key in ("lower", "last")
    ]
    (listing,) = provider.listings
    assert listing.hints.after == date(2024, 2, 28)
    assert listing.hints.before == end.date() + timedelta(days=1)


@every_command
def test_a_time_at_midnight_still_excludes_only_itself(
    workspace_cli, served, provider, command: CommandSubject
):
    items = {
        key: command.item(key, created_at)
        for key, created_at in (("midnight", UPPER), ("next", UPPER + MICROSECOND))
    }
    command.stock(provider, items.values())
    result = workspace_cli.run(
        command.name,
        command.change,
        "--preview",
        "--after",
        "2024-03-01T00:00Z",
        "--verbose",
        output_format="json",
    )
    assert result.exit_code == 0, result.output
    assert command.planned_ids(json_output(result)) == [command.key(items["next"])]


@every_command
def test_a_human_preview_shows_times_in_utc(
    workspace_cli, served, provider, command: CommandSubject
):
    result = workspace_cli.run(
        command.name, command.change, "--preview", *TIME_FLAGS[:-1]
    )
    assert result.exit_code == 0, result.output
    output = unwrapped(result.stdout)
    assert ("From 2024-02-29 07:30 UTC · Until 2024-02-29 17:00:30 UTC") in output
    assert_private(result)


@every_command
def test_a_human_preview_names_the_lower_bound_and_no_upper_limit(
    workspace_cli, served, provider, command: CommandSubject
):
    result = workspace_cli.run(
        command.name, command.change, "--preview", "--after", "2023-01-01"
    )
    assert result.exit_code == 0, result.output
    output = unwrapped(result.stdout)
    assert "Preview (no changes)" in output
    assert "From 2023-01-02 00:00 UTC" in output
    assert "no upper limit" in output
    assert "All dates" not in output
    (listing,) = provider.listings
    assert (listing.hints.after, listing.hints.before) == (date(2023, 1, 1), None)
    assert provider.changes == []
    assert_private(result)


@every_command
@pytest.mark.parametrize("output_format", ["table", "json"])
@pytest.mark.parametrize("value", ["2024-13-45", "2024-3-1", "20240301", "yesterday"])
def test_a_malformed_date_is_a_usage_error_that_hides_the_value(
    *, workspace_cli, served, command: CommandSubject, output_format, value
):
    for option in ("--after", "--before"):
        result = workspace_cli.run(
            command.name,
            command.change,
            "--preview",
            option,
            value,
            output_format=output_format,
        )
        assert result.exit_code == 2, result.output
        assert value not in result.output
        if output_format == "json":
            assert json_output(result)["error"]["code"] == "usage_error"
        message = _error_message(result, output_format)
        assert f"{option} must be a date (YYYY-MM-DD) or a time" in message
    assert not served.calls


@every_command
@pytest.mark.parametrize("output_format", ["table", "json"])
def test_the_last_supported_date_is_a_usage_error(
    workspace_cli, served, command: CommandSubject, output_format
):
    result = workspace_cli.run(
        command.name,
        command.change,
        "--preview",
        "--after",
        "9999-12-31",
        output_format=output_format,
    )
    assert result.exit_code == 2, result.output
    assert "last supported date" in " ".join(result.output.split())
    assert not served.calls
    assert_private(result)
