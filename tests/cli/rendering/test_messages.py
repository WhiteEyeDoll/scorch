"""The verbose message list: channel names, literal text, and safe controls."""

import pytest

from scorch.cleanup import CleanupResult
from scorch.providers.models import Channel
from tests.support.reports import (
    finished,
    message_report,
    rendered,
    sent,
    table_rows,
)
from tests.support.secrets import MESSAGE_TEXT


def channel_report(*channels: Channel) -> str:
    """The verbose view of one message in each of ``channels``."""
    report = message_report(
        *(
            sent("body", identifier=f"{index}.0", channel=channel.id)
            for index, channel in enumerate(channels)
        ),
        channels=channels,
        verbose=True,
    )
    return rendered(report, verbose=True, width=200)


def test_table_displays_message_text_and_multiline_unicode_literally():
    text = "[bold]Literal markup[/bold]\nSecond line: ääkköset 👋"
    output = rendered(message_report(sent(text), verbose=True), verbose=True)
    assert "text" in output
    assert "[bold]Literal markup[/bold]" in output
    assert "Second line: ääkköset 👋" in output


def test_message_table_names_each_message_by_its_own_channel():
    output = channel_report(
        Channel(id="C2", name="private-testing"), Channel(id="C1", name="general")
    )
    # IDs stay in the JSON report; the table shows channel, send time, and text.
    rows = table_rows(output, "✉ Messages")
    assert rows == [
        ["channel", "sent_at", "text"],
        ["private-testing", "2026-01-01 00:00:00Z", "body"],
        ["general", "2026-01-01 00:00:00Z", "body"],
    ]


def test_message_table_renders_channel_names_literally_and_safely():
    output = channel_report(Channel(id="C1", name="[bold]日本語[/bold]\x1b[2J"))
    assert r"[bold]日本語[/bold]\x1b[2J" in output.split("✉ Messages", 1)[1]
    assert "\x1b" not in output


def test_message_table_falls_back_to_the_channel_id_without_a_name():
    rows = table_rows(channel_report(Channel(id="C1", name="")), "✉ Messages")
    assert rows[1][:2] == ["C1", "2026-01-01 00:00:00Z"]


def test_table_folds_long_message_content_instead_of_truncating_it():
    text = " ".join(f"word{index}" for index in range(80))
    output = rendered(message_report(sent(text), verbose=True), width=100, verbose=True)
    assert "word0" in output
    assert "word79" in output
    assert "…" not in output


@pytest.mark.parametrize(
    "text",
    [
        "",
        "message with [brackets]",
        "first\nsecond\tcolumn",
        "Unicode: 日本語 👋 :smile:",
        "\x1b[2Jterminal\x07\r\x08control\x9b",
        "Formatting: \u202eabc\u202c \u2066id\u2069 \ud800",
    ],
)
def test_verbose_reports_keep_exact_message_content_for_the_table_only(text):
    report = message_report(sent(text), verbose=True)
    assert report.messages is not None
    assert report.messages[0].text == text
    assert "text" not in report.model_dump(mode="json")["messages"][0]


def test_table_never_emits_message_terminal_control_sequences():
    controls = "\x07\r\x08\x9b\u202e\u202c\u2066\u2069\ud800"
    report = message_report(sent(f"before\x1b[2Jafter{controls}"), verbose=True)
    output = rendered(report, width=240, verbose=True)
    for control in "\x1b" + controls:
        assert control not in output
        assert control.encode("unicode_escape").decode("ascii") in output
    assert r"\x1b[2J" in output


def test_table_keeps_the_joiners_of_emoji_and_scripts():
    # A family emoji is joined by ZWJ; Persian uses ZWNJ inside words. A
    # zero-width space and a word joiner are formatting, shown as escapes.
    family = "\U0001f468\u200d\U0001f469\u200d\U0001f467"
    text = f"{family} \u0645\u06cc\u200c\u0634\u0648\u0645"
    report = message_report(sent(f"{text}\u200b\u2060"), verbose=True)
    output = rendered(report, width=240, verbose=True)
    assert text in output
    assert r"\u200b\u2060" in output


@pytest.mark.parametrize("verbose", [False, True])
@pytest.mark.parametrize("result", [False, True], ids=["plan", "result"])
def test_only_a_verbose_plan_lists_message_text(verbose, result):
    report = message_report(apply=result, verbose=verbose)
    if result:
        report = finished(report, CleanupResult(eligible=1, deleted=1))
    output = rendered(report, verbose=verbose)
    listed = verbose and not result
    assert (MESSAGE_TEXT in output) == listed
    assert ("sent_at" in output) == listed
    # The table never names a message by its ID.
    assert "1.0" not in output
    # A result does not repeat the plan.
    assert ("1 eligible message" in output) == (not result)
    assert ("general" in output) == (not result)
    assert ("C1" in output) == (not result)
    # JSON never holds message text, verbose or not.
    assert MESSAGE_TEXT not in str(report.model_dump(mode="json"))
