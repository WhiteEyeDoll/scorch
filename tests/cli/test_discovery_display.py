"""The transient discovery display: pages, channels, or candidates done, and
rate-limit waits.

Providers report progress through ``observe_discovery_progress``; the display
draws it only on a terminal. A search retry across every channel names none.
"""

import threading
from functools import partial
from io import StringIO

from rich.console import Console
from rich.text import Text

from scorch.cli.progress import (
    DiscoveryDisplay,
    LiveNotes,
    channel_listing_label,
    discovery_label,
)
from scorch.cli.subjects import FILES, MESSAGES, REACTIONS
from scorch.cli.theme import LIGHT, drawing_in
from scorch.providers.events import DiscoveryNote, DiscoveryProgress, RateLimitWait
from tests.support.cli_harness import TtyStream
from tests.support.reports import assert_role, colour_console


def display(*, terminal: bool) -> tuple[DiscoveryDisplay, StringIO]:
    stream = TtyStream() if terminal else StringIO()
    console = Console(
        file=stream, force_terminal=terminal, color_system=None, width=120
    )
    label = partial(discovery_label, MESSAGES)
    return DiscoveryDisplay(label=label, console=console), stream


def frame(shown: DiscoveryDisplay) -> str:
    console = Console(file=StringIO(), record=True, width=120, color_system=None)
    console.print(shown.renderable())
    return console.export_text()


def test_pages_then_candidates_are_counted_each_from_the_start():
    shown, _ = display(terminal=True)
    with shown:
        shown.progress(DiscoveryProgress(step="search", unit="pages", done=3, total=12))
        text = frame(shown)
        assert "Searching for your messages in all selected channels at once" in text
        assert "3/12 pages" in text
        shown.progress(
            DiscoveryProgress(step="confirm", unit="candidates", done=37, total=912)
        )
        text = frame(shown)
        assert "Confirming your messages against channel history" in text
        assert "37/912 candidates" in text
        assert "pages" not in text


def test_a_listing_without_a_total_counts_what_is_done_alone():
    shown, _ = display(terminal=True)
    with shown:
        shown.progress(DiscoveryProgress(step="search", unit="pages", done=3, total=12))
        # A total an earlier step had does not stay with one that has none.
        shown.progress(DiscoveryProgress(step="channels", unit="pages", done=7))
        text = frame(shown)
        assert "Listing the workspace's channels to find the selected ones" in text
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
        assert "Too many requests · waiting 30s" in frame(shown)
        shown.rate_limited(RateLimitWait())
        assert "Too many requests" not in frame(shown)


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
        "Searching for your messages channel by channel"
    )
    assert discovery_label(FILES, "search", "pages") == (
        "Listing your files in all selected channels at once"
    )
    assert discovery_label(FILES, "search", "channels") == (
        "Listing your files channel by channel"
    )
    assert discovery_label(REACTIONS, "scan", "channels") == (
        "Reading channel history for your reactions"
    )
    # Listing channels reads the same for every subject, and without one.
    assert discovery_label(FILES, "channels", "pages") == (
        channel_listing_label("channels", "pages")
    )
