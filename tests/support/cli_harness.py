"""One way to run the Scorch CLI in tests, and the checks every CLI suite shares."""

import itertools
import json
import os
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from io import StringIO
from pathlib import Path

import pytest
import typer
from rich.console import Console
from rich.text import Text
from typer.core import TyperGroup
from typer.testing import CliRunner, Result

from scorch.application.config import config_file
from scorch.cli import console, main
from scorch.cli.main import app
from tests.support.builtins import builtin_names, profile

type ResultCheck = Callable[[Result], None]


class Terminal:
    """Whether the CLI's checks of its standard streams see a terminal; tests
    flip it."""

    def __init__(
        self, *, stdin: bool = False, stdout: bool = False, stderr: bool = False
    ) -> None:
        self.stdin = stdin
        self.stdout = stdout
        self.stderr = stderr


class _TerminalStream:
    """A standard stream that answers ``isatty`` from the test, and is the
    stream the runner set up, read when called, for everything else."""

    def __init__(
        self, stream: Callable[[], object], is_terminal: Callable[[], bool]
    ) -> None:
        self._stream = stream
        self.isatty = is_terminal

    def __getattr__(self, name: str) -> object:
        return getattr(self._stream(), name)


class _TerminalSys:
    """Stands in for ``sys`` in modules that ask whether a stream is a TTY,
    such as before a prompt, or read standard input."""

    def __init__(self, terminal: Terminal) -> None:
        self.stdin = _TerminalStream(lambda: sys.stdin, lambda: terminal.stdin)
        self.stdout = _TerminalStream(lambda: sys.stdout, lambda: terminal.stdout)
        self.stderr = _TerminalStream(lambda: sys.stderr, lambda: terminal.stderr)


class TtyStream(StringIO):
    """In-memory output that says it is a terminal, as a progress line needs."""

    def isatty(self) -> bool:
        return True

    def screen(self) -> str:
        """The last frame drawn, as plain text: what the terminal shows now.

        A live display returns to the start of its line before redrawing, so
        the text after the last carriage return is the current frame (after
        anything printed before the first one).
        """
        return self.frames()[-1]

    def frames(self) -> list[str]:
        """Every frame drawn, in order, as plain text; the first one follows
        whatever was printed before it."""
        return [Text.from_ansi(frame).plain for frame in self.getvalue().split("\r")]


def patch_terminal(monkeypatch: pytest.MonkeyPatch, terminal: Terminal) -> None:
    """Answer the CLI's terminal checks from ``terminal``.

    ``console.interactive()`` decides whether a prompt can be answered,
    ``console.announce_lock_wait()`` whether a person sees a wait for the
    configuration directory, and the root callback detects
    ``--output-format auto``; nothing else reads a TTY.
    """

    for module in (console, main):
        monkeypatch.setattr(module, "sys", _TerminalSys(terminal))


def forbid_provider_requests(monkeypatch: pytest.MonkeyPatch, reason: str) -> None:
    """Fail the test on any built-in provider's SDK request; ``reason`` states
    the suite's rule. Each provider's profile names its request methods."""

    # Fails when called, before anything is awaited or sent, for an async
    # method and for one a worker thread runs alike.
    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail(reason)

    for name in builtin_names():
        for method in profile(name).request_methods:
            monkeypatch.setattr(method, forbidden)


def use_consoles(
    monkeypatch: pytest.MonkeyPatch,
    *,
    output: Console | None = None,
    errors: Console | None = None,
) -> None:
    """Send the CLI's standard output and standard error to these consoles.

    Every module looks the two consoles up in ``scorch.cli.console`` when it
    prints, so replacing them there redirects everything.
    """

    if output is not None:
        monkeypatch.setattr(console, "console", output)
    if errors is not None:
        monkeypatch.setattr(console, "error_console", errors)


_CLEANUP_COMMANDS = frozenset({"messages", "files", "reactions"})
_DATE_OPTIONS = ("--before", "--after", "--older-than", "--newer-than", "--all-dates")
_DATE_VARIABLES = (
    "SCORCH_BEFORE",
    "SCORCH_AFTER",
    "SCORCH_OLDER_THAN",
    "SCORCH_NEWER_THAN",
)


def _runs_cleanup(args: Sequence[str]) -> bool:
    """Whether the arguments name a cleanup command and then its subcommand."""
    return any(
        argument in _CLEANUP_COMMANDS and not following.startswith("-")
        for argument, following in itertools.pairwise(args)
    )


def _names_dates(args: Sequence[str], env: Mapping[str, str] | None) -> bool:
    """Whether a run's arguments or environment choose its dates."""
    given = {**os.environ, **(env or {})}
    return any(arg.startswith(_DATE_OPTIONS) for arg in args) or any(
        name in given for name in _DATE_VARIABLES
    )


class CliHarness:
    """Run the Typer app synchronously after a fixture's global options.

    Unless the arguments choose ``--output-format``, every run uses
    ``default_output_format``, so table tests never depend on terminal
    detection; output-mode tests pass ``None`` to exercise detection itself.
    A cleanup subcommand that names no dates, in its arguments or the
    environment, gets ``--all-dates``, which every such run needs; tests of
    that requirement pass ``all_dates=False``.
    The terminal width comes from ``COLUMNS`` unless a run sets its own, and is
    applied to the given consoles and to ``COLUMNS`` for that run only.
    ``checks`` are invariants every run must keep, such as privacy.
    """

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        global_args: Sequence[str] = (),
        default_output_format: str | None = "table",
        consoles: Sequence[Console] = (),
        checks: Sequence[ResultCheck] = (),
        color: bool = False,
    ) -> None:
        self._monkeypatch = monkeypatch
        self._global_args = tuple(global_args)
        self._default_output_format = default_output_format
        self._consoles = tuple(consoles)
        self._checks = tuple(checks)
        self._color = color
        self._runner = CliRunner()

    def invoke(
        self,
        args: Sequence[str],
        *,
        input: str | None = None,
        terminal_width: int | None = None,
        env: Mapping[str, str] | None = None,
        all_dates: bool = True,
    ) -> Result:
        """Run with these arguments after the fixture's global options, and
        ``--all-dates`` as the class says."""

        arguments = [*self._global_args, *args]
        if all_dates and _runs_cleanup(args) and not _names_dates(args, env):
            arguments.append("--all-dates")
        if self._default_output_format is not None and not any(
            argument.startswith("--output-format") for argument in arguments
        ):
            arguments = ["--output-format", self._default_output_format, *arguments]
        width = terminal_width or int(os.environ.get("COLUMNS", "80"))
        for shown in self._consoles:
            shown.width = width
        with self._monkeypatch.context() as invocation:
            invocation.setenv("COLUMNS", str(width))
            result = self._runner.invoke(
                app,
                arguments,
                input=input,
                env=env,
                color=self._color,
                terminal_width=width,
            )
        for check in self._checks:
            check(result)
        return result

    def run(
        self,
        *args: str,
        workspace: str | None = "work",
        output_format: str | None = None,
        input: str | None = None,
        terminal_width: int | None = None,
        env: Mapping[str, str] | None = None,
        all_dates: bool = True,
    ) -> Result:
        """Run a command for ``workspace``, in ``output_format`` when given."""
        selection = ["--workspace", workspace] if workspace is not None else []
        output = ["--output-format", output_format] if output_format else []
        return self.invoke(
            [*selection, *output, *args],
            input=input,
            terminal_width=terminal_width,
            env=env,
            all_dates=all_dates,
        )


class ConfigDirCli(CliHarness):
    """Runs against one ``--config-dir``; ``config_file`` is its config.yaml."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        config_dir: Path,
        global_args: Sequence[str] = (),
        default_output_format: str | None = "table",
        consoles: Sequence[Console] = (),
        checks: Sequence[ResultCheck] = (),
        color: bool = False,
    ) -> None:
        super().__init__(
            monkeypatch,
            global_args=("--config-dir", str(config_dir), *global_args),
            default_output_format=default_output_format,
            consoles=consoles,
            checks=checks,
            color=color,
        )
        self.config_dir = config_dir
        # config.yaml itself, for tests that compare its bytes.
        self.config_file = config_file(config_dir)


def command_parameters(*path: str):
    """The Click parameters of ``scorch <path>``, such as ``messages delete``,
    in declaration order."""

    found = typer.main.get_command(app)
    for name in path:
        assert isinstance(found, TyperGroup)
        ctx = found.make_context(name, ["--help"], resilient_parsing=True)
        found = found.get_command(ctx, name)
        assert found is not None
    return found.params


def json_output(result: Result) -> dict:
    """The one JSON document a JSON-mode run prints, with nothing on stderr."""
    assert result.stderr == "", result.stderr
    document = json.loads(result.stdout)
    assert isinstance(document, dict)
    return document


def assert_error(
    result: Result,
    output_format: str,
    *,
    code: str,
    message: str | None = None,
    naming: Iterable[str] = (),
    exit_code: int | None = None,
) -> None:
    """The failure a run reports: in JSON, the one error document with ``code``;
    in the table view, on stderr, however the console wrapped it.

    ``message`` is the whole message; a contract that only says what the
    message must name, such as the option that fixes it, gives ``naming``.
    ``exit_code``, when given, is the status the run exits with.
    """
    if exit_code is not None:
        assert result.exit_code == exit_code, result.output
    if output_format == "json":
        document = json_output(result)
        assert set(document) == {"version", "error"}
        assert document["version"] == 1
        assert document["error"]["code"] == code
        shown = document["error"]["message"]
        if message is not None:
            assert document["error"] == {"code": code, "message": message}
    else:
        shown = " ".join(result.stderr.split())
        if message is not None:
            assert message in shown
    for name in naming:
        assert name in shown


def assert_hidden(result: Result, *, values: Iterable[str]) -> None:
    """None of ``values`` and no traceback on stdout or stderr.

    The one privacy check every CLI suite uses with its own planted values;
    ``result.output`` interleaves both streams, so one check covers each.
    """
    for value in values:
        assert value not in result.output
    assert "Traceback" not in result.output
