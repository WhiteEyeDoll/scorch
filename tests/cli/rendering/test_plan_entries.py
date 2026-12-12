"""The plan's inclusions and exclusions, counted by kind, and the channel
table's word for the inclusion that selected each channel."""

import pytest

from scorch.cli.reports import CleanupReport, ReferenceEntry
from scorch.providers.models import Channel
from tests.support.reports import (
    message_report,
    rendered,
    sent,
    table_rows,
    unwrapped,
)

BY_NAME_HINT = "By name entries follow renames · scorch pin keeps them"
PINNED = ReferenceEntry(reference="C1", pinned_as="general", kind="name")
NAME = ReferenceEntry(reference="random", kind="name")
ID = ReferenceEntry(reference="C3", kind="id")
SET = ReferenceEntry(reference="set:all", kind="set")
PATTERN = ReferenceEntry(reference="project-*", kind="pattern")
AS_WRITTEN = ReferenceEntry(reference="lobby")


def _report(
    include: tuple[ReferenceEntry, ...],
    exclude: tuple[ReferenceEntry, ...] = (),
    *,
    selected_by: tuple[ReferenceEntry | None, ...] = (),
) -> CleanupReport:
    """A message plan with these lists, and one message in each channel
    ``selected_by`` gives the inclusion of, in order."""
    channels = tuple(
        Channel(id=f"C{index}", name=f"channel-{index}")
        for index in range(1, len(selected_by) + 1)
    ) or (Channel(id="C1", name="channel-1"),)
    report = message_report(
        *(
            sent(identifier=f"{index}.0", channel=channel.id)
            for index, channel in enumerate(channels)
        ),
        channels=channels,
    )
    entries = tuple(
        entry.model_copy(update={"selected_by": by})
        for entry, by in zip(report.channels, selected_by, strict=False)
    )
    return report.model_copy(
        update={
            "include": include,
            "exclude": exclude or None,
            "channels": entries or report.channels,
        }
    )


@pytest.mark.parametrize(
    ("include", "exclude", "rows"),
    [
        (
            (PINNED, PINNED, NAME, ID, SET, PATTERN, PATTERN),
            (PINNED, SET),
            (
                "Include 7 entries · 2 pinned, 1 by name, 1 ID, 1 set, 2 patterns",
                "Exclude 2 entries · 1 pinned, 1 set",
            ),
        ),
        ((ID, ID), (), ("Include 2 entries · 2 IDs",)),
        ((AS_WRITTEN,), (AS_WRITTEN,), ("Include 1 entry · 1 as written",)),
    ],
    ids=["every-kind", "ids", "as-written"],
)
def test_each_list_is_one_line_counting_its_entries_by_kind(include, exclude, rows):
    output = unwrapped(rendered(_report(include, exclude), width=100))
    for row in rows:
        assert row in output
    # The entries themselves are not listed.
    assert "project-*" not in output
    assert ("Exclude" in output) is bool(exclude)


@pytest.mark.parametrize(
    ("include", "exclude", "hinted"),
    [
        ((NAME,), (), True),
        ((PINNED,), (NAME,), True),
        ((PINNED, ID, SET, PATTERN), (SET,), False),
        ((AS_WRITTEN,), (), False),
    ],
    ids=["included-name", "excluded-name", "no-name", "as-written"],
)
def test_the_rename_hint_shows_only_with_an_entry_by_name(include, exclude, hinted):
    output = unwrapped(rendered(_report(include, exclude), width=100))
    assert (BY_NAME_HINT in output) is hinted


def test_the_channel_table_words_the_inclusion_that_selected_each_channel():
    selected_by = (PINNED, NAME, ID, SET, PATTERN, AS_WRITTEN, None)
    report = _report(selected_by[:-1], selected_by=selected_by)
    rows = table_rows(rendered(report, width=120), "# Channels")
    assert rows[0] == ["Name", "ID", "Selected by", "Count"]
    assert [row[2] for row in rows[1:]] == [
        "pinned · general",
        "by name",
        "ID",
        "set · set:all",
        "pattern · project-*",
        "lobby",
        "unknown",
    ]


def test_the_column_is_left_out_when_no_channel_says_what_selected_it():
    rows = table_rows(rendered(_report((NAME,)), width=100), "# Channels")
    assert rows[0] == ["Name", "ID", "Count"]
