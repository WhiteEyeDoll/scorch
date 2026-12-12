import os
import signal
import sys
import threading
import unicodedata
from collections.abc import Generator
from contextlib import contextmanager, redirect_stdout, suppress
from io import TextIOWrapper
from types import FrameType
from typing import IO

import typer
from rich.console import Console

from scorch.cli._click import getchar


# The two consoles every command writes to: results on standard output,
# everything said on the way on standard error. Modules look them up here
# when they print, so one replacement redirects all output.
class _Console(Console):
    """A Rich console that reports a closed pipe as the ``OSError`` it is.

    Rich's default exits at once and silently; the caller may still have
    something to say on the other stream, such as a run's counts.
    """

    def on_broken_pipe(self) -> None:
        self.quiet = True
        if self.file is sys.stdout:
            # As Rich does: nothing more reaches the closed pipe.
            _discard(self.file)
        raise BrokenPipeError


console = _Console()
error_console = _Console(stderr=True, markup=False, highlight=False)


def _discard(stream: IO[str]) -> None:
    """Point ``stream``'s descriptor at the null device, so that nothing
    written to it afterwards, Python's final flush included, can fail."""
    with suppress(OSError, ValueError):
        devnull = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull, stream.fileno())
        finally:
            os.close(devnull)


@contextmanager
def unwritable_output_discarded() -> Generator[None]:
    """On the way out, point each standard stream that cannot be written at
    the null device.

    A write that failed, such as on a full disk or a closed pipe, leaves its
    bytes in the stream's buffer, and Python's final flush would fail on
    them again and end the process with status 120 instead of the
    command's own.
    """
    try:
        yield
    finally:
        for name in ("stdout", "stderr"):
            # Either may be missing or replaced, as under pythonw or in tests.
            stream = getattr(sys, name, None)
            if stream is None:
                continue
            try:
                stream.flush()
            except OSError:
                _discard(stream)


@contextmanager
def without_colour(*, disabled: bool) -> Generator[None]:
    """Scope colour suppression to one CLI phase, including Typer's own consoles."""
    if not disabled and not os.environ.get("NO_COLOR"):
        yield
        return
    previous_env = os.environ.get("NO_COLOR")
    previous_consoles = [
        (output, output.no_color) for output in (console, error_console)
    ]
    os.environ["NO_COLOR"] = "1"
    for output, _ in previous_consoles:
        output.no_color = True
    try:
        yield
    finally:
        for output, no_color in previous_consoles:
            output.no_color = no_color
        if previous_env is None:
            os.environ.pop("NO_COLOR", None)
        else:
            os.environ["NO_COLOR"] = previous_env


# Error handlers that already write something for any character.
_TOLERANT = frozenset(
    {"replace", "backslashreplace", "xmlcharrefreplace", "namereplace", "ignore"}
)


@contextmanager
def replacing_unencodable() -> Generator[None]:
    """Write characters the output streams cannot encode as replacements.

    A terminal or pipe whose encoding cannot hold an emoji or a name from the
    service would otherwise fail a command after it did its work, with a raw
    traceback. Every console, prompt, and Typer's own output writes through
    ``sys.stdout`` and ``sys.stderr``, so their error handler is set for one
    invocation and restored afterwards.
    """
    restore: list[tuple[TextIOWrapper, str]] = []
    for name in ("stdout", "stderr"):
        # Either may be missing or replaced, as under pythonw or in tests.
        stream = getattr(sys, name, None)
        if isinstance(stream, TextIOWrapper) and stream.errors not in _TOLERANT:
            restore.append((stream, stream.errors))
            stream.reconfigure(errors="replace")
    try:
        yield
    finally:
        for stream, errors in restore:
            # Reconfiguring flushes first; a closed or broken stream keeps
            # whatever it had, as the process is ending its output anyway.
            with suppress(OSError, ValueError):
                stream.reconfigure(errors=errors)


@contextmanager
def quiet_error_console(*, enabled: bool) -> Generator[None]:
    """Keep standard error silent for one JSON-mode command.

    JSON mode promises nothing on standard error: everything a command has to
    say is in the document on standard output.
    """
    previous = error_console.quiet
    error_console.quiet = previous or enabled
    try:
        yield
    finally:
        error_console.quiet = previous


def announce_lock_wait() -> None:
    """Say that another command holds the configuration directory, to a
    person at a terminal only; JSON mode stays silent there."""
    if sys.stderr.isatty() and not error_console.quiet:
        error_console.print(
            "Waiting for another Scorch command to finish with the configuration "
            "directory (it may be waiting for a keychain dialog)..."
        )


# Kept as they are: line breaks and tabs, and the joiners that hold emoji
# sequences and some scripts' letters together, which cannot reorder or
# hide text.
_SHOWN = frozenset("\n\t\u200c\u200d")


def escape_controls(text: str) -> str:
    """Display control, formatting, and surrogate characters literally."""
    return "".join(
        char.encode("unicode_escape").decode("ascii")
        if unicodedata.category(char) in {"Cc", "Cf", "Cs"} and char not in _SHOWN
        else char
        for char in text
    )


def read_answer(label: str, *, default: str = "", secret: bool = False) -> str:
    """One answer from the terminal, prompting on stderr; Ctrl-C/EOF propagate.

    The label, and a default shown in it, are escaped: either can hold names
    from the service. Click echoes visible input to stdout even when the
    prompt uses stderr, so stdout is redirected for the prompt and stays
    machine-readable. A single Ctrl-C, or a stop, interrupts the prompt at
    once, also inside an event loop, as a sign-in's prompts are.
    """
    # Never put stored secrets in defaults.
    shown = escape_controls(label)
    if default and not secret:
        # Display an escaped copy while Enter still returns the original value.
        shown = f"{shown} [{escape_controls(default)}]"
    with interruptible(), redirect_stdout(error_console.file):
        return typer.prompt(
            shown, default=default, show_default=False, hide_input=secret, err=True
        )


def read_line() -> str:
    """One line of standard input without its line ending; "" at its end.

    For values piped in, such as secrets kept out of the command line, so
    nothing is prompted or echoed. Ctrl-C, or a stop, interrupts the wait
    for it at once, as at a prompt.
    """
    with interruptible():
        return sys.stdin.readline().rstrip("\r\n")


# What a service manager's stop and a closed terminal send. A command treats
# both as Ctrl-C, so one that is stopped still reports what it changed.
_TERMINATIONS = tuple(
    getattr(signal, name) for name in ("SIGTERM", "SIGHUP") if hasattr(signal, name)
)


@contextmanager
def terminations_as_interrupts() -> Generator[None]:
    """While inside, SIGTERM and SIGHUP do what Ctrl-C would do at that moment.

    One handler, for a command's whole duration, hands each to whatever
    handles SIGINT then: inside an event loop, asyncio's runner, which
    cancels the main task on the first and raises ``KeyboardInterrupt`` on
    the next; outside one, and at a prompt or a wait that a stop may end
    (``interruptible``), Python's own, which raises it at once. So a stop is
    a Ctrl-C at every point of a command, the event loop's shutdown
    included, and what an uncertain-outcome boundary keeps, such as a
    rotated sign-in, is saved instead of lost with the process. Where Ctrl-C
    itself is ignored, as in a background job, a stop raises as Python's own
    handler does.

    A signal someone set to be ignored, as ``nohup`` does with SIGHUP, or
    gave a handler of their own, keeps it; outside the main thread, where no
    handler can be set, both keep their default action.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = {
        sent: signal.signal(sent, _as_interrupt)
        for sent in _TERMINATIONS
        if signal.getsignal(sent) == signal.SIG_DFL
    }
    try:
        yield
    finally:
        for sent, handler in previous.items():
            signal.signal(sent, handler)


def _as_interrupt(signum: int, frame: FrameType | None) -> None:
    """Handle a termination as SIGINT's current handler handles Ctrl-C."""
    del signum
    handler = signal.getsignal(signal.SIGINT)
    if not callable(handler):
        handler = signal.default_int_handler
    handler(signal.SIGINT, frame)


@contextmanager
def interruptible() -> Generator[None]:
    """Let Ctrl-C, and a stop, interrupt a blocking call, even inside an
    event loop, by raising ``KeyboardInterrupt`` in it.

    The runner's SIGINT handler only cancels the main task, which a thread
    blocked in ``input()``, in a lock, or in the OS keychain never notices:
    the first Ctrl-C would do nothing visible until the call returned, and a
    stop would wait as long. Python's default handler raises in the call
    instead, and ``terminations_as_interrupts`` hands a stop to it.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        yield
    finally:
        if previous is not None:
            signal.signal(signal.SIGINT, previous)


if sys.platform == "win32":

    def _discard_typed_ahead() -> None:
        """Nothing to discard: Windows consoles have no POSIX input queue."""

else:
    import termios

    def _discard_typed_ahead() -> None:
        """Discard what was typed at the terminal but not yet read, so an
        answer counts only when typed after its question was shown.

        Only where standard input is a terminal; best effort, as the
        answer is still compared exactly afterwards.
        """
        if not interactive():
            return
        with suppress(OSError, ValueError, termios.error):
            termios.tcflush(sys.stdin, termios.TCIFLUSH)


def read_confirmation(label: str) -> str:
    """A confirmation answer, typed after the question was shown: input
    typed ahead, such as while the plan was being found, is discarded.
    Ctrl-C or end of input counts as no answer."""
    _discard_typed_ahead()
    try:
        return read_answer(label)
    # Cancellation boundary, deliberately not failures.CANCELLATIONS: the
    # prompt blocks without awaiting, so a task's cancellation cannot reach
    # it, and these two are how the person declines to answer.
    except typer.Abort, KeyboardInterrupt:
        return ""


def interactive() -> bool:
    """Whether standard input is a terminal that can answer a prompt."""
    return sys.stdin.isatty()


def live_terminal(console: Console) -> bool:
    """Whether ``console`` draws on a terminal that can move its cursor, as
    a progress line or a pager needs."""
    # FORCE_COLOR may make Rich report a pipe as a terminal. It must not
    # authorize cursor controls or live refreshes on redirected output.
    return (
        console.file.isatty() and console.is_terminal and not console.is_dumb_terminal
    )


def read_key() -> str:
    """One key from the terminal, not echoed; Ctrl-C raises
    ``KeyboardInterrupt`` at once, also inside an event loop, and a
    termination does too."""
    with interruptible():
        return getchar()
