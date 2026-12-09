"""Transient stderr progress displays: the stages of a run, discovery, and
applying changes, and the live notes discovery prints while it runs."""

from collections.abc import Callable, Generator, Iterable, Mapping
from contextlib import contextmanager, nullcontext
from math import ceil
from time import monotonic
from types import MappingProxyType, TracebackType
from typing import Self

from rich.console import Console, ConsoleOptions, RenderableType, RenderResult
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    ProgressColumn,
    Task,
    TaskID,
    TextColumn,
    TimeElapsedColumn,
)
from rich.table import Column, Table
from rich.text import Text

from scorch.application.events import RunStage, StageReached, observe_stages
from scorch.cleanup import CleanupProgress
from scorch.cleanup.models import CleanupProgressStatus
from scorch.cli.console import escape_controls, live_terminal
from scorch.cli.debug import running_trace
from scorch.cli.render.items import item_text
from scorch.cli.render.widgets import (
    OUTCOME_LABELS,
    OUTCOMES,
    outcome_accent,
    outcome_text,
)
from scorch.cli.subjects import ActionWords, Subject
from scorch.cli.theme import drawing_in, palette
from scorch.models import Record
from scorch.providers.events import (
    ApprovalWait,
    DiscoveryNote,
    DiscoveryProgress,
    DiscoveryStep,
    DiscoveryUnit,
    RateLimitWait,
    ResolvedScope,
    observe_approvals,
    observe_discovery_progress,
    observe_rate_limits,
    observe_scope,
)
from scorch.providers.models import OpaqueId
from scorch.values import DisplayText

# The labels of the statuses whose words depend neither on the subject nor,
# as an item's outcome does, on OUTCOME_LABELS.
_STATUSES: Mapping[CleanupProgressStatus, str] = MappingProxyType(
    {
        "starting": "Starting",
        "redacting": "Redacting",
        "removing": "Taking out of a channel",
        "stopped": "Stopped",
        "cancelled": "Cancelled",
        "complete": "Complete",
    }
)


def _status_style(status: CleanupProgressStatus) -> str:
    """The accent of a status: its outcome's, or the run's end, or work."""
    colours = palette()
    outcome = OUTCOMES.find(status)
    if outcome is not None:
        return outcome_accent(outcome)
    match status:
        case "stopped" | "cancelled":
            return colours.error
        case "complete":
            return colours.success
        case _:
            return colours.apply


_FINAL_STATUSES = frozenset({"stopped", "cancelled", "complete"})
# The longest in-flight item shown, in cells.
_ITEM_WIDTH = 120


class ProgressState(Record):
    """What the progress line shows: the known counts, the status, any wait.

    ``counts`` is the engine's latest event without its item, or no counts
    before the first one. ``status`` is how the line words that event's status,
    ``retry_at`` the ``time.monotonic()`` deadline of a rate-limit wait, and
    ``item`` the in-flight item's content, shown only in verbose mode.
    """

    counts: CleanupProgress
    status: str = "Waiting"
    status_style: str
    retry_at: float | None = None
    item: str | None = None


def _no_counts(eligible: int) -> CleanupProgress:
    """The counts before the engine's first event: nothing processed yet."""
    return CleanupProgress(
        eligible=eligible,
        processed=0,
        deleted=0,
        redacted=0,
        removed=0,
        already_gone=0,
        failed=0,
        status="starting",
    )


def _one_line(value: str) -> Text:
    safe = escape_controls(value).replace("\t", " ")
    text = Text(
        " ↵ ".join(safe.splitlines()),
        style=palette().body,
        no_wrap=True,
        overflow="ellipsis",
    )
    text.truncate(_ITEM_WIDTH, overflow="ellipsis")
    return text


class _CountColumn(MofNCompleteColumn):
    def render(self, task: Task) -> Text:
        text = super().render(task)
        text.style = palette().preview
        return text


class _ElapsedColumn(TimeElapsedColumn):
    def render(self, task: Task) -> Text:
        text = super().render(task)
        text.style = palette().muted
        return text


_MINUTE = 60


def duration_text(seconds: float) -> str:
    """``seconds`` as a person reads a duration: ``4.2 s``, or ``3 min 5 s``."""
    if seconds < _MINUTE:
        return f"{seconds:.1f} s"
    minutes, rest = divmod(round(seconds), _MINUTE)
    return f"{minutes} min {rest} s" if rest else f"{minutes} min"


def _seconds_left(retry_at: float) -> int:
    """Whole seconds to the ``time.monotonic()`` deadline ``retry_at``."""
    return max(0, ceil(retry_at - monotonic()))


def _short_wait(remaining: int) -> str:
    """Every progress display's rate-limit countdown, short enough to sit
    beside the change line's counts."""
    return f"Rate limited · {remaining}s"


def _retry_text(retry_at: float) -> Text:
    """A rate-limit countdown to the ``time.monotonic()`` deadline ``retry_at``."""
    return Text(_short_wait(_seconds_left(retry_at)), style=palette().warning)


# The change line's status column fits its longest status or a wait under
# 1000 s, so neither a status nor a wait moves it.
_STATUS_WIDTH = max(
    len(text)
    for text in (*_STATUSES.values(), *OUTCOME_LABELS.values(), _short_wait(999))
)


class _ChangeLine:
    """The change line's counts on the left and, on the right, the status, or
    a wait in its place.

    The status column has a fixed width and is aligned to its right edge, so
    the space goes between it and the counts, and nothing moves as statuses
    and waits come and go.
    """

    def __init__(self, counts: Text, status: Text) -> None:
        self._counts = counts
        self._status = status

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        line = Table.grid(padding=(0, 1), expand=True)
        line.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
        line.add_column(
            width=_STATUS_WIDTH, justify="right", no_wrap=True, overflow="ellipsis"
        )
        line.add_row(self._counts, self._status)
        yield line


class _Display(Progress):
    """A label, Rich's bar, a count, and the elapsed time, with the lines
    ``details`` adds; drawn only on an interactive terminal.

    A task whose ``bar`` field is false is drawn without the bar, and its
    count takes the bar's space, cut short only where the line does not fit.
    Each task is laid out on its own, so one line's bar does not take space
    from another's count.
    """

    def __init__(
        self,
        label: ProgressColumn,
        count: ProgressColumn,
        *,
        details: Callable[[], Iterable[RenderableType]],
        console: Console,
    ) -> None:
        # Set first: Rich draws a first frame while it is constructed.
        self._details = details
        # Rich also redraws from its own refresh thread, which does not see
        # the invocation's palette (a context variable), so every frame is
        # drawn in the palette the display was made in.
        self._palette = palette()
        interactive = live_terminal(console)
        self._label = label
        self._bar = BarColumn(
            bar_width=None,
            style=palette().track,
            complete_style=palette().progress,
            finished_style=palette().success,
            pulse_style=palette().accent,
            table_column=Column(ratio=1),
        )
        self._count = count
        self._elapsed = _ElapsedColumn()
        super().__init__(
            self._label,
            self._bar,
            self._count,
            self._elapsed,
            console=console,
            auto_refresh=interactive,
            transient=True,
            disable=not interactive,
            redirect_stdout=False,
            redirect_stderr=False,
            expand=True,
        )

    def make_tasks_table(self, tasks: Iterable[Task]) -> Table:
        lines = Table.grid(expand=True)
        for task in tasks:
            if task.visible:
                lines.add_row(self._line(task))
        return lines

    def _line(self, task: Task) -> Table:
        count = self._count.get_table_column().copy()
        if task.fields.get("bar", True):
            columns = (self._label, self._bar, self._count, self._elapsed)
        else:
            columns = (self._label, self._count, self._elapsed)
            count.ratio = 1
        line = Table.grid(
            *(
                count if column is self._count else column.get_table_column().copy()
                for column in columns
            ),
            padding=(0, 1),
            expand=True,
        )
        line.add_row(*(column(task) for column in columns))
        return line

    def get_renderables(self) -> Iterable[RenderableType]:
        # Built in full inside the block, so no part of the frame is drawn
        # after the palette is reset.
        with drawing_in(self._palette):
            return [*super().get_renderables(), *self._details()]

    def show(self) -> None:
        """Draw the current frame, starting the display the first time."""
        if self.disable:
            return
        if self.live.is_started:
            self.refresh()
        else:
            self.start()

    def close(self) -> None:
        """Erase the display if it was drawn; it is not drawn again."""
        if self.live.is_started:
            self.stop()


class ChangeDisplay:
    """Show transient terminal progress; the final report owns persisted outcomes.

    Redirected and dumb terminals receive no progress output. Message bodies,
    file names, and reacted text are shown only when verbose output is requested.
    ``state`` and ``renderable()`` are the read-only view of what it shows.
    """

    def __init__(
        self,
        eligible: int,
        *,
        subject: Subject,
        words: ActionWords,
        console: Console,
        verbose: bool = False,
    ) -> None:
        self._subject = subject
        self._words = words
        self._verbose = verbose
        self._state = ProgressState(
            counts=_no_counts(eligible), status_style=palette().apply
        )
        self._active = False
        self._closed = False
        self._started = False
        self._display = _Display(
            TextColumn("▶ Cleaning up", style=palette().apply, markup=False),
            _CountColumn(),
            details=self._details,
            console=console,
        )
        self._task_id = self._display.add_task("", start=False, total=eligible)

    @property
    def state(self) -> ProgressState:
        """What the line shows now."""
        return self._state

    @property
    def live(self) -> bool:
        """Whether the line is drawn on the terminal right now."""
        return self._display.live.is_started

    def renderable(self) -> RenderableType:
        """The line as it would be drawn now, even where it is not drawn."""
        return self._display.get_renderable()

    def _details(self) -> Iterable[RenderableType]:
        yield _ChangeLine(self._counts_text(), self._status_text())
        if self._state.item:
            yield _one_line(self._state.item)

    def _status_text(self) -> Text:
        state = self._state
        if state.retry_at is not None:
            return Text(
                _short_wait(_seconds_left(state.retry_at)), style=palette().warning
            )
        return Text(state.status, style=state.status_style)

    def _counts_text(self) -> Text:
        return outcome_text(
            self._state.counts,
            self._words,
            deleted_label=self._subject.done_label,
            final=False,
        )

    def _status(self, status: CleanupProgressStatus) -> str:
        outcome = OUTCOMES.find(status)
        if outcome == "deleted":
            return self._subject.done_label
        if outcome is not None:
            return OUTCOME_LABELS[outcome]
        if status == "deleting":
            return self._subject.doing_label
        return _STATUSES[status]

    def __enter__(self) -> Self:
        if self._active or self._closed:
            raise RuntimeError("ChangeDisplay requires a fresh context")
        self._active = True
        return self

    def update(self, event: CleanupProgress) -> None:
        if not self._active:
            raise RuntimeError("ChangeDisplay.update requires an active context")
        item = (
            item_text(event.item) if self._verbose and event.item is not None else None
        )
        # Events are authoritative, including partial stop/cancel counts. Never
        # advance to total merely because the display context is closing.
        self._state = ProgressState(
            # The item's content stays out of the counts: only ``item`` shows it.
            counts=event.model_copy(update={"item": None}),
            status=self._status(event.status),
            status_style=_status_style(event.status),
            item=self._state.item if item is None else item,
        )
        self._display.update(
            self._task_id, total=event.eligible, completed=event.processed
        )
        # Starting a started task changes nothing (Rich).
        self._display.start_task(self._task_id)
        if event.status in _FINAL_STATUSES:
            self._display.stop_task(self._task_id)
        self._refresh()

    def rate_limited(self, wait: RateLimitWait) -> None:
        """Temporarily show a retry countdown without advancing outcome counts."""
        if not self._active:
            raise RuntimeError("ChangeDisplay.rate_limited requires an active context")
        retry_after = wait.seconds
        if retry_after is None:
            if self._state.retry_at is None:
                return
            self._state = self._state.model_copy(update={"retry_at": None})
        else:
            self._state = self._state.model_copy(
                update={"retry_at": monotonic() + retry_after}
            )
            self._display.start_task(self._task_id)
        self._refresh()

    def _refresh(self) -> None:
        self._started = True
        self._display.show()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._active = False
        self._closed = True
        if self._started:
            self._display.stop_task(self._task_id)
            self._display.close()


# What a step is doing, given its unit, as the display words it.
type StepLabel = Callable[[DiscoveryStep, DiscoveryUnit], str]

_CHANNEL_LISTING = "Listing channels"


def channel_listing_label(step: DiscoveryStep, unit: DiscoveryUnit) -> str:
    """The label of a command that only resolves channels, whatever the step."""
    return _CHANNEL_LISTING


def discovery_label(subject: Subject, step: DiscoveryStep, unit: DiscoveryUnit) -> str:
    """What a discovery step is doing, in the subject's words where the
    command alone does not say it, kept short so the count and the channel
    being read fit beside it on a 100-column line."""
    if step == "channels":
        return _CHANNEL_LISTING
    if step == "confirm":
        return "Confirming against history"
    if step == "scan":
        return f"Scanning history for {subject.plural}"
    doing = "Reading" if step == "read" else subject.search_phrase
    if unit == "pages":
        return f"{doing} in all channels at once"
    return f"{doing} channel by channel"


class _StepColumn(TextColumn):
    """A step's label, or a rate-limit countdown in its place while the
    task carries the wait's ``retry_at``, so the wait takes no line of its
    own."""

    def render(self, task: Task) -> Text:
        retry_at = task.fields.get("retry_at")
        if retry_at is None:
            return super().render(task)
        return Text("▶ ", style=palette().warning).append_text(_retry_text(retry_at))


# Units a step counts too rarely for a bar to say more than its count, one
# request or one channel's read at a time: such a step shows its count alone,
# and the channel being read gets the bar's space.
_COUNTED_WITHOUT_BAR: frozenset[DiscoveryUnit] = frozenset({"channels", "pages"})


class _UnitCountColumn(MofNCompleteColumn):
    """``done/total`` beside a bar, ``done of total`` without one, or
    ``done`` alone without a total, then what is counted, and the channel
    being read, by name or else by ID, when a step names one."""

    def render(self, task: Task) -> Text:
        unit = task.fields.get("unit")
        if not unit:
            return Text()
        count = super().render(task)
        done = int(task.completed)
        if task.total is None:
            count = Text(str(done), style=count.style)
        elif not task.fields.get("bar", True):
            count = Text(f"{done} of {int(task.total)}", style=count.style)
        count.append(f" {unit}", style=palette().muted)
        reading = task.fields.get("reading")
        if reading:
            count.append(f" · {escape_controls(reading)}", style=palette().muted)
        return count


def _channel_text(name: DisplayText | None, channel_id: OpaqueId | None) -> str | None:
    """How a discovery event's channel is shown: by its name, which only
    this transient terminal display shows, or else by its ID."""
    return name or channel_id


def _scope_text(scope: ResolvedScope) -> str:
    """``12 channels (2 excluded)``: the scope as counts."""
    noun = "channel" if scope.channels == 1 else "channels"
    excluded = f" ({scope.excluded:,} excluded)" if scope.excluded else ""
    return f"{scope.channels:,} {noun}{excluded}"


class DiscoveryDisplay:
    """Show transient discovery progress and rate-limit waits on a terminal.

    Providers report the step they are on and how many pages, channels, or
    candidates of it they have finished, and the scope once it is resolved.
    A step counted in pages or channels shows its count without a bar; one
    counted in candidates or messages, which come many at a time, has one.
    A step counted in channels reads one channel at a time, and what is
    reported before it reaches its total is that channel's read: its line
    stays, and the step the read is on shows indented beneath it, until the
    next channel starts or the loop ends. Any other step replaces the line.
    The display keeps its height while a loop runs: the line beneath it is
    always drawn, blank between a channel's steps, and a rate-limit wait
    takes its place; outside a loop the wait takes the place of the step's
    label.
    With ``waiting``, what the display says from the start, it is drawn at
    once, and the scope replaces that text until the first step; without it,
    nothing is drawn until the first report or wait. Redirected and dumb
    terminals receive nothing.
    """

    def __init__(
        self, *, label: StepLabel, console: Console, waiting: str | None = None
    ) -> None:
        self._label = label
        self._step: tuple[DiscoveryStep, DiscoveryUnit] | None = None
        # The step a channel's read is on, and its line, while one shows.
        self._inner_step: tuple[DiscoveryStep, DiscoveryUnit] | None = None
        self._inner_id: TaskID | None = None
        self._looping = False
        self._retry_at: float | None = None
        self._waiting = waiting
        self._display = _Display(
            _StepColumn("{task.description}", style=palette().preview, markup=False),
            _UnitCountColumn(table_column=Column(no_wrap=True, overflow="ellipsis")),
            details=self._details,
            console=console,
        )
        self._task_id = self._display.add_task(
            "" if waiting is None else f"▶ {waiting}…", total=None, unit=""
        )

    def renderable(self) -> RenderableType:
        """The display as it would be drawn now, even where it is not drawn."""
        return self._display.get_renderable()

    def _details(self) -> Iterable[RenderableType]:
        # The line beneath a channel loop, when its read shows no step.
        if not self._looping:
            return
        if self._retry_at is not None:
            yield Text("  ").append_text(_retry_text(self._retry_at))
        elif self._inner_id is None:
            yield Text("")

    def __enter__(self) -> Self:
        if self._waiting is not None:
            self._display.show()
        return self

    def progress(self, event: DiscoveryProgress) -> None:
        """Show ``event``; a new step starts its own count and time."""
        step = (event.step, event.unit)
        if self._looping and event.unit != "channels":
            self._show_inner(step, event)
        else:
            self._end_inner()
            if step != self._step:
                self._step = step
                self._task_id = self._new_task(f"▶ {self._label(*step)}", event)
            self._looping = event.unit == "channels" and (
                event.total is not None and event.done < event.total
            )
            self._display.update(
                self._task_id,
                total=event.total,
                completed=event.done,
                reading=_channel_text(event.channel_name, event.channel_id),
            )
        self._place_wait()
        self._display.show()

    def _new_task(self, description: str, event: DiscoveryProgress) -> TaskID:
        """The task of a new step, in place of the last one's.

        A new task, not a reset one: Rich cannot take a total away, and a
        step may have none.
        """
        self._display.remove_task(self._task_id)
        return self._add_step(description, event)

    def _add_step(self, description: str, event: DiscoveryProgress) -> TaskID:
        """A line for the step ``event`` reports, with a bar unless its unit
        is counted without one."""
        return self._display.add_task(
            description,
            total=event.total,
            unit=event.unit,
            bar=event.unit not in _COUNTED_WITHOUT_BAR,
        )

    def _show_inner(
        self, step: tuple[DiscoveryStep, DiscoveryUnit], event: DiscoveryProgress
    ) -> None:
        if self._inner_id is None or step != self._inner_step:
            self._end_inner()
            self._inner_step = step
            self._inner_id = self._add_step(f"  {self._label(*step)}", event)
        self._display.update(self._inner_id, total=event.total, completed=event.done)

    def _end_inner(self) -> None:
        if self._inner_id is not None:
            self._display.remove_task(self._inner_id)
            self._inner_id = None
            self._inner_step = None

    def scope(self, event: ResolvedScope) -> None:
        """Say how many channels discovery reads, until its first step."""
        if self._step is None and self._waiting is not None:
            self._display.update(
                self._task_id, description=f"▶ {_scope_text(event)} · reading…"
            )
            self._display.show()

    def rate_limited(self, wait: RateLimitWait) -> None:
        """Show a countdown until the provider sends the request again."""
        self._retry_at = None if wait.seconds is None else monotonic() + wait.seconds
        self._place_wait()
        self._display.show()

    def _place_wait(self) -> None:
        """Show a rate-limit wait without changing the display's height: on
        the line beneath a channel loop, in place of the read's step, or
        else in place of the step's label."""
        self._display.update(
            self._task_id, retry_at=None if self._looping else self._retry_at
        )
        if self._inner_id is not None:
            self._display.update(self._inner_id, visible=self._retry_at is None)

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._display.close()


def _both[Event](
    shown: Callable[[Event], None] | None, traced: Callable[[Event], None] | None
) -> Callable[[Event], None] | None:
    """An observer that shows an event and traces it, either, or None."""
    if shown is None or traced is None:
        return shown or traced

    def observe(event: Event) -> None:
        traced(event)
        shown(event)

    return observe


@contextmanager
def discovery_shown(
    label: StepLabel, console: Console | None, *, waiting: str | None = None
) -> Generator[None]:
    """Show a provider's discovery progress, its scope, and rate-limit waits
    on ``console`` while the block runs, saying ``waiting`` until then, and
    trace its steps and scope when a debug trace runs; with no console, as
    in JSON mode, only the trace observes them."""
    display = (
        nullcontext(None)
        if console is None
        else DiscoveryDisplay(label=label, console=console, waiting=waiting)
    )
    trace = running_trace()
    with (
        display as shown,
        observe_rate_limits(None if shown is None else shown.rate_limited),
        observe_discovery_progress(
            _both(
                None if shown is None else shown.progress,
                None if trace is None else trace.discovery,
            )
        ),
        observe_scope(
            _both(
                None if shown is None else shown.scope,
                None if trace is None else trace.scope,
            )
        ),
    ):
        yield


class LiveNotes:
    """Live status for long-running discovery choices; other notes land on the plan.

    One instance serves one discovery: a reaction scan is announced once, and
    the progress line then counts the messages it reads. Without a console,
    as in JSON mode, nothing is printed. A running debug trace records each
    note's kind.
    """

    def __init__(self, console: Console | None) -> None:
        self._console = console
        self._scanning = False
        self._trace = running_trace()

    def __call__(self, note: DiscoveryNote) -> None:
        """Print ``note``; its channel is None for a search across every channel."""
        if self._trace is not None:
            self._trace.note(note)
        if self._console is None:
            return
        if note.kind == "search_retry":
            channel = _channel_text(note.channel_name, note.channel_id)
            searched = (
                "Search results"
                if channel is None
                else f"Search results for {escape_controls(channel)}"
            )
            self._console.print(
                Text(
                    f"{searched} are inconsistent; the index may still be updating "
                    "after recent changes. Retrying…",
                    style=palette().warning,
                )
            )
        elif note.kind == "reaction_scan" and not self._scanning:
            self._scanning = True
            self._console.print(
                Text(
                    "Reading each selected channel's history for your reactions "
                    "within the date limits, instead of listing them directly; "
                    "this takes longer.",
                    style=palette().muted,
                )
            )


# What the line says at each stage that has no display of its own;
# discovery and the changes show their own progress.
_STAGE_LABELS: Mapping[RunStage, str] = MappingProxyType(
    {
        "signing_in": "Signing in",
        "keychain": "Waiting for the OS keychain; unlock it if it asks",
        "renewing": "Renewing the sign-in",
        "checking_account": "Checking the account",
        "stopping": "Stopping; the outcomes so far are kept",
    }
)

# The phases a --verbose run's timings name, by the stages they span.
_PHASES: Mapping[RunStage, str] = MappingProxyType(
    {
        "signing_in": "signing in",
        "keychain": "signing in",
        "renewing": "signing in",
        "checking_account": "finding",
        "discovering": "finding",
        "confirming": "waiting for you",
        "applying": "changing",
        "stopping": "changing",
    }
)


class _StageLine:
    """One stage's transient line: its words, a pulsing bar, and the time."""

    def __init__(self, text: str, console: Console) -> None:
        self._display = _Display(
            TextColumn("{task.description}", style=palette().muted, markup=False),
            TextColumn(""),
            details=lambda: (),
            console=console,
        )
        self._task_id = self._display.add_task(f"▶ {text}…", total=None)
        self._display.show()

    def say(self, text: str) -> None:
        self._display.update(self._task_id, description=f"▶ {text}…")
        self._display.show()

    def close(self) -> None:
        self._display.close()


class RunStages:
    """Follows the stages of one run: says each one that has no display of
    its own on a transient line, traces it when a debug trace runs, and
    times the run's phases.

    Used as a context manager around the whole run, it observes the
    application's stages and erases its line at the end. Only one live
    display can be drawn at a time, so its line is erased as soon as a stage
    with a display of its own starts. Without a console, as in JSON mode,
    nothing is drawn.
    """

    def __init__(self, console: Console | None) -> None:
        self._console = console
        self._trace = running_trace()
        self._line: _StageLine | None = None
        self._stage: RunStage | None = None
        self._since = monotonic()
        self._spent: dict[str, float] = {}

    def __call__(self, event: StageReached) -> None:
        if self._trace is not None:
            self._trace.stage(event)
        self._lap()
        self._stage = event.stage
        text = _STAGE_LABELS.get(event.stage)
        if text is None or self._console is None:
            self._erase()
        elif self._line is None:
            self._line = _StageLine(text, self._console)
        else:
            self._line.say(text)

    def _lap(self) -> None:
        now = monotonic()
        if self._stage is not None:
            phase = _PHASES[self._stage]
            self._spent[phase] = self._spent.get(phase, 0.0) + now - self._since
        self._since = now

    def _erase(self) -> None:
        if self._line is not None:
            self._line.close()
            self._line = None

    def phases(self) -> str:
        """The time each phase took, in order: ``signing in 0.8 s · …``."""
        return " · ".join(
            f"{phase} {duration_text(seconds)}"
            for phase, seconds in self._spent.items()
        )

    @contextmanager
    def following(self) -> Generator[Self]:
        """Observe the stages while the block runs; erase the line after."""
        try:
            with observe_stages(self):
                yield self
        finally:
            self._lap()
            self._stage = None
            self._erase()


class _ApprovalLine:
    """A transient line while a sign-in waits for an approval in the
    browser, with the time left before it gives up."""

    def __init__(self, console: Console) -> None:
        self._console = console
        self._display: _Display | None = None
        self._until = 0.0

    def __call__(self, wait: ApprovalWait) -> None:
        if wait.seconds is None:
            self.close()
            return
        self._until = monotonic() + wait.seconds
        if self._display is None:
            self._display = _Display(
                TextColumn(
                    "▶ Waiting for you to approve the sign-in in the browser",
                    style=palette().muted,
                    markup=False,
                ),
                TextColumn(""),
                details=self._left,
                console=self._console,
            )
            self._display.add_task("", total=None)
        self._display.show()

    def _left(self) -> Iterable[RenderableType]:
        minutes, seconds = divmod(max(0, ceil(self._until - monotonic())), _MINUTE)
        yield Text(
            f"{minutes}:{seconds:02} left; Ctrl-C stops waiting", style=palette().muted
        )

    def close(self) -> None:
        if self._display is not None:
            self._display.close()
            self._display = None


@contextmanager
def approvals_shown(console: Console | None) -> Generator[None]:
    """Show each wait for an approval in the browser on ``console`` while
    the block runs; with None, as in JSON mode, nothing observes them."""
    line = None if console is None else _ApprovalLine(console)
    try:
        with observe_approvals(line):
            yield
    finally:
        if line is not None:
            line.close()
