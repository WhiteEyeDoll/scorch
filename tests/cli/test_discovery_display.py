"""The transient discovery display: pages, channels, or candidates done, and
rate-limit waits.

Providers report progress through ``observe_discovery_progress``; the display
draws it only on a terminal. A search retry across every channel names none.
"""

import threading
from functools import partial
from io import StringIO

import pytest
from rich.console import Console
from rich.text import Text

from scorch.cli.progress import (
    DiscoveryDisplay,
    LiveNotes,
    channel_listing_label,
    discovery_label,
)
from scorch.cli.subjects import FILES, MESSAGES, REACTIONS, Subject
from scorch.cli.theme import LIGHT, drawing_in
from scorch.providers.events import DiscoveryNote, DiscoveryProgress, RateLimitWait
from tests.support.cli_harness import TtyStream
from tests.support.reports import assert_role, colour_console


def display(
    *, terminal: bool, subject: Subject = MESSAGES
) -> tuple[DiscoveryDisplay, StringIO]:
    stream = TtyStream() if terminal else StringIO()
    console = Console(
        file=stream, force_terminal=terminal, color_system=None, width=120
    )
    label = partial(discovery_label, subject)
    return DiscoveryDisplay(label=label, console=console), stream


def frame(shown: DiscoveryDisplay, width: int = 120) -> str:
    console = Console(file=StringIO(), record=True, width=width, color_system=None)
    console.print(shown.renderable())
    return console.export_text()


def lines(shown: DiscoveryDisplay) -> list[str]:
    return frame(shown, width=100).splitlines()


def channel(done: int, *, name: str | None = None) -> DiscoveryProgress:
    return DiscoveryProgress(
        step="search",
        unit="channels",
        done=done,
        total=12,
        channel_id=None if done == 12 else f"C{done}",
        channel_name=name,
    )


# What Rich draws a bar with.
BAR = "━"

CANDIDATES = DiscoveryProgress(step="confirm", unit="candidates", done=30, total=120)


def test_pages_then_candidates_are_counted_each_from_the_start():
    shown, _ = display(terminal=True)
    with shown:
        shown.progress(DiscoveryProgress(step="search", unit="pages", done=3, total=12))
        text = frame(shown)
        assert "Searching in all channels at once" in text
        assert "3 of 12 pages" in text
        shown.progress(
            DiscoveryProgress(step="confirm", unit="candidates", done=37, total=912)
        )
        (line,) = lines(shown)
        assert "Confirming against history" in line
        assert "37/912 candidates" in line


def test_the_channel_being_read_is_named_or_else_identified():
    shown, _ = display(terminal=True)
    with shown:
        shown.progress(
            DiscoveryProgress(
                step="search",
                unit="channels",
                done=3,
                total=12,
                channel_id="C1",
                channel_name="general",
            )
        )
        text = frame(shown)
        assert "3 of 12 channels · general" in text
        assert "C1" not in text
        shown.progress(
            DiscoveryProgress(
                step="search", unit="channels", done=4, total=12, channel_id="C2"
            )
        )
        assert "4 of 12 channels · C2" in frame(shown)


def test_a_channels_read_shows_its_step_beneath_the_channel():
    shown, _ = display(terminal=True)
    with shown:
        shown.progress(channel(3, name="general"))
        shown.progress(CANDIDATES)
        outer, inner = lines(shown)
        assert outer.startswith("▶ Searching channel by channel")
        assert inner.startswith("  Confirming against history")
        assert "30/120 candidates" in inner
        # The next channel's read starts without the last one's step.
        shown.progress(channel(4, name="general"))
        outer, _ = lines(shown)
        assert "4 of 12 channels · general" in outer
        assert "candidates" not in frame(shown)


def test_only_steps_counting_many_items_have_a_bar():
    shown, _ = display(terminal=True)
    with shown:
        shown.progress(DiscoveryProgress(step="search", unit="pages", done=3, total=12))
        assert BAR not in frame(shown)
        shown.progress(channel(3, name="general"))
        shown.progress(CANDIDATES)
        outer, inner = lines(shown)
        assert BAR not in outer
        assert BAR in inner


@pytest.mark.parametrize("subject", [MESSAGES, FILES, REACTIONS])
def test_a_channels_name_takes_the_space_a_bar_would_and_is_cut_only_to_fit(
    subject,
):
    # A 25-character name fits whole at 100 columns beside every label.
    name = "engineering-announcements"
    shown, _ = display(terminal=True, subject=subject)
    with shown:
        shown.progress(channel(3, name=name))
        shown.progress(CANDIDATES)
        outer, _ = frame(shown, width=100).splitlines()
        assert f"3 of 12 channels · {name} " in outer
        outer, _ = frame(shown, width=70).splitlines()
        assert "3 of 12 channels · engin" in outer
        assert f"{name} " not in outer
        # The time keeps its place at the right edge either way.
        assert outer.endswith("0:00:00")


def test_a_channel_loop_keeps_its_height_through_steps_and_waits():
    shown, _ = display(terminal=True)
    with shown:
        shown.progress(channel(3))
        assert lines(shown)[1] == ""
        shown.progress(CANDIDATES)
        shown.progress(DiscoveryProgress(step="read", unit="pages", done=1, total=4))
        assert lines(shown)[1].startswith("  Reading")
        # A wait takes the place of the read's step, not a line of its own.
        shown.rate_limited(RateLimitWait(seconds=30))
        assert lines(shown)[1] == "  Rate limited · 30s"
        shown.rate_limited(RateLimitWait())
        assert lines(shown)[1].startswith("  Reading")
        shown.progress(channel(4))
        assert lines(shown)[1] == ""
        shown.rate_limited(RateLimitWait(seconds=30))
        assert lines(shown)[1] == "  Rate limited · 30s"
        shown.rate_limited(RateLimitWait())
        assert lines(shown)[1] == ""


def test_the_channels_read_step_goes_when_the_loop_ends():
    shown, _ = display(terminal=True)
    with shown:
        shown.progress(channel(11))
        shown.progress(CANDIDATES)
        assert len(lines(shown)) == 2
        shown.progress(channel(12))
        (line,) = lines(shown)
        assert "12 of 12 channels" in line
        # A step after the loop is not part of a channel's read: it replaces it.
        shown.progress(CANDIDATES)
        (line,) = lines(shown)
        assert line.startswith("▶ Confirming against history")


def test_a_listing_without_a_total_counts_what_is_done_alone():
    shown, _ = display(terminal=True)
    with shown:
        shown.progress(DiscoveryProgress(step="search", unit="pages", done=3, total=12))
        # A total an earlier step had does not stay with one that has none.
        shown.progress(DiscoveryProgress(step="channels", unit="pages", done=7))
        text = frame(shown)
        assert "Listing channels" in text
        assert "7 pages" in text
        assert "/" not in text


def test_frames_drawn_from_another_thread_keep_the_invocations_palette():
    # Rich redraws a live display from its own refresh thread, which does not
    # see the invocation's palette; the timer must not flicker between two.
    with drawing_in(LIGHT):
        shown, _ = display(terminal=True)
    with shown:
        shown.progress(DiscoveryProgress(step="search", unit="pages", done=3, total=12))
        frames: list = []
        refresh = threading.Thread(target=lambda: frames.append(shown.renderable()))
        refresh.start()
        refresh.join()
    console = colour_console(120)
    console.print(frames[0])
    output = Text.from_ansi(console.export_text(styles=True))
    assert_role(output, "pages", LIGHT.muted)
    assert_role(output, "0:00:00", LIGHT.muted)


def test_a_rate_limit_wait_shows_a_countdown_until_the_retry():
    shown, _ = display(terminal=True)
    with shown:
        shown.rate_limited(RateLimitWait(seconds=30))
        assert "Rate limited · 30s" in frame(shown)
        shown.rate_limited(RateLimitWait())
        assert "Rate limited" not in frame(shown)


def test_a_wait_in_a_single_step_takes_the_place_of_its_label():
    shown, _ = display(terminal=True)
    with shown:
        shown.progress(DiscoveryProgress(step="search", unit="pages", done=3, total=12))
        shown.rate_limited(RateLimitWait(seconds=30))
        (line,) = lines(shown)
        assert line.startswith("▶ Rate limited · 30s")
        assert "3 of 12 pages" in line
        shown.rate_limited(RateLimitWait())
        (line,) = lines(shown)
        assert line.startswith("▶ Searching in all channels at once")


def test_redirected_output_receives_nothing():
    shown, stream = display(terminal=False)
    with shown:
        shown.progress(DiscoveryProgress(step="search", unit="pages", done=1, total=2))
        shown.rate_limited(RateLimitWait(seconds=5))
        shown.rate_limited(RateLimitWait())
    assert stream.getvalue() == ""


def test_a_search_retry_across_every_channel_names_no_channel():
    stream = StringIO()
    console = Console(file=stream, color_system=None, width=200)
    LiveNotes(console)(DiscoveryNote(kind="search_retry"))
    assert stream.getvalue().startswith("Search results are inconsistent;")


def test_a_reaction_scan_is_announced_once_for_every_channel():
    stream = StringIO()
    notes = LiveNotes(Console(file=stream, color_system=None, width=200))
    for channel_id in ("C1", "C2", "C3"):
        notes(DiscoveryNote(kind="reaction_scan", channel_id=channel_id))
    lines = stream.getvalue().splitlines()
    assert len(lines) == 1
    assert "instead of listing them directly" in lines[0]
    assert "C1" not in lines[0]


def test_each_step_is_named_in_the_subjects_words():
    assert discovery_label(MESSAGES, "search", "channels") == (
        "Searching channel by channel"
    )
    assert discovery_label(FILES, "search", "pages") == (
        "Listing files in all channels at once"
    )
    assert discovery_label(FILES, "search", "channels") == (
        "Listing files channel by channel"
    )
    assert discovery_label(MESSAGES, "read", "channels") == (
        "Reading channel by channel"
    )
    assert discovery_label(REACTIONS, "scan", "channels") == (
        "Scanning history for reactions"
    )
    # Listing channels reads the same for every subject, and without one.
    assert discovery_label(FILES, "channels", "pages") == (
        channel_listing_label("channels", "pages")
    )
