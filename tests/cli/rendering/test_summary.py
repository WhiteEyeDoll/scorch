"""The plan panel: who, the dates, the selectors, the scope, and the time taken."""

from datetime import UTC, datetime

import pytest
from rich.text import Text

from scorch.cleanup import MessagePlan, TimeBounds
from scorch.providers.models import Channel
from tests.support.fake import FAKE
from tests.support.items import ME
from tests.support.reports import (
    message_report,
    rendered,
    report_of,
    sent,
    timed,
    unwrapped,
)
from tests.support.secrets import MESSAGE_TEXT

CUTOFF = datetime(2026, 10, 6, 12, 34, 56, 123456, tzinfo=UTC)


@pytest.mark.parametrize("apply", [False, True])
def test_summary_panel_groups_context_and_shows_friendly_date_range(apply):
    report = message_report(
        apply=apply,
        bounds=TimeBounds(end=datetime(2026, 1, 2, tzinfo=UTC)),
    )
    output = rendered(report)
    assert ("Deletion plan" if apply else "Preview (no changes)") in output
    assert f"Configuration  {FAKE}/work" in output
    assert f"Workspace      {ME.workspace_id}" in output
    assert f"User           {ME.user_id}" in output
    assert "Dates          Until 2026-01-02 00:00 UTC" in output
    assert "Scope          1 eligible message in 1 channel" in output
    assert "Include 1 entry · 1 as written" in unwrapped(output)
    # Without exclusions there is no Exclude row.
    assert "Exclude" not in output
    if apply:
        assert (
            output.index("Scope") < output.index("Action") < output.index("# Channels")
        )
    assert "Marker" not in output
    assert "Warning" not in output
    assert "Time taken" not in output
    assert "\n\n# Channels\n" in output
    assert MESSAGE_TEXT not in output


@pytest.mark.parametrize("apply", [False, True])
@pytest.mark.parametrize("width", [80, 140])
def test_rolling_retention_shows_exact_end_and_preserves_it_in_json(apply, width):
    report = message_report(
        apply=apply,
        bounds=TimeBounds(end=CUTOFF),
        older_than="30d",
    )
    text = unwrapped(rendered(report, width=width))
    # Shown to the second; the plan and the report keep the exact instant.
    assert "Older than 30d · Until 2026-10-06 12:34:56 UTC" in text
    assert "All dates" not in text
    assert report.end == CUTOFF
    document = report.model_dump(mode="json")
    assert document["end"] == "2026-10-06T12:34:56.123456+00:00"
    assert document["older_than"] == "30d"
    assert "start" not in document


@pytest.mark.parametrize("width", [80, 140])
def test_a_rolling_start_is_shown_with_its_duration_and_reported(width):
    start = datetime(2026, 10, 6, 12, 34, 56, 1, tzinfo=UTC)
    report = message_report(bounds=TimeBounds(start=start), newer_than="2h")
    text = unwrapped(rendered(report, width=width))
    assert "Newer than 2h · From 2026-10-06 12:34:56 UTC · no upper limit" in text
    document = report.model_dump(mode="json")
    assert (document["newer_than"], document["start"]) == (
        "2h",
        "2026-10-06T12:34:56.000001+00:00",
    )
    assert "older_than" not in document


@pytest.mark.parametrize("width", [80, 140])
@pytest.mark.parametrize(
    ("end", "older_than", "upper"),
    [
        (None, None, "no upper limit"),
        (
            datetime(2026, 1, 2, tzinfo=UTC),
            None,
            "Until 2026-01-02 00:00 UTC",
        ),
        (CUTOFF, "30d", "Older than 30d · Until 2026-10-06 12:34:56 UTC"),
    ],
    ids=["start", "end", "older-than"],
)
def test_the_start_is_shown_and_reported_in_utc(width, end, older_than, upper):
    report = message_report(
        bounds=TimeBounds(start=datetime(2026, 1, 1, tzinfo=UTC), end=end),
        older_than=older_than,
    )
    text = unwrapped(rendered(report, width=width))
    assert f"Dates From 2026-01-01 00:00 UTC · {upper}" in text
    assert "All dates" not in text
    assert MESSAGE_TEXT not in text
    document = report.model_dump(mode="json")
    assert document["start"] == "2026-01-01T00:00:00+00:00"
    assert ("end" in document) == (end is not None)


@pytest.mark.parametrize("width", [80, 140])
def test_limits_are_shown_to_the_second_and_reported_exactly(width):
    # Just after 07:30 UTC, as --after with a time sets it.
    report = message_report(
        bounds=TimeBounds(
            start=datetime(2026, 1, 1, 7, 30, 0, 1, tzinfo=UTC),
            end=datetime(2026, 1, 2, 17, 0, 45, tzinfo=UTC),
        )
    )
    text = unwrapped(rendered(report, width=width))
    assert ("Dates From 2026-01-01 07:30 UTC · Until 2026-01-02 17:00:45 UTC") in text
    document = report.model_dump(mode="json")
    # The start the run used: the first instant after 07:30.
    assert (document["start"], document["end"]) == (
        "2026-01-01T07:30:00.000001+00:00",
        "2026-01-02T17:00:45+00:00",
    )
    assert not {"before", "after"} & set(document)


@pytest.mark.parametrize("apply", [False, True])
# Wide enough for the longest entry, which a narrower table folds.
@pytest.mark.parametrize("width", [80, 140])
def test_selected_by_cells_escape_literal_controls_and_keep_resolved_scope(
    apply, width
):
    include = (
        "set:public_channels",
        "[bold]project*[/bold]\x1b[2J",
        "!keep\u202eabc\u202c\ud800",
    )
    exclude = ("[red]protected[/red]\r\x00:fire:",)
    channels = tuple(Channel(id=f"C{index}", name=f"c{index}") for index in (1, 2, 3))
    plan = MessagePlan(
        provider=FAKE,
        identity=ME,
        channels=channels,
        messages=tuple(
            sent(identifier=f"{index}.0", channel=channel.id)
            for index, channel in enumerate(channels)
        ),
    )
    report = report_of(
        plan,
        apply=apply,
        include=include,
        exclude=exclude,
        selected_by={
            channel.id: reference
            for channel, reference in zip(channels, include, strict=True)
        },
    )
    output = rendered(report, width=width)
    compact = "".join(output.replace("│", "").split())
    assert "Include 3 entries · 3 as written" in unwrapped(output)
    assert "Exclude 1 entry · 1 as written" in unwrapped(output)
    assert "set:public_channels" in compact
    assert r"[bold]project*[/bold]\x1b[2J" in compact
    assert r"!keep\u202eabc\u202c\ud800" in compact
    # An exclusion selects nothing, so no cell names it.
    assert "protected" not in output
    assert MESSAGE_TEXT not in output
    for control in ("\x1b", "\r", "\x00", "\u202e", "\u202c", "\ud800"):
        assert control not in output
    assert all(Text(line).cell_len <= width for line in output.splitlines())
    # The report keeps the selectors exactly for the view, which escapes
    # them; JSON never holds them.
    assert tuple(entry.reference for entry in report.include or ()) == include
    assert tuple(entry.reference for entry in report.exclude or ()) == exclude
    document = report.model_dump(mode="json")
    assert not {"include", "exclude"} & set(document)
    assert all("selected_by" not in channel for channel in document["channels"])


def test_summary_panel_formats_all_dates_and_large_counts():
    messages = (sent(identifier=f"{index}.0") for index in range(2048))
    output = rendered(message_report(*messages))
    assert "Dates          All dates" in output
    assert "2,048 eligible messages" in output


@pytest.mark.parametrize("apply", [False, True])
def test_elapsed_time_follows_the_plan_once(apply):
    output = rendered(timed(message_report(apply=apply), 1.234))
    assert output.count("Time taken") == 1
    assert output.count("1.23 seconds") == 1
    # Elapsed time is a footer after the plan, not part of the panel.
    assert output.index("# Channels") < output.index("Time taken: 1.23 seconds")
    assert MESSAGE_TEXT not in output


@pytest.mark.parametrize("apply", [False, True])
@pytest.mark.parametrize("width", [36, 50])
def test_a_narrow_terminal_wraps_the_title_and_subtitle_instead_of_cutting_them(
    apply, width
):
    report = message_report(sent(), apply=apply)
    output = rendered(report, width=width)
    title = "Deletion plan" if apply else "Preview (no changes)"
    subtitle = (
        "⚠ Permanent deletion · review this scope"
        if apply
        else "Read-only · nothing will be deleted"
    )
    words = unwrapped(output)
    assert f"SCORCH · {title}" in words
    assert subtitle in words
    assert "…" not in output
