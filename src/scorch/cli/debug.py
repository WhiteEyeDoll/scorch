"""``--debug``: what Scorch did, for a bug report, never what anyone wrote.

The trace holds Scorch's own events only: each request a provider sent (its
operation, status, and time, from ``RequestTrace``), each stage a run
reached with its time, what discovery decided (the steps it took, the scope
as counts, and the kinds of its notes), and where in Scorch's code an
unexpected error happened. It never holds credentials, URLs, parameters,
answers, exception text, local variables, message text, names, or IDs.
"""

import os
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from time import monotonic
from types import TracebackType
from typing import TextIO

from rich.text import Text

import scorch
from scorch.application.events import StageReached
from scorch.cli import console as consoles
from scorch.cli.theme import palette
from scorch.cli.wording import counted
from scorch.providers.events import (
    DiscoveryNote,
    DiscoveryProgress,
    RequestTrace,
    ResolvedScope,
    observe_requests,
)

# Scorch's own source files, the only ones a location names.
_PACKAGE = Path(scorch.__file__).resolve().parent
# Through cause and context; a longer chain is cut off here.
_CHAIN_LIMIT = 8


class DebugTrace:
    """Writes one invocation's debug lines through ``write``.

    A failed write stops the trace for the rest of the run instead of failing
    the command: the trace must never change what a run does.
    """

    def __init__(self, write: Callable[[str], None]) -> None:
        self._write = write
        self._broken = False
        self._started = monotonic()
        # The discovery steps traced: a step is traced once, as it starts.
        self._steps: set[tuple[str, str]] = set()

    def line(self, text: str) -> None:
        if self._broken:
            return
        try:
            self._write(f"debug: {text}")
        # A file or console write fails with OSError (a full disk, a closed
        # pipe) or ValueError (a closed stream, or UnicodeEncodeError on a
        # terminal that cannot show a character).
        except OSError, ValueError:
            self._broken = True

    def request(self, trace: RequestTrace) -> None:
        took = f"{trace.seconds:.2f} s"
        if trace.status is None:
            ended = f"no answer ({trace.failure or 'unknown'}) after {took}"
        else:
            ended = f"{trace.status} in {took}"
            if trace.retry_after is not None:
                ended += f", retry after {trace.retry_after} s"
        self.line(f"request {trace.operation}: {ended}")

    def stage(self, event: StageReached) -> None:
        """The stage a run reached, and when, since the trace started."""
        self.line(f"stage {event.stage} at {monotonic() - self._started:.2f} s")

    def scope(self, event: ResolvedScope) -> None:
        channels = counted(event.channels, "channel", "channels")
        self.line(f"scope {channels}, {event.excluded:,} taken out by exclusions")

    def discovery(self, event: DiscoveryProgress) -> None:
        """A discovery step as it starts, by what it counts: one listing
        across every channel counts pages, one per channel counts channels."""
        step = (event.step, event.unit)
        if step not in self._steps:
            self._steps.add(step)
            self.line(f"discovery {event.step} by {event.unit}")

    def note(self, event: DiscoveryNote) -> None:
        """A discovery note by its kind, never the channel it concerns."""
        self.line(f"discovery note {event.kind}")

    def unexpected(self, error: BaseException) -> None:
        """The chain of ``error``'s types, each with its frames in Scorch."""
        for depth, link in enumerate(_chain(error)):
            self.line(f"{'unexpected' if depth == 0 else 'from'} {_type_name(link)}")
            for location in _locations(link.__traceback__):
                self.line(f"  at {location}")


def _chain(error: BaseException) -> Iterator[BaseException]:
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen and len(seen) < _CHAIN_LIMIT:
        seen.add(id(current))
        yield current
        current = current.__cause__ or (
            None if current.__suppress_context__ else current.__context__
        )


def _type_name(error: BaseException) -> str:
    kind = type(error)
    module = kind.__module__
    return (
        kind.__qualname__ if module == "builtins" else f"{module}.{kind.__qualname__}"
    )


def _locations(traceback: TracebackType | None) -> list[str]:
    """``path:line in function`` for each frame in Scorch's own code.

    Read from the code objects only: never a frame's locals or source text.
    """
    locations: list[str] = []
    inside = True
    while traceback is not None:
        code = traceback.tb_frame.f_code
        path = _resolved(code.co_filename)
        inside = path is not None and path.is_relative_to(_PACKAGE)
        if path is not None and inside:
            relative = path.relative_to(_PACKAGE.parent).as_posix()
            locations.append(f"{relative}:{traceback.tb_lineno} in {code.co_name}")
        traceback = traceback.tb_next
    if not inside:
        # Raised in a provider, a library, or Python itself, named no further.
        locations.append("code outside Scorch")
    return locations


def _resolved(filename: str) -> Path | None:
    """``filename`` resolved like the package path, or None if it cannot be.

    An install reached through a symbolic link, such as /home -> /var/home,
    imports its modules under the unresolved path.
    """
    try:
        return Path(filename).resolve()
    # A link loop raises RuntimeError on some versions, a null byte ValueError.
    except OSError, RuntimeError, ValueError:
        return None


# The trace of the running invocation, set by ``tracing``; context-local, like
# the provider observers, so a test's invocation never sees another's.
_current: ContextVar[DebugTrace | None] = ContextVar("debug_trace", default=None)


@contextmanager
def tracing(trace: DebugTrace) -> Generator[None]:
    """Send this invocation's requests and unexpected errors to ``trace``."""
    token = _current.set(trace)
    try:
        with observe_requests(trace.request):
            yield
    finally:
        _current.reset(token)


def trace_unexpected(error: BaseException) -> None:
    """Where ``error`` happened, when a trace is running."""
    trace = _current.get()
    if trace is not None:
        trace.unexpected(error)


def running_trace() -> DebugTrace | None:
    """The invocation's trace, when one is running, for what a command
    traces besides requests: the stages, discovery's steps, scope, and notes."""
    return _current.get()


def to_error_console() -> DebugTrace:
    """A trace on standard error, above any progress line, in table mode."""

    def write(text: str) -> None:
        consoles.error_console.print(Text(text, style=palette().muted), soft_wrap=True)

    return DebugTrace(write)


@contextmanager
def to_file(path: Path) -> Generator[DebugTrace]:
    """A trace written line by line to ``path``, created or emptied, owner-only.

    It is written as the run goes, not replaced atomically, so the lines of a
    run that hangs are already there. A symbolic link is refused.
    """
    descriptor = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
    )
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        os.fchmod(stream.fileno(), 0o600)
        yield DebugTrace(_line_writer(stream))


def _line_writer(stream: TextIO) -> Callable[[str], None]:
    def write(text: str) -> None:
        stream.write(text + "\n")
        stream.flush()

    return write
