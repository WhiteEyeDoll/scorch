"""Long plans in the pager: on a terminal in table mode, a plan's tables
taller than the screen are offered in ``$PAGER`` after a pause that only
chooses whether to look at them.

The pause never confirms anything: the change still needs its typed word.
"""

import os
import re
import shlex
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

from rich.console import Console
from rich.text import Text

from scorch.cli import console as consoles
from scorch.cli.console import interactive, interruptible, live_terminal
from scorch.cli.theme import palette

# The pager without $PAGER: less, passing colours through. Neither -X nor -F:
# less then shows the tables on a screen of its own, and quitting returns to
# the plan.
_DEFAULT = ("less", "-R")
# The first less that can pin lines at the top of its screen (--header).
_HEADER_SINCE = 600
_KEYS_TO_PAGE = frozenset({"\r", "\n", " "})
_KEYS_TO_SKIP = frozenset({"q", "Q", "\x1b"})


def pager_command() -> tuple[str, ...] | None:
    """The pager ``$PAGER`` names, else less; None for one that only prints,
    ``cat`` or nothing, or that cannot be read as a command."""
    given = os.environ.get("PAGER")
    if given is None:
        return _DEFAULT
    try:
        command = tuple(shlex.split(given))
    except ValueError:
        return None
    if not command or Path(command[0]).name == "cat":
        return None
    return command


def _less_version(program: str) -> int | None:
    """The version of the less at ``program``; None when it does not say."""
    try:
        answer = subprocess.run(  # noqa: S603 - The user's own pager, asked for its version.
            [program, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except OSError, subprocess.SubprocessError:
        return None
    found = re.match(r"less (\d+)", answer.stdout)
    return None if found is None else int(found.group(1))


def _pinning(command: Sequence[str]) -> tuple[str, ...]:
    """``command``, pinning the first line on its screen when it is a less
    that can."""
    program = command[0]
    if Path(program).name != "less":
        return tuple(command)
    version = _less_version(program)
    if version is None or version < _HEADER_SINCE:
        return tuple(command)
    return (*command, "--header=1")


def _output_of(console: Console) -> int | None:
    """The descriptor ``console`` writes to, for the pager to write there
    too; None to leave the pager its own standard output."""
    try:
        return console.file.fileno()
    except AttributeError, OSError, ValueError:
        return None


def run_pager(command: Sequence[str], text: str, console: Console) -> None:
    """Show ``text`` in the pager until it quits; an interrupt ends the
    pager and is raised again."""
    process = subprocess.Popen(  # noqa: S603 - The user's own pager.
        _pinning(command), stdin=subprocess.PIPE, stdout=_output_of(console)
    )
    try:
        with interruptible(terminations=True):
            if process.stdin is not None:
                try:
                    process.stdin.write(text.encode("utf-8", errors="replace"))
                    process.stdin.close()
                except BrokenPipeError:
                    # The pager quit before it read everything.
                    pass
            process.wait()
    except BaseException:
        # Cancellation boundary: an interrupt ends the pager first.
        if process.poll() is None:
            process.terminate()
            process.wait()
        raise


def _pause(summary: str, console: Console) -> bool:
    """Whether the person chose to page through the tables. The pause only
    chooses what to look at: it never confirms anything."""
    console.print(
        Text(
            f"{summary} · Enter to page through them, q to skip", style=palette().label
        )
    )
    while True:
        # Looked up when called, so a test can answer it.
        key = consoles.read_key()
        if key in _KEYS_TO_PAGE:
            return True
        if key in _KEYS_TO_SKIP:
            return False


def show_tables(
    console: Console,
    tables: Callable[[Console], None],
    *,
    summary: str,
    paging: bool,
) -> None:
    """Print ``tables``, or, when ``paging`` and they are taller than the
    screen of a terminal that can answer, offer them in the pager.

    ``summary`` says what the tables list; the pager pins it at the top.
    Ctrl-C at the pause or in the pager is raised as ``KeyboardInterrupt``.
    """
    command = pager_command()
    if not paging or command is None or not (live_terminal(console) and interactive()):
        tables(console)
        return
    with console.capture() as captured:
        tables(console)
    text = captured.get()
    if text.count("\n") <= console.size.height:
        tables(console)
        return
    console.print()
    if _pause(summary, console):
        run_pager(command, f"{summary} · q to go back\n{text}", console)
