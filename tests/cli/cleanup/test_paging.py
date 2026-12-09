"""A plan's tables taller than the screen, offered in the pager after a pause,
and the typed confirmation after them.

The pause only chooses whether to look: the change still needs its typed
word, typed after the plan was shown, and Ctrl-C or the end of input at the
pause, or Ctrl-C in the pager, cancels before the prompt. Everything else,
every run that cannot page or asks nothing, and a pager that cannot start,
prints straight through.
"""

import json
import shlex
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from rich.console import Console

from scorch.cli import console as consoles
from tests.support.cli_harness import Terminal, TtyStream, use_consoles

_PAUSE = "1 channel and 2 messages to list · Enter to page through them, q to skip"
_PINNED = "1 channel and 2 messages to list · q to go back"
_TABLE = "# Channels"
_PROMPT = "Type DELETE"

# A pager that keeps what it was given, and with "interrupt" then
# interrupts Scorch as Ctrl-C in the pager would.
_PAGER = """
import os, signal, sys, time
with open(sys.argv[1], "wb") as kept:
    kept.write(sys.stdin.buffer.read())
if sys.argv[2] == "interrupt":
    os.kill(os.getppid(), signal.SIGINT)
    time.sleep(30)
"""
# A less that says its version, and keeps its arguments and its input.
_LESS = """#!{python}
import sys
if sys.argv[1:] == ["--version"]:
    print("less {version} (PCRE2 regular expressions)")
    sys.exit(0)
with open(sys.argv[0] + ".args", "w") as kept:
    kept.write("\\n".join(sys.argv[1:]))
sys.stdin.read()
"""


def _console(stream: TtyStream | None, *, height: int) -> Console:
    """A 100-column console: a terminal of ``height`` rows on ``stream``,
    or redirected output without one."""
    if stream is None:
        return Console(stderr=True, width=100, force_terminal=False, color_system=None)
    return Console(
        file=stream, force_terminal=True, color_system=None, width=100, height=height
    )


class Screen:
    """Standard output and standard error on terminals, the keys pressed at
    the pause, and the pager's input."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.errors = TtyStream()
        self.output = TtyStream()
        self.paged = tmp_path / "paged.txt"
        self.keys: list[str | BaseException] = []
        self.pauses = 0
        self._tmp_path = tmp_path
        self._monkeypatch = monkeypatch
        self.size(height=6)
        monkeypatch.setattr(consoles, "read_key", self._read_key)
        self.pager()

    def size(self, *, height: int, errors: bool = True) -> None:
        use_consoles(
            self._monkeypatch,
            output=_console(self.output, height=height),
            errors=_console(self.errors if errors else None, height=height),
        )

    def pager(self, mode: str = "keep") -> None:
        script = self._tmp_path / "pager.py"
        script.write_text(_PAGER)
        self._monkeypatch.setenv(
            "PAGER", shlex.join([sys.executable, str(script), str(self.paged), mode])
        )

    def less(self, version: int) -> Path:
        """A fake less of ``version`` as the pager; returns where it keeps
        its arguments."""
        program = self._tmp_path / "bin" / "less"
        program.parent.mkdir(exist_ok=True)
        program.write_text(_LESS.format(python=sys.executable, version=version))
        program.chmod(0o755)
        self._monkeypatch.setenv("PAGER", f"{program} -R")
        return program.with_suffix(".args")

    def _read_key(self) -> str:
        self.pauses += 1
        key = self.keys.pop(0)
        if isinstance(key, BaseException):
            raise key
        return key

    def shown(self) -> str:
        return "\n".join(self.errors.frames())


@pytest.fixture
def screen(
    workspace_cli,
    served,
    terminal: Terminal,
    xterm_environment: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Screen:
    terminal.stdin = terminal.stdout = True
    return Screen(tmp_path, monkeypatch)


def _delete(workspace_cli, *flags: str):
    return workspace_cli.run(
        "messages", "delete", "--verbose", *flags, input="DELETE\n"
    )


def test_enter_pages_through_the_tables_then_the_prompt_follows(
    workspace_cli, provider, screen: Screen
):
    screen.keys = ["x", "\r"]
    result = _delete(workspace_cli)
    assert result.exit_code == 0, result.output
    shown = screen.shown()
    # The panel and the pause, then the prompt: the tables are in the pager.
    assert _PAUSE in shown
    assert _TABLE not in shown
    assert _PROMPT in result.stderr
    paged = screen.paged.read_text()
    assert paged.splitlines()[0] == _PINNED
    assert _TABLE in paged
    # Another key waits for one of the two; the pause never confirmed.
    assert screen.pauses == 2
    assert len(provider.changes) == 2


def test_q_skips_the_tables_and_the_change_still_needs_its_word(
    workspace_cli, provider, screen: Screen
):
    screen.keys = ["q"]
    result = workspace_cli.run("messages", "delete", "--verbose", input="no\n")
    assert result.exit_code == 1, result.output
    shown = screen.shown()
    assert _PAUSE in shown
    assert _TABLE not in shown
    assert _PROMPT in result.stderr
    assert not screen.paged.exists()
    assert provider.changes == []


@pytest.mark.parametrize(
    "where", ["ctrl-c-at-the-pause", "ctrl-d-at-the-pause", "nothing-read", "pager"]
)
def test_ctrl_c_or_end_of_input_at_the_pause_and_ctrl_c_in_the_pager_cancel(
    workspace_cli, provider, screen: Screen, where
):
    keys: dict[str, list[str | BaseException]] = {
        "ctrl-c-at-the-pause": [KeyboardInterrupt()],
        # What the terminal's key read raises for Ctrl-D.
        "ctrl-d-at-the-pause": [EOFError()],
        # A terminal that reads nothing more, as one that hung up: no second
        # read follows.
        "nothing-read": [""],
        "pager": ["\r"],
    }
    screen.keys = keys[where]
    if where == "pager":
        screen.pager("interrupt")
    result = _delete(workspace_cli)
    assert result.exit_code == 1, result.output
    assert "Cancelled; no messages were deleted" in screen.shown()
    assert _PROMPT not in result.stderr
    assert provider.changes == []


def _no_pager(workspace_cli, screen: Screen, monkeypatch) -> list[str]:
    return ["--no-pager"]


def _pager_cat(workspace_cli, screen: Screen, monkeypatch) -> list[str]:
    monkeypatch.setenv("PAGER", "cat")
    return []


def _pager_empty(workspace_cli, screen: Screen, monkeypatch) -> list[str]:
    monkeypatch.setenv("PAGER", "")
    return []


def _tall_screen(workspace_cli, screen: Screen, monkeypatch) -> list[str]:
    screen.size(height=200)
    return []


def _dumb_terminal(workspace_cli, screen: Screen, monkeypatch) -> list[str]:
    monkeypatch.setenv("TERM", "dumb")
    return []


def _redirected(workspace_cli, screen: Screen, monkeypatch) -> list[str]:
    screen.size(height=6, errors=False)
    return []


@pytest.mark.parametrize(
    "straight",
    [_no_pager, _pager_cat, _pager_empty, _tall_screen, _dumb_terminal, _redirected],
    ids=lambda case: case.__name__.strip("_").replace("_", "-"),
)
def test_without_paging_the_tables_print_straight_through(
    workspace_cli,
    provider,
    screen: Screen,
    monkeypatch,
    straight: Callable[..., list[str]],
):
    flags = straight(workspace_cli, screen, monkeypatch)
    root = ["--no-pager"] if flags else []
    result = workspace_cli.invoke(
        [*root, "--workspace", "work", "messages", "delete", "--verbose"],
        input="DELETE\n",
    )
    assert result.exit_code == 0, result.output
    assert screen.pauses == 0
    assert not screen.paged.exists()
    shown = screen.shown() if straight is not _redirected else result.stderr
    assert _TABLE in shown
    assert len(provider.changes) == 2


@pytest.mark.parametrize("answerable", [True, False], ids=["terminal", "no-terminal"])
def test_a_run_that_asks_nothing_prints_its_tables_straight_through(
    workspace_cli, provider, screen: Screen, terminal: Terminal, answerable
):
    terminal.stdin = answerable
    result = workspace_cli.run("messages", "delete", "--verbose", "--no-confirm")
    assert result.exit_code == 0, result.output
    assert screen.pauses == 0
    assert _TABLE in screen.shown()
    assert len(provider.changes) == 2


def test_json_never_pauses_or_pages(workspace_cli, provider, screen: Screen):
    result = workspace_cli.run(
        "messages", "delete", "--verbose", "--no-confirm", output_format="json"
    )
    assert result.exit_code == 0, result.output
    assert json.loads(screen.output.getvalue())["result"]["deleted"] == 2
    assert screen.pauses == 0
    assert not screen.paged.exists()
    assert screen.errors.getvalue() == ""


def test_a_preview_pages_its_tables_too(workspace_cli, provider, screen: Screen):
    screen.keys = ["\r"]
    result = workspace_cli.run("messages", "delete", "--verbose", "--preview")
    assert result.exit_code == 0, result.output
    shown = "\n".join(screen.output.frames())
    assert _PAUSE in shown
    assert _TABLE not in shown
    assert "To make this change, run it without --preview:" in shown
    assert _TABLE in screen.paged.read_text()


@pytest.mark.parametrize(("version", "pinned"), [(643, True), (590, False)])
def test_only_a_less_that_can_pins_the_summary_line(
    workspace_cli, provider, screen: Screen, version, pinned
):
    arguments = screen.less(version)
    screen.keys = ["\r"]
    result = _delete(workspace_cli)
    assert result.exit_code == 0, result.output
    assert arguments.read_text().splitlines() == (
        ["-R", "--header=1"] if pinned else ["-R"]
    )


def test_a_pager_that_cannot_start_leaves_the_tables_printed(
    workspace_cli, provider, screen: Screen, tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("PAGER", str(tmp_path / "missing-pager"))
    screen.keys = ["\r"]
    result = _delete(workspace_cli)
    assert result.exit_code == 0, result.output
    shown = screen.shown()
    assert _PAUSE in shown
    assert _TABLE in shown
    assert _PROMPT in result.stderr
    assert len(provider.changes) == 2


class _Termios:
    """Stands in for the terminal's input queue: a flush discards what was
    typed and not yet read."""

    TCIFLUSH = 0
    error = OSError

    def __init__(self) -> None:
        self.flushed: list[int] = []

    def tcflush(self, stream, queue: int) -> None:
        self.flushed.append(queue)
        stream.read()


def test_what_was_typed_before_the_prompt_does_not_confirm(
    workspace_cli, provider, screen: Screen, monkeypatch
):
    termios = _Termios()
    monkeypatch.setattr(consoles, "termios", termios)
    screen.keys = ["q"]
    # Typed while the plan was being found, before the prompt was shown.
    result = _delete(workspace_cli)
    assert result.exit_code == 1, result.output
    assert _PROMPT in result.stderr
    assert termios.flushed == [termios.TCIFLUSH]
    assert provider.changes == []
