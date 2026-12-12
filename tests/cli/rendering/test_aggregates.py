"""Scope aggregates, channel kinds, and the item tables' compact columns."""

from datetime import UTC, datetime

import pytest

from scorch.application.runs import readable_participants
from scorch.cleanup import FilePlan, MessagePlan
from scorch.providers.models import Channel, File, FileShare
from tests.support import items
from tests.support.fake import FAKE
from tests.support.items import GENERAL, ME, RANDOM
from tests.support.reports import (
    day,
    file_report,
    message_report,
    reacted,
    reaction_report,
    rendered,
    report_of,
    sent,
    table_rows,
    unwrapped,
    uploaded,
)
from tests.support.secrets import MESSAGE_TEXT, PRIVATE_FILE_NAME, REACTED_TEXT


def test_span_fields_cover_the_eligible_items_and_are_omitted_when_empty():
    report = file_report(uploaded("F1", "C1", on=3), uploaded("F2", "C1", on=9))
    document = report.model_dump(mode="json")
    # Typed in the model; written in ISO form with the UTC offset.
    assert document["oldest"] == "2026-01-03T00:00:00+00:00"
    assert document["newest"] == "2026-01-09T00:00:00+00:00"
    assert (
        "2 eligible files in 1 channel · 4.0 KiB · uploaded 2026-01-03 – 2026-01-09"
        in unwrapped(rendered(report))
    )
    assert not {"oldest", "newest"} & file_report().model_dump(mode="json").keys()
    reactions = reaction_report(reacted("1.0", on=5))
    assert reactions.oldest == reactions.newest == day(5)


@pytest.mark.parametrize("width", [80, 140])
@pytest.mark.parametrize(
    ("second", "expected"),
    [
        (None, "1 eligible message in 1 channel · sent 2026-01-01 – 2026-01-01"),
        (day(1), "2 eligible messages in 1 channel · sent 2026-01-01 – 2026-01-01"),
        (
            datetime(2026, 2, 1, 12, tzinfo=UTC),
            "2 eligible messages in 1 channel · sent 2026-01-01 – 2026-02-01",
        ),
    ],
    ids=["one", "same-day", "span"],
)
def test_message_scope_shows_the_date_span_of_eligible_messages(
    width, second, expected
):
    messages = [sent()]
    if second is not None:
        messages.append(sent(identifier="2.0", created_at=second))
    output = rendered(message_report(*messages), width=width)
    assert expected in unwrapped(output)
    assert MESSAGE_TEXT not in output


def test_file_scope_reports_total_size_and_unknown_sizes():
    report = file_report(
        uploaded("F1", "C1", size=1536), uploaded("F2", "C1", size=None, on=2)
    )
    assert (
        "2 eligible files in 1 channel · 1.5 KiB (+1 of unknown size) · "
        "uploaded 2026-01-01 – 2026-01-02" in unwrapped(rendered(report))
    )
    unknown = file_report(uploaded("F1", "C1", size=None))
    assert (
        "1 eligible file in 1 channel · size unknown · uploaded 2026-01-01 – 2026-01-01"
        in unwrapped(rendered(unknown))
    )


def test_a_file_plan_that_only_takes_shares_out_shows_no_size():
    # A share taken out frees nothing, so there is no size to be unknown.
    shared = items.file("F1", GENERAL.id, "C9", size=None, held=True)
    plan = FilePlan(
        provider=FAKE,
        identity=ME,
        channels=(GENERAL,),
        files=(),
        shares=(FileShare(file=shared, message=shared.share_messages[0]),),
    )
    output = unwrapped(rendered(report_of(plan)))
    assert "1 share to take out" in output
    assert "size" not in output


def test_reaction_scope_counts_reacted_messages_and_dates_them():
    report = reaction_report(
        reacted("1.0", "tada"), reacted("1.0", "fire"), reacted("2.0", "fire", on=3)
    )
    output = rendered(report)
    assert (
        "3 eligible reactions on 2 messages in 1 channel · sent 2026-01-01 – 2026-01-03"
        in (unwrapped(output))
    )
    assert REACTED_TEXT not in output


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        (0, "0 B"),
        (1023, "1,023 B"),
        (1024, "1.0 KiB"),
        (1536, "1.5 KiB"),
        (5 * 1024**2, "5.0 MiB"),
        (3 * 1024**3, "3.0 GiB"),
        (2 * 1024**4, "2.0 TiB"),
        (3000 * 1024**4, "3,000.0 TiB"),
    ],
)
def test_sizes_use_binary_units_in_tables_and_exact_bytes_in_json(size, expected):
    report = file_report(uploaded("F1", "C1", size=size), verbose=True)
    assert expected in rendered(report, verbose=True)
    assert report.model_dump(mode="json")["files"][0]["size"] == size


def test_channel_table_shows_conversation_types_when_the_provider_reports_them():
    channels = (
        Channel(id="mystery", name="mystery"),
        Channel(id="dm", name="dm:U1", kind="direct"),
        Channel(id="vault", name="private-room", kind="private"),
        Channel(id="room", name="general", kind="public"),
    )
    spread = ["mystery"] + ["dm"] * 4 + ["room"] * 7
    report = message_report(
        *(
            sent(identifier=f"{index}.0", channel=channel)
            for index, channel in enumerate(spread)
        ),
        channels=channels,
    )
    output = rendered(report)
    rows = table_rows(output, "# Channels")
    assert rows == [
        ["Name", "Type", "ID", "Count"],
        ["mystery", "unknown", "mystery", "1"],
        ["dm:U1", "direct message", "dm", "4"],
        ["general", "public", "room", "7"],
    ]
    # Channels with nothing to change are counted in the Scope row, not listed.
    assert "12 eligible messages in 3 of 4 channels" in output
    assert "private-room" not in output.split("# Channels")[1]
    # Without any kind there is no type column at all.
    assert table_rows(rendered(message_report()), "# Channels")[0] == [
        "Name",
        "ID",
        "Count",
    ]


@pytest.mark.parametrize(
    ("report", "heading", "private"),
    [
        (file_report(uploaded("F1", "C1"), verbose=True), "🗎 Files", PRIVATE_FILE_NAME),
        (reaction_report(reacted("1.0"), verbose=True), "☺ Reactions", REACTED_TEXT),
        (message_report(verbose=True), "✉ Messages", MESSAGE_TEXT),
    ],
    ids=["files", "reactions", "messages"],
)
def test_verbose_item_tables_follow_the_channel_list_and_carry_private_content(
    report, heading, private
):
    summary = rendered(report)
    assert "# Channels" in summary
    assert heading not in summary
    assert private not in summary
    listed = rendered(report, verbose=True)
    assert listed.index("# Channels") < listed.index(heading) < listed.index(private)


def test_orphaned_preview_has_no_channel_table():
    output = rendered(file_report(uploaded("F1"), files_scope="orphaned"))
    # Selectors do not scope an orphaned file run, so there are no rows for them.
    assert "# Channels" not in output
    assert "Include" not in output
    assert "Exclude" not in output
    assert "Files Orphaned · your uploads with no share you can see" in unwrapped(
        output
    )
    assert "1 eligible file · 2.0 KiB · uploaded 2026-01-01 – 2026-01-01" in unwrapped(
        output
    )


def test_file_table_lists_names_channel_labels_and_compact_utc_timestamps():
    plan = FilePlan(
        provider=FAKE,
        identity=ME,
        channels=(GENERAL, RANDOM),
        files=(uploaded("F1", "C1", "C2", size=1536),),
    )
    report = report_of(plan, verbose=True)
    rows = table_rows(rendered(report, verbose=True, width=200), "🗎 Files")
    assert rows == [
        ["Name", "File type", "Size", "Uploaded at", "Channels"],
        [
            PRIVATE_FILE_NAME,
            "pdf",
            "1.5 KiB",
            "2026-01-01 00:00:00Z",
            "general, random",
        ],
    ]
    assert report.model_dump(mode="json")["files"][0]["created_at"] == (
        "2026-01-01T00:00:00+00:00"
    )


def test_file_table_identifies_a_file_without_a_name_by_its_id():
    nameless = File(
        id="F1",
        owner_id=ME.user_id,
        created_at=day(1),
        channel_ids=("C1",),
        deletable=True,
    )
    rows = table_rows(
        rendered(file_report(nameless, verbose=True), verbose=True), "🗎 Files"
    )
    assert rows[1] == ["F1", "—", "—", "2026-01-01 00:00:00Z", "general"]


def test_item_tables_keep_text_readable_in_a_narrow_terminal():
    report = message_report(
        sent(
            f"{MESSAGE_TEXT} " * 20,
            identifier="1700000000.000001",
            channel="C0123456789",
            created_at=datetime(2023, 11, 14, 22, 13, 20, 1, tzinfo=UTC),
        ),
        channels=(Channel(id="C0123456789", name="general"),),
        verbose=True,
    )
    output = rendered(report, verbose=True, width=100)
    rows = table_rows(output, "✉ Messages")
    assert rows[1][:2] == ["general", "2023-11-14 22:13:20Z"]
    assert "1700000000.000001" not in output
    # The text column keeps a usable share of a 100-column terminal.
    header = output.split("✉ Messages", 1)[1]
    text_width = len(
        next(line for line in header.splitlines() if "Text" in line).split("│")[3]
    )
    assert text_width >= 40


def test_reaction_table_shows_the_emoji_and_message_time_not_the_message_id():
    report = reaction_report(reacted("1700000000.000001"), verbose=True)
    output = rendered(report, verbose=True, width=100)
    rows = table_rows(output, "☺ Reactions")
    assert rows[0] == ["Channel", "Reaction", "Message sent at", "Text"]
    assert rows[1] == ["general", ":fire:", "2026-01-01 00:00:00Z", REACTED_TEXT]
    assert "1700000000.000001" not in output


def test_item_tables_rule_between_rows_while_the_channel_table_does_not():
    report = file_report(uploaded("F1", "C1"), uploaded("F2", "C1", on=2), verbose=True)
    channels, files = rendered(report, verbose=True).split("🗎 Files", 1)
    # One rule under the header only.
    assert sum(line.startswith("├") for line in channels.splitlines()) == 1
    # Header rule plus one between the two file rows.
    assert sum(line.startswith("├") for line in files.splitlines()) == 2
    messages = rendered(message_report(verbose=True), verbose=True)
    assert (
        sum(
            line.startswith("├")
            for line in messages.split("✉ Messages")[1].splitlines()
        )
        == 1
    )


@pytest.mark.parametrize(
    ("kind", "label"),
    [
        ("direct", "DM with Bo Example"),
        ("group_direct", "Group DM with Bo Example, Ann"),
        # Names label only a direct message, whichever provider gave them.
        ("private", "dm:U9"),
        (None, "dm:U9"),
    ],
)
def test_a_direct_message_is_labelled_by_its_participants_but_json_keeps_none(
    kind, label
):
    channel = Channel(id="D1", name="dm:U9", kind=kind)
    plan = MessagePlan(
        provider=FAKE,
        identity=ME,
        channels=(channel,),
        messages=(sent(channel="D1"),),
    )
    names = ("Bo Example",) if kind == "direct" else ("Bo Example", "Ann")
    report = report_of(plan, verbose=True, participants={"D1": names})
    rows = table_rows(rendered(report, verbose=True), "# Channels")
    assert rows[1][0] == label
    # Other people's names never reach the JSON a person saves or shares.
    document = report.model_dump(mode="json")
    assert document["channels"] == [
        {"id": "D1", "count": 1} | ({} if kind is None else {"kind": kind})
    ]
    assert "Bo Example" not in report.model_dump_json()


def test_names_a_person_cannot_read_are_left_out():
    names = readable_participants(
        {
            "D1": ("Bo",),
            "D2": ["Ann", "Bo"],
            "D3": ("Bo", "bad\nname"),
            "D4": (" ",),
            "D5": (),
            "D6": "Bo",
            "D7": (7,),
            7: ("Bo",),
        }
    )
    assert names == {"D1": ("Bo",), "D2": ("Ann", "Bo")}
