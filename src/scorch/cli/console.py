import asyncio
import os
import signal
import sys
import threading
import unicodedata
from collections.abc import Coroutine, Generator
from contextlib import contextmanager, redirect_stdout, suppress
from io import TextIOWrapper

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
            # As Rich does: nothing more reaches the closed pipe, so Python's
            # final flush cannot fail on it.
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        raise BrokenPipeError


console = _Console()
error_console = _Console(stderr=True, markup=False, highlight=False)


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
    machine-readable. A single Ctrl-C, or a termination, interrupts the
    prompt at once, also inside an event loop, as a sign-in's prompts are.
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
    nothing is prompted or echoed.
    """
    return sys.stdin.readline().rstrip("\r\n")


# What a service manager's stop and a closed terminal send. A command treats
# both as Ctrl-C, so one that is stopped still reports what it changed.
_TERMINATIONS = tuple(
    getattr(signal, name) for name in ("SIGTERM", "SIGHUP") if hasattr(signal, name)
)


def run_terminable[T](operation: Coroutine[object, object, T]) -> T:
    """Run ``operation`` in an event loop of its own, which SIGTERM and SIGHUP
    cancel as Ctrl-C does.

    Every event loop a command runs goes through here, so a stop at any
    point, signing in or renewing included, ends as a cancellation the
    command reports, and what an uncertain-outcome boundary keeps, such as a
    rotated sign-in, is saved instead of lost with the process.
    """

    async def terminable() -> T:
        with _terminations_cancel():
            return await operation

    return asyncio.run(terminable())


@contextmanager
def _terminations_cancel() -> Generator[None]:
    """While inside, SIGTERM and SIGHUP cancel the current task, as asyncio's
    runner does on Ctrl-C.

    A signal someone set to be ignored, as ``nohup`` does with SIGHUP, or
    given a handler of their own, keeps it. Where the loop cannot handle
    signals, such as outside the main thread, they keep their default action.
    """
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    installed: list[signal.Signals] = []
    for sent in _TERMINATIONS:
        if task is None or signal.getsignal(sent) != signal.SIG_DFL:
            continue
        try:
            loop.add_signal_handler(sent, task.cancel)
        except NotImplementedError, RuntimeError, ValueError:
            continue
        installed.append(sent)
    try:
        yield
    finally:
        for sent in installed:
            loop.remove_signal_handler(sent)


@contextmanager
def interruptible() -> Generator[None]:
    """Let Ctrl-C and a termination interrupt a blocking prompt, even inside
    an event loop, by raising ``KeyboardInterrupt`` in it.

    The runner's SIGINT handler, and ``run_terminable``'s for a termination,
    only cancel the main task, which a thread blocked in ``input()`` never
    notices: the first Ctrl-C would do nothing visible until Enter, and a
    stop would wait for an answer. Python's default handler raises in the
    prompt instead. A termination someone set to be ignored stays ignored.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = {
        sent: signal.signal(sent, signal.default_int_handler)
        for sent in (signal.SIGINT, *_TERMINATIONS)
        if sent == signal.SIGINT or signal.getsignal(sent) != signal.SIG_IGN
    }
    try:
        yield
    finally:
        for sent, handler in previous.items():
            if handler is not None:
                signal.signal(sent, handler)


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
