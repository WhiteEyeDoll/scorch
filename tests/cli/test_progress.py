"""The transient progress line of a cleanup run, and its rate-limit countdown,
through its public read seam.

``state`` is what the line shows, ``renderable()`` the frame it would draw
(also where nothing is drawn), and ``live`` whether it is drawn right now.
"""

import asyncio
import re
import threading
from io import StringIO

import pytest
from rich.color import Color
from rich.console import Console
from rich.text import Text

from scorch.cleanup import CleanupProgress, CleanupResult, MessageAction
from scorch.cleanup.models import CleanupProgressStatus
from scorch.cli.progress import ChangeDisplay
from scorch.cli.render.cleanup import render_cleanup
from scorch.cli.subjects import FILES, MESSAGES, REACTIONS, Subject
from scorch.cli.theme import DARK, LIGHT, drawing_in
from scorch.providers.events import RateLimitWait
from scorch.providers.models import File, Message, Reaction
from scorch.values import Choice
from tests.support.ansi import colour_styles
from tests.support.cli_harness import TtyStream
from tests.support.reports import (
    assert_role,
    colour_console,
    failure,
    finished,
    plain_console,
    reacted,
    sent,
    styles_at,
    subject_report,
    uploaded,
)
from tests.support.secrets import MESSAGE_TEXT, PRIVATE_FILE_NAME, REACTED_TEXT

pytestmark = pytest.mark.usefixtures("xterm_environment")

type Item = Message | File | Reaction

# What each subject changes, and how its verbose line shows the item.
SUBJECTS = [
    pytest.param(MESSAGES, sent(), MESSAGE_TEXT, id="messages"),
    pytest.param(FILES, uploaded("F1", "C1"), f"F1 {PRIVATE_FILE_NAME}", id="files"),
    pytest.param(REACTIONS, reacted("1.0"), f":fire: {REACTED_TEXT}", id="reactions"),
]
# The in-flight status of each kind of change, and the words it is shown in.
IN_FLIGHT = [
    pytest.param(MESSAGES, "delete", "deleting", "Deleting", id="messages"),
    pytest.param(MESSAGES, "redact", "redacting", "Redacting", id="redaction"),
    pytest.param(FILES, "delete", "deleting", "Deleting", id="files"),
    pytest.param(REACTIONS, "delete", "deleting", "Removing", id="reactions"),
]
# Each status's label for messages deleted one by one: the status, capitalized.
STATUS_TEXT: dict[CleanupProgressStatus, str] = {
    status: status.replace("_", " ").capitalize()
    for status in Choice[CleanupProgressStatus](CleanupProgressStatus).values
}


def line(
    subject: Subject = MESSAGES,
    *,
    action: MessageAction = "delete",
    terminal: bool = False,
    verbose: bool = False,
    eligible: int = 4,
    width: int = 180,
) -> tuple[ChangeDisplay, StringIO]:
    """A progress line on a console that is a terminal or redirected output."""
    stream = TtyStream() if terminal else StringIO()
    console = Console(
        file=stream, force_terminal=terminal, color_system=None, width=width
    )
    progress = ChangeDisplay(
        eligible,
        subject=subject,
        words=subject.words(action),
        console=console,
        verbose=verbose,
    )
    return progress, stream


def event(
    status: CleanupProgressStatus = "starting",
    *,
    eligible: int = 4,
    processed: int = 0,
    deleted: int = 0,
    redacted: int = 0,
    already_gone: int = 0,
    failed: int = 0,
    item: Item | None = None,
) -> CleanupProgress:
    return CleanupProgress(
        status=status,
        eligible=eligible,
        processed=processed,
        deleted=deleted,
        redacted=redacted,
        removed=0,
        already_gone=already_gone,
        failed=failed,
        item=item,
    )


def frame(progress: ChangeDisplay, *, width: int = 180) -> str:
    """The frame the line would draw now, as plain text."""
    console = plain_console(width)
    console.print(progress.renderable())
    return console.export_text()


def styled_frame(progress: ChangeDisplay, *, width: int = 180) -> Text:
    """The frame the line would draw now, with its colours."""
    console = colour_console(width)
    console.print(progress.renderable())
    return Text.from_ansi(console.export_text(styles=True))


def plain(stream: StringIO) -> str:
    return Text.from_ansi(stream.getvalue()).plain


def run_to_completion(progress: ChangeDisplay, item: Item) -> None:
    progress.update(event())
    for count in range(1, 5):
        progress.update(
            event("deleting", processed=count - 1, deleted=count - 1, item=item)
        )
        progress.update(event("deleted", processed=count, deleted=count, item=item))
    progress.update(event("complete", processed=4, deleted=4))


@pytest.mark.parametrize(("subject", "item", "shown"), SUBJECTS)
@pytest.mark.parametrize("terminal", [False, True])
def test_success_counts_in_one_transient_live_context(subject, item, shown, terminal):
    progress, stream = line(subject, terminal=terminal)
    with progress as entered:
        assert entered is progress
        assert not progress.live
        run_to_completion(progress, item)
        assert progress.live is terminal
        # Without --verbose the line never holds an item's content.
        assert progress.state.item is None
    assert not progress.live
    output = frame(progress)
    assert "4/4" in output
    assert f"{subject.done_label.lower()} 4 · gone 0 · failed 0" in output
    assert "redacted" not in output
    assert "Complete" in output
    assert "0:00" in output
    assert progress.state.counts.processed == progress.state.counts.deleted == 4
    assert shown not in output + plain(stream)
    if terminal:
        assert "\x1b[" in stream.getvalue()
        assert "\r" in stream.getvalue()
    else:
        assert stream.getvalue() == ""
        assert output.count("▶ Cleaning up") == 1


@pytest.mark.parametrize(("subject", "item", "shown"), SUBJECTS)
def test_in_flight_and_done_statuses_use_the_subjects_words(subject, item, shown):
    progress, _ = line(subject)
    with progress:
        progress.update(event("deleting", item=item))
        assert progress.state.status == subject.doing_label
        progress.update(event("deleted", processed=1, deleted=1, item=item))
        assert progress.state.status == subject.done_label
    assert subject.done_label in frame(progress)


@pytest.mark.parametrize(("subject", "item", "shown"), SUBJECTS)
@pytest.mark.parametrize("terminal", [False, True])
def test_nonfatal_failure_and_already_gone_counts(subject, item, shown, terminal):
    progress, _ = line(subject, terminal=terminal, eligible=3)
    with progress:
        progress.update(event(eligible=3))
        progress.update(event("deleted", eligible=3, processed=1, deleted=1, item=item))
        progress.update(
            event("already_gone", eligible=3, processed=2, deleted=1, already_gone=1)
        )
        progress.update(
            event(
                "failed", eligible=3, processed=3, deleted=1, already_gone=1, failed=1
            )
        )
        progress.update(
            event(
                "complete", eligible=3, processed=3, deleted=1, already_gone=1, failed=1
            )
        )
    output = frame(progress)
    assert "3/3" in output
    assert f"{subject.done_label.lower()} 1 · gone 1 · failed 1" in output
    assert "Complete" in output
    assert progress.state.counts.failed == progress.state.counts.already_gone == 1


@pytest.mark.parametrize(("subject", "item", "shown"), SUBJECTS)
@pytest.mark.parametrize("terminal", [False, True])
@pytest.mark.parametrize("status", ["stopped", "cancelled"])
def test_terminal_events_preserve_partial_counts(
    *, subject, item, shown, terminal, status
):
    progress, _ = line(subject, terminal=terminal)
    with progress:
        progress.update(event())
        progress.update(event("deleted", processed=1, deleted=1, item=item))
        progress.update(event(status, processed=2, deleted=1, failed=1))
    output = frame(progress)
    assert "2/4" in output
    assert f"{subject.done_label.lower()} 1 · gone 0 · failed 1" in output
    assert STATUS_TEXT[status] in output
    assert "4/4" not in output
    assert "Complete" not in output
    assert progress.state.counts.processed == 2


@pytest.mark.parametrize("terminal", [False, True])
@pytest.mark.parametrize(
    "exception", [RuntimeError("failure"), asyncio.CancelledError()]
)
@pytest.mark.parametrize("final_event", [False, True])
def test_exception_closes_live_without_inventing_completion(
    *, terminal, exception, final_event
):
    progress, _ = line(terminal=terminal)
    status: CleanupProgressStatus = (
        "cancelled" if isinstance(exception, asyncio.CancelledError) else "stopped"
    )
    # The progress line's exit is what is tested, so the failure starts inside.
    with pytest.raises(type(exception)), progress:  # noqa: PT012
        progress.update(event("deleted", processed=1, deleted=1))
        assert progress.live is terminal
        if final_event:
            progress.update(event(status, processed=1, deleted=1))
        raise exception
    assert not progress.live
    output = frame(progress)
    assert "1/4" in output
    assert "Complete" not in output
    assert progress.state.counts.processed == 1
    assert (STATUS_TEXT[status] in output) == final_event


@pytest.mark.parametrize("terminal", [False, True])
def test_no_events_produce_no_phantom_completion(terminal):
    progress, stream = line(terminal=terminal)
    with progress:
        assert not progress.live
    assert stream.getvalue() == ""
    assert progress.state.counts.processed == 0
    output = frame(progress)
    assert "0/4" in output
    assert "Waiting" in output
    # Nothing started, so no time has elapsed either.
    assert "-:--:--" in output


@pytest.mark.parametrize("terminal", [False, True])
@pytest.mark.parametrize("status", ["starting", "complete"])
def test_zero_total_is_safe_and_preserves_event_status(terminal, status):
    progress, _ = line(terminal=terminal, eligible=0)
    with progress:
        progress.update(event(status, eligible=0))
    output = frame(progress)
    assert "0/0" in output
    assert STATUS_TEXT[status] in output
    assert ("Complete" in output) == (status == "complete")


@pytest.mark.parametrize(("subject", "item", "shown"), SUBJECTS)
@pytest.mark.parametrize("terminal", [False, True])
def test_verbose_shows_the_current_item_below_the_line(subject, item, shown, terminal):
    progress, stream = line(subject, terminal=terminal, verbose=True)
    with progress:
        progress.update(event("deleting", item=item))
        assert progress.state.item == shown
        lines = frame(progress).strip().splitlines()
        if not terminal:
            assert stream.getvalue() == ""
    assert len(lines) == 3
    assert "▶ Cleaning up" in lines[0]
    assert subject.doing_label in lines[1]
    assert shown not in lines[0] + lines[1]
    assert lines[2] == shown


@pytest.mark.parametrize("terminal", [False, True])
def test_verbose_replaces_the_current_item_instead_of_accumulating(terminal):
    progress, _ = line(terminal=terminal, verbose=True)
    with progress:
        progress.update(event("deleted", processed=1, deleted=1, item=sent("FIRST")))
        progress.update(event("deleting", processed=1, deleted=1, item=sent("LAST")))
        assert progress.state.item == "LAST"
        progress.update(event("complete", processed=4, deleted=4))
    output = frame(progress)
    assert "Complete" in output
    # The final event has no item; the last one shown stays.
    assert output.count("LAST") == 1
    assert "FIRST" not in output
    assert len(output.strip().splitlines()) == 3


def test_verbose_unicode_markup_and_controls_are_literal_and_one_line():
    progress, _ = line(verbose=True, width=240)
    controls = "\x07\r\x08\x9b\u202e\u202c\u2066\u2069\ud800"
    body = f"[bold red]日本語 👋[/bold red]\nnext\tcell\x1b[2J{controls}\u2028end"
    with progress:
        progress.update(event("deleting", item=sent(body)))
    output = frame(progress, width=240)
    assert "[bold red]日本語 👋[/bold red]" in output
    assert " ↵ next cell" in output
    for control in "\x1b\t\u2028" + controls:
        assert control not in output
    for control in "\x1b" + controls:
        assert control.encode("unicode_escape").decode("ascii") in output
    assert r"\x1b[2J" in output
    assert len(output.strip().splitlines()) == 3


@pytest.mark.parametrize("width", [80, 180, 300])
def test_long_verbose_items_are_bounded_and_ellipsized(width):
    progress, _ = line(verbose=True, width=width)
    with progress:
        progress.update(event("deleting", item=sent("日本語 " * 500 + "HIDDEN-END")))
    lines = frame(progress, width=width).strip().splitlines()
    assert len(lines) == 3
    assert "…" in lines[2]
    assert "HIDDEN-END" not in lines[2]
    assert Text(lines[2]).cell_len <= 120


@pytest.mark.parametrize("console_kind", ["forced-colour", "opted-out"])
def test_a_console_that_is_not_a_live_terminal_never_animates(
    console_kind, monkeypatch
):
    if console_kind == "forced-colour":
        # FORCE_COLOR makes redirected output look like a terminal to Rich.
        monkeypatch.setenv("FORCE_COLOR", "1")
        stream = StringIO()
        console = Console(file=stream)
        assert console.is_terminal
        assert not console.file.isatty()
    else:
        # A terminal, but the console opts out of terminal output.
        stream = TtyStream()
        console = Console(file=stream, force_terminal=False)
    progress = ChangeDisplay(
        4, subject=MESSAGES, words=MESSAGES.words("delete"), console=console
    )
    with progress:
        progress.update(event("deleting", processed=1, deleted=1))
        progress.rate_limited(RateLimitWait(seconds=3))
        progress.rate_limited(RateLimitWait())
        progress.update(event("cancelled", processed=2, deleted=1, failed=1))
        assert not progress.live
    assert stream.getvalue() == ""
    assert progress.state.counts.processed == 2
    assert progress.state.counts.failed == 1


@pytest.mark.parametrize("terminal", [False, True])
def test_a_stderr_console_leaves_json_stdout_untouched(terminal, capsys, monkeypatch):
    console = Console(
        stderr=True, force_terminal=terminal, color_system=None, width=180
    )
    # The console writes to capsys's stderr, which is no terminal of its own.
    monkeypatch.setattr(console.file, "isatty", lambda: terminal)
    progress = ChangeDisplay(
        4, subject=MESSAGES, words=MESSAGES.words("delete"), console=console
    )
    with progress:
        progress.update(event("deleted", processed=1, deleted=1))
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "1/4" in frame(progress)
    if terminal:
        assert "1/4" in Text.from_ansi(captured.err).plain
    else:
        assert captured.err == ""


@pytest.mark.parametrize("terminal", [False, True])
@pytest.mark.parametrize("verbose", [False, True])
def test_redaction_updates_one_region_and_counts_each_message_once(terminal, verbose):
    progress, stream = line(
        action="delete_or_redact",
        terminal=terminal,
        verbose=verbose,
        width=240,
        eligible=2,
    )
    body = sent("[bold]PRIVATE-BODY[/bold]\nnext\x1b[2J")
    with progress:
        progress.update(event(eligible=2))
        progress.update(event("deleting", eligible=2, item=body))
        progress.update(event("redacting", eligible=2, item=body))
        assert progress.state.status == "Redacting"
        assert progress.state.counts.redacted == progress.state.counts.processed == 0
        progress.update(
            event("redacted", eligible=2, processed=1, redacted=1, item=body)
        )
        assert progress.state.status == "Redacted"
        assert progress.state.counts.redacted == progress.state.counts.processed == 1
        progress.update(
            event("deleted", eligible=2, processed=2, deleted=1, redacted=1)
        )
        progress.update(
            event("complete", eligible=2, processed=2, deleted=1, redacted=1)
        )
        # The state keeps the text; only the frame escapes it, on one line.
        assert progress.state.item == (body.text if verbose else None)
    output = frame(progress, width=240)
    assert (r"[bold]PRIVATE-BODY[/bold] ↵ next\x1b[2J" in output) == verbose
    assert "2/2" in output
    assert "deleted 1 · redacted 1 · gone 0 · failed 0" in output
    assert ("PRIVATE-BODY" in output) == verbose
    assert ("PRIVATE-BODY" in plain(stream)) == (verbose and terminal)
    assert output.count("▶ Cleaning up") == 1
    assert len(output.strip().splitlines()) == (3 if verbose else 2)


@pytest.mark.parametrize("status", ["stopped", "cancelled"])
def test_redaction_partial_stop_never_advances_to_total(status):
    progress, _ = line(action="redact", eligible=5)
    with progress:
        progress.update(event("redacted", eligible=5, processed=1, redacted=1))
        progress.update(event("redacting", eligible=5, processed=1, redacted=1))
        progress.update(event(status, eligible=5, processed=2, redacted=1, failed=1))
    output = frame(progress)
    assert "2/5" in output
    assert "5/5" not in output
    # Redaction alone shows its deletion count only when one happened.
    assert "redacted 1 · gone 0 · failed 1" in output
    assert "deleted" not in output
    assert STATUS_TEXT[status] in output
    assert "Complete" not in output


@pytest.mark.parametrize(
    ("status", "role"),
    [
        ("starting", DARK.apply),
        ("deleting", DARK.apply),
        ("redacting", DARK.apply),
        ("deleted", DARK.success),
        ("redacted", DARK.success),
        ("complete", DARK.success),
        ("already_gone", DARK.preview),
        ("failed", f"bold {DARK.error}"),
        ("stopped", DARK.error),
        ("cancelled", DARK.error),
    ],
)
def test_status_and_label_render_with_distinct_palette_roles(status, role):
    progress, _ = line(action="delete_or_redact", eligible=14)
    with progress:
        progress.update(event(status, eligible=14, processed=2))
    output = styled_frame(progress)
    assert_role(output, "▶ Cleaning up", DARK.apply)
    assert_role(output, "2/14", DARK.preview)
    assert_role(output, "0:00:00", DARK.muted)
    status_line = output[output.plain.index("\n") :]
    assert_role(status_line, STATUS_TEXT[status], role)


def test_frames_drawn_from_another_thread_keep_the_invocations_palette():
    # Rich redraws a live display from its own refresh thread, which does not
    # see the invocation's palette; the line must not flicker between two.
    with drawing_in(LIGHT):
        progress, _ = line(eligible=14)
        with progress:
            progress.update(event("deleted", eligible=14, processed=2))
    frames: list = []
    refresh = threading.Thread(target=lambda: frames.append(progress.renderable()))
    refresh.start()
    refresh.join()
    console = colour_console(180)
    console.print(frames[0])
    output = Text.from_ansi(console.export_text(styles=True))
    assert_role(output, "2/14", LIGHT.preview)
    assert_role(output, "0:00:00", LIGHT.muted)


@pytest.mark.parametrize(("subject", "action", "status", "shown"), IN_FLIGHT)
def test_rate_limit_countdown_preserves_counts_and_restores_the_status(
    *, subject, action, status, shown, monkeypatch
):
    clock = [100.0]
    # The countdown reads the module's clock; there is no other seam for time.
    monkeypatch.setattr("scorch.cli.progress.monotonic", lambda: clock[0])
    progress, stream = line(subject, action=action)
    with progress:
        progress.update(event(status, processed=1, deleted=1))
        before = progress.state
        progress.rate_limited(RateLimitWait(seconds=10))
        assert "Too many requests · waiting 10s" in frame(progress)
        clock[0] = 102.2
        assert "Too many requests · waiting 8s" in frame(progress)
        clock[0] = 111.0
        assert "Too many requests · waiting 0s" in frame(progress)
        progress.rate_limited(RateLimitWait(seconds=4))
        clock[0] = 112.0
        assert "Too many requests · waiting 3s" in frame(progress)
        # Waiting processes nothing.
        assert progress.state.model_copy(update={"retry_at": None}) == before
        progress.rate_limited(RateLimitWait())
        assert progress.state == before
    assert stream.getvalue() == ""
    output = frame(progress)
    assert "Too many requests" not in output
    assert shown in output
    assert "1/4" in output


@pytest.mark.parametrize("status", ["stopped", "cancelled"])
def test_a_wait_before_the_first_change_starts_the_line_and_the_final_event_wins(
    status,
):
    progress, stream = line()
    with progress:
        progress.rate_limited(RateLimitWait())
        # Ending a wait that never began starts nothing.
        assert "-:--:--" in frame(progress)
        progress.rate_limited(RateLimitWait(seconds=5))
        assert "-:--:--" not in frame(progress)
        assert "Too many requests · waiting" in frame(progress)
        progress.update(event(status))
        progress.rate_limited(RateLimitWait())
        assert progress.state.retry_at is None
    assert stream.getvalue() == ""
    output = frame(progress)
    assert status.capitalize() in output
    assert "0/4" in output
    assert "Complete" not in output


def test_a_redirected_wait_is_silent_but_its_frame_has_two_lines():
    progress, stream = line()
    with progress:
        progress.update(event("deleting", processed=1, deleted=1))
        progress.rate_limited(RateLimitWait(seconds=7))
        assert stream.getvalue() == ""
        assert not progress.live
        assert progress.state.counts.processed == 1
        lines = frame(progress).rstrip().splitlines()
    assert stream.getvalue() == ""
    assert len(lines) == 2
    assert "▶ Cleaning up" in lines[0]
    assert "1/4" in lines[0]
    assert "Too many requests" not in lines[0]
    assert "deleted 1 · gone 0 · failed 0" in lines[1]
    assert "Too many requests · waiting" in lines[1]


def test_rate_limit_status_requires_an_active_line():
    progress, _ = line()
    with pytest.raises(RuntimeError, match="active context"):
        progress.rate_limited(RateLimitWait(seconds=1))
    with progress:
        pass
    with pytest.raises(RuntimeError, match="active context"):
        progress.rate_limited(RateLimitWait())


def test_rate_limit_warning_keeps_its_own_colour_and_restores_action_style():
    progress, _ = line()
    with progress:
        progress.update(event("deleting", processed=1, deleted=1))
        progress.rate_limited(RateLimitWait(seconds=3))
        assert_role(styled_frame(progress), "Too many requests · waiting", DARK.warning)
        assert progress.state.counts.processed == 1
        progress.rate_limited(RateLimitWait())
        output = styled_frame(progress)
        assert "Too many requests" not in output.plain
        assert_role(output, "Deleting", DARK.apply)
        assert progress.state.counts.processed == 1


@pytest.mark.parametrize("count", [0, 1])
def test_outcome_counts_use_status_colours_only_when_nonzero(count):
    progress, _ = line()
    with progress:
        progress.update(
            event(
                "failed" if count else "starting",
                processed=4 * count,
                deleted=count,
                redacted=count,
                already_gone=count,
                failed=count,
            )
        )
    output = styled_frame(progress)
    counts = output[output.plain.index("\n") + 1 :]
    # Deletion alone shows its redaction count only when one happened.
    redacted = f"redacted {count} · " if count else ""
    expected = f"deleted {count} · {redacted}gone {count} · failed {count}"
    assert counts.plain.startswith(expected)
    for label, accent in (
        ("deleted", DARK.success),
        *((("redacted", DARK.success),) if count else ()),
        ("gone", DARK.preview),
        ("failed", DARK.error),
    ):
        offset = counts.plain.index(f"{label} ") + len(label) + 1
        assert_role(
            counts[offset : offset + 1], str(count), accent if count else DARK.muted
        )


@pytest.mark.parametrize(
    ("processed", "colours"),
    [(0, {DARK.track}), (2, {DARK.progress, DARK.track}), (4, {DARK.success})],
)
def test_the_bar_shows_its_track_progress_and_finished_colours(processed, colours):
    progress, _ = line()
    with progress:
        progress.update(event("deleting", processed=processed))
    output = styled_frame(progress)
    bar = re.search(r"[━╸╺]+", output.plain)
    assert bar is not None
    shown = {
        style.color for style in styles_at(output[bar.start() : bar.end()], bar.group())
    }
    assert shown == {Color.parse(colour) for colour in colours}


@pytest.mark.parametrize("color_mode", ["NO_COLOR", "no_color", "color_system"])
@pytest.mark.parametrize("verbose", [False, True])
def test_disabling_color_preserves_the_exact_plain_frame(
    color_mode, verbose, monkeypatch
):
    progress, _ = line(verbose=verbose)
    with progress:
        progress.update(
            event(
                "complete",
                processed=4,
                deleted=4,
                item=sent("[red]LITERAL[/red] 日本語"),
            )
        )
    coloured = StringIO()
    Console(file=coloured, force_terminal=True, color_system="256", width=180).print(
        progress.renderable()
    )
    assert colour_styles(coloured.getvalue())
    if color_mode == "NO_COLOR":
        monkeypatch.setenv("NO_COLOR", "1")
    uncoloured = StringIO()
    Console(
        file=uncoloured,
        force_terminal=True,
        color_system=None if color_mode == "color_system" else "256",
        no_color=True if color_mode == "no_color" else None,
        width=180,
    ).print(progress.renderable())
    output = uncoloured.getvalue()
    assert not colour_styles(output)
    # The same frame, character for character, only without colour.
    assert Text.from_ansi(output).plain == plain(coloured)
    assert ("[red]LITERAL[/red] 日本語" in output) == verbose


def test_coloured_output_keeps_item_text_literal_in_the_body_style():
    progress, stream = line(verbose=True, width=240)
    body = "[bold green]PRIVATE 日本語[/bold green]\nnext\x1b[2J\x07"
    literal = r"[bold green]PRIVATE 日本語[/bold green] ↵ next\x1b[2J\x07"
    with progress:
        progress.update(event("failed", item=sent(body)))
    output = styled_frame(progress, width=240)
    assert output.plain.rstrip().splitlines()[2] == literal
    assert_role(output, literal, DARK.body)
    assert "\x1b[2J" not in output.plain
    assert "\x07" not in output.plain
    assert stream.getvalue() == ""


def test_updates_require_an_active_fresh_context():
    progress, _ = line()
    with pytest.raises(RuntimeError, match="active context"):
        progress.update(event())
    with progress:
        progress.update(event())
    with pytest.raises(RuntimeError, match="active context"):
        progress.update(event())
    with pytest.raises(RuntimeError, match="fresh context"), progress:
        pass
    assert frame(progress).count("▶ Cleaning up") == 1


@pytest.mark.parametrize("width", [45, 80, 180])
@pytest.mark.parametrize("verbose", [False, True])
def test_the_bar_keeps_its_width_whatever_the_status_and_countdown(
    width, verbose, monkeypatch
):
    clock = [100.0]
    # The countdown reads the module's clock; there is no other seam for time.
    monkeypatch.setattr("scorch.cli.progress.monotonic", lambda: clock[0])
    progress, _ = line(verbose=verbose, width=width)
    bars: set[tuple[int, int]] = set()

    def snapshot(status: str) -> None:
        lines = frame(progress, width=width).rstrip().splitlines()
        assert len(lines) == (3 if verbose else 2)
        assert "2000/4000" in lines[0]
        assert status in lines[1]
        assert all(Text(shown).cell_len <= width for shown in lines)
        bar = re.search(r"[━╸╺]+", lines[0])
        assert bar is not None
        bars.add(bar.span())

    with progress:
        progress.update(
            event(
                "deleting",
                eligible=4000,
                processed=2000,
                deleted=2000,
                item=sent("CURRENT-MESSAGE"),
            )
        )
        snapshot("Deleting")
        progress.rate_limited(RateLimitWait(seconds=10))
        snapshot("Too many requests · waiting 10s")
        clock[0] = 109.1
        snapshot("Too many requests · waiting 1s")
        progress.rate_limited(RateLimitWait())
        snapshot("Deleting")
        progress.update(
            event("redacting", eligible=4000, processed=2000, deleted=1, redacted=1999)
        )
        snapshot("Redacting")
    assert len(bars) == 1


@pytest.mark.parametrize("status", ["complete", "stopped", "cancelled"])
@pytest.mark.parametrize("verbose", [False, True])
@pytest.mark.parametrize("dumb_terminal", [False, True])
def test_redirected_and_dumb_terminals_stay_silent_through_updates_and_exit(
    *, status, verbose, dumb_terminal, monkeypatch
):
    monkeypatch.setenv("TERM", "dumb" if dumb_terminal else "xterm")
    progress, stream = line(terminal=dumb_terminal, verbose=verbose)
    with progress:
        for current in ("starting", "deleting", "redacting", "redacted"):
            progress.update(event(current, item=sent("PRIVATE-BODY")))
            assert stream.getvalue() == ""
        progress.rate_limited(RateLimitWait(seconds=10))
        progress.rate_limited(RateLimitWait())
        progress.update(event(status, processed=2, redacted=1, failed=1))
        assert stream.getvalue() == ""
        assert not progress.live
    assert stream.getvalue() == ""
    assert progress.state.counts.processed == 2
    assert progress.state.counts.redacted == progress.state.counts.failed == 1
    assert STATUS_TEXT[status] in frame(progress)


@pytest.mark.parametrize("status", ["complete", "stopped", "cancelled"])
@pytest.mark.parametrize("verbose", [False, True])
def test_transient_terminal_rows_are_erased_before_the_final_result(status, verbose):
    progress, stream = line(terminal=True, verbose=verbose)
    with progress:
        progress.update(
            event("redacting", processed=1, deleted=1, item=sent("LIVE-BODY"))
        )
        progress.update(event(status, processed=2, deleted=1, failed=1))
        assert progress.live
        before_exit = len(stream.getvalue())
    assert not progress.live
    assert "▶ Cleaning up" in plain(stream)
    erasure = stream.getvalue()[before_exit:]
    assert erasure.count("\x1b[2K") >= (3 if verbose else 2)
    assert "\x1b[1A" in erasure
    # A complete run reached every item; a stopped one left two.
    eligible = 2 if status == "complete" else 4
    report = finished(
        subject_report("messages", count=eligible, apply=True),
        CleanupResult(
            eligible=eligible, deleted=1, failed=1, failures=(failure("messages"),)
        ),
        interrupted=status == "cancelled",
    )
    render_cleanup(report, progress_console(stream), verbose=False)
    # Captured bytes include old frames. Only content after the final row erasure
    # belongs to the remaining screen, so do not treat ANSI history as duplication.
    remaining = Text.from_ansi(stream.getvalue().rsplit("\x1b[2K", 1)[1]).plain
    assert ("Cleanup result" in remaining) == (status == "complete")
    assert remaining.count("Deleted 1 · Already gone 0 · Failed 1") == 1
    assert f"Processed 2 of {eligible} eligible" in remaining
    assert "▶ Cleaning up" not in remaining
    assert "LIVE-BODY" not in remaining
    assert "deleted 1" not in remaining


def progress_console(stream: StringIO) -> Console:
    """A second console on the progress line's terminal, as the CLI's stderr."""
    return Console(file=stream, force_terminal=True, color_system=None, width=180)


class _Clock:
    """A ``monotonic`` the test moves on."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.mark.parametrize(
    ("done", "seconds_each", "shown"),
    [
        (4, 1.0, None),
        (5, 1.0, "about 15 s left (estimate)"),
        (10, 30.0, "about 5 min left (estimate)"),
        (20, 1.0, None),
    ],
    ids=["too-few", "seconds", "minutes", "none-left"],
)
def test_the_time_left_is_estimated_from_the_recent_pace_once_enough_are_done(
    monkeypatch, done, seconds_each, shown
):
    clock = _Clock()
    monkeypatch.setattr("scorch.cli.progress.monotonic", clock)
    progress, _ = line(eligible=20)
    with progress:
        progress.update(event(eligible=20))
        for count in range(1, done + 1):
            clock.now += seconds_each
            progress.update(
                event("deleted", eligible=20, processed=count, deleted=count)
            )
        rendered = frame(progress)
    if shown is None:
        assert "estimate" not in rendered
    else:
        assert shown in rendered


def test_a_rate_limit_wait_counts_in_the_pace_and_hides_the_estimate(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr("scorch.cli.progress.monotonic", clock)
    progress, _ = line(eligible=20)
    with progress:
        progress.update(event(eligible=20))
        for count in range(1, 6):
            # The fifth item waited 25 seconds for the rate limit.
            clock.now += 25.0 if count == 5 else 1.0
            progress.update(
                event("deleted", eligible=20, processed=count, deleted=count)
            )
        assert progress.estimate() == pytest.approx(29.0 / 5 * 15)
        progress.rate_limited(RateLimitWait(seconds=30))
        assert "estimate" not in frame(progress)
