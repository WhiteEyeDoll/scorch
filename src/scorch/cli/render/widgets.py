"""The pieces every table-mode view is built from: cells, panels, and tables."""

import shlex
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from types import MappingProxyType

from rich import box
from rich.console import Console, Group, RenderableType
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from scorch.application.pins import RenamedEntry
from scorch.cleanup import CleanupProgress, CleanupResult, Outcome
from scorch.cli.console import escape_controls
from scorch.cli.reports import UsageExample
from scorch.cli.subjects import ActionWords
from scorch.cli.theme import WORDMARK, palette
from scorch.models import Record
from scorch.providers.models import Identity
from scorch.values import Choice

# Bytes in a KiB, and each binary unit in the next one.
_UNIT = 1024


# The title of an Examples panel, in a command's help or a provider's
# reference.
_EXAMPLES = "💡 Examples"


def help_panel(body: RenderableType, title: str, *, style: str | None = None) -> Panel:
    """A titled panel, like the panels of a command's help."""
    return Panel(
        body,
        title=Text(title, style=style or palette().header),
        title_align="left",
        border_style=palette().border,
    )


def examples_panel(examples: Iterable[UsageExample], *, note: str) -> Panel:
    """An Examples panel: each example's description over its command line,
    then ``note``."""
    colours = palette()
    grid = Table.grid(expand=True)
    grid.add_column(ratio=1)
    for example in examples:
        grid.add_row(Text(example.description, style=colours.label))
        grid.add_row(Text(shlex.join(("scorch", *example.command)), style=colours.body))
        grid.add_row()
    grid.add_row(Text(note, style=colours.muted))
    return help_panel(grid, _EXAMPLES)


def print_command(console: Console, command: Sequence[str]) -> None:
    """A command on a line of its own and never wrapped, so it can be copied
    whole."""
    console.print(
        Text(escape_controls(shlex.join(command)), style=palette().emphasis),
        soft_wrap=True,
    )


def cell_text(value: object) -> Text:
    """Any value as text, with control and formatting characters escaped."""
    return Text(escape_controls(str(value)))


def lines_text(lines: Sequence[str]) -> Text:
    """One escaped line per entry; escaping each keeps the separators intact."""
    return Text("\n").join(cell_text(line) for line in lines)


def named_id_text(name: str | None, identifier: str) -> Text:
    """A remote name with its ID muted beside it, or the ID alone."""
    text = cell_text(name or identifier)
    text.stylize(palette().emphasis)
    if name:
        text.append(" · ", style=palette().muted)
        secondary = cell_text(identifier)
        secondary.stylize(palette().muted)
        text.append_text(secondary)
    return text


def account_grid(configuration: str, identity: Identity | None) -> Table:
    """The label and value columns of every panel, opened by the rows that say
    which local workspace and which account a command uses.

    Every panel shows them the same way: the remote names first, with the IDs
    muted beside them.
    """
    details = Table.grid(padding=(0, 2))
    details.add_column(style=palette().label, no_wrap=True)
    details.add_column(style=palette().body, overflow="fold")
    configuration_text = cell_text(configuration)
    configuration_text.stylize(palette().emphasis)
    details.add_row("Configuration", configuration_text)
    if identity is None:
        return details
    details.add_row(
        "Workspace", named_id_text(identity.workspace, identity.workspace_id)
    )
    details.add_row("User", named_id_text(identity.user, identity.user_id))
    return details


def heading(title: str, accent: str) -> Text:
    """The SCORCH wordmark and a title, the top line of every panel."""
    text = Text(WORDMARK, style="bold")
    text.stylize(palette().brand)
    text.append(" · ", style=palette().muted)
    text.append(title, style=accent)
    return text


def _fits(text: Text, console: Console) -> bool:
    """Whether ``text`` fits in a panel's top or bottom edge between its corners,
    with a space on each side."""
    return text.cell_len + 2 <= console.width - 4


def print_panel(
    console: Console,
    details: Table,
    *,
    title: Text,
    subtitle: str | None,
    subtitle_style: str,
) -> None:
    """A panel of details after a blank line, framed like every other.

    The title and any subtitle sit in the frame when they fit there; in a
    terminal too narrow for them, they go inside it, where they wrap instead
    of being cut off.
    """
    subtitle_text = None if subtitle is None else Text(subtitle, style=subtitle_style)
    framed = _fits(title, console) and (
        subtitle_text is None or _fits(subtitle_text, console)
    )
    inside: list[RenderableType] = [title, "", details]
    if subtitle_text is not None:
        inside += ["", subtitle_text]
    console.print()
    console.print(
        Panel(
            details if framed else Group(*inside),
            title=title if framed else None,
            title_align="left",
            subtitle=subtitle_text if framed else None,
            subtitle_align="left",
            border_style=palette().border,
            padding=(1, 2),
        )
    )


_NUMERIC_COLUMNS = frozenset({"count", "size"})
# Identifiers, times, and the emoji, which the body's text stands apart from.
_MUTED_COLUMNS = frozenset(
    {
        "id",
        "channel_id",
        "message_id",
        "file_id",
        "reaction",
        "sent_at",
        "uploaded_at",
        "message_sent_at",
    }
)


def _column_style(column: str) -> str:
    colours = palette()
    if column in _NUMERIC_COLUMNS:
        return colours.number
    if column in _MUTED_COLUMNS:
        return colours.muted
    return colours.error if column == "code" else colours.body


def _header(record_type: type[Record], column: str) -> str:
    """A column's header: its field's ``title``, else the field's name in
    words, such as ``Channel ID`` for ``channel_id``."""
    title = record_type.model_fields[column].title
    if title is not None:
        return title
    words = " ".join("ID" if word == "id" else word for word in column.split("_"))
    return words[:1].upper() + words[1:]


def print_table(
    console: Console, records: Sequence[Record], *, lines: bool = False
) -> None:
    """Print rows of one record type as a table; empty input says so.

    Each field is a column, in field order, headed by ``_header``; a field
    that is None in the first row is left out, so a record leaves out a
    column by leaving it unset in every row. ``lines`` rules between rows,
    for cells that wrap onto several lines.
    """
    if not records:
        console.print(Text("No results.", style=palette().muted))
        return
    rows = [record.model_dump(exclude_none=True) for record in records]
    columns = list(rows[0])
    table = Table(
        box=box.ROUNDED,
        border_style=palette().border,
        style=palette().body,
        show_header=True,
        header_style=palette().table_header,
        show_lines=lines,
        expand=True,
    )
    for column in columns:
        # No column is flexible: a flexible text column would receive only the
        # space left over by unbreakable IDs and timestamps in narrow terminals.
        table.add_column(
            _header(type(records[0]), column),
            style=_column_style(column),
            justify="right" if column in _NUMERIC_COLUMNS else "left",
            overflow="fold",
        )
    for row in rows:
        cells = []
        for column in columns:
            cell = cell_text(row[column])
            if column in _NUMERIC_COLUMNS and row[column] == 0:
                cell.stylize(f"not bold {palette().muted}")
            cells.append(cell)
        table.add_row(*cells)
    console.print(table)


def human_size(size: int) -> str:
    """Binary units with one decimal; JSON reports keep the exact byte count."""
    if size < _UNIT:
        return f"{size:,} B"
    value = size / _UNIT
    units = ("KiB", "MiB", "GiB", "TiB")
    unit = units[0]
    for unit in units:
        if value < _UNIT or unit == units[-1]:
            break
        value /= _UNIT
    return f"{value:,.1f} {unit}"


def compact_timestamp(value: datetime) -> str:
    """``2024-01-31 09:30:00Z`` for human tables; JSON keeps the full ISO form."""
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%SZ")


def reference_lines(references: Sequence[str], pinned_by: Mapping[str, str]) -> Text:
    """One reference per line: selectors as typed first, then pinned channels.

    Pinned channels show their saved reference with the ID muted. The JSON report
    keeps references in configuration order; this ordering is display only.
    """
    ordered = [reference for reference in references if reference not in pinned_by]
    ordered += [reference for reference in references if reference in pinned_by]
    return Text("\n").join(
        _reference_text(reference, pinned_by) for reference in ordered
    )


def _reference_text(reference: str, pinned_by: Mapping[str, str]) -> Text:
    saved = pinned_by.get(reference)
    if saved is None or saved == reference:
        return cell_text(reference)
    return named_id_text(saved, reference)


def renamed_note(entry: RenamedEntry) -> str:
    """How to correct a pinned channel whose saved reference no longer names it.

    Names come from the service; callers print the note escaped. The
    commands quote them, so they can be copied whatever the name holds; a
    report read back from JSON keeps only the ID.
    """
    if entry.name is None or entry.reference is None:
        return (
            f"Pinned channel {entry.id} was renamed; correct its saved "
            f"{entry.list} entry with config add and config remove, then pin again"
        )
    return (
        f"Pinned channel {entry.reference} is now named {entry.name}; run config "
        f"add {entry.list} {shlex.quote(entry.name)} and config remove "
        f"{entry.list} {shlex.quote(entry.reference)}, then pin again"
    )


# A run's outcome counts, in the order every view shows them.
OUTCOMES = Choice[Outcome](Outcome)


def outcome_accent(outcome: Outcome) -> str:
    """The outcome's accent: of its count when it is not zero, and of the
    status that reports one item's outcome."""
    colours = palette()
    match outcome:
        case "deleted" | "redacted" | "removed":
            return colours.success
        case "already_gone":
            return colours.preview
        case "failed":
            return colours.error


# How a result and a status name each outcome; a deletion takes its subject's
# word instead, such as "Deleted" or "Removed".
OUTCOME_LABELS: Mapping[Outcome, str] = MappingProxyType(
    {
        "redacted": "Redacted",
        "removed": "Taken out of channels",
        "already_gone": "Already gone",
        "failed": "Failed",
    }
)
# The progress line's counts, redrawn as they change, name each outcome in
# lowercase, and this one shorter.
_SHORT_LABELS: Mapping[Outcome, str] = MappingProxyType(
    {"removed": "taken out", "already_gone": "gone"}
)


def _label(outcome: Outcome, deleted_label: str, *, final: bool) -> str:
    label = deleted_label if outcome == "deleted" else OUTCOME_LABELS[outcome]
    return label if final else _SHORT_LABELS.get(outcome, label.lower())


def outcome_text(
    tally: CleanupResult | CleanupProgress,
    words: ActionWords,
    *,
    deleted_label: str,
    final: bool,
) -> Text:
    """The outcome counts, in their order, a deletion named ``deleted_label``.

    The ``final`` result names only the outcomes that happened, in full, groups
    digits, and bolds the accents. The progress line, redrawn as it counts,
    does none of that: it shows every outcome the action can produce, at zero
    too, so its columns stay put, and another only when it is not zero.
    """
    counts: Mapping[Outcome, int] = {
        "deleted": tally.deleted,
        "redacted": tally.redacted,
        "removed": tally.removed,
        "already_gone": tally.already_gone,
        "failed": tally.failed,
    }
    colours = palette()
    text = Text(style=colours.body)
    for outcome in OUTCOMES.values:
        count = counts[outcome]
        if not count and (final or outcome not in words.outcomes):
            continue
        if text:
            text.append(" · ", style=colours.muted)
        text.append(f"{_label(outcome, deleted_label, final=final)} ")
        if final:
            style = f"bold {outcome_accent(outcome)}"
        elif count:
            style = outcome_accent(outcome)
        else:
            style = colours.muted
        text.append(f"{count:,}" if final else str(count), style=style)
    return text
